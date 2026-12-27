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
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, escape_html

from aqarpro.connectors.catalog import PORTAL_IDS
from aqarpro.serializers import iso, loads
from aqarpro.utils import errors
from aqarpro.utils.quotas import ACTIVE_JOB_STATUSES, plan_docs, plan_dto

PUBLIC_FIELDS = ("reference", "title_en", "title_ar", "description_en", "description_ar", "purpose", "property_type", "price_qar",
	"rental_frequency", "furnishing", "amenities", "area_sqm", "bedrooms", "bathrooms", "city", "district", "latitude", "longitude",
	"permit", "images", "floor_plans", "advertiser")
REPORT_REASONS = {
	"details": "Wrong price or details",
	"unavailable": "No longer available",
	"photos": "Photos are not of this home",
	"fraud": "Possible fraud",
	"other": "Something else",
}
REPORT_TEXT_LIMIT = 10_000


def _public(snapshot: dict, organization: str) -> dict:
	out = {k: snapshot.get(k) for k in PUBLIC_FIELDS}
	out["id"] = snapshot.get("property_id")
	out["organizationId"] = organization
	return out


def advertiser_now(snapshot: dict, organization: frappe._dict) -> dict:
	"""Approval and the contact number are read now, so a listing published last month can't keep an old badge."""
	number = re.sub(r"\D", "", loads(organization.custom_settings, {}).get("publicWhatsapp") or "")
	return {
		**(snapshot.get("advertiser") or {}),
		"verified": organization.custom_verification_status == "verified",
		"whatsapp": number or None,
	}


def _portals(properties: list[str]) -> dict[str, list[dict]]:
	"""The portals each home is on. `live`: the portal confirmed it; otherwise the portal has only collected it from our
	feed. A home still waiting, or not collected in time, is on no portal, so nothing is said about it."""
	rows = frappe.get_all(
		"Aqar Publishing Job",
		filters={"property": ("in", properties), "destination": ("in", PORTAL_IDS), "status": ("in", ("in-feed", "accepted"))},
		fields=["property", "destination", "status"],
		ignore_permissions=True,
	) if properties else []
	found: dict[str, dict[str, bool]] = {}
	for row in rows:
		portals = found.setdefault(row.property, {})
		portals[row.destination] = portals.get(row.destination, False) or row.status == "accepted"
	return {name: [{"id": p, "live": portals[p]} for p in PORTAL_IDS if p in portals] for name, portals in found.items()}


def _snapshots(filters: dict, limit: int) -> list[dict]:
	jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={**filters, "status": ("in", ACTIVE_JOB_STATUSES)},
		fields=["property", "organization", "payload_snapshot", "creation"],
		order_by="modified desc",
		limit_page_length=limit * 4,
		ignore_permissions=True,
	)
	seen, out = set(), []
	# When a home first went out, for "Recently added" and the newest-first order (meeting 17.12.26, point 1).
	listed: dict[str, object] = {}
	for j in jobs:
		listed[j.property] = min(listed.get(j.property) or j.creation, j.creation)
	organizations = {
		row.name: row
		for row in frappe.get_all(
			"CRM Organization",
			filters={"name": ("in", list({j.organization for j in jobs}))},
			fields=["name", "custom_org_status", "custom_verification_status", "custom_settings"],
			ignore_permissions=True,
		)
		if row.custom_org_status != "suspended" and row.custom_verification_status != "rejected"
	} if jobs else {}
	for j in jobs:
		if j.property in seen or not j.payload_snapshot or j.organization not in organizations:
			continue
		seen.add(j.property)
		snapshot = json.loads(j.payload_snapshot)
		out.append({
			**_public(snapshot, j.organization),
			"listed_at": iso(listed[j.property]),
			"advertiser": advertiser_now(snapshot, organizations[j.organization]),
		})
		if len(out) >= limit:
			break
	portals = _portals([home["id"] for home in out])
	for home in out:
		home["portals"] = portals.get(home["id"], [])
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


def _platform_staff() -> list[str]:
	users = frappe.get_all("Has Role", filters={"role": "Aqar Platform Admin", "parenttype": "User"}, pluck="parent", ignore_permissions=True)
	return frappe.get_all("User", filters={"name": ("in", users), "enabled": 1}, pluck="name", ignore_permissions=True) if users else []


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=20, seconds=60 * 60)
def report_property(name: str, reason: str, details: str = ""):
	"""A visitor says something is wrong with a listing. Every platform admin gets a to-do; while it is open, the same
	reason adds to it. The advertiser is not told, so the record itself is left alone."""
	if reason not in REPORT_REASONS:
		errors.validation(_("Choose what is wrong with this listing."))
	home = next(iter(_snapshots({"property": name}, 1)), None)
	if not home:
		raise frappe.DoesNotExistError
	title = f"Listing report {home['id']}: {REPORT_REASONS[reason]}"
	details = escape_html(str(details or "").strip()[:1000])
	opened = frappe.get_all("ToDo", filters={"status": "Open", "description": ("like", f"%{title}%")}, fields=["name", "description"], ignore_permissions=True)
	for todo in opened:
		if details and details not in todo.description and len(todo.description) < REPORT_TEXT_LIMIT:
			frappe.db.set_value("ToDo", todo.name, "description", f"{todo.description}<br>{details}")
	if not opened:
		lines = (escape_html(title), escape_html(home["title_en"] or home["title_ar"] or ""), escape_html(home["advertiser"].get("name") or ""), details)
		# A to-do is seen by the person it is given to; its role field shows it to nobody. Without staff, System Managers see it.
		for user in _platform_staff() or [None]:
			frappe.get_doc(
				{
					"doctype": "ToDo",
					"allocated_to": user,
					"priority": "High" if reason == "fraud" else "Medium",
					"description": "<br>".join(line for line in lines if line),
				}
			).insert(ignore_permissions=True)
	return {"ok": True}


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
