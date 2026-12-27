# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Organization onboarding, profile, branding and team management (GEM-01, GEM-17)."""

from __future__ import annotations

import hashlib
import json
import re
import secrets

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, add_months, cint, get_datetime, now_datetime, today, validate_email_address
from pypdf.errors import PyPdfError

from aqarpro.serializers import (
	DEVELOPER_SWITCH_ORG_TYPES,
	MEMBER_STATUS_FROM_DTO,
	ORG_TYPE_FROM_DTO,
	ORG_TYPE_TO_DTO,
	OWNER_ORG_TYPES,
	PROFILE_BLOCKED_ORG_TYPES,
	member_aliases,
	membership_dto,
	organization_dto,
)
from aqarpro.utils import errors, identity
from aqarpro.utils.consent import assert_launch_country, record_consent, validate_signup_consents
from aqarpro.utils.command import current, org_command, retry_on_deadlock, safe_commit
from aqarpro.utils.quotas import FIRST_PLAN, plan_audience, reserve_seat
from aqarpro.utils.rbac import TEAM_ROLES, is_platform_admin

COUNTRIES = ("QA", "AE", "SA")
INVITE_DAYS = 7
DOMAIN_RE = re.compile(r"^(?=.{4,200}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _text(value, label, max_len=160, required=True) -> str:
	value = (value or "").strip()
	if required and not value:
		errors.validation(_("{0} is required.").format(label))
	if len(value) > max_len:
		errors.validation(_("{0} must be at most {1} characters.").format(label, max_len))
	return value


def _check_revision(doc, revision, field="custom_revision"):
	if revision is not None and cint(revision) != (cint(doc.get(field)) or 1):
		errors.conflict(_("This record changed. Reload the current revision."))


def _bump(doc, field="custom_revision"):
	doc.set(field, (cint(doc.get(field)) or 1) + 1)


def _first_plan(organization_type: str) -> str:
	"""The free trial runs on the smallest plan made for this kind of account."""
	plan = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": FIRST_PLAN[plan_audience(organization_type)]})
	if not plan:
		frappe.throw(_("Starter plan is not configured. Run bench migrate."))
	return plan


def create_organization_records(
	*,
	user: str,
	email: str,
	full_name: str,
	name: str,
	name_ar: str,
	organization_type: str,
	country: str,
	for_signup: bool = False,
) -> str:
	if organization_type not in ORG_TYPE_FROM_DTO:
		errors.validation(_("Choose a supported organization type."))
	if for_signup:
		assert_launch_country(country)
	if country not in COUNTRIES:
		errors.validation(_("Choose a supported country."))
	name = _text(name, _("Organization name"))
	if frappe.db.exists("CRM Organization", name):
		errors.validation(_("This company is already on AqarPro. If you work there, ask its owner to invite you. Otherwise use a different name."))

	org = frappe.get_doc(
		{
			"doctype": "CRM Organization",
			"organization_name": name,
			"custom_name_ar": _text(name_ar, _("Arabic name"), required=False),
			"custom_org_type": ORG_TYPE_FROM_DTO[organization_type],
			"custom_country": country,
			"custom_org_status": "onboarding",
			"custom_verification_status": "verification-pending",
			"custom_brand_name": name,
			"custom_settings": json.dumps({"approvalRequired": True, "locale": "en", "leadNotifications": True}),
			"custom_revision": 1,
		}
	).insert(ignore_permissions=True)

	start = today()
	sub = frappe.get_doc(
		{
			"doctype": "Aqar Subscription",
			"organization": org.name,
			"plan": _first_plan(organization_type),
			"status": "Trial",
			"current_period_start": start,
			"current_period_end": add_months(start, 1),
			"gateway_provider": "Manual",
		}
	).insert(ignore_permissions=True)
	frappe.db.set_value("CRM Organization", org.name, "custom_subscription", sub.name, update_modified=False)

	role = "owner" if organization_type in OWNER_ORG_TYPES else organization_type
	frappe.get_doc(
		{
			"doctype": "Aqar Membership",
			"organization": org.name,
			"user": user,
			"email": email,
			"full_name": full_name,
			"role": role,
			"status": "Active",
			"available": 0 if organization_type in OWNER_ORG_TYPES else 1,
			"accepted_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	# The founder stands in until there is a team: without them the first enquiry has nobody to go to.
	frappe.get_doc(
		{"doctype": "Aqar Lead Routing", "organization": org.name, "method": "round-robin", "fallback_agent": user}
	).insert(ignore_permissions=True)
	frappe.db.set_value("User", user, "custom_default_crm_organization", org.name, update_modified=False)
	return org.name


def _create_user(email: str, full_name: str, password: str) -> str:
	if len(password or "") < 10:
		errors.validation(_("Use a password of at least 10 characters."))
	first, _sep, last = (full_name or email).partition(" ")
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": identity.record_name(email),
			"first_name": first[:140] or email,
			"last_name": last[:140] or None,
			"enabled": 1,
			"user_type": "System User",
			"send_welcome_email": 0,
			"new_password": password,
			"roles": [{"role": "Sales User"}] if frappe.db.exists("Role", "Sales User") else [],
		}
	)
	user.flags.ignore_permissions = True
	user.flags.ignore_password_policy = False
	user.insert()
	if user.name != email:
		identity.set_email(user.name, email)
	return user.name


@frappe.whitelist(methods=["POST"])
def create_organization(name: str, organization_type: str = "agency", country: str = "QA", name_ar: str = ""):
	"""Signed-in user creates an additional organization (becomes its owner)."""
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)
	org = create_organization_records(
		user=user,
		email=frappe.db.get_value("User", user, "email") or user,
		full_name=frappe.utils.get_fullname(user),
		name=name,
		name_ar=name_ar,
		organization_type=organization_type,
		country=country,
		for_signup=True,
	)
	from aqarpro.utils.command import write_audit

	write_audit(organization=org, actor=user, role="owner", action="organization-created", target_doctype="CRM Organization", target_name=org, revision=1)
	return {"id": org, "organization": organization_dto(org)}


