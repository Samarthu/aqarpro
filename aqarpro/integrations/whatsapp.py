# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.utils import add_to_date, get_datetime, now_datetime
from whatsapp.whatsapp.api.messages import _submit

from aqarpro.assistant import onboarding, reply

LEAD_TEMPLATE = "aqarpro_new_lead"
LEAD_TEMPLATE_BODIES = {
	"en": "New lead for {{agency}}: {{lead_name}}, phone {{phone}}. "
	"Open your leads in AqarPro to reply, or send *login* here for a sign-in link.",
	"ar": "عميل محتمل جديد لـ {{agency}}: {{lead_name}}، الهاتف {{phone}}. "
	"افتح العملاء في عقار برو للرد، أو أرسل *دخول* هنا للحصول على رابط تسجيل الدخول.",
}
LEAD_TEMPLATE_VARIABLES = {
	"agency": ("custom_organization", "Pearl Coast Realty"),
	"lead_name": ("lead_name", "Ahmed Ali"),
	"phone": ("mobile_no", "+974 5555 0101"),
}
# WhatsApp allows free-form messages for 24 hours after the member last wrote; an hour is kept in hand.
SERVICE_WINDOW_HOURS = 23


def enqueue_new_lead_notifications(doc, method=None):
	if doc.doctype != "CRM Lead":
		return
	frappe.enqueue(
		"aqarpro.integrations.whatsapp.handle_new_lead",
		queue="short",
		lead_name=doc.name,
		enqueue_after_commit=True,
	)


def handle_new_lead(lead_name: str):
	lead = frappe.get_doc("CRM Lead", lead_name)
	if lead.custom_whatsapp_notified:
		return

	org = lead.custom_organization
	if not org:
		return

	config = frappe.db.get_value(
		"Aqar Connector Config",
		{
			"organization": org,
			"connector_type": "WhatsApp Business",
			"is_active": 1,
		},
		["name", "whatsapp_account", "account_identifier"],
		as_dict=True,
	)
	if not config or not config.whatsapp_account:
		_alert_through_assistant(lead)
		lead.db_set("custom_whatsapp_notified", 1, update_modified=False)
		return

	template_name = config.account_identifier or "buyer_welcome"

	if lead.lead_owner:
		agent_phone = frappe.db.get_value("User", lead.lead_owner, "mobile_no")
		if agent_phone:
			try:
				from whatsapp.whatsapp.api.messages import send_message

				property_label = lead.custom_property or _project_name(lead) or "N/A"
				text = (
					f"New lead: {lead.lead_name}\n"
					f"Phone: {lead.mobile_no or '-'}\n"
					f"Source: {lead.custom_source_portal or '-'}\n"
					f"Property: {property_label}"
				)
				send_message(
					to=agent_phone,
					message=text,
					reference_doctype="CRM Lead",
					reference_docname=lead.name,
				)
			except Exception:
				frappe.log_error(title="AqarPro WhatsApp agent alert failed")

	if lead.mobile_no and lead.get("custom_reply_allowed"):
		try:
			from whatsapp.whatsapp.api.messages import send_template

			send_template(
				template_name,
				lead.mobile_no,
				reference_doctype="CRM Lead",
				reference_docname=lead.name,
			)
		except Exception:
			frappe.log_error(title="AqarPro WhatsApp buyer template failed")
	elif lead.mobile_no and org:
		from aqarpro.integrations.whatsapp_inbound import prompt_consent_session

		prompt_consent_session(org, lead.mobile_no, lead.name)

	lead.db_set("custom_whatsapp_notified", 1, update_modified=False)


def _alert_through_assistant(lead) -> None:
	"""The lead's agent, or whoever runs the agency while it is unassigned, hears about it from the assistant number
	they linked: free text inside WhatsApp's 24-hour window, else the approved template. Nothing goes out while the
	assistant is off or the agency suspended, nor to disabled users, paused chats, or numbers silent for 30 days,
	which may have changed hands (onboarding.needs_reverify)."""
	if not frappe.db.get_single_value("Aqar Platform Settings", "assistant_enabled"):
		return
	if frappe.db.get_value("CRM Organization", lead.custom_organization, "custom_org_status") == "suspended":
		return
	users = [lead.lead_owner] if lead.lead_owner else _in_charge(lead.custom_organization)
	users = users and frappe.get_all("User", filters={"name": ("in", users), "enabled": 1}, pluck="name")
	if not users:
		return
	window = add_to_date(now_datetime(), hours=-SERVICE_WINDOW_HOURS)
	for session in frappe.get_all(
		"Aqar WhatsApp Session", filters={"user": ("in", users), "state": "active", "paused": 0}, fields=["*"]
	):
		if onboarding.needs_reverify(session):
			continue
		try:
			if session.last_seen and get_datetime(session.last_seen) > window:
				reply.send_text(
					session,
					_lead_text(session, lead),
					reference_doctype="CRM Lead",
					reference_docname=lead.name,
				)
			elif template := _lead_template(session.language):
				_send_lead_template(session, template, lead)
		except Exception:
			frappe.log_error(
				"AqarPro WhatsApp lead alert failed", reference_doctype="CRM Lead", reference_name=lead.name
			)


