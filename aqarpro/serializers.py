# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Frappe documents → AqarPro frontend DTOs (camelCase).

Shapes mirror the TypeScript domain types in maxpro/apps/web/src/lib:
CanonicalProperty, DemoJob, CanonicalLead, CrmRepository, Campaign,
OrganizationRepository. Frontend status enums that still carry a `-demo`
suffix are kept for compatibility; `serverStatus` fields carry the real state.
"""

from __future__ import annotations

import html
import json
import re
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import frappe
from frappe.utils import cint, flt, get_datetime, get_system_timezone, getdate

from aqarpro.connectors.catalog import TYPE_TO_ID
from aqarpro.utils.quotas import plan_code, plan_docs, plan_dto

# ------------------------------------------------------------------ helpers


def iso(value) -> str | None:
	if not value:
		return None
	dt = get_datetime(value)
	if dt.tzinfo is None:
		# Stored without a zone, in the site's own time, while the Z promises UTC. A plain date stays that date.
		dt = dt.replace(tzinfo=ZoneInfo(get_system_timezone()) if isinstance(value, datetime | str) else UTC)
	dt = dt.astimezone(UTC)
	return dt.strftime("%Y-%m-%dT%H:%M:%S.") + f"{dt.microsecond // 1000:03d}Z"


def loads(value, default):
	if not value:
		return default
	if isinstance(value, (dict, list)):
		return value
	try:
		return json.loads(value)
	except (TypeError, ValueError):
		return default


def strip_html(value: str | None) -> str:
	if not value:
		return ""
	if "<" not in value:
		return value
	text = re.sub(r"<br\s*/?>|</p>|</div>", "\n", value)
	text = re.sub(r"<[^>]+>", "", text)
	return html.unescape(text).strip()


# --------------------------------------------------------------- people


def member_aliases(organization: str) -> dict[str, str]:
	"""user → unique display alias within the organization."""
	rows = frappe.get_all(
		"Aqar Membership",
		filters={"organization": organization},
		fields=["user", "email", "full_name"],
		order_by="creation asc",
		ignore_permissions=True,
	)
	aliases: dict[str, str] = {}
	seen: set[str] = set()
	for row in rows:
		key = row.user or row.email
		alias = (row.full_name or row.email or "").strip() or row.email
		if alias.lower() in seen:
			alias = f"{alias} ({row.email})"
		seen.add(alias.lower())
		aliases[key] = alias
	return aliases


def user_for_alias(organization: str, alias: str | None) -> str | None:
	if not alias:
		return None
	for user, name in member_aliases(organization).items():
		if name == alias:
			return user
	return None


# ----------------------------------------------------------- organization

ORG_TYPE_TO_DTO = {
	"Private Landlord": "landlord",
	"Independent Broker": "broker",
	"Real Estate Agency": "agency",
	"Developer": "developer",
	"Property Manager": "property-manager",
}
ORG_TYPE_FROM_DTO = {v: k for k, v in ORG_TYPE_TO_DTO.items()}
# Freelancers (independent brokers) can join (meeting 17.12.26, point 4), and developers too: the owner reversed
# point 5 on 27.12.26 (openspec 0035). They start on Developer Custom, whose terms AqarPro agrees with them.
SIGNUP_ORG_TYPES = frozenset({"agency", "broker", "developer", "landlord", "property-manager"})
# Becoming a developer is a decision of its own (organizations.become_developer), not a value in the profile form.
PROFILE_BLOCKED_ORG_TYPES: frozenset[str] = frozenset({"developer"})
# Companies with owners and a team; a private owner or freelancer is one person and joins as a developer instead.
DEVELOPER_SWITCH_ORG_TYPES = frozenset({"agency", "property-manager"})
OWNER_ORG_TYPES = frozenset({"agency", "developer", "property-manager"})
ORG_STATUS_TO_DTO = {"onboarding": "onboarding", "active": "active-demo", "suspended": "suspended-demo"}
ORG_STATUS_FROM_DTO = {v: k for k, v in ORG_STATUS_TO_DTO.items()}
VERIFICATION_TO_DTO = {
	"verification-pending": "verification-pending",
	"submitted": "submitted-demo",
	"verified": "verified",
	"rejected": "rejected",
}
MEMBER_STATUS_TO_DTO = {"Invited": "invited-demo", "Active": "active-demo", "Suspended": "suspended-demo"}
MEMBER_STATUS_FROM_DTO = {v: k for k, v in MEMBER_STATUS_TO_DTO.items()}
DEFAULT_SETTINGS = {"approvalRequired": True, "locale": "en", "leadNotifications": True, "publicWhatsapp": ""}


def organization_dto(org) -> dict:
	if isinstance(org, str):
		org = frappe.get_doc("CRM Organization", org)
	plan = frappe.db.get_value("Aqar Subscription", {"organization": org.name}, "plan")
	code = frappe.db.get_value("Aqar Subscription Plan", plan, "plan_code") if plan else None
	return {
		"id": org.name,
		"revision": cint(org.get("custom_revision")) or 1,
		"name": org.organization_name or org.name,
		"nameAr": org.get("custom_name_ar") or "",
		"type": ORG_TYPE_TO_DTO.get(org.get("custom_org_type"), "agency"),
		"country": org.get("custom_country") or "QA",
		"businessName": org.get("custom_business_name") or "",
		"license": org.get("custom_moj_license") or "",
		"brand": org.get("custom_brand_name") or org.organization_name or "",
		"domain": org.get("custom_requested_domain") or "",
		"domainPreview": bool(org.get("custom_domain_preview")),
		"plan": code or "freelancer-starter",
		"status": ORG_STATUS_TO_DTO.get(org.get("custom_org_status") or "onboarding", "onboarding"),
		"verification": VERIFICATION_TO_DTO.get(org.get("custom_verification_status") or "verification-pending"),
		"kyc": kyc_dto(org.name),
		"settings": {**DEFAULT_SETTINGS, **loads(org.get("custom_settings"), {})},
	}


KYC_FIELDS = ("cr_number", "computer_card_number", "trade_license_number", "cr_document", "computer_card_document", "trade_license_document",
	"id_number", "id_document", "ownership_document", "signatory_name")


def kyc_dto(organization: str) -> dict | None:
	"""The agency's latest verification submission (documents stay private files of the organization)."""
	row = frappe.db.get_value(
		"Aqar Verification",
		{"organization": organization, "kind": "Organization"},
		["status", "notes", "creation", "reviewed_at", *KYC_FIELDS],
		as_dict=True,
		order_by="creation desc",
	)
	if not row:
		return None

	def document(url):
		return {"url": url, "name": url.rsplit("/", 1)[-1]} if url else None

	return {
		"status": row.status,
		"note": row.notes or "",
		"submittedAt": iso(row.creation),
		"reviewedAt": iso(row.reviewed_at),
		"crNumber": row.cr_number or "",
		"computerCardNumber": row.computer_card_number or "",
		"tradeLicenseNumber": row.trade_license_number or "",
		"idNumber": row.id_number or "",
		"signatoryName": row.signatory_name or "",
		"documents": {
			"cr": document(row.cr_document),
			"computerCard": document(row.computer_card_document),
			"tradeLicense": document(row.trade_license_document),
			"id": document(row.id_document),
			"ownership": document(row.ownership_document),
		},
	}


