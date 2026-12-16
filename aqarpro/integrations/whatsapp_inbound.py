# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Deterministic inbound WhatsApp routing (consent, STOP, enquiry menu)."""

from __future__ import annotations

import re

import frappe
from frappe import _
from frappe.utils import now_datetime

from aqarpro.api.crm import intake_lead
from aqarpro.utils.consent import record_consent

STOP_WORDS = frozenset({"stop", "unsubscribe", "إيقاف", "الغاء", "cancel"})
YES_WORDS = frozenset({"yes", "y", "ok", "okay", "نعم", "ايوه", "أيوه", "موافق"})
MENU_TEXT = _(
	"Welcome to {brand}.\n"
	"Reply with:\n"
	"1 - Property enquiry\n"
	"2 - List my property\n"
	"3 - Speak to an agent\n"
	"Reply MENU anytime."
)


def handle_incoming(doc, method=None):
	if doc.doctype != "WA Message" or doc.direction != "Incoming":
		return
	try:
		_route(doc)
	except Exception:
		frappe.log_error(title="AqarPro WhatsApp inbound failed")


def _route(doc):
	organization = _organization_for_account(doc.whatsapp_account)
	if not organization:
		return
	phone = _sender_phone(doc)
	if not phone:
		return
	body = (doc.message or "").strip()
	normalized = body.lower()

	if _is_member(organization, phone):
		_reply(doc, _("Add and review listings in your MaxPro workspace at {0}.").format(_workspace_link()))
		return

	if normalized in STOP_WORDS or normalized.startswith("stop "):
		_handle_stop(organization, phone, doc)
		return

	session = _get_session(organization, phone)
	if session and session.state == "awaiting_consent" and _is_yes(normalized):
		_grant_consent(organization, phone, session, doc)
		return

	if session and session.state == "awaiting_enquiry_detail" and body:
		_create_enquiry_lead(organization, phone, body, session, doc)
		return

	if normalized in YES_WORDS:
		if session and session.lead:
			_apply_lead_consent(session.lead, organization, phone, doc)
		return

	if normalized in ("1", "enquiry", "property", "عقار"):
		_start_enquiry(organization, phone, doc)
		return
	if normalized in ("2", "list", "sell", "rent", "أعرض"):
		_start_list_property(organization, phone, doc)
		return
	if normalized in ("3", "agent", "human", "وكيل"):
		_handoff_agent(organization, phone, doc)
		return

	brand = frappe.db.get_value("CRM Organization", organization, "custom_brand_name") or organization
	_reply(doc, MENU_TEXT.format(brand=brand))
	_upsert_session(organization, phone, "menu")


def _organization_for_account(whatsapp_account: str | None) -> str | None:
	if not whatsapp_account:
		return None
	return frappe.db.get_value(
		"Aqar Connector Config",
		{"whatsapp_account": whatsapp_account, "connector_type": "WhatsApp Business", "is_active": 1},
		"organization",
	)


def _sender_phone(doc) -> str | None:
	if not doc.to:
		return None
	return frappe.db.get_value("WA Profile", doc.to, "phone_number")


def _is_member(organization: str, phone: str) -> bool:
	users = frappe.get_all(
		"Aqar Membership",
		filters={"organization": organization, "status": "Active", "user": ("is", "set")},
		pluck="user",
		ignore_permissions=True,
	)
	if not users:
		return False
	for user in users:
		mobile = frappe.db.get_value("User", user, "mobile_no")
		if mobile and _phones_match(mobile, phone):
			return True
	return False


def _phones_match(a: str, b: str) -> bool:
	digits = lambda s: re.sub(r"\D", "", s or "")
	return digits(a) == digits(b) and bool(digits(a))


def _reply(doc, text: str):
	if not text:
		return
	try:
		from whatsapp.whatsapp.api.messages import send_message

		phone = _sender_phone(doc)
		if not phone:
			return
		send_message(
			to=phone,
			message=text[:4000],
			reference_doctype="WA Message",
			reference_docname=doc.name,
		)
	except Exception:
		frappe.log_error(title="AqarPro WhatsApp inbound reply failed")


def _handle_stop(organization: str, phone: str, doc):
	for lead in frappe.get_all(
		"CRM Lead",
		filters={"custom_organization": organization, "mobile_no": phone},
		pluck="name",
		ignore_permissions=True,
	):
		frappe.db.set_value("CRM Lead", lead, {"custom_reply_allowed": 0}, update_modified=False)
	record_consent(purpose="whatsapp_contact", granted=False, source="whatsapp", phone=phone, organization=organization)
	_reply(doc, _("You will not receive further marketing messages on this number. Reply MENU for help."))
	_upsert_session(organization, phone, "menu", lead=None)


def _is_yes(text: str) -> bool:
	return text.strip().lower() in YES_WORDS


