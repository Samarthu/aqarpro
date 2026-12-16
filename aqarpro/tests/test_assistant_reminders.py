"""Continue reminders: one nudge inside WhatsApp's 24-hour window for unfinished signup steps and drafts."""

import secrets
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime

from aqarpro.ai import gateway
from aqarpro.assistant import inbound, reminders
from aqarpro.tests.factory import incoming, make_bot_account, make_org, ready_property


class TestAssistantReminders(IntegrationTestCase):
	def setUp(self):
		self.account = make_bot_account()
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_reminders_enabled", 1)
		for target, kwargs in (
			("aqarpro.assistant.inbound.frappe.enqueue", {}),
			("whatsapp.whatsapp.doctype.wa_message.wa_message.WAMessage._send", {}),
			("aqarpro.assistant.onboarding.agent_turn", {}),
			("aqarpro.ai.gateway.platform_provider", {"return_value": gateway.Provider("template")}),
		):
			patcher = patch(target, **kwargs)
			patcher.start()
			self.addCleanup(patcher.stop)
		patcher = patch.object(inbound, "QUIET_SECONDS", 0)
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.cache.delete_keys("aqar_wa_rate:")
		self.addCleanup(frappe.set_user, "Administrator")

	def _session(self, text: str = "Hi") -> str:
		self.phone = f"+9745{secrets.randbelow(10**7):07d}"
		msg = incoming(self.account, self.phone, text)
		inbound.process(msg.to)
		return msg.to

	def _quiet_for(self, profile: str, hours: float) -> None:
		frappe.db.set_value("Aqar WhatsApp Session", profile, "last_seen", add_to_date(now_datetime(), minutes=-int(hours * 60)), update_modified=False)

	def _sent(self, profile: str) -> list[str]:
		return frappe.get_all("WA Message", filters={"to": profile, "direction": "Outgoing"}, pluck="message", order_by="creation asc")

	def _active_with_draft(self, **changes) -> str:
		org, owner = make_org()
		pid = ready_property(org)
		frappe.db.set_value("Aqar Property", pid, changes)
		profile = self._session()
		frappe.db.set_value("Aqar WhatsApp Session", profile, {"state": "active", "user": owner, "organization": org, "open_property": pid})
		return profile

	def test_unfinished_signup_step_is_asked_again_once(self):
		profile = self._session()
		frappe.db.set_value("Aqar WhatsApp Session", profile, "state", "org_name")
		self._quiet_for(profile, 3)
		before = len(self._sent(profile))
		reminders.run()
		sent = self._sent(profile)[before:]
		self.assertEqual(len(sent), 1)
		self.assertIn("let's finish", sent[0])
		self.assertIn("company", sent[0].lower())  # the org-name question itself is repeated
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before + 1)

	def test_outside_the_window_or_paused_gets_nothing(self):
		for hours, paused in ((0.5, 0), (23, 0), (3, 1)):
			profile = self._session()
			frappe.db.set_value("Aqar WhatsApp Session", profile, {"state": "email", "paused": paused})
			self._quiet_for(profile, hours)
			before = len(self._sent(profile))
			reminders.run()
			self.assertEqual(len(self._sent(profile)), before, (hours, paused))

	def test_unfinished_draft_names_what_is_missing(self):
		profile = self._active_with_draft(moj_permit_number="", description_en="")
		self._quiet_for(profile, 5)
		before = len(self._sent(profile))
		reminders.run()
		sent = self._sent(profile)[before:]
		self.assertEqual(len(sent), 1)
		self.assertIn("Marina view apartment", sent[0])
		self.assertIn("description", sent[0])
		self.assertIn("permit number", sent[0].lower())
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before + 1)

	def test_member_writing_meanwhile_is_answered_not_reminded(self):
		profile = self._session()
		frappe.db.set_value("Aqar WhatsApp Session", profile, "state", "org_name")
		self._quiet_for(profile, 3)
		self.assertEqual(incoming(self.account, self.phone, "Pearl Homes").to, profile)  # arrived, not processed yet
		before = len(self._sent(profile))
		with patch("aqarpro.assistant.reminders.frappe.enqueue") as enqueue:
			reminders.run()
		self.assertEqual(len(self._sent(profile)), before)
		enqueue.assert_called_once()
		self.assertEqual(enqueue.call_args.kwargs["profile"], profile)

	def test_email_reverification_is_not_called_setup(self):
		profile = self._session()
		frappe.db.set_value("Aqar WhatsApp Session", profile, {"state": "code", "state_data": frappe.as_json({"mode": "reverify", "email": "a@example.com"})})
		self._quiet_for(profile, 3)
		before = len(self._sent(profile))
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before)

	def test_reminders_are_off_until_switched_on(self):
		profile = self._session()
		frappe.db.set_value("Aqar WhatsApp Session", profile, "state", "org_name")
		self._quiet_for(profile, 3)
		before = len(self._sent(profile))
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_reminders_enabled", 0)
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before)

	def test_complete_draft_and_kill_switch_get_nothing(self):
		profile = self._active_with_draft()
		self._quiet_for(profile, 5)
		before = len(self._sent(profile))
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before)
		frappe.db.set_value("Aqar WhatsApp Session", profile, "state", "org_type")
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_enabled", 0)
		reminders.run()
		self.assertEqual(len(self._sent(profile)), before)