def membership_dto(row, aliases: dict[str, str]) -> dict:
	return {
		"id": row.name,
		"organizationId": row.organization,
		"alias": aliases.get(row.user or row.email) or row.full_name or row.email,
		"email": row.email,
		"user": row.user,
		"role": row.role,
		"status": MEMBER_STATUS_TO_DTO.get(row.status, "invited-demo"),
		"available": bool(row.available),
		"revision": cint(row.revision) or 1,
	}


REVIEW_TO_DTO = {
	"pending-review": "pending-review",
	"approved": "approved-demo",
	"changes-requested": "changes-requested",
	"rejected": "rejected",
	"verification-pending": "verification-pending",
}


def organization_repository(user: str, organizations: list[str], active: str | None, role: str) -> dict:
	from aqarpro.utils.rbac import is_platform_admin

	orgs = [organization_dto(o) for o in organizations]
	if is_platform_admin():
		# Staff see every company but only load the open one's members.
		seats = dict(frappe.get_all("Aqar Membership", filters={"status": ("!=", "Suspended")}, fields=["organization", {"COUNT": "name"}], group_by="organization", as_list=True))
		for o in orgs:
			o["seats"] = seats.get(o["id"], 0)
	members, reviews, audit = [], [], []
	if active:
		aliases = member_aliases(active)
		for row in frappe.get_all(
			"Aqar Membership",
			filters={"organization": active},
			fields=["name", "organization", "user", "email", "full_name", "role", "status", "available", "revision"],
			order_by="creation asc",
			ignore_permissions=True,
		):
			members.append(membership_dto(row, aliases))
		for row in frappe.get_all(
			"Aqar Verification",
			filters={"organization": active, "kind": "Property"},
			fields=["property", "property_revision", "status", "notes", "reviewer", "modified"],
			order_by="modified desc",
			ignore_permissions=True,
		):
			if any(r["propertyId"] == row.property for r in reviews):
				continue
			reviews.append(
				{
					"propertyId": row.property,
					"propertyRevision": cint(row.property_revision),
					"status": REVIEW_TO_DTO.get(row.status, "pending-review"),
					"note": row.notes or "",
					"actor": frappe.utils.get_fullname(row.reviewer) if row.reviewer else "System",
					"at": iso(row.modified),
				}
			)
		if role in ("owner", "manager", "landlord", "broker", "super-admin"):
			for row in frappe.get_all(
				"Aqar Audit Event",
				filters={"organization": active},
				fields=["name", "organization", "actor", "role", "action", "target_name", "revision", "creation", "outcome", "note"],
				order_by="creation desc",
				limit_page_length=300,
				ignore_permissions=True,
			):
				audit.append(
					{
						"id": row.name,
						"organizationId": row.organization,
						"actor": frappe.utils.get_fullname(row.actor) if row.actor else "System",
						"role": row.role if row.role in ("owner", "manager", "agent", "landlord", "broker", "super-admin") else "super-admin",
						"action": row.action,
						"target": row.target_name or "",
						"revision": row.revision,
						"at": iso(row.creation),
						"outcome": "denied-demo" if row.outcome == "denied" else "applied-demo",
						"note": row.note or "",
					}
				)

	plan_overrides = {plan_code(doc): plan_dto(doc) for doc in plan_docs()}

	settings = frappe.get_cached_doc("Aqar Platform Settings")
	return {
		"version": 1,
		"activeOrganizationId": active,
		"organizations": orgs,
		"members": members,
		"actor": role if role != "none" else ("super-admin" if is_platform_admin(user) else "agent"),
		"reviews": reviews,
		"audit": audit,
		"planOverrides": plan_overrides,
		"operational": {
			"maintenance": bool(settings.maintenance_mode),
			"reviewNoteRequired": bool(settings.review_note_required),
		},
	}


