# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Per-destination publishing jobs (GEM-05, GEM-08, GEM-09).

State machine: queued → in-feed (first partner fetch containing it) → accepted |
rejected (partner acknowledgement only). blocked = preflight failed. cancelled /
withdrawn remove the job from feeds. One destination failing never changes the
master property or other destinations.
"""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from aqarpro.connectors.adapters import build_snapshot
from aqarpro.connectors.catalog import CONFIRMATION_REQUIRED_IDS, OUTBOUND_IDS, PORTAL_IDS, mapping_version, to_type
from aqarpro.utils.capabilities import organization_capabilities
from aqarpro.utils.property_edits import permit_portal_issues
from aqarpro.serializers import job_dto, property_dto
from aqarpro.utils import errors
from aqarpro.utils.command import current, lock_row, org_command, org_read
from aqarpro.utils.quotas import ACTIVE_JOB_STATUSES, reserve_listing, reserve_portals

MAX_ATTEMPTS = 100


def _usable_media(doc):
	return [r for r in doc.media or [] if r.availability == "uploaded" and r.image and r.processing_status != "failed"]


def preflight(doc, destination: str) -> list[str]:
	"""Server port of canonicalPreflight + destinationReadiness (canonical-property.ts, syndication-engine.ts)."""
	missing: list[str] = []
	if not (doc.description_en or "").strip():
		missing.append("English description")
	if not (doc.description_ar or "").strip():
		missing.append("Arabic description")
	if not (doc.title_en or "").strip():
		missing.append("English property title")
	if not (doc.title_ar or "").strip():
		missing.append("Arabic property title")
	if flt(doc.price) <= 0:
		missing.append("Valid asking price")
	if flt(doc.area_sqm) <= 0 or cint(doc.bathrooms) < 1:
		missing.append("Area and bathroom specifications")
	if doc.purpose != "Sale" and cint(doc.cheques) < 1:
		missing.append("Valid rental payment terms")
	if not (doc.city or "").strip() or not (doc.district or "").strip():
		missing.append("City and district")
	try:
		lat, lng = float(doc.latitude or ""), float(doc.longitude or "")
		if abs(lat) > 90 or abs(lng) > 180:
			raise ValueError
	except ValueError:
		missing.append("Location coordinates")
	if destination in PORTAL_IDS:
		missing.extend(permit_portal_issues(doc, destination))
	if not doc.owner_approved:
		missing.append("Advertiser / owner approval")
	if not doc.ready_to_publish and not (doc.facts_reviewed and doc.copy_reviewed):
		missing.append("Ready to publish review")
	media = _usable_media(doc)
	if len([r for r in media if r.kind == "image" and r.room not in ("Floor plan", "Other")]) < 3:
		missing.append("At least three categorized media assets")
	floor_plan = any(r.kind == "floor-plan" for r in media)
	if destination in ("property-finder", "meta-catalog") and not floor_plan:
		missing.append("Floor plan")
	if doc.lifecycle == "archived":
		missing.append("Archived property")

	config = frappe.db.get_value(
		"Aqar Connector Config",
		{"organization": doc.organization, "connector_type": to_type(destination)},
		["is_active", "agreement_acknowledged"],
		as_dict=True,
	)
	if not config or not config.is_active:
		missing.append("Connector setup missing")
	elif destination in CONFIRMATION_REQUIRED_IDS and not config.agreement_acknowledged:
		missing.append("Partner and country eligibility confirmation")

	review = frappe.db.get_value(
		"Aqar Verification",
		{"property": doc.name, "kind": "Property"},
		["status", "property_revision"],
		as_dict=True,
		order_by="modified desc",
	)
	if review and (review.status != "approved" or cint(review.property_revision) != cint(doc.revision)):
		missing.append("Moderation requires current-revision approval")
	return list(dict.fromkeys(missing))


def _prop_org(kwargs):
	return frappe.db.get_value("Aqar Property", kwargs.get("name"), "organization")


def _job_org(kwargs):
	return frappe.db.get_value("Aqar Publishing Job", kwargs.get("job_id"), "organization")


def _attempt(job, action, status, missing, message=""):
	job.append(
		"attempts",
		{
			"at": now_datetime(),
			"action": action,
			"property_revision": job.property_revision,
			"mapping_version": job.mapping_version,
			"status": status,
			"missing": json.dumps(missing),
			"message": message,
		},
	)


def _parse_list(value):
	value = frappe.parse_json(value) if isinstance(value, str) else value
	return value if isinstance(value, list) else []


@frappe.whitelist()
def get_preflight(name: str, destinations: str | list | None = None):
	doc = frappe.get_doc("Aqar Property", name)
	from aqarpro.utils.tenant import assert_org_access

	assert_org_access(doc.organization)
	dests = _parse_list(destinations) or list(OUTBOUND_IDS)
	return {d: preflight(doc, d) for d in dests if d in OUTBOUND_IDS}


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_prop_org)
def approve_and_queue(name: str, expected_revision: int, destinations: str | list, approved: bool = False):
	"""Human-approved publish of the current revision to one job per destination."""
	ctx = current()
	dests = _parse_list(destinations)
	approved = bool(frappe.parse_json(approved) if isinstance(approved, str) else approved)
	if not dests or len(set(dests)) != len(dests) or any(d not in OUTBOUND_IDS for d in dests):
		errors.validation(_("Choose one or more portal destinations."))
	if not approved:
		errors.validation(_("Review and approve the current property, destinations and setup first."))
	lock_row("Aqar Property", name)
	doc = frappe.get_doc("Aqar Property", name)
	verified = organization_capabilities(doc.organization)["canPublishPortals"]
	if cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Property changed. Review the current revision again."))

	results, queued = [], []
	plans = {d: preflight(doc, d) for d in dests}
	ready = [d for d, missing in plans.items() if not missing]
	if ready:
		reserve_listing(doc.organization, doc.name)
		if verified:
			reserve_portals(doc.organization, [d for d in ready if d in PORTAL_IDS])

	for destination, missing in plans.items():
		key = f"{doc.organization}|{doc.name}|{destination}|r{doc.revision}"
		existing = frappe.db.get_value("Aqar Publishing Job", {"idempotency_key": key}, "name")
		if existing:
			results.append(job_dto(existing))
			continue
		# Supersede older active jobs for the same destination.
		for old in frappe.get_all(
			"Aqar Publishing Job",
			filters={"property": doc.name, "destination": destination, "status": ("in", (*ACTIVE_JOB_STATUSES, "blocked", "pending_verification"))},
			pluck="name",
		):
			old_job = frappe.get_doc("Aqar Publishing Job", old)
			old_job.status = "withdrawn"
			_attempt(old_job, "withdraw", "withdrawn", [], f"Superseded by revision {doc.revision}")
			old_job.save(ignore_permissions=True)
		waiting_verification = not verified and destination in OUTBOUND_IDS
		if waiting_verification and not missing:
			status = "pending_verification"
		elif missing:
			status = "blocked"
		else:
			status = "queued"
		job = frappe.get_doc(
			{
				"doctype": "Aqar Publishing Job",
				"organization": doc.organization,
				"property": doc.name,
				"property_revision": doc.revision,
				"destination": destination,
				"status": status,
				"missing": json.dumps(missing),
				"mapping_version": mapping_version(destination),
				"idempotency_key": key,
				"approved_by": ctx.user,
				"approval_context": json.dumps({"revision": doc.revision, "destinations": dests}),
				"payload_snapshot": None if missing else json.dumps(build_snapshot(doc, destination), default=str),
			}
		)
		_attempt(job, "simulate", status, missing)
		job.insert(ignore_permissions=True)
		results.append(job_dto(job))
		if status == "queued":
			queued.append(destination)

	if queued:
		frappe.db.set_value("Aqar Property", doc.name, {"status": "Published", "published_at": doc.published_at or now_datetime()}, update_modified=False)
	ctx.audit("publishing-queued", "Aqar Property", doc.name, doc.revision, note=f"queued={queued} blocked={[d for d in dests if d not in queued]}")
	return {"id": doc.name, "jobs": results, "property": property_dto(doc.name)}


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_job_org)
def retry(job_id: str, expected_revision: int, approved: bool = False):
	ctx = current()
	approved = bool(frappe.parse_json(approved) if isinstance(approved, str) else approved)
	if not approved:
		errors.validation(_("Review and approve the current property before retrying."))
	lock_row("Aqar Publishing Job", job_id)
	job = frappe.get_doc("Aqar Publishing Job", job_id)
	doc = frappe.get_doc("Aqar Property", job.property)
	if cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Property changed. Review the current revision again."))
	if job.status in ACTIVE_JOB_STATUSES and cint(job.property_revision) == cint(doc.revision):
		errors.validation(_("This revision is already queued. Cancel it before resubmitting."))
	if len(job.attempts or []) >= MAX_ATTEMPTS:
		errors.capacity(_("This job reached its attempt limit. Start a new publication."))
	missing = preflight(doc, job.destination)
	verified = organization_capabilities(doc.organization)["canPublishPortals"]
	if not missing and verified:
		reserve_listing(doc.organization, doc.name)
		reserve_portals(doc.organization, [job.destination] if job.destination in PORTAL_IDS else [])
	job.property_revision = doc.revision
	job.mapping_version = mapping_version(job.destination)
	if missing:
		job.status = "blocked"
	elif not verified and job.destination in OUTBOUND_IDS:
		job.status = "pending_verification"
	else:
		job.status = "queued"
	job.missing = json.dumps(missing)
	job.payload_snapshot = None if missing else json.dumps(build_snapshot(doc, job.destination), default=str)
	job.first_fetched_at = None
	job.acknowledged_at = None
	job.external_reference = None
	_attempt(job, "retry", job.status, missing)
	job.save(ignore_permissions=True)
	ctx.audit("publishing-job-retried", "Aqar Publishing Job", job.name, doc.revision, note=job.status)
	return {"id": job.name, "job": job_dto(job), "property": property_dto(doc.name)}


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_job_org)
def cancel(job_id: str):
	ctx = current()
	lock_row("Aqar Publishing Job", job_id)
	job = frappe.get_doc("Aqar Publishing Job", job_id)
	if job.status in ("cancelled", "withdrawn"):
		errors.validation(_("No active job to cancel."))
	job.status = "cancelled"
	_attempt(job, "cancel", "cancelled", json.loads(job.missing or "[]"), "Removed from partner feed")
	job.save(ignore_permissions=True)
	_refresh_market_status(job.property)
	ctx.audit("publishing-job-cancelled", "Aqar Publishing Job", job.name, job.property_revision)
	return {"id": job.name, "job": job_dto(job), "property": property_dto(job.property)}


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_job_org)
def acknowledge(job_id: str, accepted: bool, external_reference: str = "", note: str = ""):
	"""Record partner acknowledgement (from the partner portal/report or a partner webhook)."""
	ctx = current()
	accepted = bool(frappe.parse_json(accepted) if isinstance(accepted, str) else accepted)
	lock_row("Aqar Publishing Job", job_id)
	job = frappe.get_doc("Aqar Publishing Job", job_id)
	if job.status not in ("queued", "in-feed", "accepted", "rejected"):
		errors.validation(_("Only queued or in-feed jobs can be acknowledged."))
	job.status = "accepted" if accepted else "rejected"
	job.external_reference = (external_reference or "")[:140] or job.external_reference
	job.acknowledged_at = now_datetime()
	_attempt(job, "acknowledge", job.status, [], (note or "")[:500])
	job.save(ignore_permissions=True)
	_refresh_market_status(job.property)
	ctx.audit("publishing-acknowledged", "Aqar Publishing Job", job.name, job.property_revision, note=f"{job.status} {job.external_reference or ''}")
	return {"id": job.name, "job": job_dto(job)}


def withdraw_property_jobs(property_name: str, reason: str) -> None:
	for name in frappe.get_all(
		"Aqar Publishing Job", filters={"property": property_name, "status": ("in", (*ACTIVE_JOB_STATUSES, "blocked"))}, pluck="name"
	):
		job = frappe.get_doc("Aqar Publishing Job", name)
		job.status = "withdrawn"
		_attempt(job, "withdraw", "withdrawn", [], reason)
		job.save(ignore_permissions=True)
	_refresh_market_status(property_name)


def _refresh_market_status(property_name: str) -> None:
	lifecycle = frappe.db.get_value("Aqar Property", property_name, "lifecycle")
	active = frappe.db.exists("Aqar Publishing Job", {"property": property_name, "status": ("in", ACTIVE_JOB_STATUSES)})
	status = "Archived" if lifecycle == "archived" else ("Published" if active else "Draft")
	frappe.db.set_value("Aqar Property", property_name, "status", status, update_modified=False)


@frappe.whitelist()
@org_read
def list_jobs(organization: str, limit: int = 500):
	names = frappe.get_all(
		"Aqar Publishing Job",
		filters={"organization": organization},
		pluck="name",
		order_by="creation desc",
		limit_page_length=min(cint(limit) or 500, 1000),
	)
	return [job_dto(n) for n in names]


def activate_pending_portal_jobs(organization: str) -> int:
	"""When an organization is verified, move pending_verification jobs to queued or blocked."""
	activated = 0
	for name in frappe.get_all(
		"Aqar Publishing Job",
		filters={"organization": organization, "status": "pending_verification"},
		pluck="name",
	):
		job = frappe.get_doc("Aqar Publishing Job", name)
		doc = frappe.get_doc("Aqar Property", job.property)
		if cint(job.property_revision) != cint(doc.revision):
			continue
		missing = preflight(doc, job.destination)
		if missing:
			job.status = "blocked"
			job.missing = json.dumps(missing)
			job.payload_snapshot = None
		else:
			reserve_listing(organization, doc.name)
			reserve_portals(organization, [job.destination] if job.destination in PORTAL_IDS else [])
			job.status = "queued"
			job.missing = json.dumps([])
			job.payload_snapshot = json.dumps(build_snapshot(doc, job.destination), default=str)
			activated += 1
		_attempt(job, "retry", job.status, missing if missing else [], "Organization verified")
		job.save(ignore_permissions=True)
	return activated


def mark_fetched(job_names: list[str]) -> None:
	"""First partner fetch that contains a queued job moves it to in-feed."""
	for name in job_names:
		job = frappe.get_doc("Aqar Publishing Job", name)
		if job.status != "queued":
			continue
		job.status = "in-feed"
		job.first_fetched_at = now_datetime()
		_attempt(job, "feed-fetch", "in-feed", [], "Included in a partner feed fetch")
		job.save(ignore_permissions=True)


def reconcile_stale_jobs() -> None:
	"""Hourly: queued jobs never fetched for 7 days move to retry-wait for operator review."""
	from frappe.utils import add_days

	cutoff = add_days(now_datetime(), -7)
	for name in frappe.get_all("Aqar Publishing Job", filters={"status": "queued", "modified": ("<", cutoff)}, pluck="name"):
		job = frappe.get_doc("Aqar Publishing Job", name)
		job.status = "retry-wait"
		_attempt(job, "feed-fetch", "retry-wait", [], "No partner fetch within 7 days; check the feed URL with the partner.")
		job.save(ignore_permissions=True)
