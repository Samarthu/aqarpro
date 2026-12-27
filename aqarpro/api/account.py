# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""A person's own account: contact details, security, marketing choices, saved homes and enquiries."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.sessions import clear_sessions
from frappe.utils import cint
from frappe.utils.password import check_password, has_password

from aqarpro.api.auth import LOCALES, has_proof, replace_password, require_user
from aqarpro.serializers import DEVELOPER_SWITCH_ORG_TYPES, ORG_TYPE_TO_DTO
from aqarpro.utils import errors, identity, one_time_code, two_factor
from aqarpro.utils.command import retry_on_deadlock
from aqarpro.utils.consent import record_consent, stopped_whatsapp

CHOICES = ("marketing", "whatsapp_contact")
MAX_SAVED = 200


@frappe.whitelist(methods=["GET"])
def get_account() -> dict:
	user = require_user()
	row = frappe.db.get_value(
		"User",
		user,
		["full_name", "language", "custom_verified_mobile", "custom_email_verified", "custom_google_sub", "custom_apple_sub"],
		as_dict=True,
	)
	email = identity.real_email(user)
	companies = frappe.get_all("Aqar Membership", filters={"user": user, "status": "Active"}, pluck="organization", order_by="creation asc")
	default = frappe.db.get_value("User", user, "custom_default_crm_organization")
	organization = default if default in companies else (companies[0] if companies else None)
	return {
		"fullName": row.full_name,
		"locale": row.language if row.language in LOCALES else "en",
		"email": email,
		"emailVerified": bool(email and row.custom_email_verified),
		"mobile": row.custom_verified_mobile,
		"hasPassword": has_password(user),
		"canSetPassword": has_proof() or not has_password(user),
		"twoFactor": two_factor.enabled(user),
		"providers": [p for p in ("google", "apple") if row.get(f"custom_{p}_sub")],
		"choices": {purpose: _choice(user, row.custom_verified_mobile, purpose) for purpose in CHOICES},
		"advertiser": bool(organization),
		# The company the account page's AI assistant works for (meeting 17.12.26, point 11).
		"organization": organization,
		"canBecomeDeveloper": _can_become_developer(user, organization),
		"enquiries": enquiries(user),
		"saved": list_saved(),
	}


def _can_become_developer(user: str, organization: str | None) -> bool:
	if not organization or not frappe.db.exists("Aqar Membership", {"user": user, "organization": organization, "status": "Active", "role": "owner"}):
		return False
	return ORG_TYPE_TO_DTO.get(frappe.db.get_value("CRM Organization", organization, "custom_org_type")) in DEVELOPER_SWITCH_ORG_TYPES


def _choice(user: str, mobile: str | None, purpose: str) -> bool:
	"""STOP on WhatsApp is stored against the number; the newer of the two answers counts (B6)."""
	filters = [["user", "=", user]] + ([["phone", "=", mobile]] if mobile else [])
	rows = frappe.get_all(
		"Aqar Consent",
		filters={"purpose": purpose},
		or_filters=filters,
		fields=["granted"],
		order_by="captured_at desc, creation desc",
		limit=1,
		ignore_permissions=True,
	)
	return bool(rows and rows[0].granted)


@frappe.whitelist(methods=["POST"])
def update_account(full_name: str, locale: str = "en") -> dict:
	from aqarpro.api.organizations import _text

	user = require_user()
	first, _sep, last = _text(full_name, _("Full name"), 140).partition(" ")

	def write():
		doc = frappe.get_doc("User", user)
		doc.first_name, doc.middle_name, doc.last_name = first, None, last or None
		doc.language = locale if locale in LOCALES else "en"
		doc.flags.ignore_permissions = True
		doc.save()
		return doc.full_name

	return {"ok": True, "fullName": retry_on_deadlock(write)}


@frappe.whitelist(methods=["POST"])
def set_choice(purpose: str, granted: bool | int | str, source_page: str = "") -> dict:
	user = require_user()
	if purpose not in CHOICES:
		errors.validation(_("Unknown choice."))
	granted = bool(cint(frappe.parse_json(granted) if isinstance(granted, str) else granted))
	record_consent(
		purpose=purpose,
		granted=granted,
		source="account",
		user=user,
		phone=frappe.db.get_value("User", user, "custom_verified_mobile"),
		source_page=source_page,
	)
	return {"ok": True, "granted": granted}


# --------------------------------------------------------- ways to sign in


@frappe.whitelist(methods=["POST"])
def add_contact(identifier: str) -> dict:
	"""Send a code to an email address or number this person wants to add or change to."""
	user = require_user()
	kind, value = identity.parse_identifier(identifier)
	owner = identity.find_user(kind, value)
	if owner and owner != user:
		errors.conflict(_("This is already used by another AqarPro account. Sign in with it instead."))
	sent = one_time_code.send(kind, value, purpose=f"add:{user}")
	return {"channel": kind, "identifier": value, "masked": identity.mask(kind, value), **sent}


@frappe.whitelist(methods=["POST"])
def confirm_contact(identifier: str, code: str) -> dict:
	user = require_user()
	kind, value = identity.parse_identifier(identifier)
	one_time_code.check(kind, value, code, purpose=f"add:{user}")
	owner = identity.find_user(kind, value)
	if owner and owner != user:
		errors.conflict(_("This is already used by another AqarPro account. Sign in with it instead."))
	if kind == "email":
		identity.set_email(user, value)
	identity.mark_verified(user, kind, value)
	return {"ok": True, "channel": kind}