# ----------------------------------------------------------------- profile


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_profile(
	organization: str,
	revision: int,
	name: str,
	name_ar: str = "",
	organization_type: str = "agency",
	country: str = "QA",
	business_name: str = "",
	license: str = "",
):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	if organization_type not in ORG_TYPE_FROM_DTO or country not in COUNTRIES:
		errors.validation(_("Check organization type and country."))
	# What is closed at launch stays closed here too. A company that already has the value keeps it.
	if organization_type in PROFILE_BLOCKED_ORG_TYPES and ORG_TYPE_FROM_DTO[organization_type] != doc.custom_org_type:
		errors.validation(_("Use Switch to a developer account on the organization page."))
	if doc.custom_org_type == "Developer" and organization_type != "developer" and frappe.db.exists("Aqar Project", {"organization": organization}):
		errors.validation(_("This company has projects, so it stays a developer account."))
	if country != doc.custom_country:
		assert_launch_country(country)
	doc.organization_name = _text(name, _("Organization name"))
	doc.custom_name_ar = _text(name_ar, _("Arabic name"), required=False)
	doc.custom_org_type = ORG_TYPE_FROM_DTO[organization_type]
	doc.custom_country = country
	legal = (doc.custom_business_name or "", doc.custom_moj_license or "")
	doc.custom_business_name = _text(business_name, _("Business name"), required=False)
	doc.custom_moj_license = _text(license, _("License"), 100, required=False)
	if doc.custom_verification_status == "verified" and legal != (doc.custom_business_name, doc.custom_moj_license):
		doc.custom_verification_status = "verification-pending"
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("profile", "CRM Organization", organization, doc.custom_revision)
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def become_developer(organization: str, revision: int):
	"""An agency starts selling its own projects (openspec 0035). Listings, team, enquiries and verification stay, and so
	does the plan with its limits, until AqarPro agrees Developer Custom with the company."""
	if current().role != "owner" and not is_platform_admin():
		errors.forbidden(_("Only the owner can switch the company to a developer account."))
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	if ORG_TYPE_TO_DTO.get(doc.custom_org_type) not in DEVELOPER_SWITCH_ORG_TYPES:
		errors.validation(_("This kind of account cannot be switched to a developer account."))
	before = doc.custom_org_type
	doc.custom_org_type = "Developer"
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("become-developer", "CRM Organization", organization, doc.custom_revision, note=f"was {before}")
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_branding(organization: str, revision: int, brand: str, domain: str = "", preview: bool = False):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	domain = (domain or "").strip().lower()
	if domain and not DOMAIN_RE.match(domain):
		errors.validation(_("Enter a valid domain name such as homes.example.com."))
	doc.custom_brand_name = _text(brand, _("Brand name"))
	changed = domain != (doc.custom_requested_domain or "")
	doc.custom_requested_domain = domain
	# Preview only for an unchanged, already-requested domain; DNS/TLS verification is a separate ops step.
	doc.custom_domain_preview = 0 if changed else cint(frappe.parse_json(preview) if isinstance(preview, str) else preview)
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("branding", "CRM Organization", organization, doc.custom_revision, note=f"domain={domain or '-'}")
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_settings(organization: str, revision: int, settings: str | dict):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	settings = frappe.parse_json(settings) if isinstance(settings, str) else settings
	if not isinstance(settings, dict) or settings.get("locale") not in ("en", "ar"):
		errors.validation(_("Invalid organization preference."))
	number = settings.get("publicWhatsapp", frappe.parse_json(doc.custom_settings or "{}").get("publicWhatsapp"))
	clean = {
		"approvalRequired": bool(settings.get("approvalRequired")),
		"leadNotifications": bool(settings.get("leadNotifications")),
		"locale": settings["locale"],
		"publicWhatsapp": identity.clean_mobile(str(number), _("Enter a valid WhatsApp number.")) if number else "",
	}
	doc.custom_settings = json.dumps(clean)
	_bump(doc)
	doc.save(ignore_permissions=True)
	return {"id": organization, "organization": organization_dto(doc)}


