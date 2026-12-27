# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import now_datetime

from aqarpro.utils import errors

POLICY_VERSION = "2026-01"
REQUIRED_SIGNUP = frozenset({"terms", "privacy"})
VALID_PURPOSES = frozenset({"terms", "privacy", "marketing", "whatsapp_contact"})
VALID_SOURCES = frozenset({"signup", "whatsapp", "crm", "account", "enquiry"})


def launch_country() -> str | None:
	"""Advertisers come from Qatar at launch (AQP-UJ-001). Set `aqarpro_launch_country` to "" to open every country."""
	return frappe.conf.get("aqarpro_launch_country", "QA") or None


def assert_launch_country(country: str) -> None:
	locked = launch_country()
	if locked and country != locked:
		errors.validation(_("Sign up is currently limited to {0}.").format(locked))


def _parse_consents(raw) -> dict[str, bool]:
	if raw is None or raw == "":
		return {}
	if isinstance(raw, str):
		try:
			raw = json.loads(raw)
		except ValueError:
			errors.validation(_("Consents must be a JSON object."))
	if not isinstance(raw, dict):
		errors.validation(_("Consents must be a JSON object."))
	out: dict[str, bool] = {}
	for key, val in raw.items():
		if key not in VALID_PURPOSES:
			continue
		out[key] = bool(val) if not isinstance(val, str) else val.lower() in ("1", "true", "yes", "on")
	return out


def validate_signup_consents(raw) -> dict[str, bool]:
	consents = _parse_consents(raw)
	missing = [p for p in REQUIRED_SIGNUP if not consents.get(p)]
	if missing:
		errors.validation(_("Accept the terms of service and privacy policy to continue."))
	return consents


def record_consent(
	*,
	purpose: str,
	granted: bool,
	source: str,
	user: str | None = None,
	phone: str | None = None,
	email: str | None = None,
	organization: str | None = None,
	policy_version: str = POLICY_VERSION,
	source_page: str | None = None,
) -> str:
	if purpose not in VALID_PURPOSES:
		frappe.throw(_("Invalid consent purpose."))
	if source not in VALID_SOURCES:
		frappe.throw(_("Invalid consent source."))
	if not (user or phone or email):
		frappe.throw(_("Consent requires a user, phone or email."))
	doc = frappe.get_doc(
		{
			"doctype": "Aqar Consent",
			"user": user,
			"phone": phone,
			"email": email,
			"organization": organization,
			"purpose": purpose,
			"granted": 1 if granted else 0,
			"policy_version": policy_version,
			"source": source,
			"source_page": (source_page or "")[:140] or None,
			"captured_at": now_datetime(),
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def latest_consent(
	*,
	user: str | None = None,
	organization: str | None = None,
	phone: str | None = None,
	purpose: str,
	policy_version: str | None = None,
) -> bool | None:
	filters: dict = {"purpose": purpose}
	if policy_version:
		filters["policy_version"] = policy_version
	if phone:
		filters["phone"] = phone
	if organization:
		filters["organization"] = organization
	if user:
		filters["user"] = user
	row = frappe.get_all(
		"Aqar Consent",
		filters=filters,
		fields=["granted"],
		order_by="captured_at desc, creation desc",
		limit=1,
		ignore_permissions=True,
	)
	if not row:
		return None
	return bool(row[0].granted)


def accepted_terms(user: str, organization: str) -> bool:
	"""Both texts, in today's version. Raise POLICY_VERSION when a text changes, and everyone is asked again."""
	return all(
		latest_consent(user=user, organization=organization, purpose=purpose, policy_version=POLICY_VERSION) is True
		for purpose in REQUIRED_SIGNUP
	)


def stopped_whatsapp(phone: str) -> bool:
	"""Did this number send STOP, and not start again since? Leaving the box unticked at sign-up is not a STOP."""
	row = frappe.get_all(
		"Aqar Consent",
		filters={"purpose": "whatsapp_contact", "phone": phone, "source": "whatsapp"},
		pluck="granted",
		order_by="captured_at desc, creation desc",
		limit=1,
		ignore_permissions=True,
	)
	return bool(row) and not row[0]
