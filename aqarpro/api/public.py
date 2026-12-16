# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Guest-safe public projections for branded landing pages (GEM-17).

Only properties with an active publishing job are visible, rendered from the
approved payload snapshot (never draft edits). No owner/agent PII beyond the
advertiser brand is exposed.
"""

from __future__ import annotations

import json
import re

import frappe
from frappe.rate_limiter import rate_limit
from frappe.utils import cint

from aqarpro.utils.quotas import ACTIVE_JOB_STATUSES, plan_docs, plan_dto

PUBLIC_FIELDS = ("reference", "title_en", "title_ar", "description_en", "description_ar", "purpose", "property_type", "price_qar",
	"rental_frequency", "furnishing", "amenities", "area_sqm", "bedrooms", "bathrooms", "city", "district", "latitude", "longitude",
	"permit", "images", "floor_plans", "advertiser")


def _public(snapshot: dict, organization: str) -> dict:
	out = {k: snapshot.get(k) for k in PUBLIC_FIELDS}
	out["id"] = snapshot.get("property_id")
	out["organizationId"] = organization
	return out


def _snapshots(filters: dict, limit: int) -> list[dict]:
	jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={**filters, "status": ("in", ACTIVE_JOB_STATUSES)},
		fields=["property", "organization", "payload_snapshot"],
		order_by="modified desc",
		limit_page_length=limit * 4,
		ignore_permissions=True,
	)
	seen, out = set(), []
	suspended = set(frappe.get_all("CRM Organization", filters={"custom_org_status": "suspended"}, pluck="name", ignore_permissions=True))
	suspended |= set(frappe.get_all("CRM Organization", filters={"custom_verification_status": "rejected"}, pluck="name", ignore_permissions=True))
	for j in jobs:
		if j.property in seen or not j.payload_snapshot or j.organization in suspended:
			continue
		seen.add(j.property)
		out.append(_public(json.loads(j.payload_snapshot), j.organization))
		if len(out) >= limit:
			break
	return out


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def list_properties(organization: str | None = None, limit: int = 50):
	filters = {"organization": organization} if organization else {}
	return _snapshots(filters, min(max(cint(limit), 1), 100))


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def list_plans():
	"""The plans on the pricing page, exactly as staff set them."""
	return [plan_dto(d) for d in plan_docs(on_website=1)]


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def get_property(name: str):
	items = _snapshots({"property": name}, 1)
	if not items:
		raise frappe.DoesNotExistError
	return items[0]


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def get_branding(organization: str | None = None, domain: str | None = None):
	if domain:
		organization = frappe.db.get_value("CRM Organization", {"custom_requested_domain": domain.lower(), "custom_domain_preview": 1})
	if not organization or not frappe.db.exists("CRM Organization", organization):
		raise frappe.DoesNotExistError
	org = frappe.db.get_value("CRM Organization", organization, ["name", "organization_name", "custom_brand_name", "custom_name_ar", "organization_logo", "custom_org_status"], as_dict=True)
	if org.custom_org_status == "suspended":
		raise frappe.DoesNotExistError
	return {"id": org.name, "brand": org.custom_brand_name or org.organization_name, "nameAr": org.custom_name_ar or "", "logo": org.organization_logo}


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def get_assistant_contact():
	"""The WhatsApp assistant's number in digits, for wa.me links; None while the assistant is off."""
	settings = frappe.db.get_singles_dict("Aqar Platform Settings", cast=True)
	number = re.sub(r"\D", "", settings.assistant_whatsapp_number or "")
	on = settings.assistant_enabled and settings.assistant_whatsapp_account
	return {"whatsapp": number if on and number else None}