# KYC documents an agency uploads before it may publish (utils/verification.py).
KYC_DOCUMENTS = {"cr": "cr_document", "computer_card": "computer_card_document", "trade_license": "trade_license_document",
	"id": "id_document", "ownership": "ownership_document"}
KYC_NUMBERS = {"cr_number": "CR number", "computer_card_number": "Computer Card number", "trade_license_number": "Trade license number"}
KYC_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png", ".webp")
KYC_MAX_BYTES = 10 * 1024 * 1024
MAX_REJECTIONS = 3


@frappe.whitelist(methods=["POST"])
@org_command("profile", idempotent=False)
def upload_verification_document(organization: str, kind: str):
	"""Store one KYC document as a private file of this organization (members can't write CRM Organization,
	so Frappe's upload_file would refuse)."""
	if kind not in KYC_DOCUMENTS:
		errors.validation(_("Unknown document type."))
	upload = frappe.request.files.get("file") if frappe.request else None
	if not upload or not upload.filename:
		errors.validation(_("Choose a file to upload."))
	filename = upload.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1][:120]
	if not filename.lower().endswith(KYC_EXTENSIONS):
		errors.validation(_("Upload a PDF, JPG, PNG or WEBP file."))
	content = upload.stream.read(KYC_MAX_BYTES + 1)
	if not content or len(content) > KYC_MAX_BYTES:
		errors.validation(_("The file must be smaller than 10 MB."))
	try:
		file = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"kyc-{kind}-{filename}",
				"attached_to_doctype": "CRM Organization",
				"attached_to_name": organization,
				"is_private": 1,
				"content": content,
			}
		).insert(ignore_permissions=True)
	except PyPdfError:
		errors.validation(_("This PDF is damaged. Save it again or upload a photo instead."))
	current().audit("verification-document-uploaded", "CRM Organization", organization, note=kind)
	return {"file_url": file.file_url, "name": file.file_name}


def _own_private_file(organization: str, url: str | None, label: str) -> str:
	"""A private file uploaded for this organization; another agency's file URL is refused."""
	# Frappe stores identical content once and shares the URL between File rows, so look for this
	# organization's own private row rather than any row with the URL.
	own = isinstance(url, str) and frappe.db.exists(
		"File",
		{"file_url": url, "is_private": 1, "attached_to_doctype": "CRM Organization", "attached_to_name": organization},
	)
	if not own:
		errors.validation(_("Upload the {0} here first.").format(label))
	return url


