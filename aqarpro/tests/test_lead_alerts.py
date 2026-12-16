import json
from unittest.mock import patch

import frappe
from frappe.utils import add_to_date, now_datetime

from aqarpro.api import crm
from aqarpro.integrations import whatsapp as lead_alerts
from aqarpro.tests.test_assistant_agent import AgentTestCase, _final

PUSH_TO_META = "whatsapp.whatsapp.doctype.wa_template.wa_template.WATemplate._push_to_meta"


class TestLeadAlerts(AgentTestCase):
	"""Agencies without their own WhatsApp Business number hear about new leads from the assistant number."""

	def _lead(self, owner: str | None) -> str:
		self._patch("aqarpro.integrations.whatsapp.frappe.enqueue")
		lead = crm.intake_lead(
			self.org,
			source="Property Finder",
			external_event_id=frappe.generate_hash(length=10),
			name="Buyer Ali",
			phone="+97455501234",
		)
		frappe.db.set_value("CRM Lead", lead, "lead_owner", owner)
		return lead

	def _sent(self) -> list[frappe._dict]:
		return frappe.get_all(
			"WA Message",
			filters={"to": self.session.wa_profile, "direction": "Outgoing"},
			fields=["message", "is_template", "whatsapp_template", "template_body_parameters"],
			order_by="creation asc",
		)

	def test_linked_agent_hears_about_their_new_lead(self):
		lead = self._lead(self.owner)
		lead_alerts.handle_new_lead(lead)
		(alert,) = self._sent()
		for text in ("Buyer Ali", "+97455501234", "/en/workspace/leads"):
			self.assertIn(text, alert.message)
		self.assertTrue(frappe.db.get_value("CRM Lead", lead, "custom_whatsapp_notified"))

	def test_unassigned_lead_goes_to_the_owner(self):
		lead_alerts.handle_new_lead(self._lead(None))
		self.assertEqual(len(self._sent()), 1)

	def test_unassigned_lead_reaches_a_broker_who_runs_the_account(self):
		frappe.db.set_value(
			"Aqar Membership", {"organization": self.org, "user": self.owner}, "role", "broker"
		)
		lead_alerts.handle_new_lead(self._lead(None))
		self.assertEqual(len(self._sent()), 1)

	def test_member_silent_for_30_days_gets_no_lead_alert(self):
		"""The number may have changed hands (onboarding.needs_reverify), so the buyer's details stay off it."""
		with patch(PUSH_TO_META):
			lead_alerts.create_lead_alert_templates()
		frappe.db.set_value("WA Template", {"template_name": lead_alerts.LEAD_TEMPLATE}, "status", "Approved")
		self.session.db_set("last_seen", add_to_date(now_datetime(), days=-31))
		lead_alerts.handle_new_lead(self._lead(self.owner))
		self.assertEqual(self._sent(), [])

	def test_lead_alerts_never_reach_the_ai_model(self):
		lead_alerts.handle_new_lead(self._lead(self.owner))
		self.assertIn("Buyer Ali", self._sent()[0].message)
		self.turn("hello", _final("Hi!"))
		self.assertNotIn("Buyer Ali", json.dumps(self.chat.call_args.args[1], ensure_ascii=False))

	def test_disabled_user_gets_no_lead_alert(self):
		lead = self._lead(self.owner)
		frappe.db.set_value("User", self.owner, "enabled", 0)
		lead_alerts.handle_new_lead(lead)
		self.assertEqual(self._sent(), [])

	def test_no_lead_alerts_while_the_assistant_is_off(self):
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_enabled", 0)
		lead_alerts.handle_new_lead(self._lead(self.owner))
		self.assertEqual(self._sent(), [])

	def test_suspended_agency_gets_no_lead_alerts(self):
		lead = self._lead(self.owner)
		frappe.db.set_value("CRM Organization", self.org, "custom_org_status", "suspended")
		lead_alerts.handle_new_lead(lead)
		self.assertEqual(self._sent(), [])

	def test_new_lead_alert_waits_for_the_lead_to_be_saved(self):
		enqueue = self._patch("aqarpro.integrations.whatsapp.frappe.enqueue")
		crm.intake_lead(
			self.org,
			source="Property Finder",
			external_event_id=frappe.generate_hash(length=10),
			name="Buyer Ali",
			phone="+97455501234",
		)
		(call,) = [
			c
			for c in enqueue.call_args_list
			if c.args[:1] == ("aqarpro.integrations.whatsapp.handle_new_lead",)
		]
		self.assertTrue(call.kwargs.get("enqueue_after_commit"))

	def test_paused_member_gets_no_alert(self):
		self.session.db_set("paused", 1)
		lead_alerts.handle_new_lead(self._lead(self.owner))
		self.assertEqual(self._sent(), [])

	def test_after_24_hours_only_the_approved_template_reaches_them(self):
		self.session.db_set("last_seen", add_to_date(now_datetime(), days=-2))
		lead_alerts.handle_new_lead(self._lead(self.owner))
		self.assertEqual(self._sent(), [])
		with patch(PUSH_TO_META):
			lead_alerts.create_lead_alert_templates()
		frappe.db.set_value("WA Template", {"template_name": lead_alerts.LEAD_TEMPLATE}, "status", "Approved")
		lead_alerts.handle_new_lead(self._lead(self.owner))
		(alert,) = self._sent()
		english = frappe.db.get_value(
			"WA Template", {"template_name": lead_alerts.LEAD_TEMPLATE, "language": "en"}
		)
		self.assertEqual((alert.is_template, alert.whatsapp_template), (1, english))
		self.assertIn("Buyer Ali", alert.template_body_parameters)

	def test_lead_alert_templates_are_created_once_per_language(self):
		with patch(PUSH_TO_META) as push:
			lead_alerts.create_lead_alert_templates()
			lead_alerts.create_lead_alert_templates()
		languages = frappe.get_all(
			"WA Template",
			filters={"template_name": lead_alerts.LEAD_TEMPLATE, "whatsapp_account": self.account},
			pluck="language",
			order_by="language",
		)
		self.assertEqual((languages, push.call_count), (["ar", "en"], 2))
