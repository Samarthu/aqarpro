# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe


def enqueue_new_lead_notifications(doc, method=None):
	if doc.doctype != "CRM Lead":
		return
	frappe.enqueue(
		"aqarpro.integrations.whatsapp.handle_new_lead",
		queue="short",
		lead_name=doc.name,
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
		return

	template_name = config.account_identifier or "buyer_welcome"

	if lead.lead_owner:
		agent_phone = frappe.db.get_value("User", lead.lead_owner, "mobile_no")
		if agent_phone:
			try:
				from whatsapp.whatsapp.api.messages import send_message

				property_label = lead.custom_property or "N/A"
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
		frappe.log_error(title="MaxPro WhatsApp reply failed")
		msg.db_set("status", "failed")
