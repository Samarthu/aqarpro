# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Unified lead CRM on Frappe CRM Leads (GEM-13…16, GEM-24).

- Intake: dedupe per (organization, source, external event id) via a unique receipt
  key, plus the phone+property 24h heuristic.
- Routing: round-robin over active+available members under a row lock on the
  organization's Aqar Lead Routing record, so duplicates never advance the cursor.
- Replies: consent-gated; sent through WhatsApp when an approved connector exists,
  otherwise saved as an outbound note.
"""

from __future__ import annotations

import hashlib
import json
import re
from zoneinfo import ZoneInfo

import frappe
from frappe import _
from frappe.utils import add_to_date, cint, flt, get_datetime, get_system_timezone, getdate, now_datetime, validate_email_address

from aqarpro.serializers import (
	SOURCE_FROM_DTO,
	SOURCE_TO_DTO,
	crm_repository,
	lead_dto,
	loads,
	member_aliases,
	routing_doc,
	routing_dto,
	user_for_alias,
)
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command, org_read

STAGES = ("New", "Contacted", "Qualified", "Viewing", "Won", "Lost")
CRM_STATUS = {"New": "New", "Contacted": "Contacted", "Qualified": "Qualified", "Lost": "Unqualified", "Won": "Converted"}
DESTINATION = {"Property Finder": "property-finder", "Qatar Living": "qatar-living", "Meta Ads": "meta-catalog"}


def _info(lead_name: str, text: str):
	frappe.get_doc(
		{"doctype": "Comment", "comment_type": "Info", "reference_doctype": "CRM Lead", "reference_name": lead_name, "content": text[:1000]}
	).insert(ignore_permissions=True)


# ---------------------------------------------------------------- routing


def eligible_agents(organization: str, routing) -> list[str]:
	unavailable = set(loads(routing.unavailable_agents, []))
	return [
		u
		for u in frappe.get_all(
			"Aqar Membership",
			filters={"organization": organization, "status": "Active", "available": 1, "user": ("is", "set")},
			pluck="user",
			order_by="creation asc",
			ignore_permissions=True,
		)
		if u not in unavailable
	]


def decide_assignment(organization: str) -> tuple[str | None, str]:
	"""Lock routing, pick the next agent and advance the cursor atomically."""
	routing_doc(organization)
	row = frappe.db.sql("select name, method, `cursor`, fallback_agent from `tabAqar Lead Routing` where organization=%s for update", organization, as_dict=True)[0]
	routing = frappe.get_doc("Aqar Lead Routing", row.name)
	if routing.method == "manual":
		return None, "Manual policy · awaiting human assignment"
	pool = eligible_agents(organization, routing)
	if pool:
		agent = pool[cint(row.cursor) % len(pool)]
		frappe.db.set_value("Aqar Lead Routing", row.name, "cursor", cint(row.cursor) + 1, update_modified=False)
		return agent, "Round-robin · active and available"
	fallback = routing.fallback_agent
	if fallback and frappe.db.exists("Aqar Membership", {"organization": organization, "user": fallback, "status": "Active"}):
		return fallback, "Fallback · no eligible rotating agents"
	return None, "Backlog · no eligible or available fallback agent"


def _record_assignment(organization, lead_name, from_user, to_user, reason):
	frappe.get_doc({"doctype": "Aqar Lead Assignment", "organization": organization, "lead": lead_name, "from_user": from_user, "to_user": to_user, "reason": reason[:140]}).insert(ignore_permissions=True)


# ----------------------------------------------------------------- intake


def _site_time(value):
	"""Providers send a zone with their times; the database keeps the site's own time without one."""
	value = get_datetime(value)
	return value.astimezone(ZoneInfo(get_system_timezone())).replace(tzinfo=None) if value.tzinfo else value


def _scope_key(organization, source, event_id):
	return hashlib.sha256(f"{organization}|{source}|{event_id}".encode()).hexdigest()