@frappe.whitelist(methods=["POST"])
@org_command("profile", retry=True)
def submit_verification(
	organization: str,
	revision: int,
	business_name: str = "",
	cr_number: str = "",
	computer_card_number: str = "",
	trade_license_number: str = "",
	cr_document: str | None = None,
	computer_card_document: str | None = None,
	trade_license_document: str | None = None,
	notes: str = "",
	name_ar: str = "",
	id_number: str = "",
	id_document: str | None = None,
	ownership_document: str | None = None,
	signatory_name: str = "",
):
	"""Companies send their registration papers and their authorised signatory's QID (meeting 17.12.26, point 6);
	an individual owner sends a QID and proof of ownership (B8, REG-07); a freelancer sends a QID and, if they
	have one, their broker licence number."""
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	if doc.custom_verification_status == "verified":
		errors.validation(_("Your agency is already verified."))
	_check_rejections(organization)
	if doc.custom_org_type == ORG_TYPE_FROM_DTO["landlord"]:
		numbers = {"id_number": _text(id_number, _("QID number"), 60)}
		files = {
			"id_document": _own_private_file(organization, id_document, _("QID copy")),
			"ownership_document": _own_private_file(organization, ownership_document, _("title deed")),
		}
	elif doc.custom_org_type == ORG_TYPE_FROM_DTO["broker"]:
		numbers = {
			"id_number": _text(id_number, _("QID number"), 60),
			"trade_license_number": _text(trade_license_number, _("Broker licence number"), 60, required=False),
		}
		files = {"id_document": _own_private_file(organization, id_document, _("QID copy"))}
	else:
		if business_name:
			doc.custom_business_name = _text(business_name, _("Legal business name"))
		if not (doc.custom_business_name or "").strip():
			errors.validation(_("Add your legal business name (as on the CR)."))
		doc.custom_name_ar = _text(name_ar or doc.custom_name_ar, _("Arabic name"))
		numbers = {field: _text(value, _(KYC_NUMBERS[field]), 60) for field, value in (
			("cr_number", cr_number), ("computer_card_number", computer_card_number), ("trade_license_number", trade_license_number))}
		_check_cr_is_free(organization, numbers["cr_number"])
		files = {
			"cr_document": _own_private_file(organization, cr_document, _("CR document")),
			"computer_card_document": _own_private_file(organization, computer_card_document, _("Computer Card")),
			"trade_license_document": _own_private_file(organization, trade_license_document, _("trade license")),
		}
		numbers["signatory_name"] = _text(signatory_name, _("Authorised signatory's name"), 140)
		numbers["id_number"] = _text(id_number, _("Authorised signatory's QID number"), 60)
		if id_document:
			files["id_document"] = _own_private_file(organization, id_document, _("QID copy"))
	frappe.get_doc(
		{
			"doctype": "Aqar Verification",
			"organization": organization,
			"kind": "Organization",
			"status": "pending-review",
			**numbers,
			**files,
			"notes": _text(notes, _("Notes"), 1000, required=False),
		}
	).insert(ignore_permissions=True)
	doc.custom_verification_status = "submitted"
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("verification-submitted", "CRM Organization", organization, doc.custom_revision)
	return {"id": organization, "organization": organization_dto(doc)}


def _ask_support(message: str) -> str:
	contact = frappe.db.get_single_value("Aqar Platform Settings", "assistant_support_contact")
	return f"{message} {_('Contact support: {0}').format(contact)}" if contact else f"{message} {_('Contact AqarPro support.')}"


def _check_rejections(organization: str) -> None:
	"""After three rejections a person at AqarPro has to look first (REG-20)."""
	rejected = frappe.db.count(
		"Aqar Verification", {"organization": organization, "kind": "Organization", "status": "rejected"}
	)
	if rejected >= MAX_REJECTIONS:
		errors.validation(_ask_support(_("These papers were rejected {0} times.").format(rejected)))


def _check_cr_is_free(organization: str, cr_number: str) -> None:
	"""One commercial registration, one company on AqarPro (REG-10)."""
	digits = re.sub(r"\W", "", cr_number).lower()
	for row in frappe.get_all(
		"Aqar Verification",
		filters={
			"organization": ("!=", organization),
			"kind": "Organization",
			"status": ("in", ("pending-review", "approved")),
			"cr_number": ("is", "set"),
		},
		fields=["cr_number"],
		ignore_permissions=True,
	):
		if re.sub(r"\W", "", row.cr_number).lower() == digits:
			errors.conflict(_ask_support(_("This CR number is already registered on AqarPro.")))


# ------------------------------------------------------------------- team


def _invite_url(token: str) -> str:
	base = frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or "http://localhost:3000"
	return f"{base.rstrip('/')}/en/invite/{token}"


