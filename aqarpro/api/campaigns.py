# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Marketing campaigns with ordered, revision-bound approvals (GEM-10, GEM-11, GEM-21).

Server port of applyCampaignCommand (maxpro/apps/web/src/lib/campaign-engine.ts).
The acting campaign role is *derived from the authenticated membership*; a role
claimed by the client only selects which action is requested:

  editor           → campaign.edit
  policy-reviewer  → campaign.approve
  advertiser       → campaign.approve and business owner (owner / landlord / broker)
  admin            → AqarPro platform administrator

No ad platform is called: `simulate` marks an approved campaign as handed off; real
spend is recorded explicitly as Aqar Channel Cost rows.
"""

from __future__ import annotations

import copy
import json
import re
import uuid
from datetime import date

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from aqarpro.ai import gateway
from aqarpro.connectors.catalog import TYPE_TO_ID
from aqarpro.serializers import campaign_dto, iso
from aqarpro.utils import errors
from aqarpro.utils.command import current, lock_row, org_command, org_read
from aqarpro.utils.quotas import allowed_connector_ids, get_plan_for_org, plan_code
from aqarpro.utils.rbac import can, is_platform_admin
from aqarpro.utils.verification import is_verified
from aqarpro.utils.verification import message as verification_message

BUDGET_CAPS = {
	"starter": 500,
	"agency-starter": 2500,
	"agency-professional": 10000,
	"agency": 25000,
	"enterprise": 50000,
	"freelancer-starter": 500,
	"pro": 5000,
	"freelancer-premium": 10000,
}
OBJECTIVES = ("enquiries", "awareness", "conversations")
GOALS = ("enquiry", "qualified-lead", "viewing-request")
TARGETING = ("broad-housing", "age-exclusion", "sensitive-interests")
KINDS = ("copy", "headline", "features", "objective", "creative", "budget", "summary")
APPROVING = ("review-policy", "approve-advertiser", "approve-admin", "simulate", "reject")
CHANNEL_SOURCE = {"meta-catalog": "Meta Ads", "google-ads": "Direct Website"}


def _now():
	return iso(now_datetime())


def _amount_ok(v) -> bool:
	return isinstance(v, (int, float)) and v >= 0 and v <= 10_000_000 and round(v * 100) == v * 100


def _date_ok(v) -> bool:
	try:
		return isinstance(v, str) and bool(re.match(r"^\d{4}-\d\d-\d\d$", v)) and bool(date.fromisoformat(v))
	except ValueError:
		return False


def _property(name):
	return frappe.get_doc("Aqar Property", name) if name and frappe.db.exists("Aqar Property", name) else None


def input_errors(i: dict, p, organization: str) -> list[str]:
	if not isinstance(i, dict) or not isinstance(i.get("assetIds"), list) or not isinstance(i.get("checklist"), dict):
		return ["Malformed campaign input."]
	out = []
	if not p or p.organization != organization:
		out.append("Unknown canonical property in this organization.")
	if i.get("objective") not in OBJECTIVES or i.get("channel") not in ("meta-catalog", "google-ads") or i.get("conversionGoal") not in GOALS or i.get("targeting") not in TARGETING:
		out.append("Unsupported campaign configuration.")
	if not all(isinstance(i.get(k), str) and len(i[k]) <= 4000 and not re.search(r"data:|blob:", i[k], re.I) for k in ("headlineEn", "headlineAr", "copyEn", "copyAr")):
		out.append("Copy must be text up to 4,000 characters.")
	if not _amount_ok(i.get("mediaBudget")) or not _amount_ok(i.get("serviceFee")):
		out.append("Use nonnegative QAR amounts with at most two decimal places.")
	if not _date_ok(i.get("startDate")) or not _date_ok(i.get("endDate")) or i["endDate"] < i["startDate"] or (date.fromisoformat(i["endDate"]) - date.fromisoformat(i["startDate"])).days > 89:
		out.append("Choose valid dates with a duration of 1–90 days.")
	media_ids = {r.media_id or r.name for r in (p.media if p else [])}
	ids = i.get("assetIds") or []
	if len(ids) > 60 or len(set(ids)) != len(ids) or any(x not in media_ids for x in ids):
		out.append("Creative assets must reference this canonical property.")
	if not isinstance(i.get("adminRequired"), bool) or not all(isinstance(i["checklist"].get(k), bool) for k in ("housing", "factual", "rights", "providerLimitations")):
		out.append("Review configuration is invalid.")
	return out


def clean_input(i: dict) -> dict:
	keys = ("propertyId", "objective", "channel", "headlineEn", "headlineAr", "copyEn", "copyAr", "startDate", "endDate", "mediaBudget", "serviceFee", "targeting", "conversionGoal", "adminRequired")
	out = {k: i.get(k) for k in keys}
	out["assetIds"] = list(i.get("assetIds") or [])
	out["checklist"] = {k: bool(i["checklist"].get(k)) for k in ("housing", "factual", "rights", "providerLimitations")}
	return out


def _numbers(text: str) -> list[float]:
	text = text.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩٬٫", "0123456789,."))
	out = []
	for m in re.findall(r"[0-9]+(?:[,.][0-9]+)*", text):
		try:
			out.append(float(re.sub(r",(?=\d{3}(?:\D|$))", "", m)))
		except ValueError:
			pass
	return out


def blockers(c: dict, p, organization: str, code: str) -> list[str]:
	i = c["input"]
	out = input_errors(i, p, organization)
	if not p or p.organization != organization:
		return out
	if cint(c.get("propertyRevision")) != cint(p.revision):
		out.append("Property revision changed. Save a refreshed draft.")
	if p.lifecycle == "archived":
		out.append("Archived property cannot be marketed.")
	if not is_verified(organization):
		out.append(verification_message())
	if not p.facts_reviewed or not p.copy_reviewed or p.lifecycle != "reviewed":
		out.append("Mark the property ready to publish first.")
	if not (p.moj_permit_number or "").strip() or not p.owner_approved:
		out.append("Add the permit number and confirm the owner authorized the advert.")
	if not (p.title_en or "").strip() or flt(p.price) <= 0 or flt(p.area_sqm) <= 0 or not p.city or not p.district:
		out.append("Add the property title, price, area, city and district.")
	if not all((i.get(k) or "").strip() for k in ("headlineEn", "copyEn")):
		out.append("Write the ad headline and text (English; Arabic is optional).")
	usable = {r.media_id or r.name for r in p.media or [] if r.kind == "image" and r.availability == "uploaded" and r.image}
	if not i["assetIds"] or any(x not in usable for x in i["assetIds"]):
		out.append("Choose at least one uploaded photo for the ad.")
	facts = [flt(p.price), flt(p.area_sqm), cint(p.bedrooms), cint(p.bathrooms), flt(p.deposit), cint(p.cheques)]
	if any(n not in facts for n in _numbers(" ".join([i["copyEn"], i["copyAr"]]))):
		out.append("Advertisement contains numeric claims not found in canonical price, area, bedrooms, bathrooms or payment facts. Review the copy.")
	if i["targeting"] != "broad-housing":
		out.append("Unsupported targeting. Remove age exclusions and sensitive-interest targeting.")
	if flt(i["mediaBudget"]) <= 0:
		out.append("Media budget must be greater than zero.")
	if flt(i["mediaBudget"]) + flt(i["serviceFee"]) > BUDGET_CAPS[code]:
		out.append(f"Proposed total exceeds the {code} plan cap of QAR {BUDGET_CAPS[code]}.")
	if i["channel"] == "meta-catalog" and "meta-catalog" not in allowed_connector_ids(get_plan_for_org(organization)):
		out.append("Meta ads need a bigger plan.")
	if not all(i["checklist"].get(key) for key in ("housing", "factual", "rights", "providerLimitations")):
		out.append("Confirm the ad is accurate and you have the rights to its photos.")
	return list(dict.fromkeys(out))


def _event(c: dict, action: str, role: str) -> dict:
	c["updatedAt"] = _now()
	c["history"] = (c.get("history") or []) + [{"id": str(uuid.uuid4()), "at": _now(), "revision": c["revision"], "role": role, "action": action}]
	c["history"] = c["history"][-200:]
	return c


def _clear(c: dict, status: str | None = "draft") -> dict:
	c.update({"policy": None, "advertiser": None, "admin": None, "approvedBudget": None})
	if status:
		c["status"] = status
	return c


def _save(doc, c: dict):
	doc.status = c["status"]
	doc.revision = c["revision"]
	doc.property_revision = c["propertyRevision"]
	doc.channel = c["input"]["channel"]
	doc.approved_budget = c.get("approvedBudget")
	data = {k: v for k, v in c.items() if k not in ("id", "organizationId", "revision", "status", "propertyRevision", "approvedBudget", "spend", "updatedAt")}
	doc.data = json.dumps(data, ensure_ascii=False, default=str)
	doc.save(ignore_permissions=True)
	return doc


def _authorize_role(ctx, role: str):
	platform = is_platform_admin(ctx.user)
	if role == "editor":
		ok = can(ctx.role, "campaign.edit") or platform
	elif role == "policy-reviewer":
		ok = can(ctx.role, "campaign.approve") or platform
	elif role == "advertiser":
		ok = ctx.role in ("owner", "landlord", "broker") and can(ctx.role, "campaign.approve")
	elif role == "admin":
		ok = platform
	else:
		ok = False
	if not ok:
		errors.forbidden(_("Your membership cannot act as {0} for campaigns.").format(role))


def invalidate_for_property(property_name: str, revision: int) -> None:
	"""Called when a canonical property gets a new revision."""
	for name in frappe.get_all("Aqar Campaign", filters={"property": property_name, "property_revision": ("!=", revision)}, pluck="name"):
		doc = frappe.get_doc("Aqar Campaign", name)
		c = campaign_dto(doc)
		p = frappe.get_doc("Aqar Property", property_name)
		media_ids = {r.media_id or r.name for r in p.media or []}
		c["revision"] += 1
		c["propertyRevision"] = revision
		c["input"]["assetIds"] = [x for x in c["input"]["assetIds"] if x in media_ids]
		c["input"]["checklist"] = {"housing": False, "factual": False, "rights": False, "providerLimitations": False}
		_clear(c, None if c["status"] in ("cancelled", "rejected") else "draft")
		_event(c, "Canonical property changed; approvals invalidated", "system")
		_save(doc, c)


CLIENT_ID_RE = re.compile(r"^[A-Z]+(-[A-Z]+)*-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _client_name(cmd: dict) -> str | None:
	"""Adopt the frontend-generated id so optimistic navigation stays valid."""
	client_id = str(cmd.get("clientId") or "")
	return client_id if CLIENT_ID_RE.match(client_id) and not frappe.db.exists("Aqar Campaign", client_id) else None


def _campaign_org(kwargs):
	cmd = kwargs.get("command")
	cmd = frappe.parse_json(cmd) if isinstance(cmd, str) else cmd
	if isinstance(cmd, dict) and cmd.get("type") == "create":
		return kwargs.get("organization")
	return frappe.db.get_value("Aqar Campaign", (cmd or {}).get("id"), "organization")


@frappe.whitelist(methods=["POST"])
@org_command(None, org_from=_campaign_org)
def command(command: str | dict, organization: str | None = None):
	"""Single campaign command boundary. Returns {id, campaign, leadId?}."""
	ctx = current()
	cmd = frappe.parse_json(command) if isinstance(command, str) else command
	if not isinstance(cmd, dict):
		errors.validation(_("Invalid campaign command."))
	ctype = cmd.get("type")
	action = cmd.get("action")
	role = cmd.get("role") or "editor"
	if ctype == "transition" and action not in APPROVING:
		role = "editor" if action in ("submit-policy", "request-advertiser", "cancel", "resume", "duplicate") else role
	if ctype in ("create", "save", "suggest", "review-proposal", "lead", "spend"):
		role = "editor"
	_authorize_role(ctx, role)
	org = ctx.organization
	code = plan_code(get_plan_for_org(org))

	if ctype == "create":
		i = cmd.get("input") or {}
		p = _property(i.get("propertyId"))
		if frappe.db.count("Aqar Campaign", {"organization": org}) >= 500:
			errors.capacity(_("Campaign capacity reached."))
		settings = frappe.parse_json(frappe.db.get_value("CRM Organization", org, "custom_settings") or "{}") or {}
		if isinstance(i, dict) and settings.get("approvalRequired", True):
			i["adminRequired"] = True
		errs = input_errors(i, p, org)
		if errs:
			errors.validation(" ".join(errs))
		c = {"version": 1, "revision": 1, "propertyRevision": cint(p.revision), "input": clean_input(i), "status": "draft",
			"createdAt": _now(), "policy": None, "advertiser": None, "admin": None, "approvedBudget": None, "history": [], "proposals": []}
		_event(c, "Campaign draft created", "editor")
		doc = frappe.get_doc({"doctype": "Aqar Campaign", "organization": org, "property": p.name})
		doc.update({"status": c["status"], "revision": 1, "property_revision": c["propertyRevision"], "channel": c["input"]["channel"],
			"data": json.dumps({k: v for k, v in c.items() if k not in ("revision", "status", "propertyRevision", "approvedBudget")}, ensure_ascii=False)})
		doc.insert(ignore_permissions=True, set_name=_client_name(cmd))
		ctx.audit("campaign:create", "Aqar Campaign", doc.name, 1)
		return {"id": doc.name, "campaign": campaign_dto(doc)}

	lock_row("Aqar Campaign", cmd.get("id"))
	doc = frappe.get_doc("Aqar Campaign", cmd.get("id"))
	c = campaign_dto(doc)
	if cint(cmd.get("revision")) != c["revision"]:
		errors.conflict(_("Stale campaign revision. Reload and review the current draft."))
	p = _property(c["input"]["propertyId"])
	if not p or p.organization != org:
		errors.validation(_("Linked canonical property is unavailable."))
	if c["propertyRevision"] != cint(p.revision):
		errors.conflict(_("Property revision changed. Reload the refreshed draft."))
	active = c["status"] not in ("cancelled", "rejected")
	lead_id = None

	if ctype == "save":
		i = cmd.get("input") or {}
		if not active:
			errors.validation(_("Resume a cancelled/rejected campaign before editing."))
		if i.get("propertyId") != c["input"]["propertyId"]:
			errors.validation(_("Campaign property is fixed. Create a new draft for another property."))
		if i.get("channel") != c["input"]["channel"] and (c["spend"] or frappe.db.exists("CRM Lead", {"custom_campaign": doc.name}) or any(e["action"].startswith("simulate") for e in c["history"])):
			errors.validation(_("A handed-off campaign keeps its platform. Duplicate it to plan another platform."))
		errs = input_errors(i, p, org)
		if errs:
			errors.validation(" ".join(errs))
		new_input = clean_input(i)
		if new_input != c["input"]:
			c["input"] = new_input
			c["revision"] += 1
			c["propertyRevision"] = cint(p.revision)
			_clear(c)
			_event(c, "Draft revised; all previous approvals invalidated", "editor")
	elif ctype == "suggest":
		kind = cmd.get("kind")
		if not active or kind not in KINDS:
			errors.validation(_("Unsupported suggestion for this campaign."))
		if not p.facts_reviewed or not p.copy_reviewed or p.lifecycle != "reviewed":
			errors.validation(_("Review complete canonical property facts before preparing grounded suggestions."))
		if len(c["proposals"]) >= 80:
			errors.capacity(_("Proposal history is full."))
		proposal = _propose(ctx, c, p, kind, code, doc.name)
		c["proposals"].append(proposal)
		_event(c, f"{kind} proposal prepared; human review pending", "editor")
	elif ctype == "review-proposal":
		if not active:
			errors.validation(_("Campaign is not active."))
		s = next((x for x in c["proposals"] if x["id"] == cmd.get("proposalId")), None)
		if not s or s["status"] != "proposed":
			errors.validation(_("Proposal unavailable or already reviewed."))
		if s["propertyRevision"] != cint(p.revision) or s["campaignRevision"] != c["revision"]:
			errors.conflict(_("Proposal is stale. Prepare a new suggestion."))
		en, ar = cmd.get("en"), cmd.get("ar")
		if not all(isinstance(x, str) and x.strip() and len(x) <= 4000 and not re.search(r"data:|blob:", x, re.I) for x in (en, ar)):
			errors.validation(_("Review both language proposals (up to 4,000 characters)."))
		accept = bool(cmd.get("accept"))
		new_input = copy.deepcopy(c["input"])
		if accept:
			if s["kind"] in ("copy", "features"):
				new_input.update({"copyEn": en, "copyAr": ar})
			elif s["kind"] == "headline":
				new_input.update({"headlineEn": en, "headlineAr": ar})
			elif s["kind"] == "objective":
				new_input["objective"] = "enquiries"
			elif s["kind"] == "creative":
				new_input["assetIds"] = s["assetIds"]
			elif s["kind"] == "budget":
				new_input["mediaBudget"] = s["amount"]
		errs = input_errors(new_input, p, org)
		if errs:
			errors.validation(_("Proposal cannot be applied: {0}").format(" ".join(errs)))
		s.update({"en": en, "ar": ar, "status": "accepted" if accept else "rejected", "reviewedAt": _now()})
		changed = new_input != c["input"]
		c["input"] = new_input
		if changed:
			c["revision"] += 1
			_clear(c)
		_event(c, f"{'Accepted' if accept else 'Rejected'} {s['kind']} proposal{'; previous approvals invalidated' if changed else ''}", "editor")
	elif ctype == "lead":
		if c["status"] != "simulated" or not cmd.get("consent"):
			errors.validation(_("A handed-off campaign and recorded consent are required."))
		from aqarpro.api.crm import intake_lead

		event_id = str(cmd.get("eventId") or "")[:100]
		if not re.match(r"^[A-Za-z0-9_.:-]{1,100}$", event_id):
			errors.validation(_("Enter the platform lead/event ID."))
		lead_id = intake_lead(org, source=CHANNEL_SOURCE[c["input"]["channel"]], external_event_id=event_id, name=cmd.get("name") or "Campaign enquiry",
			email=cmd.get("email"), phone=cmd.get("phone"), property_name=p.name, campaign=doc.name, reply_allowed=True)
		_event(c, "Campaign enquiry recorded through CRM", "editor")
	elif ctype == "spend":
		qar = cmd.get("qar")
		d = cmd.get("date")
		if c["status"] != "simulated" or not _date_ok(d) or not _amount_ok(qar) or qar <= 0:
			errors.validation(_("Record a valid dated cost on a handed-off campaign."))
		if d < c["input"]["startDate"] or d > c["input"]["endDate"]:
			errors.validation(_("Cost date must fall inside the campaign schedule."))
		if sum(flt(s["qar"]) for s in c["spend"]) + qar > flt(c["approvedBudget"] or c["input"]["mediaBudget"]):
			errors.capacity(_("Recorded spend exceeds the approved media budget."))
		frappe.get_doc({"doctype": "Aqar Channel Cost", "organization": org, "source": "Meta Lead Ads" if c["input"]["channel"] == "meta-catalog" else "Website",
			"cost_date": d, "amount_qar": qar, "campaign": doc.name}).insert(ignore_permissions=True)
		_event(c, "Media cost recorded", "editor")
	elif ctype == "transition":
		receipt = {"revision": c["revision"], "propertyRevision": cint(p.revision), "at": _now(), "role": role, "actor": ctx.user}
		if action == "duplicate":
			dup = copy.deepcopy(c)
			dup.update({"revision": 1, "status": "draft", "createdAt": _now(), "history": [], "proposals": []})
			dup["input"]["checklist"] = {k: False for k in ("housing", "factual", "rights", "providerLimitations")}
			_clear(dup)
			_event(dup, f"Duplicated from {doc.name}; approvals cleared", "editor")
			new = frappe.get_doc({"doctype": "Aqar Campaign", "organization": org, "property": p.name})
			new.update({"status": "draft", "revision": 1, "property_revision": dup["propertyRevision"], "channel": dup["input"]["channel"],
				"data": json.dumps({k: v for k, v in dup.items() if k not in ("id", "spend")}, ensure_ascii=False)})
			new.insert(ignore_permissions=True, set_name=_client_name(cmd))
			ctx.audit("campaign:duplicate", "Aqar Campaign", new.name, 1)
			return {"id": new.name, "campaign": campaign_dto(new)}
		if action == "cancel":
			if not active:
				errors.validation(_("Campaign is not active."))
			_clear(c, "cancelled")
			_event(c, "Campaign cancelled", "editor")
		elif action == "reject":
			if not ((role == "policy-reviewer" and c["status"] == "pending-policy") or (role == "admin" and c["status"] == "pending-admin")):
				errors.validation(_("Rejection requires the assigned review role and stage."))
			_clear(c, "rejected")
			_event(c, "Review rejected; revise before resubmission", role)
		elif action == "resume":
			if active:
				errors.validation(_("Only cancelled or rejected campaigns can be resumed."))
			c["revision"] += 1
			c["input"]["checklist"] = {k: False for k in ("housing", "factual", "rights", "providerLimitations")}
			_clear(c)
			_event(c, "Campaign resumed as a new draft revision", "editor")
		else:
			rules = {
				"submit-policy": ("draft", "editor", "pending-policy"),
				"review-policy": ("pending-policy", "policy-reviewer", "policy-reviewed"),
				"request-advertiser": ("policy-reviewed", "editor", "pending-advertiser"),
				"approve-advertiser": ("pending-advertiser", "advertiser", "pending-admin" if c["input"]["adminRequired"] else "approved-local"),
				"approve-admin": ("pending-admin", "admin", "approved-local"),
				"simulate": ("approved-local", "editor", "simulated"),
			}
			rule = rules.get(action)
			if not rule or rule[0] != c["status"] or rule[1] != role:
				errors.validation(_("Out-of-order transition for the current stage."))
			b = blockers(c, p, org, code)
			if b:
				errors.validation(" ".join(b))
			fresh = lambda r: bool(r) and r["revision"] == c["revision"] and r["propertyRevision"] == cint(p.revision)  # noqa: E731
			if action in ("request-advertiser", "approve-advertiser", "approve-admin", "simulate") and not fresh(c["policy"]):
				errors.validation(_("Current-revision policy review required."))
			if action in ("approve-admin", "simulate") and not fresh(c["advertiser"]):
				errors.validation(_("Current-revision advertiser approval required."))
			if action == "simulate" and c["input"]["adminRequired"] and not fresh(c["admin"]):
				errors.validation(_("Current-revision AqarPro approval required."))
			if action == "simulate":
				prepared = {TYPE_TO_ID.get(t) for t in frappe.get_all("Aqar Connector Config", filters={"organization": org, "is_active": 1}, pluck="connector_type")}
				if c["input"]["channel"] not in prepared:
					errors.validation(_("Configure the advertising connector before hand-off."))
			if action == "review-policy":
				c["policy"] = receipt
			if action == "approve-advertiser":
				c["advertiser"] = receipt
				c["approvedBudget"] = c["input"]["mediaBudget"]
			if action == "approve-admin":
				c["admin"] = receipt
			c["status"] = rule[2]
			_event(c, f"{action}", role)
	else:
		errors.validation(_("Unknown campaign command."))

	_save(doc, c)
	ctx.audit(f"campaign:{ctype}{':' + action if action else ''}", "Aqar Campaign", doc.name, c["revision"])
	return {"id": doc.name, "campaign": campaign_dto(doc), "leadId": lead_id}


def _propose(ctx, c: dict, p, kind: str, code: str, campaign_id: str) -> dict:
	f = gateway.facts_for(p)
	refs = [f"{p.name}@{cint(p.revision)}.source.factsReviewed"]
	en = ar = ""
	amount = None
	asset_ids: list[str] = []
	if kind in ("copy", "features", "headline"):
		result, provider = gateway.run(ctx.organization, ctx.user, f"campaign-{kind}", p, lambda prov: gateway.campaign_text(prov, p, kind))
		if result:
			en, ar = result["en"], result["ar"]
		elif kind == "headline":
			en, ar = f"{f['titleEn']} · {f['district']}", f"{f['titleAr']} · {f['district']}"
		else:
			t = gateway.template_listing_copy(f)
			en, ar = t["descriptionEn"], t["descriptionAr"]
		refs += gateway.references(p, ["titleEn", "titleAr", "areaSqm", "beds", "baths", "district", "city", "priceQar", "purpose", "rentalFrequency"])
	elif kind == "objective":
		en = "Proposed objective: property enquiries. Review this choice; no outcome is predicted."
		ar = "الهدف المقترح: استفسارات العقار. راجع هذا الاختيار؛ لا توقع لنتائج الأداء."
		refs.append(f"{campaign_id}.input.propertyId")
	elif kind == "creative":
		asset_ids = [r.media_id or r.name for r in sorted(p.media or [], key=lambda r: cint(r.sort_order)) if r.kind == "image" and r.availability == "uploaded" and r.image][:3]
		en = f"Select {len(asset_ids)} uploaded images in canonical media order. Review room labels and creative rights."
		ar = f"اختيار {len(asset_ids)} صور مرفوعة بترتيب وسائط العقار. راجع تصنيف الغرف وحقوق الاستخدام."
		refs += [f"{p.name}@{cint(p.revision)}.media.{x}" for x in asset_ids]
	elif kind == "budget":
		amount = max(1, min(350, BUDGET_CAPS[code] - flt(c["input"]["serviceFee"])))
		en = f"Planning scenario: QAR {amount:g} media budget (plan cap QAR {BUDGET_CAPS[code]} including fees). No performance forecast."
		ar = f"سيناريو تخطيط: ميزانية وسائط {amount:g} ر.ق (الحد {BUDGET_CAPS[code]} ر.ق شاملاً الرسوم). لا توقع للأداء."
		refs += [f"plan-cap.{code}", f"{campaign_id}.input.serviceFee"]
	else:  # summary
		leads = frappe.get_all("CRM Lead", filters={"custom_campaign": campaign_id}, fields=["custom_stage", "custom_qualification"])
		if not leads:
			errors.validation(_("No campaign-linked enquiries support a summary yet."))
		qualified = len([x for x in leads if x.custom_qualification == "Qualified"])
		won = len([x for x in leads if x.custom_stage == "Won"])
		spend = sum(flt(s["qar"]) for s in c["spend"])
		en = f"Campaign summary: {len(leads)} enquiries, {qualified} qualified, {won} won. Recorded media cost QAR {spend:g}. Review CRM follow-up."
		ar = f"ملخص الحملة: {len(leads)} استفسارات، {qualified} مؤهلة، {won} مكتسبة. تكلفة الوسائط المسجلة {spend:g} ر.ق. راجع متابعة العملاء."
		refs.append(f"crm.first-touch.{campaign_id}")
	return {"id": f"PROPOSAL-{uuid.uuid4()}", "kind": kind, "propertyRevision": cint(p.revision), "campaignRevision": c["revision"], "createdAt": _now(),
		"status": "proposed", "reviewedAt": None, "en": en, "ar": ar, "references": refs, "assetIds": asset_ids, "amount": amount}


@frappe.whitelist()
@org_read
def list_campaigns(organization: str):
	return [campaign_dto(n) for n in frappe.get_all("Aqar Campaign", filters={"organization": organization}, pluck="name", order_by="modified desc", limit_page_length=500)]
