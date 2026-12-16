# Copyright (c) 2026, samarth.upare@com and contributors

from __future__ import annotations

from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.integrations.whatsapp_inbound import _handle_stop, _is_yes
from aqarpro.tests.factory import make_org, unique


class TestWhatsAppInbound(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_yes_detection(self):
		self.assertTrue(_is_yes("yes"))
		self.assertTrue(_is_yes("نعم"))

	def test_stop_revokes_lead_consent(self):
		lead = frappe.get_doc(
			{
				"doctype": "CRM Lead",
				"first_name": "Buyer",
				"lead_name": "Buyer",
				"mobile_no": "+97450001111",
				"status": "New",
				"custom_organization": self.org,
				"custom_reply_allowed": 1,
			}
		).insert(ignore_permissions=True)
		doc = frappe._dict(name="MSG-1", message_id=unique("wa"))
		with patch("aqarpro.integrations.whatsapp_inbound._reply"):
			_handle_stop(self.org, "+97450001111", doc)
		self.assertEqual(frappe.db.get_value("CRM Lead", lead.name, "custom_reply_allowed"), 0)
		self.assertTrue(
			frappe.db.exists(
				"Aqar Consent",
				{"organization": self.org, "phone": "+97450001111", "purpose": "whatsapp_contact", "granted": 0},
			)
		)