@frappe.whitelist(methods=["POST"])
@org_command("team")
def invite_member(organization: str, email: str, role: str, full_name: str = ""):
	ctx = current()
	email = validate_email_address((email or "").strip().lower(), throw=True)
	if role not in TEAM_ROLES:
		errors.validation(_("Choose a valid member role."))
	if role == "owner" and ctx.role not in ("owner", "super-admin"):
		errors.forbidden(_("Only an owner can invite owners."))
	if frappe.db.count("Aqar Membership", {"organization": organization}) >= 100:
		errors.capacity(_("Membership capacity reached."))
	if frappe.db.exists("Aqar Membership", {"organization": organization, "email": email}):
		errors.validation(_("{0} is already a member or invited.").format(email))
	reserve_seat(organization)

	token = secrets.token_urlsafe(32)
	existing_user = frappe.db.get_value("User", {"email": email})
	member = frappe.get_doc(
		{
			"doctype": "Aqar Membership",
			"organization": organization,
			"email": email,
			"full_name": _text(full_name, _("Name"), 140, required=False) or (frappe.utils.get_fullname(existing_user) if existing_user else email),
			"role": role,
			"status": "Invited",
			"invite_token_hash": _hash(token),
			"invite_expires": add_days(now_datetime(), INVITE_DAYS),
			"invited_by": ctx.user,
		}
	).insert(ignore_permissions=True)

	url = _invite_url(token)
	org_name = frappe.db.get_value("CRM Organization", organization, "organization_name")
	try:
		frappe.sendmail(
			recipients=[email],
			subject=_("You're invited to {0} on AqarPro").format(org_name),
			message=_("You have been invited to join {0} as {1}. Accept within {2} days: {3}").format(org_name, role, INVITE_DAYS, url),
			delayed=True,
		)
	except Exception:
		errors.log_failure("AqarPro invite email failed")
	ctx.audit("invitation-sent", "Aqar Membership", member.name, 1, note=f"{email} as {role}")
	return {"id": member.name, "inviteUrl": url, "member": membership_dto(member, member_aliases(organization))}


def _membership_by_token(token: str):
	if not token or len(token) > 200:
		errors.validation(_("Invalid invitation link."))
	name = frappe.db.get_value("Aqar Membership", {"invite_token_hash": _hash(token), "status": "Invited"})
	if not name:
		errors.validation(_("This invitation was already used or cancelled. If you have joined, sign in. Otherwise ask your agency for a new one."))
	member = frappe.get_doc("Aqar Membership", name)
	if member.invite_expires and get_datetime(member.invite_expires) < now_datetime():
		errors.validation(_("This invitation has expired. Ask your agency for a new one."))
	return member


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
@rate_limit(limit=30, seconds=60 * 10)
def get_invite(token: str):
	member = _membership_by_token(token)
	return {
		"organizationName": frappe.db.get_value("CRM Organization", member.organization, "organization_name"),
		"email": member.email,
		"role": member.role,
		"fullName": member.full_name,
		"userExists": bool(frappe.db.exists("User", {"email": member.email})),
		"signedInAs": None if frappe.session.user == "Guest" else identity.real_email(frappe.session.user) or frappe.session.user,
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60 * 10)
def accept_invite(token: str, full_name: str = "", password: str = "", consents: str | dict | None = None, locale: str = "en"):
	"""Join the team. Someone new becomes a person here too, so they accept the terms like everyone else; the
	password is optional because the link already proved their email."""
	session_user = frappe.session.user

	def write():
		member = _membership_by_token(token)
		existing_user = frappe.db.get_value("User", {"email": member.email})

		if existing_user:
			# Never set a password on an existing account from an invite link.
			if session_user != existing_user:
				errors.forbidden(_("Sign in as {0} to accept this invitation.").format(member.email))
			user = existing_user
		else:
			if session_user != "Guest":
				errors.forbidden(_("Sign out first: this invitation is for {0}.").format(member.email))
			from aqarpro.api.auth import LOCALES, MIN_PASSWORD, create_person

			accepted = validate_signup_consents(consents)
			if password and len(password) < MIN_PASSWORD:
				errors.validation(_("Use a password of at least 10 characters."))
			user = create_person(
				email=member.email,
				full_name=_text(full_name or member.full_name, _("Full name"), 140),
				password=password,
				locale=locale if locale in LOCALES else "en",
			)
			for purpose, granted in accepted.items():
				record_consent(purpose=purpose, granted=granted, source="signup", user=user, organization=member.organization, source_page="/invite")

		activate_invite(member, user, full_name)
		# The invitation link reached this inbox, which is the same proof as a code.
		identity.mark_verified(user, "email", member.email)
		return user, member.organization

	user, organization = retry_on_deadlock(write)
	safe_commit()
	if session_user == "Guest" and getattr(frappe.local, "login_manager", None):
		from aqarpro.api.session import _sign_in

		_sign_in(user)
	else:
		from aqarpro.api.session import keep_signed_in

		keep_signed_in(user)
	return {"ok": True, "organizationId": organization}