def intake_lead(
	organization: str,
	*,
	source: str,
	external_event_id: str | None,
	name: str,
	email: str | None = None,
	phone: str | None = None,
	property_name: str | None = None,
	project_name: str | None = None,
	campaign: str | None = None,
	reply_allowed: bool = False,
	message: str | None = None,
	source_at=None,
) -> str:
	"""Create (or deduplicate) a CRM Lead for an organization. `source` is a CRM portal value."""
	if property_name and frappe.db.get_value("Aqar Property", property_name, "organization") != organization:
		errors.validation(_("Unknown property in this organization."))
	if property_name:
		# A unit belongs to its own project, whatever the sender says.
		project_name = frappe.db.get_value("Aqar Property", property_name, "project")
	elif project_name and frappe.db.get_value("Aqar Project", project_name, "organization") != organization:
		errors.validation(_("Unknown project in this organization."))
	if campaign and frappe.db.get_value("Aqar Campaign", campaign, "organization") != organization:
		campaign = None
	event_id = (external_event_id or "").strip()[:140] or None
	key = _scope_key(organization, source, event_id) if event_id else None
	if key:
		existing = frappe.db.get_value("Aqar Lead Event Receipt", {"scope_key": key}, ["lead"], as_dict=True)
		if existing:
			frappe.get_doc({"doctype": "Aqar Lead Event Receipt", "organization": organization, "source": source, "external_event_id": event_id,
				"status": "duplicate", "lead": existing.lead, "detail": "Replay ignored; first-touch attribution preserved."}).insert(ignore_permissions=True)
			return existing.lead
	if phone and (property_name or project_name):
		since = add_to_date(now_datetime(), hours=-24)
		dup = frappe.db.get_value("CRM Lead", {"custom_organization": organization, "mobile_no": phone, "custom_property": property_name or ("is", "not set"),
			**({} if property_name else {"custom_project": project_name}), "creation": (">", since)})
		if dup:
			if key:
				frappe.get_doc({"doctype": "Aqar Lead Event Receipt", "organization": organization, "scope_key": key, "source": source,
					"external_event_id": event_id, "status": "duplicate", "lead": dup, "detail": "Same phone and property within 24h."}).insert(ignore_permissions=True)
			return dup

	agent, reason = decide_assignment(organization)
	routing = frappe.db.get_value("Aqar Lead Routing", {"organization": organization}, ["first_response_minutes"], as_dict=True)
	sla_minutes = cint(routing.first_response_minutes if routing else 60) or 60
	lead = frappe.new_doc("CRM Lead")
	lead.first_name = (name or "Enquiry")[:140]
	lead.lead_name = lead.first_name
	lead.email = email
	lead.mobile_no = phone
	lead.status = "New"
	lead.lead_owner = agent
	lead.custom_organization = organization
	lead.custom_property = property_name
	lead.custom_project = project_name
	lead.custom_source_portal = source
	lead.custom_external_lead_id = event_id
	lead.custom_campaign = campaign
	lead.custom_stage = "New"
	lead.custom_priority = "Normal"
	lead.custom_qualification = "Unreviewed"
	lead.custom_reply_allowed = 1 if reply_allowed else 0
	if reply_allowed:
		lead.custom_consent_at = now_datetime()
	lead.custom_preferred_channel = SOURCE_TO_DTO.get(source, "Website")
	lead.custom_source_at = _site_time(source_at) if source_at else now_datetime()
	lead.custom_destination = DESTINATION.get(source)
	lead.custom_first_response_due = add_to_date(now_datetime(), minutes=sla_minutes)
	lead.insert(ignore_permissions=True)
	if key:
		frappe.get_doc({"doctype": "Aqar Lead Event Receipt", "organization": organization, "scope_key": key, "source": source,
			"external_event_id": event_id, "status": "accepted", "lead": lead.name, "detail": "Lead created."}).insert(ignore_permissions=True)
	_record_assignment(organization, lead.name, None, agent, reason)
	if message:
		frappe.get_doc({"doctype": "Aqar Lead Message", "organization": organization, "lead": lead.name, "direction": "inbound",
			"channel": source, "status": "received", "text": message[:2000]}).insert(ignore_permissions=True)
	_info(lead.name, f"Accepted {source} enquiry; first-touch attribution preserved.")
	frappe.enqueue("aqarpro.integrations.analytics.track_generate_lead", queue="short", lead_name=lead.name, enqueue_after_commit=True)
	return lead.name