@frappe.whitelist(methods=["POST"])
def set_password(password: str, current_password: str = "") -> dict:
	"""Needs the current password, or a code entered in the last 15 minutes (the "forgot password" way)."""
	user = require_user()
	if has_password(user) and not has_proof():
		if one_time_code._count(f"aqar_password_change:{user}", 900) > 5:
			frappe.throw(_("Too many wrong passwords. Try again in 15 minutes."), frappe.TooManyRequestsError)
		try:
			check_password(user, current_password or "")
		except frappe.AuthenticationError:
			frappe.clear_messages()
			errors.validation(_("The current password does not match."))
		frappe.cache.delete_value(f"aqar_password_change:{user}")
	replace_password(user, password)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def sign_out_other_devices() -> dict:
	clear_sessions(user=require_user(), keep_current=True, force=True)
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def begin_two_factor() -> dict:
	user = require_user()
	if two_factor.enabled(user):
		errors.conflict(_("Two-step sign-in is already on."))
	return two_factor.begin(user)


@frappe.whitelist(methods=["POST"])
def confirm_two_factor(code: str) -> dict:
	return {"ok": True, "recoveryCodes": two_factor.confirm(require_user(), code)}


@frappe.whitelist(methods=["POST"])
def turn_off_two_factor(code: str) -> dict:
	user = require_user()
	two_factor.check(user, code)
	two_factor.turn_off(user)
	return {"ok": True}


# ------------------------------------------------------ enquiries and saved


def enquiries(user: str) -> list[dict]:
	"""Enquiries sent with this person's verified email or number, also from before they joined (REG-01, REG-06)."""
	mobile, verified = frappe.db.get_value("User", user, ["custom_verified_mobile", "custom_email_verified"])
	email = identity.real_email(user) if verified else None
	matches = []
	# After STOP on WhatsApp, chats are not tied back to the account.
	if mobile and not stopped_whatsapp(mobile):
		matches.append(["mobile_no", "in", [mobile, mobile.removeprefix("+"), mobile.removeprefix("+974")]])
	if email:
		matches.append(["email", "=", email])
	if not matches:
		return []
	rows = frappe.get_all(
		"CRM Lead",
		or_filters=matches,
		filters={"custom_organization": ("is", "set")},
		fields=["name", "creation", "custom_organization", "custom_property", "custom_project", "custom_source_portal"],
		order_by="creation desc",
		limit=20,
		ignore_permissions=True,
	)
	return [
		{
			"id": row.name,
			"at": str(row.creation),
			"agency": frappe.db.get_value("CRM Organization", row.custom_organization, "custom_brand_name")
			or row.custom_organization,
			"propertyId": row.custom_property,
			"title": frappe.db.get_value("Aqar Property", row.custom_property, "title_en")
			if row.custom_property
			else frappe.db.get_value("Aqar Project", row.custom_project, "name_en")
			if row.custom_project
			else None,
			"projectId": row.custom_project,
			"source": row.custom_source_portal,
		}
		for row in rows
	]


@frappe.whitelist(methods=["GET"])
def list_saved() -> list[dict]:
	rows = frappe.get_all(
		"Aqar Saved Item",
		filters={"user": require_user()},
		fields=["name", "kind", "reference", "title", "details", "alert", "creation"],
		order_by="creation desc",
		limit=MAX_SAVED,
		ignore_permissions=True,
	)
	return [
		{
			"id": row.name,
			"kind": row.kind,
			"reference": row.reference,
			"title": row.title,
			"details": json.loads(row.details) if row.details else None,
			"alert": bool(row.alert),
		}
		for row in rows
	]


@frappe.whitelist(methods=["POST"])
def save_item(
	kind: str, reference: str, title: str = "", details: str | dict | None = None, alert: bool | int | str = False
) -> dict:
	"""Saving the same thing twice is not an error: a saved home stays saved."""
	user = require_user()
	reference = (reference or "").strip()
	if kind not in ("favourite", "search") or not reference or len(reference) > 140:
		errors.validation(_("This can't be saved."))
	details = frappe.as_json(frappe.parse_json(details) if isinstance(details, str) else details) if details else None
	if details and len(details) > 4000:
		errors.validation(_("This can't be saved."))
	values = {
		"title": (title or "").strip()[:140],
		"details": details,
		"alert": cint(frappe.parse_json(alert) if isinstance(alert, str) else alert),
	}
	name = frappe.db.get_value("Aqar Saved Item", {"user": user, "kind": kind, "reference": reference})
	if name:
		frappe.db.set_value("Aqar Saved Item", name, values)
		return {"id": name}
	if frappe.db.count("Aqar Saved Item", {"user": user}) >= MAX_SAVED:
		errors.validation(_("Your saved list is full. Remove something first."))
	doc = frappe.get_doc({"doctype": "Aqar Saved Item", "user": user, "kind": kind, "reference": reference, **values})
	return {"id": doc.insert(ignore_permissions=True).name}


@frappe.whitelist(methods=["POST"])
def remove_item(kind: str, reference: str) -> dict:
	frappe.db.delete("Aqar Saved Item", {"user": require_user(), "kind": kind, "reference": reference})
	return {"ok": True}