def _in_charge(organization: str) -> list[str]:
	"""Owners and managers, or the broker or landlord who runs the account."""
	return frappe.get_all(
		"Aqar Membership",
		filters={
			"organization": organization,
			"role": ("in", ["owner", "manager", "broker", "landlord"]),
			"status": "Active",
		},
		pluck="user",
	)


def _project_name(lead) -> str | None:
	return lead.get("custom_project") and frappe.db.get_value("Aqar Project", lead.custom_project, "name_en")


def _lead_text(session, lead) -> str:
	title = lead.custom_property and frappe.db.get_value("Aqar Property", lead.custom_property, "title_en")
	return reply.t(
		session,
		"lead_alert",
		org=lead.custom_organization,
		name=lead.lead_name or "-",
		phone=lead.mobile_no or "-",
		property=f"{title} ({lead.custom_property})" if title else lead.custom_property or _project_name(lead) or "-",
		source=lead.custom_source_portal or "-",
		url=f"{onboarding._site_url()}/{session.language or 'en'}/workspace/leads",
	)


def _lead_template(language: str | None) -> str | None:
	account = frappe.db.get_single_value("Aqar Platform Settings", "assistant_whatsapp_account")
	approved = dict(
		frappe.get_all(
			"WA Template",
			filters={"template_name": LEAD_TEMPLATE, "whatsapp_account": account, "status": "Approved"},
			fields=["language", "name"],
			as_list=True,
		)
	)
	return approved.get(language or "en") or next(iter(approved.values()), None)


def _send_lead_template(session, template: str, lead) -> None:
	doc = frappe.get_doc(
		{
			"doctype": "WA Message",
			"direction": "Outgoing",
			"to": session.wa_profile,
			"whatsapp_account": frappe.db.get_value("WA Profile", session.wa_profile, "whatsapp_account"),
			"is_template": 1,
			"whatsapp_template": template,
			"message": _lead_text(session, lead),
			"reference_doctype": "CRM Lead",
			"reference_docname": lead.name,
		}
	).insert(ignore_permissions=True)
	_submit(doc, "AqarPro lead alert template failed")


def create_lead_alert_templates() -> list[str]:
	"""Create the lead alert templates on the assistant number, one per language, skipping any that exist.
	Creating a WA Template submits it to Meta for review."""
	account = frappe.db.get_single_value("Aqar Platform Settings", "assistant_whatsapp_account")
	created = []
	for language, body in LEAD_TEMPLATE_BODIES.items():
		if frappe.db.exists(
			"WA Template", {"template_name": LEAD_TEMPLATE, "language": language, "whatsapp_account": account}
		):
			continue
		doc = frappe.get_doc(
			{
				"doctype": "WA Template",
				"template_label": LEAD_TEMPLATE,
				"template_type": "Utility",
				"language": language,
				"whatsapp_account": account,
				"reference_doctype": "CRM Lead",
				"variable_format": "Named",
				"message": body,
				"footer": "AqarPro",
				"template_variables": [
					{"variable_name": name, "variable_field": field, "variable_example": example}
					for name, (field, example) in LEAD_TEMPLATE_VARIABLES.items()
				],
			}
		).insert(ignore_permissions=True)
		created.append(doc.name)
	return created


def send_lead_reply(message_name: str):
	"""Send a consented outbound CRM reply over WhatsApp; record the outcome on the message."""
	msg = frappe.get_doc("Aqar Lead Message", message_name)
	if msg.status != "queued":
		return
	lead = frappe.get_doc("CRM Lead", msg.lead)
	if not lead.get("custom_reply_allowed") or not lead.mobile_no:
		msg.db_set("status", "failed")
		return
	try:
		from whatsapp.whatsapp.api.messages import send_message

		send_message(to=lead.mobile_no, message=msg.text, reference_doctype="CRM Lead", reference_docname=lead.name)
		msg.db_set("status", "sent")
	except Exception:
		frappe.log_error(title="AqarPro WhatsApp reply failed")
		msg.db_set("status", "failed")