def _parse_manual_payload(organization: str, raw: str) -> dict:
	if not isinstance(raw, str) or len(raw) > 16000:
		errors.validation(_("Payload is too large."))
	try:
		v = json.loads(raw)
	except ValueError:
		errors.validation(_("Payload must be JSON."))
	if not isinstance(v, dict):
		errors.validation(_("Payload must be a JSON object."))
	prop = next((v[k] for k in v if ("property" in k or k == "listing_reference") and isinstance(v[k], str)), None)
	event = next((v[k] for k in v if k.endswith(("event_id", "lead_id", "leadgen_id", "enquiry_id", "message_id")) and isinstance(v[k], str)), None)
	source_at = next((v[k] for k in ("submitted_at", "created_at", "event_time", "created_time", "message_time") if isinstance(v.get(k), str)), None)
	if source_at:
		try:
			source_at = _site_time(source_at)
		except Exception:
			source_at = None
	email = v.get("email")
	if email:
		email = validate_email_address(email, throw=True)
	phone = v.get("phone")
	if phone and not re.match(r"^\+?[0-9 ()-]{6,20}$", str(phone)):
		errors.validation(_("Enter a valid phone number."))
	return {
		"name": str(v.get("name") or v.get("demo_identity") or "Enquiry")[:140],
		"email": email,
		"phone": phone,
		"property_name": prop,
		"external_event_id": event,
		"reply_allowed": bool(v.get("reply_opt_in")),
		"message": v.get("message"),
		"campaign": v.get("campaign_reference"),
		"source_at": source_at,
	}


# --------------------------------------------------------------- commands


def _lead(organization: str, lead_id: str):
	lead = frappe.get_doc("CRM Lead", lead_id)
	if lead.get("custom_organization") != organization:
		errors.forbidden(_("Lead is not in this organization."))
	return lead


def _perm_for(kwargs) -> str:
	cmd = kwargs.get("command")
	cmd = frappe.parse_json(cmd) if isinstance(cmd, str) else cmd or {}
	t = cmd.get("type")
	return "lead.assign" if t in ("assign", "availability") else ("billing" if t == "spend" else "lead.work")


