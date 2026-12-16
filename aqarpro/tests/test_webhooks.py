import json
import time
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api import crm, webhooks
from aqarpro.api.billing import verify_stripe_signature
from aqarpro.tests.factory import add_member, make_org, ready_property


class FakeRequest:
	def __init__(self, data: bytes, headers: dict):
		self.data = data
		self.headers = headers
		self.method = "POST"
		self.host = "localhost"
		self.scheme = "http"
		self.url = "http://localhost/api/method/aqarpro.api.webhooks.property_finder_lead"
		self.path = "/api/method/aqarpro.api.webhooks.property_finder_lead"


class TestLeadsAndWebhooks(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("agency")
		self.agent_a = add_member(self.org, "agent")
		self.agent_b = add_member(self.org, "agent")
		self.pid = ready_property(self.org)
		frappe.set_user("Administrator")

	def tearDown(self):
		frappe.set_user("Administrator")

	def _cursor(self):
		return frappe.db.get_value("Aqar Lead Routing", self.org, "cursor")

	def test_dedupe_does_not_advance_round_robin(self):
		first = crm.intake_lead(self.org, source="Property Finder", external_event_id="PF-1", name="Buyer", property_name=self.pid)
		cursor = self._cursor()
		again = crm.intake_lead(self.org, source="Property Finder", external_event_id="PF-1", name="Buyer", property_name=self.pid)
		self.assertEqual(first, again)
		self.assertEqual(self._cursor(), cursor)
		self.assertEqual(frappe.db.count("CRM Lead", {"custom_organization": self.org}), 1)

	def test_round_robin_alternates_agents(self):
		owners = [frappe.db.get_value("CRM Lead", crm.intake_lead(self.org, source="Qatar Living", external_event_id=f"QL-{i}", name="B"), "lead_owner") for i in range(4)]
		self.assertEqual(owners[0], owners[2])
		self.assertEqual(owners[1], owners[3])
		self.assertNotEqual(owners[0], owners[1])

	def test_cross_org_property_rejected(self):
		other_org, _ = make_org()
		with self.assertRaises(frappe.ValidationError):
			crm.intake_lead(other_org, source="Property Finder", external_event_id="X", name="B", property_name=self.pid)

	def _call(self, body: dict, secret="s3cret", timestamp=None, signature=None):
		raw = json.dumps(body).encode()
		ts = str(timestamp or int(time.time()))
		sig = signature or webhooks.sign(secret, ts, raw)
		headers = {"X-Aqar-Timestamp": ts, "X-Aqar-Signature": sig}
		previous = getattr(frappe.local, "request", None)
		frappe.local.request = FakeRequest(raw, headers)
		frappe.local.request_ip = "127.0.0.1"
		try:
			return webhooks.property_finder_lead()
		finally:
			frappe.local.request = previous

	def test_webhook_fails_closed_without_secret(self):
		with patch.object(webhooks, "get_webhook_secret", lambda: ""):
			with self.assertRaises(frappe.AuthenticationError):
				self._call({"property": self.pid, "external_id": "W-0"})

	def test_webhook_signature_and_replay(self):
		with patch.object(webhooks, "get_webhook_secret", lambda: "s3cret"):
			ok = self._call({"property": self.pid, "external_id": "W-1", "name": "Signed"})
			self.assertTrue(ok["lead"])
			with self.assertRaises(frappe.AuthenticationError):
				self._call({"property": self.pid, "external_id": "W-2"}, signature="bad")
			with self.assertRaises(frappe.AuthenticationError):
				self._call({"property": self.pid, "external_id": "W-3"}, timestamp=int(time.time()) - 3600)

	def test_crm_commands_and_consent(self):
		lead = crm.intake_lead(self.org, source="Direct Website", external_event_id="WEB-1", name="Buyer", property_name=self.pid, reply_allowed=False)
		self.assertFalse(frappe.db.get_value("CRM Lead", lead, "custom_consent_at"))
		frappe.set_user(self.agent_a)
		with self.assertRaises(frappe.ValidationError):
			crm.command(organization=self.org, command={"type": "reply", "leadId": lead, "text": "Hello"})
		crm.command(organization=self.org, command={"type": "consent", "leadId": lead, "allowed": True})
		out = crm.command(organization=self.org, command={"type": "reply", "leadId": lead, "text": "Hello"})
		dto = next(item for item in out["crm"]["leads"] if item["id"] == lead)
		self.assertEqual(dto["conversation"]["messages"][-1]["direction"], "outbound")
		self.assertEqual(dto["stage"], "Contacted")

	def test_agent_cannot_assign(self):
		lead = crm.intake_lead(self.org, source="Direct Website", external_event_id="WEB-2", name="Buyer")
		frappe.set_user(self.agent_a)
		with self.assertRaises(frappe.PermissionError):
			crm.command(organization=self.org, command={"type": "assign", "leadId": lead, "agent": None})

	def test_stripe_signature(self):
		import hashlib
		import hmac

		payload = b'{"type":"invoice.paid"}'
		ts = int(time.time())
		good = hmac.new(b"whsec", f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
		self.assertTrue(verify_stripe_signature(payload, f"t={ts},v1={good}", "whsec"))
		self.assertFalse(verify_stripe_signature(payload, f"t={ts},v1=deadbeef", "whsec"))
		self.assertFalse(verify_stripe_signature(payload, f"t={ts - 3600},v1={good}", "whsec"))