# --------------------------------------------------------------- property

RENTAL_TO_DTO = {"Monthly": "month", "Yearly": "year"}
RENTAL_FROM_DTO = {"month": "Monthly", "year": "Yearly"}
# Listing overview facts (DTO key -> Aqar Property Select field, allowed values). Optional; "" clears.
OVERVIEW = {
	"parking": ("parking", ("None", "Street", "Shared", "Dedicated covered", "Dedicated open")),
	"contractTerm": ("contract_term", ("Monthly", "6 months", "Annual", "Flexible")),
	"acType": ("ac_type", ("Central", "Split", "Window", "None")),
	"kitchen": ("kitchen", ("Open", "Closed")),
	"commission": ("commission", ("None", "Half month", "One month", "2%", "Other")),
	"utilities": ("utilities", ("Included", "Not included", "Capped")),
	"buildingType": ("building_type", ("Apartment building", "Tower", "Compound", "Villa", "Standalone")),
}


def media_url(row) -> str | None:
	url = row.watermarked_url or row.image
	return url or None


def property_dto(doc, *, history: bool = True, publications: bool = True) -> dict:
	if isinstance(doc, str):
		doc = frappe.get_doc("Aqar Property", doc)
	facts = {
		"titleEn": doc.title_en or "",
		"titleAr": doc.title_ar or "",
		"descriptionEn": strip_html(doc.description_en),
		"descriptionAr": strip_html(doc.description_ar),
		"propertyType": doc.property_type or "Apartment",
		"purpose": "sale" if doc.purpose == "Sale" else "rent",
		"priceQar": flt(doc.price),
		"depositQar": flt(doc.deposit),
		"cheques": cint(doc.cheques) or 1,
		"areaSqm": flt(doc.area_sqm),
		"beds": cint(doc.bedrooms),
		"baths": cint(doc.bathrooms),
		"city": doc.city or "",
		"district": doc.district or "",
		"latitude": str(doc.latitude or ""),
		"longitude": str(doc.longitude or ""),
		"permit": doc.moj_permit_number or "",
		"permitExpiry": str(doc.moj_permit_expiry or ""),
		"ownerApproved": bool(doc.owner_approved),
		"amenities": [row.amenity_name for row in doc.amenities or [] if row.amenity_name],
		"rentalFrequency": RENTAL_TO_DTO.get(doc.rental_period, "month"),
		"furnishing": doc.furnishing or "Unspecified",
		**{key: doc.get(field) or "" for key, (field, _values) in OVERVIEW.items()},
	}
	media = []
	for i, row in enumerate(sorted(doc.media or [], key=lambda r: cint(r.sort_order))):
		media.append(
			{
				"id": row.media_id or row.name,
				"name": row.label or (row.image or "").rsplit("/", 1)[-1] or "Media",
				"room": row.room or "Other",
				"order": i,
				"kind": row.kind or "image",
				"availability": row.availability or ("uploaded" if row.image else "metadata-only"),
				"sampleKey": row.sample_key or None,
				"url": media_url(row),
				"processing": row.processing_status or "pending",
			}
		)
	dto = {
		"id": doc.name,
		"organizationId": doc.organization,
		"revision": cint(doc.revision) or 1,
		"status": doc.lifecycle or "draft",
		"marketStatus": doc.status,
		"createdAt": iso(doc.creation),
		"updatedAt": iso(doc.modified),
		"facts": facts,
		"source": {
			"kind": doc.source_kind or "manual",
			"notes": doc.source_notes or "",
			"factsReviewed": bool(doc.facts_reviewed),
			"copyReviewed": bool(doc.copy_reviewed),
			"readyToPublish": bool(doc.get("ready_to_publish")),
			"reviewedAt": iso(doc.reviewed_at),
		},
		"proposal": {
			"descriptionEn": doc.proposal_description_en or "",
			"descriptionAr": doc.proposal_description_ar or "",
		},
		"media": media,
		"watermark": bool(doc.watermark),
		"studioStage": min(max(cint(doc.studio_stage), 0), 5),
		"history": [],
		"publications": [],
		"assignedAgent": doc.assigned_agent,
	}
	if history:
		dto["history"] = [
			{"revision": cint(r.revision), "at": iso(r.creation), "action": r.action or ""}
			for r in frappe.get_all(
				"Aqar Property Revision",
				filters={"property": doc.name},
				fields=["revision", "creation", "action"],
				order_by="revision asc",
				limit_page_length=200,
				ignore_permissions=True,
			)
		] or [{"revision": dto["revision"], "at": dto["createdAt"], "action": "Draft created"}]
	if publications:
		dto["publications"] = [
			{
				"jobId": j.name,
				"destination": j.destination,
				"propertyRevision": cint(j.property_revision),
				"externalReference": None,
				"serverStatus": j.status,
			}
			for j in frappe.get_all(
				"Aqar Publishing Job",
				filters={"property": doc.name},
				fields=["name", "destination", "property_revision", "status"],
				order_by="creation asc",
				ignore_permissions=True,
			)
		]
	return dto


