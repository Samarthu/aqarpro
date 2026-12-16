# Copyright (c) 2026, samarth.upare@com and contributors

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api.onboarding import build_checklist
from aqarpro.api.organizations import signup
from aqarpro.tests.factory import unique
from aqarpro.utils.errors import AqarValidationError


class TestSignupOnboarding(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")

	def test_signup_requires_consents(self):
		frappe.set_user("Guest")
		email = f"{unique('signup')}@example.com"
		with self.assertRaises(AqarValidationError):
			signup(
				email=email,
				full_name="Signup User",
				password="password-10+",
				organization_name=unique("Org"),
				consents={"terms": True, "privacy": False},
			)

	def test_broker_signup_allowed(self):
		frappe.set_user("Guest")
		email = f"{unique('broker')}@example.com"
		result = signup(
			email=email,
			full_name="Broker User",
			password="password-10+",
			organization_name=unique("BrokerOrg"),
			organization_type="broker",
			consents={"terms": True, "privacy": True},
		)
		self.assertTrue(result["ok"])

	def test_signup_records_consents_and_checklist(self):
		frappe.set_user("Guest")
		email = f"{unique('ok')}@example.com"
		org_name = unique("GoodOrg")
		result = signup(
			email=email,
			full_name="Good User",
			password="password-10+",
			organization_name=org_name,
			organization_type="developer",
			consents={"terms": True, "privacy": True, "marketing": True},
			plan_code="starter",
		)
		self.assertTrue(result["ok"])
		self.assertEqual(result["onboarding"]["nextStep"], "checklist")
		org = result["organizationId"]
		self.assertTrue(frappe.db.exists("Aqar Consent", {"user": email, "organization": org, "purpose": "terms"}))
		checklist = build_checklist(org, email)
		self.assertGreaterEqual(checklist["total"], 6)
		self.assertTrue(checklist["steps"][0]["done"])