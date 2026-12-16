# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Safe vs material listing edits and duplicate detection."""

from __future__ import annotations

import json
import re

import frappe
from frappe import _
from frappe.utils import cint, getdate, today

from aqarpro.connectors.adapters import build_snapshot
from aqarpro.connectors.catalog import OUTBOUND_IDS
from aqarpro.utils.quotas import ACTIVE_JOB_STATUSES

# DTO fact keys that may change on a live listing without re-review.
SAFE_FACT_KEYS = frozenset(
	{
		"priceQar",
		"depositQar",
		"cheques",
		"descriptionEn",
		"descriptionAr",
		"rentalFrequency",
		"furnishing",
		"amenities",
	}
)


def fact_keys_changed(before: dict, after: dict) -> set[str]:
	keys = set(before) | set(after)
	return {k for k in keys if before.get(k) != after.get(k)}


def only_safe_fact_changes(before: dict, after: dict) -> bool:
	changed = fact_keys_changed(before, after)
	return bool(changed) and changed.issubset(SAFE_FACT_KEYS)


def find_possible_duplicate(organization: str, city: str, district: str, permit: str = "", exclude: str | None = None) -> str | None:
	city = (city or "").strip()
	district = (district or "").strip()
	if not city or not district:
		return None
	filters: dict = {"organization": organization, "city": city, "district": district, "lifecycle": ("!=", "archived")}
	if exclude:
		filters["name"] = ("!=", exclude)
	if permit and (permit := permit.strip()):
		filters["moj_permit_number"] = permit
		existing = frappe.db.get_value("Aqar Property", filters, "name")
		return existing
	rows = frappe.get_all("Aqar Property", filters=filters, fields=["name", "moj_permit_number"], limit=5, ignore_permissions=True)
	for row in rows:
		if row.name == exclude:
			continue
		if (row.moj_permit_number or "").strip() == (permit or "").strip() or not permit:
			return row.name
	return None


def refresh_active_job_snapshots(doc) -> int:
	"""Update feed payloads for active jobs to the current revision without re-queuing."""
	updated = 0
	for name in frappe.get_all(
		"Aqar Publishing Job",
		filters={
			"property": doc.name,
			"status": ("in", (*ACTIVE_JOB_STATUSES, "pending_verification")),
			"property_revision": cint(doc.revision),
		},
		pluck="name",
	):
		job = frappe.get_doc("Aqar Publishing Job", name)
		if job.destination not in OUTBOUND_IDS:
			continue
		job.payload_snapshot = json.dumps(build_snapshot(doc, job.destination), default=str)
		job.save(ignore_permissions=True)
		updated += 1
	return updated


def permit_portal_issues(doc, destination: str) -> list[str]:
	"""Portal-only permit rules."""
	from aqarpro.connectors.catalog import PORTAL_IDS

	if destination not in PORTAL_IDS:
		return []
	issues = []
	if not (doc.moj_permit_number or "").strip():
		issues.append(_("Permit number (required for this portal)"))
	expiry = doc.get("moj_permit_expiry")
	if expiry and getdate(expiry) < getdate(today()):
		issues.append(_("Permit expiry date is in the past"))
	if destination in PORTAL_IDS and not expiry:
		issues.append(_("Permit expiry date"))
	return issues


def normalize_address_key(city: str, district: str) -> str:
	parts = [re.sub(r"\s+", " ", (city or "").strip().lower()), re.sub(r"\s+", " ", (district or "").strip().lower())]
	return "|".join(p for p in parts if p)