# ----------------------------------------------------------------- jobs

JOB_STATUS_TO_DTO = {
	"queued": "queued-demo",
	"in-feed": "queued-demo",
	"accepted": "queued-demo",
	"retry-wait": "queued-demo",
	"blocked": "blocked-demo",
	"pending_verification": "blocked-demo",
	"cancelled": "cancelled-demo",
	"withdrawn": "cancelled-demo",
	"rejected": "cancelled-demo",
}


def job_dto(job) -> dict:
	if isinstance(job, str):
		job = frappe.get_doc("Aqar Publishing Job", job)
	attempts = [
		{
			"at": iso(a.at),
			"action": a.action if a.action in ("simulate", "retry", "cancel") else "simulate",
			"serverAction": a.action,
			"propertyRevision": cint(a.property_revision),
			"mappingVersion": a.mapping_version or job.mapping_version,
			"status": JOB_STATUS_TO_DTO.get(a.status, "queued-demo"),
			"serverStatus": a.status,
			"missing": loads(a.missing, []),
			"message": a.message or "",
		}
		for a in job.attempts or []
	]
	return {
		"id": job.name,
		"listingId": job.property,
		"organizationId": job.organization,
		"propertyRevision": cint(job.property_revision),
		"destination": job.destination,
		"status": JOB_STATUS_TO_DTO.get(job.status, "queued-demo"),
		"serverStatus": job.status,
		"missing": loads(job.missing, []),
		"at": iso(job.modified),
		"mappingVersion": job.mapping_version,
		"externalReference": job.external_reference,
		"firstFetchedAt": iso(job.first_fetched_at),
		"acknowledgedAt": iso(job.acknowledged_at),
		"attempts": attempts,
	}


