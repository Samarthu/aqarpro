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
VALID_SOURCES = frozenset({"signup", "whatsapp", "crm"})


def launch_country() -> str | None:
	return frappe.conf.get("aqarpro_launch_country") or None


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
	organization: str | None = None,
	policy_version: str = POLICY_VERSION,
) -> str:
	if purpose not in VALID_PURPOSES:
		frappe.throw(_("Invalid consent purpose."))
	if source not in VALID_SOURCES:
		frappe.throw(_("Invalid consent source."))
	if not user and not phone:
		frappe.throw(_("Consent requires a user or phone."))
	doc = frappe.get_doc(
		{
			"doctype": "Aqar Consent",
			"user": user,
			"phone": phone,
			"organization": organization,
			"purpose": purpose,
			"granted": 1 if granted else 0,
			"policy_version": policy_version,
			"source": source,
			"captured_at": now_datetime(),
		}
	)
	doc.insert(ignore_permissions=True)
	return doc.name


def record_signup_consents(user: str, organization: str, raw) -> None:
	consents = validate_signup_consents(raw)
	for purpose, granted in consents.items():
		record_consent(purpose=purpose, granted=granted, source="signup", user=user, organization=organization)


def latest_consent(*, user: str | None = None, organization: str | None = None, purpose: str) -> bool | None:
	filters: dict = {"purpose": purpose}
	if organization:
		filters["organization"] = organization
	if user:
		filters["user"] = user
	row = frappe.get_all(
		"Aqar Consent",
		filters=filters,
		fields=["granted"],
		order_by="captured_at desc",
		limit=1,
		ignore_permissions=True,
	)
	if not row:
		return None
	return bool(row[0].granted)