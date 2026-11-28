# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Backwards-compatible wrappers. New code uses aqarpro.api.crm.intake_lead."""

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, now_datetime

from aqarpro.api.webhooks import get_webhook_secret, sign  # noqa: F401


def dedupe_lead(external_id: str | None, phone: str | None, property_name: str | None) -> str | None:
	if external_id:
		existing = frappe.db.get_value("CRM Lead", {"custom_external_lead_id": external_id})
		if existing:
			return existing
	if phone and property_name:
		since = add_to_date(now_datetime(), hours=-24)
		return frappe.db.get_value("CRM Lead", {"mobile_no": phone, "custom_property": property_name, "creation": (">", since)})
	return None


def create_lead(*, organization: str, lead_name: str, mobile_no=None, email=None, property_name=None, source_portal: str,
	external_lead_id=None, utm_campaign=None):
	from aqarpro.api.crm import intake_lead

	return intake_lead(organization, source=source_portal, external_event_id=external_lead_id, name=lead_name, email=email,
		phone=mobile_no, property_name=property_name)