# ------------------------------------------------------------------ leads

SOURCE_TO_DTO = {
	"Property Finder": "Property Finder",
	"Qatar Living": "Qatar Living",
	"Meta Ads": "Meta Lead Ads",
	"Direct Website": "Website",
	"WhatsApp": "WhatsApp",
	"Manual": "Website",
}
SOURCE_FROM_DTO = {
	"Property Finder": "Property Finder",
	"Qatar Living": "Qatar Living",
	"Meta Lead Ads": "Meta Ads",
	"Website": "Direct Website",
	"WhatsApp": "WhatsApp",
}


def project_label(name: str | None) -> dict | None:
	row = name and frappe.db.get_value("Aqar Project", name, ["name", "name_en", "name_ar"], as_dict=True)
	return {"id": row.name, "en": row.name_en, "ar": row.name_ar or row.name_en} if row else None


def lead_dto(lead, aliases: dict[str, str]) -> dict:
	if isinstance(lead, str):
		lead = frappe.get_doc("CRM Lead", lead)
	source = SOURCE_TO_DTO.get(lead.get("custom_source_portal") or "Direct Website", "Website")
	alias = lambda user: aliases.get(user) if user else None  # noqa: E731
	created = iso(lead.creation)
	history = loads(lead.get("custom_attribution"), [])
	if not history:
		history = [
			{
				"id": f"ATTR-{lead.name}",
				"at": iso(lead.get("custom_source_at")) or created,
				"source": source,
				"sourceEventId": lead.get("custom_external_lead_id") or lead.name,
				"campaign": lead.get("custom_campaign"),
			}
		]
	assignments = [
		{"id": r.name, "at": iso(r.creation), "from": alias(r.from_user), "to": alias(r.to_user), "reason": r.reason or ""}
		for r in frappe.get_all(
			"Aqar Lead Assignment",
			filters={"lead": lead.name},
			fields=["name", "creation", "from_user", "to_user", "reason"],
			order_by="creation asc",
			ignore_permissions=True,
		)
	]
	messages = [
		{
			"id": m.name,
			"at": iso(m.creation),
			"direction": m.direction or "inbound",
			"status": "received-local" if m.direction == "inbound" else "saved-local",
			"serverStatus": m.status,
			"text": m.text or "",
		}
		for m in frappe.get_all(
			"Aqar Lead Message",
			filters={"lead": lead.name},
			fields=["name", "creation", "direction", "status", "text"],
			order_by="creation asc",
			ignore_permissions=True,
		)
	]
	notes = [
		{"id": n.name, "at": iso(n.creation), "text": strip_html(n.content) or n.title or ""}
		for n in frappe.get_all(
			"FCRM Note",
			filters={"reference_doctype": "CRM Lead", "reference_docname": lead.name},
			fields=["name", "creation", "title", "content"],
			order_by="creation asc",
			ignore_permissions=True,
		)
	]
	viewings = [
		{
			"id": v.name,
			"date": str(getdate(v.viewing_date)),
			"time": str(v.viewing_time)[:5] if v.viewing_time else "",
			"agent": alias(v.agent) or "",
			"status": v.status,
			"at": iso(v.modified),
		}
		for v in frappe.get_all(
			"Aqar Viewing",
			filters={"lead": lead.name},
			fields=["name", "viewing_date", "viewing_time", "agent", "status", "modified"],
			order_by="creation asc",
			ignore_permissions=True,
		)
	]
	activity = [
		{"id": c.name, "at": iso(c.creation), "text": strip_html(c.content)}
		for c in frappe.get_all(
			"Comment",
			filters={"reference_doctype": "CRM Lead", "reference_name": lead.name, "comment_type": "Info"},
			fields=["name", "creation", "content"],
			order_by="creation asc",
			limit_page_length=200,
			ignore_permissions=True,
		)
	]
	preferred = lead.get("custom_preferred_channel")
	return {
		"id": lead.name,
		"organizationId": lead.get("custom_organization"),
		"propertyId": lead.get("custom_property") or "",
		"project": project_label(lead.get("custom_project")),
		"source": source,
		"sourceEventId": lead.get("custom_external_lead_id") or lead.name,
		"sourceAt": iso(lead.get("custom_source_at")) or created,
		"receivedAt": created,
		"destination": lead.get("custom_destination") or None,
		"campaign": lead.get("custom_campaign") or None,
		"attribution": {"model": "first-touch", "history": history},
		"identity": {"alias": lead.lead_name or lead.first_name or lead.name, "email": lead.email or "", "mobile": lead.mobile_no or lead.phone or ""},
		"consent": {
			"at": iso(lead.get("custom_consent_at")) or created,
			"replyAllowed": bool(lead.get("custom_reply_allowed")),
			"preferred": preferred if preferred in SOURCE_FROM_DTO else source,
		},
		"stage": lead.get("custom_stage") or "New",
		"priority": lead.get("custom_priority") or "Normal",
		"qualification": lead.get("custom_qualification") or "Unreviewed",
		"qualificationNote": lead.get("custom_qualification_note") or "",
		"assignee": alias(lead.lead_owner),
		"assignments": assignments,
		"conversation": {"id": f"CONV-{lead.name}", "messages": messages},
		"notes": notes,
		"viewings": viewings,
		"activity": activity,
	}


