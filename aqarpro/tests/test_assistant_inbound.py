from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_to_date, now_datetime
from frappe.utils.background_jobs import get_queues_timeout

from aqarpro.assistant import inbound, reply
from aqarpro.tests.factory import incoming, make_bot_account, make_wa_account

PHONE = "+97455550001"


class TestAssistantInbound(IntegrationTestCase):
	def setUp(self):
		self.account = make_bot_account()
		self.enqueue = self._patch("aqarpro.assistant.inbound.frappe.enqueue")
		self.dispatch = self._patch("aqarpro.assistant.inbound.dispatch")
		self.send = self._patch("whatsapp.whatsapp.doctype.wa_message.wa_message.WAMessage._send")
		patcher = patch.object(inbound, "QUIET_SECONDS", 0)
		patcher.start()
		self.addCleanup(patcher.stop)

	def _patch(self, target: str):
		patcher = patch(target)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def _outgoing(self, profile: str) -> list[str]:
		return frappe.get_all(
			"WA Message",
			filters={"to": profile, "direction": "Outgoing"},
			order_by="creation asc",
			pluck="status",
		)

	def test_hook_enqueues_only_bot_incoming(self):
		msg = incoming(self.account, PHONE, "Hi")
		self.enqueue.assert_called_once()
		self.assertEqual(self.enqueue.call_args.args[0], "aqarpro.assistant.inbound.process")
		kwargs = self.enqueue.call_args.kwargs
		# The bot has a worker queue of its own where the bench defines one, and shares `long` elsewhere.
		self.assertEqual(kwargs["queue"], "whatsapp_assistant" if "whatsapp_assistant" in get_queues_timeout() else "long")
		self.assertTrue(kwargs["enqueue_after_commit"])
		self.assertEqual(kwargs["profile"], msg.to)

		self.enqueue.reset_mock()
		frappe.get_doc(
			{
				"doctype": "WA Message",
				"direction": "Outgoing",
				"to": msg.to,
				"whatsapp_account": self.account,
				"message": "hello",
			}
		).insert(ignore_permissions=True)
		incoming(make_wa_account(), PHONE, "Hi")
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_enabled", 0)
		incoming(self.account, PHONE, "Hi")
		frappe.db.set_single_value("Aqar Platform Settings", "assistant_enabled", 1)
		self.enqueue.assert_not_called()

		# Production runs without a webhook secret and without developer_mode.
		frappe.db.set_single_value("WA Settings", "webhook_secret", "")
		with patch.dict(frappe.conf, {"developer_mode": 0}):
			incoming(self.account, PHONE, "Hi")
		self.enqueue.assert_called_once()

	def test_process_claims_each_message_once(self):
		first = incoming(self.account, PHONE, "Hi")
		incoming(self.account, PHONE, "Gulf Homes")
		inbound.process(first.to)
		self.dispatch.assert_called_once()
		self.assertEqual([m.message for m in self.dispatch.call_args.args[1]], ["Hi", "Gulf Homes"])
		inbound.process(first.to)
		self.dispatch.assert_called_once()

	def test_first_job_ignores_messages_before_its_trigger(self):
		incoming(self.account, PHONE, "old message")
		trigger = incoming(self.account, PHONE, "Hi")
		inbound.process(trigger.to, message=trigger.name)
		self.assertEqual([m.message for m in self.dispatch.call_args.args[1]], ["Hi"])

	def test_lease_held_skips(self):
		msg = incoming(self.account, PHONE, "Hi")
		session = inbound.get_session(msg.to)
		session.db_set("processing_until", add_to_date(now_datetime(), seconds=60))
		inbound.process(msg.to)
		self.dispatch.assert_not_called()

	def test_message_during_turn_is_processed_after(self):
		first = incoming(self.account, PHONE, "Hi")

		def arrive(session, batch):
			if self.dispatch.call_count == 1:
				incoming(self.account, PHONE, "Gulf Homes")

		self.dispatch.side_effect = arrive
		inbound.process(first.to)
		self.assertEqual(self.dispatch.call_count, 2)
		self.assertEqual([m.message for m in self.dispatch.call_args_list[1].args[1]], ["Gulf Homes"])

	def test_send_failure_releases_lease(self):
		self.send.side_effect = Exception("window closed")
		msg = incoming(self.account, PHONE, "Hi")
		self.dispatch.side_effect = lambda session, batch: reply.send_text(session, "hello")
		inbound.process(msg.to)
		self.assertEqual(self._outgoing(msg.to), ["Failed", "Failed"])
		self.assertEqual(self.send.call_count, 2)
		self.assertIsNone(frappe.db.get_value("Aqar WhatsApp Session", msg.to, "processing_until"))

	def test_handler_error_sends_generic_reply(self):
		msg = incoming(self.account, PHONE, "Hi")
		self.dispatch.side_effect = RuntimeError("boom")
		inbound.process(msg.to)
		texts = frappe.get_all("WA Message", filters={"to": msg.to, "direction": "Outgoing"}, pluck="message")
		self.assertEqual(texts, [reply.TEXTS["en"]["error"]])
		self.assertIsNone(frappe.db.get_value("Aqar WhatsApp Session", msg.to, "processing_until"))

	def test_tapped_returns_value_and_rejects_stale(self):
		session = inbound.get_session(incoming(self.account, PHONE, "Hi").to)
		first = reply.send_buttons(
			session, "Pick", [("signup", "Get started"), ("link", "I have an account")]
		)
		button_id = frappe.get_all(
			"WA Message Interactive Button", filters={"parent": first}, order_by="idx asc", pluck="button_id"
		)[0]
		tap = frappe._dict(reply_id=button_id)
		self.assertEqual(reply.tapped(session, tap), "signup")
		reply.send_buttons(session, "Pick again", [("agency", "Agency")])
		self.assertIsNone(reply.tapped(session, tap))

	def test_each_reply_is_committed_once_sent(self):
		"""Meta's receipts arrive within a second of a send, and the webhook drops those for a message it can't
		see yet: replies committed only when the turn ends stayed "Sent" for good."""
		session = inbound.get_session(incoming(self.account, PHONE, "Hi").to)
		committed = []
		with patch.object(
			reply,
			"safe_commit",
			side_effect=lambda: committed.append(len(self._outgoing(session.wa_profile))),
		):
			reply.send_text(session, "card")
			reply.send_buttons(session, "Per month or per year?", [("m", "Per month"), ("y", "Per year")])
		self.assertEqual(committed, [1, 2])

	def test_send_buttons_truncates_titles(self):
		session = inbound.get_session(incoming(self.account, PHONE, "Hi").to)
		name = reply.send_buttons(session, "Pick", [("x", "Use Gulf Homes Simulation"), ("y", "A" * 20)])
		titles = frappe.get_all(
			"WA Message Interactive Button", filters={"parent": name}, pluck="title", order_by="idx asc"
		)
		self.assertEqual(titles, ["Use Gulf Homes Simu…", "A" * 20])

	def test_send_buttons_keeps_titles_unique(self):
		session = inbound.get_session(incoming(self.account, PHONE, "Hi").to)
		options = [("a", "Pearl Coast Realty Doha"), ("b", "Pearl Coast Realty Lusail"), ("c", "Yes")]
		name = reply.send_buttons(session, "Pick", options)
		titles = frappe.get_all(
			"WA Message Interactive Button", filters={"parent": name}, pluck="title", order_by="idx asc"
		)
		self.assertEqual(titles, ["Pearl Coast Realty…", "Pearl Coast Realt… 2", "Yes"])

	def test_language_detection(self):
		self.assertEqual(reply.detect_language("مرحبا"), "ar")
		self.assertEqual(reply.detect_language("Hi 2 bed"), "en")
		self.assertEqual(reply.detect_language("ahmed@gulfhomes.qa", "ar"), "ar")