@frappe.whitelist(methods=["POST"])
@org_command("lead.work")
def command(organization: str, command: str | dict):
	"""Single CRM command boundary (mirrors CrmCommand in lead-crm.ts)."""
	from aqarpro.utils.rbac import can, is_platform_admin

	ctx = current()
	cmd = frappe.parse_json(command) if isinstance(command, str) else command
	if not isinstance(cmd, dict):
		errors.validation(_("Invalid CRM command."))
	needed = _perm_for({"command": cmd})
	if not (can(ctx.role, needed) or is_platform_admin(ctx.user)):
		errors.forbidden(_("Your role cannot perform {0}.").format(needed))
	t = cmd.get("type")
	lead_id = cmd.get("leadId")
	aliases = member_aliases(organization)

	if t == "intake":
		if not cmd.get("acknowledged"):
			errors.validation(_("Confirm consent and source before recording the enquiry."))
		source = SOURCE_FROM_DTO.get(cmd.get("source"))
		if not source:
			errors.validation(_("Unknown lead source."))
		data = _parse_manual_payload(organization, cmd.get("payload") or "")
		lead_id = intake_lead(organization, source=source, **data)
	elif t == "assign":
		lead = _lead(organization, lead_id)
		agent = cmd.get("agent")
		user = user_for_alias(organization, agent) if agent else None
		if agent and (not user or not frappe.db.exists("Aqar Membership", {"organization": organization, "user": user, "status": "Active"})):
			errors.validation(_("Choose an active member."))
		previous = lead.lead_owner
		lead.lead_owner = user
		lead.save(ignore_permissions=True)
		_record_assignment(organization, lead.name, previous, user, "Manual handover" if user else "Returned to backlog")
	elif t == "stage":
		lead = _lead(organization, lead_id)
		stage = cmd.get("stage")
		if stage not in STAGES:
			errors.validation(_("Unknown stage."))
		lead.custom_stage = stage
		if stage in CRM_STATUS and frappe.db.exists("CRM Lead Status", CRM_STATUS[stage]):
			lead.status = CRM_STATUS[stage]
		lead.save(ignore_permissions=True)
		_info(lead.name, f"Stage changed to {stage}.")
	elif t == "qualify":
		lead = _lead(organization, lead_id)
		if cmd.get("qualification") not in ("Unreviewed", "Qualified", "Not qualified") or cmd.get("priority") not in ("Normal", "High"):
			errors.validation(_("Invalid qualification."))
		lead.custom_qualification = cmd["qualification"]
		lead.custom_priority = cmd["priority"]
		lead.custom_qualification_note = (cmd.get("text") or "")[:1000]
		lead.save(ignore_permissions=True)
		_info(lead.name, f"Qualification: {cmd['qualification']} ({cmd['priority']}).")
	elif t == "note":
		lead = _lead(organization, lead_id)
		text = (cmd.get("text") or "").strip()
		if not text or len(text) > 2000:
			errors.validation(_("Enter a note up to 2,000 characters."))
		frappe.get_doc({"doctype": "FCRM Note", "title": text[:60], "content": frappe.utils.escape_html(text), "reference_doctype": "CRM Lead", "reference_docname": lead.name}).insert(ignore_permissions=True)
	elif t == "reply":
		lead = _lead(organization, lead_id)
		text = (cmd.get("text") or "").strip()
		if not text or len(text) > 2000:
			errors.validation(_("Enter a reply up to 2,000 characters."))
		if not lead.get("custom_reply_allowed"):
			errors.validation(_("The enquirer has not consented to replies."))
		status = "saved"
		channel = "note"
		if lead.mobile_no and frappe.db.exists("Aqar Connector Config", {"organization": organization, "connector_type": "WhatsApp Business", "is_active": 1}):
			status, channel = "queued", "WhatsApp"
		msg = frappe.get_doc({"doctype": "Aqar Lead Message", "organization": organization, "lead": lead.name, "direction": "outbound", "channel": channel, "status": status, "text": text}).insert(ignore_permissions=True)
		if status == "queued":
			frappe.enqueue("aqarpro.integrations.whatsapp.send_lead_reply", queue="short", message_name=msg.name, enqueue_after_commit=True)
		if lead.custom_stage == "New":
			lead.custom_stage = "Contacted"
			lead.status = "Contacted"
			lead.save(ignore_permissions=True)
	elif t == "consent":
		lead = _lead(organization, lead_id)
		lead.custom_reply_allowed = 1 if cmd.get("allowed") else 0
		lead.custom_consent_at = now_datetime()
		lead.save(ignore_permissions=True)
		_info(lead.name, f"Reply consent {'recorded' if lead.custom_reply_allowed else 'withdrawn'}.")
	elif t == "view":
		lead = _lead(organization, lead_id)
		user = user_for_alias(organization, cmd.get("agent"))
		if not user:
			errors.validation(_("Choose an active member for the viewing."))
		d, tm = cmd.get("date"), cmd.get("time")
		try:
			getdate(d)
			if not re.match(r"^\d\d:\d\d$", tm or ""):
				raise ValueError
		except Exception:
			errors.validation(_("Choose a valid date and time."))
		frappe.db.sql("select name from `tabAqar Membership` where organization=%s and user=%s for update", (organization, user))
		clash = frappe.db.exists("Aqar Viewing", {"organization": organization, "agent": user, "viewing_date": d, "viewing_time": f"{tm}:00", "status": ("in", ("Requested", "Confirmed"))})
		if clash:
			errors.conflict(_("This agent already has a viewing at that time."))
		frappe.get_doc({"doctype": "Aqar Viewing", "organization": organization, "lead": lead.name, "property": lead.get("custom_property"), "agent": user,
			"viewing_date": d, "viewing_time": tm, "status": "Requested"}).insert(ignore_permissions=True)
		lead.custom_stage = "Viewing"
		lead.save(ignore_permissions=True)
	elif t == "view-status":
		_lead(organization, lead_id)
		viewing = frappe.get_doc("Aqar Viewing", cmd.get("viewingId"))
		if viewing.lead != lead_id or viewing.organization != organization:
			errors.forbidden(_("Viewing not found for this lead."))
		status = cmd.get("status")
		allowed = {"Requested": ("Confirmed", "Cancelled"), "Confirmed": ("Completed", "Cancelled")}
		if status not in allowed.get(viewing.status, ()):
			errors.validation(_("Invalid viewing transition."))
		viewing.status = status
		viewing.save(ignore_permissions=True)
	elif t == "availability":
		user = user_for_alias(organization, cmd.get("agent"))
		member = frappe.db.get_value("Aqar Membership", {"organization": organization, "user": user}, "name") if user else None
		if not member:
			errors.validation(_("Unknown member."))
		doc = frappe.get_doc("Aqar Membership", member)
		if doc.status != "Active" and cmd.get("available"):
			errors.validation(_("Only active members can take leads."))
		doc.available = 1 if cmd.get("available") else 0
		doc.revision = cint(doc.revision) + 1
		doc.save(ignore_permissions=True)
	elif t == "spend":
		source = cmd.get("source")
		if source not in SOURCE_FROM_DTO or not isinstance(cmd.get("qar"), (int, float)) or cmd["qar"] <= 0:
			errors.validation(_("Record a positive amount for a known source."))
		getdate(cmd.get("date"))
		frappe.get_doc({"doctype": "Aqar Channel Cost", "organization": organization, "source": source, "cost_date": cmd["date"], "amount_qar": flt(cmd["qar"])}).insert(ignore_permissions=True)
	else:
		errors.validation(_("Unknown CRM command."))

	ctx.audit(f"crm:{t}", "CRM Lead" if lead_id else None, lead_id or "workspace")
	return {"leadId": lead_id, "crm": crm_repository(organization), **routing_dto(organization)}