def crm_repository(organization: str, limit: int = 500) -> dict:
	aliases = member_aliases(organization)
	leads = [
		lead_dto(frappe.get_doc("CRM Lead", name), aliases)
		for name in frappe.get_all(
			"CRM Lead",
			filters={"custom_organization": organization},
			pluck="name",
			order_by="creation desc",
			limit_page_length=limit,
			ignore_permissions=True,
		)
	]
	receipts = [
		{
			"id": r.name,
			"attemptId": r.name,
			"at": iso(r.creation),
			"source": SOURCE_TO_DTO.get(r.source, r.source) if r.source else None,
			"eventId": r.external_event_id,
			"status": r.status,
			"leadId": r.lead,
			"detail": r.detail or "",
		}
		for r in frappe.get_all(
			"Aqar Lead Event Receipt",
			filters={"organization": organization},
			fields=["name", "creation", "source", "external_event_id", "status", "lead", "detail"],
			order_by="creation desc",
			limit_page_length=300,
			ignore_permissions=True,
		)
	]
	routing = routing_doc(organization)
	unavailable = [aliases.get(u, u) for u in loads(routing.unavailable_agents, [])]
	spend = [
		{"id": s.name, "source": s.source, "date": str(getdate(s.cost_date)), "qar": flt(s.amount_qar)}
		for s in frappe.get_all(
			"Aqar Channel Cost",
			filters={"organization": organization, "campaign": ("is", "not set")},
			fields=["name", "source", "cost_date", "amount_qar"],
			order_by="cost_date asc",
			ignore_permissions=True,
		)
	]
	return {
		"version": 1,
		"leads": leads,
		"receipts": receipts,
		"cursor": cint(routing.cursor),
		"unavailableAgents": unavailable,
		"spend": spend,
	}


