from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.ai.gateway import Provider
from aqarpro.api import campaigns, property as prop_api
from aqarpro.api.ai import generate_listing_copy
from aqarpro.api.connectors import get_connector_catalog
from aqarpro.api.workspace import bootstrap
from aqarpro.tests.factory import make_org, prepare, ready_property, verify_org
from aqarpro.utils.errors import AqarCapacityError
from aqarpro.utils.quotas import week_start


def campaign_input(pid):
	return {
		"propertyId": pid, "objective": "enquiries", "channel": "google-ads", "headlineEn": "Marina flat", "headlineAr": "شقة",
		"copyEn": "Two bedrooms at 12000 QAR.", "copyAr": "غرفتان", "assetIds": ["M1"], "startDate": "2026-12-01", "endDate": "2026-12-20",
		"mediaBudget": 300, "serviceFee": 50, "targeting": "broad-housing", "conversionGoal": "enquiry", "adminRequired": False,
		"checklist": {"housing": True, "factual": True, "rights": True, "providerLimitations": True},
	}


class TestCatalogCampaignsAI(IntegrationTestCase):
	def setUp(self):
		# Freelancer Premium: Meta included, 30 AI credits a week.
		self.org, self.owner = make_org("freelancer-premium", organization_type="broker")
		verify_org(self.org)
		self.pid = ready_property(self.org)
		patcher = patch("aqarpro.ai.gateway.platform_provider", return_value=Provider("template"))
		patcher.start()
		self.addCleanup(patcher.stop)
		frappe.set_user(self.owner)

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_catalog_marks_plan(self):
		catalog = {c["id"]: c for c in get_connector_catalog(organization=self.org)}
		self.assertTrue(catalog["meta-catalog"]["onPlan"])
		self.assertTrue(catalog["property-finder"]["portalQuota"])

	def test_bootstrap_shape(self):
		state = bootstrap(organization=self.org)
		self.assertIn(self.pid, state["properties"])
		self.assertEqual(state["organization"]["activeOrganizationId"], self.org)
		self.assertEqual(state["organization"]["actor"], "broker")
		self.assertEqual(state["plan"], "freelancer-premium")

	def test_ai_template_copy_consumes_credit(self):
		out = generate_listing_copy(property_name=self.pid)
		self.assertEqual(out["provider"], "template")
		self.assertTrue(out["proposal"]["descriptionAr"])
		self.assertEqual(out["credits"]["used"], 1)

	def test_ai_credit_limit(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Aqar Subscription", {"organization": self.org}, {"ai_credits_used": 30, "credit_week_start": week_start()})
		frappe.set_user(self.owner)
		with self.assertRaises(AqarCapacityError):
			generate_listing_copy(property_name=self.pid)

	def test_campaign_approval_flow_and_invalidation(self):
		c = campaigns.command(organization=self.org, command={"type": "create", "input": campaign_input(self.pid), "role": "editor"})["campaign"]
		self.assertTrue(c["input"]["adminRequired"])  # organization default requires AqarPro approval
		c = campaigns.command(command={"type": "transition", "id": c["id"], "revision": c["revision"], "action": "submit-policy", "role": "editor"})["campaign"]
		c = campaigns.command(command={"type": "transition", "id": c["id"], "revision": c["revision"], "action": "review-policy", "role": "policy-reviewer"})["campaign"]
		self.assertEqual(c["status"], "policy-reviewed")
		with self.assertRaises(frappe.PermissionError):
			campaigns.command(command={"type": "transition", "id": c["id"], "revision": c["revision"], "action": "approve-admin", "role": "admin"})
		prop_api.revise(name=self.pid, expected_revision=1, changes={"facts": {"priceQar": 13000}}, action="Price changed")
		refreshed = campaigns.campaign_dto(c["id"])
		self.assertEqual(refreshed["status"], "draft")
		self.assertIsNone(refreshed["policy"])