def activate_invite(member, user: str, full_name: str = "") -> None:
	"""Make an Invited membership Active for `user` and their default organization; the caller commits."""
	seats_cap = frappe.db.get_value(
		"Aqar Subscription Plan",
		frappe.db.get_value("Aqar Subscription", {"organization": member.organization}, "plan"),
		"max_team_seats",
	)
	member.user = user
	member.full_name = full_name.strip() or member.full_name or frappe.utils.get_fullname(user)
	member.status = "Active"
	if member.role == "agent":
		# Agents are invited to answer enquiries; they, or their manager, can step out of the rotation later.
		member.available = 1
	member.invite_token_hash = None
	member.accepted_at = now_datetime()
	member.revision = cint(member.revision) + 1
	member.save(ignore_permissions=True)
	from aqarpro.utils.command import write_audit

	write_audit(organization=member.organization, actor=user, role=member.role, action="invitation-accepted", target_doctype="Aqar Membership", target_name=member.name, revision=member.revision, note=f"seat cap {seats_cap or 'unlimited'}")
	frappe.db.set_value("User", user, "custom_default_crm_organization", member.organization, update_modified=False)


def _member_org(kwargs):
	return frappe.db.get_value("Aqar Membership", kwargs.get("member_id"), "organization")


@frappe.whitelist(methods=["POST"])
@org_command("team", org_from=_member_org)
def change_member(member_id: str, revision: int, role: str, status: str, available: bool = False):
	ctx = current()
	member = frappe.get_doc("Aqar Membership", member_id)
	if cint(revision) != cint(member.revision):
		errors.conflict(_("Membership changed. Reload."))
	status = MEMBER_STATUS_FROM_DTO.get(status, status)
	if role not in (*TEAM_ROLES, member.role) or status not in ("Invited", "Active", "Suspended"):
		errors.validation(_("Invalid role or membership status."))
	if status == "Active" and not member.user:
		errors.validation(_("The member must accept the invitation before activation."))
	if status == "Invited" and member.status != "Invited":
		errors.validation(_("An accepted membership cannot return to invited."))
	if ctx.role not in ("owner", "super-admin") and (member.role == "owner" or role == "owner"):
		errors.forbidden(_("Only an owner can manage owners."))
	if member.status == "Suspended" and status != "Suspended":
		reserve_seat(member.organization)
	available = frappe.parse_json(available) if isinstance(available, str) else available
	member.role = role
	member.status = status
	member.available = 1 if (status == "Active" and available) else 0
	member.revision = cint(member.revision) + 1
	member.save(ignore_permissions=True)
	ctx.audit("membership-updated", "Aqar Membership", member.name, member.revision, note=f"{role} / {status}")
	return {"id": member.name, "member": membership_dto(member, member_aliases(member.organization))}


@frappe.whitelist(methods=["POST"])
@org_command("team", org_from=_member_org)
def revoke_invite(member_id: str):
	member = frappe.get_doc("Aqar Membership", member_id)
	if member.status != "Invited":
		errors.validation(_("Only pending invitations can be revoked."))
	frappe.delete_doc("Aqar Membership", member.name, ignore_permissions=True)
	current().audit("invitation-revoked", "Aqar Membership", member_id)
	return {"id": member_id}


@frappe.whitelist(methods=["POST"])
def set_my_availability(organization: str, available: bool):
	"""Agents may toggle their own lead availability without the team permission."""
	from aqarpro.utils.tenant import get_membership

	membership = get_membership(organization)
	if not membership:
		frappe.throw(_("Not a member of this organization."), frappe.PermissionError)
	available = frappe.parse_json(available) if isinstance(available, str) else available
	doc = frappe.get_doc("Aqar Membership", membership.name)
	doc.available = 1 if available else 0
	doc.revision = cint(doc.revision) + 1
	doc.save(ignore_permissions=True)
	return {"id": doc.name, "available": bool(doc.available), "platformAdmin": is_platform_admin()}