def routing_doc(organization: str):
	name = frappe.db.exists("Aqar Lead Routing", organization)
	if name:
		return frappe.get_doc("Aqar Lead Routing", name)
	doc = frappe.get_doc({"doctype": "Aqar Lead Routing", "organization": organization, "method": "round-robin", "cursor": 0})
	doc.insert(ignore_permissions=True)
	return doc


def routing_dto(organization: str) -> dict:
	aliases = member_aliases(organization)
	routing = routing_doc(organization)
	active = frappe.get_all(
		"Aqar Membership",
		filters={"organization": organization, "status": "Active", "available": 1},
		pluck="user",
		order_by="creation asc",
		ignore_permissions=True,
	)
	return {
		"assignMethod": routing.method or "round-robin",
		"activeAgents": [aliases.get(u, u) for u in active if u],
		"fallbackAgent": aliases.get(routing.fallback_agent, "") if routing.fallback_agent else "",
	}


# --------------------------------------------------------------- campaigns


def campaign_dto(doc) -> dict:
	if isinstance(doc, str):
		doc = frappe.get_doc("Aqar Campaign", doc)
	data = loads(doc.data, {})
	data.update(
		{
			"version": 1,
			"id": doc.name,
			"organizationId": doc.organization,
			"revision": cint(doc.revision) or 1,
			"propertyRevision": cint(doc.property_revision),
			"status": doc.status or "draft",
			"approvedBudget": flt(doc.approved_budget) if doc.approved_budget else None,
			"createdAt": data.get("createdAt") or iso(doc.creation),
			"updatedAt": iso(doc.modified),
		}
	)
	data.setdefault("policy", None)
	data.setdefault("advertiser", None)
	data.setdefault("admin", None)
	data.setdefault("history", [])
	data.setdefault("proposals", [])
	data["spend"] = [
		{"id": s.name, "date": str(getdate(s.cost_date)), "qar": flt(s.amount_qar)}
		for s in frappe.get_all(
			"Aqar Channel Cost",
			filters={"campaign": doc.name},
			fields=["name", "cost_date", "amount_qar"],
			order_by="cost_date asc",
			ignore_permissions=True,
		)
	]
	return data


def prepared_connectors(organization: str) -> list[str]:
	return sorted(
		{
			TYPE_TO_ID[t]
			for t in frappe.get_all(
				"Aqar Connector Config",
				filters={"organization": organization, "is_active": 1},
				pluck="connector_type",
				ignore_permissions=True,
			)
			if t in TYPE_TO_ID
		}
	)