@frappe.whitelist(methods=["POST"])
@org_command("lead.assign")
def update_routing(organization: str, method: str, fallback_agent: str = "", active_agents: str | list | None = None):
	if method not in ("round-robin", "manual"):
		errors.validation(_("Unknown assignment method."))
	routing = routing_doc(organization)
	routing.method = method
	routing.fallback_agent = user_for_alias(organization, fallback_agent) if fallback_agent else None
	routing.save(ignore_permissions=True)
	if active_agents is not None:
		wanted = {user_for_alias(organization, a) for a in (frappe.parse_json(active_agents) if isinstance(active_agents, str) else active_agents)}
		for m in frappe.get_all("Aqar Membership", filters={"organization": organization, "status": "Active"}, fields=["name", "user", "available"]):
			target = 1 if m.user in wanted else 0
			if cint(m.available) != target:
				frappe.db.set_value("Aqar Membership", m.name, "available", target)
	return {"crm": crm_repository(organization), **routing_dto(organization)}


@frappe.whitelist()
@org_read
def get_crm(organization: str):
	return {"crm": crm_repository(organization), **routing_dto(organization)}


@frappe.whitelist()
@org_read
def get_channel_analytics(organization: str, date_from: str | None = None, date_to: str | None = None):
	filters = {"custom_organization": organization}
	if date_from and date_to:
		filters["creation"] = ("between", [date_from, f"{date_to} 23:59:59"])
	rows = frappe.get_all("CRM Lead", filters=filters, fields=["custom_source_portal as source", "custom_stage as stage", "custom_qualification as q", "custom_property as property"])
	by_source: dict[str, dict] = {}
	for r in rows:
		key = SOURCE_TO_DTO.get(r.source or "Direct Website", "Website")
		b = by_source.setdefault(key, {"source": key, "total": 0, "qualified": 0, "won": 0, "spend": 0.0})
		b["total"] += 1
		b["qualified"] += 1 if r.q == "Qualified" else 0
		b["won"] += 1 if r.stage == "Won" else 0
	cost_filters = {"organization": organization}
	if date_from and date_to:
		cost_filters["cost_date"] = ("between", [date_from, date_to])
	for c in frappe.get_all("Aqar Channel Cost", filters=cost_filters, fields=["source", "amount_qar"]):
		key = c.source if c.source in SOURCE_FROM_DTO else SOURCE_TO_DTO.get(c.source, "Website")
		by_source.setdefault(key, {"source": key, "total": 0, "qualified": 0, "won": 0, "spend": 0.0})["spend"] += flt(c.amount_qar)
	for b in by_source.values():
		b["cpql"] = round(b["spend"] / b["qualified"], 2) if b["qualified"] and b["spend"] else None
	return list(by_source.values())


@frappe.whitelist()
def get_lead(name: str):
	lead = frappe.get_doc("CRM Lead", name)
	from aqarpro.utils.tenant import assert_org_access

	assert_org_access(lead.get("custom_organization"))
	return lead_dto(lead, member_aliases(lead.custom_organization))
