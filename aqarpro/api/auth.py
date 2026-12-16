# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""One way in for everyone (AQP-UJ-001 B2–B6, REG-01–09, REG-21).

	start(identifier) ─ code ─▶ verify ─┬─ known person ──▶ signed in
	password_login ─────────────────────┤        └─ two-step on ──▶ second_step ──▶ signed in
	Google / Apple (api/social.py) ─────┴─ new person ───▶ complete (name, what for, consents) ──▶ signed in

The caller never picks "sign in" or "register": the verified email or mobile decides. Each step answers
`{"status": "signed-in" | "second-step" | "enrol-second-step" | "new", ...}`; unfinished ones carry a
`ticket` (cache only, 30 minutes) that the next call hands back.
"""

from __future__ import annotations

import secrets

import frappe
from frappe import _
from frappe.sessions import clear_sessions
from frappe.utils import cint
from frappe.utils.password import check_password

from aqarpro.api.session import _sign_in, keep_signed_in
from aqarpro.serializers import SIGNUP_ORG_TYPES
from aqarpro.utils import errors, identity, one_time_code, two_factor
from aqarpro.utils.command import retry_on_deadlock, safe_commit, write_audit
from aqarpro.utils.consent import record_consent, validate_signup_consents
from aqarpro.utils.rbac import is_platform_admin

TICKET_SECONDS = 1800
PASSWORD_TRIES, PASSWORD_LOCK_SECONDS = 5, 900
MIN_PASSWORD = 10
PROOF_SECONDS = 900
LOCALES = ("en", "ar")


@frappe.whitelist(allow_guest=True, methods=["GET"])
def options() -> dict:
	"""What the sign-in page can offer on this site."""
	from aqarpro.api.public import get_assistant_contact
	from aqarpro.api.social import configured_providers

	return {
		"mobile": one_time_code.mobile_available(),
		"providers": configured_providers(),
		"whatsapp": get_assistant_contact()["whatsapp"],
		"support": support_contact(),
		"testCode": one_time_code.test_code(),
	}


# --------------------------------------------------------------- signing in


@frappe.whitelist(allow_guest=True, methods=["POST"])
def start(identifier: str) -> dict:
	"""Send a code. The answer is the same whether or not the account exists."""
	kind, value = identity.parse_identifier(identifier)
	user = identity.find_user(kind, value)
	# Staff add a second step before an emailed code alone can open their account.
	staff_without_second_step = bool(user) and is_platform_admin(user) and not two_factor.enabled(user)
	sent = one_time_code.send(kind, value, deliver=not staff_without_second_step)
	return {"channel": kind, "identifier": value, "masked": identity.mask(kind, value), **sent}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def verify(identifier: str, code: str) -> dict:
	kind, value = identity.parse_identifier(identifier)
	one_time_code.check(kind, value, code)
	user = identity.find_user(kind, value)
	if user:
		identity.mark_verified(user, kind, value)
		return _admit(user, proof=True)
	return _newcomer({kind: value})


@frappe.whitelist(allow_guest=True, methods=["POST"])
def password_login(identifier: str, password: str) -> dict:
	"""Five misses lock password sign-in for this email or number for 15 minutes; a code still works."""
	kind, value = identity.parse_identifier(identifier)
	key = f"aqar_password_tries:{kind}:{value}"
	if one_time_code._count(key, PASSWORD_LOCK_SECONDS) > PASSWORD_TRIES:
		frappe.throw(
			_("Too many wrong passwords. Use a code instead, or try again in 15 minutes."), frappe.TooManyRequestsError
		)
	user = identity.find_user(kind, value)
	try:
		if not user or len(password or "") > 512:
			raise frappe.AuthenticationError
		check_password(user, password)
	except frappe.AuthenticationError:
		frappe.clear_messages()
		frappe.throw(_("The password does not match. Try again, or use a code."), frappe.AuthenticationError)
	frappe.cache.delete_value(key)
	return _admit(user)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def second_step(ticket: str, code: str) -> dict:
	data = read_ticket(ticket, "second-step", "enrol-second-step")
	recovery = None
	if data.kind == "enrol-second-step":
		recovery = two_factor.confirm(data.user, code)
	else:
		two_factor.check(data.user, code)
	if not one_time_code.claim(_ticket_key(ticket)):
		_ticket_expired()
	out = _admit(data.user, second_step_done=True, proof=data.proof)
	return {**out, "recoveryCodes": recovery} if recovery else out


def _admit(user: str, second_step_done: bool = False, proof: bool = False) -> dict:
	"""Sign a known person in, or say what is still missing."""
	if not cint(frappe.db.get_value("User", user, "enabled")):
		contact = support_contact()
		message = _("This account is suspended.")
		errors.forbidden(f"{message} {_('Contact support: {0}').format(contact)}" if contact else message)
	if not second_step_done:
		if two_factor.enabled(user):
			return {"status": "second-step", "ticket": make_ticket("second-step", user=user, proof=proof)}
		if two_factor.must_enrol(user):
			ticket = make_ticket("enrol-second-step", user=user, proof=proof)
			return {"status": "enrol-second-step", "ticket": ticket, **two_factor.begin(user)}
	frappe.flags.aqar_second_step_done = user
	_sign_in(user)
	if proof:
		# A code was just entered, so this session may set a new password without the old one (REG-21).
		frappe.cache.set_value(_proof_key(), 1, expires_in_sec=PROOF_SECONDS)
	safe_commit()
	return {"status": "signed-in", "home": home_for(user)}


def home_for(user: str) -> str:
	if is_platform_admin(user):
		return "/workspace"
	active = frappe.db.exists("Aqar Membership", {"user": user, "status": "Active"})
	return "/workspace" if active else "/account"


# --------------------------------------------------------------- joining


def _newcomer(known: dict, ticket: str | None = None) -> dict:
	"""Nobody has this email or number yet. Nothing is stored until `complete`."""
	invites = []
	if known.get("email"):
		from aqarpro.assistant.onboarding import pending_invites

		invites = [
			{
				"organizationName": frappe.db.get_value("CRM Organization", row.organization, "organization_name"),
				"role": row.role,
			}
			for row in pending_invites(known["email"])
		]
	return {
		"status": "new",
		"ticket": ticket or make_ticket("new", **known),
		"email": known.get("email"),
		"mobile": known.get("mobile"),
		"fullName": known.get("full_name") or "",
		"invites": invites,
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def complete(
	ticket: str,
	full_name: str,
	consents: str | dict | None = None,
	account_type: str = "seeker",
	organization_name: str = "",
	organization_name_ar: str = "",
	password: str = "",
	locale: str = "en",
	source_page: str = "",
) -> dict:
	"""Create the person, and their organisation when they advertise, then sign them in."""
	from aqarpro.api.organizations import _text

	data = read_ticket(ticket, "new")
	full_name = _text(full_name, _("Full name"), 140)
	accepted = validate_signup_consents(consents)
	if account_type != "seeker" and account_type not in SIGNUP_ORG_TYPES:
		errors.validation(_("Choose how you will use AqarPro."))
	if password and len(password) < MIN_PASSWORD:
		errors.validation(_("Use a password of at least 10 characters."))
	for kind in ("email", "mobile"):
		if data.get(kind) and identity.find_user(kind, data[kind]):
			errors.conflict(_("This account already exists. Sign in instead."))
	if data.provider and identity_by_provider(data.provider, data.sub):
		errors.conflict(_("This account already exists. Sign in instead."))

	def write() -> tuple[str, str | None]:
		user = create_person(
			email=data.email, full_name=full_name, password=password, locale=locale if locale in LOCALES else "en"
		)
		for kind in ("email", "mobile"):
			if data.get(kind):
				identity.mark_verified(user, kind, data[kind])
		if data.provider:
			frappe.db.set_value("User", user, f"custom_{data.provider}_sub", data.sub, update_modified=False)

		organization = None
		if account_type != "seeker":
			organization = open_organization(
				user, account_type, organization_name, organization_name_ar, source_page=source_page
			)
		for purpose, granted in accepted.items():
			record_consent(
				purpose=purpose,
				granted=granted,
				source="signup",
				user=user,
				phone=data.mobile,
				organization=organization,
				source_page=source_page,
			)
		return user, organization

	user, organization = retry_on_deadlock(write)
	# Last, so a mistake above leaves the ticket usable; the claim stops a double submit.
	if not one_time_code.claim(_ticket_key(ticket)):
		_ticket_expired()
	safe_commit()
	return {**_admit(user, proof=True), "isNew": True, "organizationId": organization}


def create_person(*, email: str | None, full_name: str, password: str = "", locale: str = "en") -> str:
	"""A website user. Desk roles come from memberships (aqar_membership.sync_user_access), never from joining."""
	first, _sep, last = full_name.partition(" ")
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": identity.record_name(email),
			"first_name": first[:140],
			"last_name": last[:140] or None,
			"enabled": 1,
			"user_type": "Website User",
			"language": locale,
			"send_welcome_email": 0,
			"new_password": password or None,
		}
	)
	user.flags.ignore_permissions = True
	user.flags.no_welcome_mail = True
	# Frappe stops at 60 new users an hour for the whole site; raise `throttle_user_limit` before a launch.
	if frappe.db.get_creation_count("User", 60) > frappe.conf.get("throttle_user_limit", 60):
		frappe.throw(_("Many people are joining right now. Please try again in a few minutes."), frappe.TooManyRequestsError)
	user.insert()
	if email and user.name != email:
		identity.set_email(user.name, email)
	return user.name


def open_organization(
	user: str, organization_type: str, name: str, name_ar: str = "", source_page: str = ""
) -> str:
	"""Owners list in their own name; companies need a company name. The same call serves REG-07 to REG-15."""
	from aqarpro.api.organizations import create_organization_records

	full_name = frappe.utils.get_fullname(user)
	if organization_type == "landlord" and not (name or "").strip():
		name = own_name(full_name)
	organization = create_organization_records(
		user=user,
		email=frappe.db.get_value("User", user, "email"),
		full_name=full_name,
		name=name,
		name_ar=name_ar,
		organization_type=organization_type,
		country="QA",
		for_signup=True,
	)
	write_audit(
		organization=organization,
		actor=user,
		role="owner" if organization_type != "landlord" else "landlord",
		action="organization-created",
		target_doctype="CRM Organization",
		target_name=organization,
		revision=1,
		note=f"from {source_page}"[:200] if source_page else "",
	)
	return organization


def own_name(full_name: str) -> str:
	"""Organisations are named uniquely, and two owners can share a name."""
	name = full_name[:120]
	if not frappe.db.exists("CRM Organization", name):
		return name
	return f"{name} {frappe.generate_hash(length=4).upper()}"


@frappe.whitelist(methods=["POST"])
def become_advertiser(
	account_type: str, organization_name: str = "", organization_name_ar: str = "", source_page: str = ""
) -> dict:
	"""REG-08: a signed-in person adds an advertiser profile to the same account."""
	user = require_user()
	if account_type not in SIGNUP_ORG_TYPES:
		errors.validation(_("Choose how you will use AqarPro."))
	if one_time_code._count(f"aqar_new_org:{user}", 3600) > 5:
		frappe.throw(_("Too many attempts. Try again later."), frappe.TooManyRequestsError)
	def write() -> str:
		organization = open_organization(user, account_type, organization_name, organization_name_ar, source_page)
		frappe.db.set_value("User", user, "custom_default_crm_organization", organization, update_modified=False)
		# The terms accepted at sign-up cover the new organisation too; the checklist reads them per organisation.
		for purpose in ("terms", "privacy"):
			record_consent(
				purpose=purpose, granted=True, source="signup", user=user, organization=organization, source_page=source_page
			)
		return organization

	organization = retry_on_deadlock(write)
	keep_signed_in(user)
	return {"ok": True, "organizationId": organization, "home": "/workspace"}


# --------------------------------------------------------------- helpers


def require_user() -> str:
	if frappe.session.user == "Guest":
		frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)
	return frappe.session.user


def support_contact() -> str | None:
	return frappe.db.get_single_value("Aqar Platform Settings", "assistant_support_contact") or None


def identity_by_provider(provider: str, sub: str) -> str | None:
	return frappe.db.get_value("User", {f"custom_{provider}_sub": sub}, "name")


def make_ticket(kind: str, **data) -> str:
	ticket = secrets.token_urlsafe(32)
	frappe.cache.set_value(_ticket_key(ticket), {"kind": kind, **data}, expires_in_sec=TICKET_SECONDS)
	return ticket


def read_ticket(ticket: str, *kinds: str) -> frappe._dict:
	data = frappe.cache.get_value(_ticket_key(ticket or ""))
	if not data or data["kind"] not in kinds:
		_ticket_expired()
	return frappe._dict(data)


def _ticket_expired():
	frappe.throw(_("This took too long. Start again."), frappe.AuthenticationError)


def _ticket_key(ticket: str) -> str:
	return f"aqar_auth_ticket:{ticket}"


def _proof_key() -> str:
	return f"aqar_auth_proof:{frappe.session.sid}"


def has_proof() -> bool:
	return bool(frappe.cache.get_value(_proof_key()))


def replace_password(user: str, password: str) -> None:
	"""Any other device signed in with the old password is signed out (REG-21)."""
	if len(password or "") < MIN_PASSWORD:
		errors.validation(_("Use a password of at least 10 characters."))

	def write():
		doc = frappe.get_doc("User", user)
		doc.new_password = password
		doc.flags.ignore_permissions = True
		doc.save()
		clear_sessions(user=user, keep_current=True, force=True)

	retry_on_deadlock(write)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def resume(ticket: str) -> dict:
	"""Pick an unfinished sign-in up again after a redirect (Google, Apple, the WhatsApp link)."""
	data = read_ticket(ticket, "new", "second-step", "enrol-second-step")
	if data.kind == "new":
		known = {k: data[k] for k in ("email", "mobile", "full_name", "provider", "sub") if data.get(k)}
		return _newcomer(known, ticket)
	if data.kind == "enrol-second-step":
		return {"status": data.kind, "ticket": ticket, **two_factor.begin(data.user)}
	return {"status": data.kind, "ticket": ticket}