def _grant_consent(organization: str, phone: str, session, doc):
	if session.lead:
		_apply_lead_consent(session.lead, organization, phone, doc)
	else:
		record_consent(purpose="whatsapp_contact", granted=True, source="whatsapp", phone=phone, organization=organization)
		_reply(doc, _("Thank you. An agent may contact you on this number about your enquiry."))
	_upsert_session(organization, phone, "menu", lead=None)


def _apply_lead_consent(lead_name: str, organization: str, phone: str, doc):
	frappe.db.set_value(
		"CRM Lead",
		lead_name,
		{"custom_reply_allowed": 1, "custom_consent_at": now_datetime()},
		update_modified=False,
	)
	record_consent(purpose="whatsapp_contact", granted=True, source="whatsapp", phone=phone, organization=organization)
	_reply(doc, _("Thank you. An agent will follow up on WhatsApp."))
	_upsert_session(organization, phone, "menu", lead=None)


def _start_enquiry(organization: str, phone: str, doc):
	_reply(doc, _("Tell us the property reference or district you are interested in."))
	_upsert_session(organization, phone, "awaiting_enquiry_detail")


def _start_list_property(organization: str, phone: str, doc):
	name = frappe.db.get_value("WA Profile", doc.to, "profile_name") or "Enquiry"
	lead = intake_lead(
		organization,
		source="WhatsApp",
		external_event_id=doc.message_id or doc.name,
		name=name[:140],
		phone=phone,
		message=_("List property enquiry via WhatsApp"),
		reply_allowed=False,
	)
	_reply(
		doc,
		_(
			"Thanks {0}. An agent will contact you about listing your property. "
			"May we message you on this number? Reply YES to confirm."
		).format(name),
	)
	_upsert_session(organization, phone, "awaiting_consent", lead=lead)


def _create_enquiry_lead(organization: str, phone: str, detail: str, session, doc):
	name = frappe.db.get_value("WA Profile", doc.to, "profile_name") or "Enquiry"
	prop = frappe.db.get_value("Aqar Property", {"organization": organization, "name": detail}, "name")
	if not prop and len(detail) <= 20:
		prop = frappe.db.get_value(
			"Aqar Property",
			{"organization": organization, "title_en": ("like", f"%{detail}%")},
			"name",
		)
	lead = intake_lead(
		organization,
		source="WhatsApp",
		external_event_id=doc.message_id or doc.name,
		name=name[:140],
		phone=phone,
		property_name=prop,
		message=detail[:500],
		reply_allowed=False,
	)
	_reply(
		doc,
		_("Recorded your enquiry. May one of our agents contact you on this WhatsApp number? Reply YES to confirm."),
	)
	_upsert_session(organization, phone, "awaiting_consent", lead=lead)


def _handoff_agent(organization: str, phone: str, doc):
	routing = frappe.db.get_value("Aqar Lead Routing", {"organization": organization}, "fallback_agent")
	agent_phone = frappe.db.get_value("User", routing, "mobile_no") if routing else None
	if agent_phone:
		try:
			from whatsapp.whatsapp.api.messages import send_message

			send_message(
				to=agent_phone,
				message=_("WhatsApp handoff requested from {0}").format(phone),
				reference_doctype="WA Message",
				reference_docname=doc.name,
			)
		except Exception:
			frappe.log_error(title="AqarPro WhatsApp agent handoff failed")
	_reply(doc, _("An agent will follow up shortly."))
	_upsert_session(organization, phone, "handoff")


def _get_session(organization: str, phone: str):
	name = frappe.db.get_value("Aqar WhatsApp Enquiry Session", {"organization": organization, "phone": phone})
	return frappe.get_doc("Aqar WhatsApp Enquiry Session", name) if name else None


def _upsert_session(organization: str, phone: str, state: str, lead: str | None = None):
	existing = frappe.db.get_value("Aqar WhatsApp Enquiry Session", {"organization": organization, "phone": phone})
	payload = {
		"organization": organization,
		"phone": phone,
		"state": state,
		"lead": lead,
		"updated_at": now_datetime(),
	}
	if existing:
		doc = frappe.get_doc("Aqar WhatsApp Enquiry Session", existing)
		doc.update(payload)
		doc.save(ignore_permissions=True)
	else:
		frappe.get_doc({"doctype": "Aqar WhatsApp Enquiry Session", **payload}).insert(ignore_permissions=True)


def _workspace_link() -> str:
	return (frappe.conf.get("maxpro_workspace_url") or "https://maxpro.example").rstrip("/") + "/workspace"


def prompt_consent_session(organization: str, phone: str, lead_name: str):
	"""Called when a lead is created without reply consent (e.g. portal webhook)."""
	if not phone or not organization:
		return
	_upsert_session(organization, phone, "awaiting_consent", lead=lead_name)