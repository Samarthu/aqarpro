import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api import property as prop_api
from aqarpro.tests.factory import add_member, make_org
from aqarpro.utils.errors import AqarConflictError, AqarForbiddenError


class TestCanonicalProperty(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org()
		self.other_org, self.other_owner = make_org()

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_create_and_revise(self):
		frappe.set_user(self.owner)
		created = prop_api.create(organization=self.org, client_id="PRP-00000000-0000-4000-8000-000000000001")
		self.assertEqual(created["id"], "PRP-00000000-0000-4000-8000-000000000001")
		self.assertEqual(created["property"]["revision"], 1)
		result = prop_api.revise(name=created["id"], expected_revision=1, changes={"facts": {"titleEn": "Villa", "priceQar": 5000}}, action="Facts edited")
		p = result["property"]
		self.assertEqual(p["revision"], 2)
		self.assertEqual(p["facts"]["titleEn"], "Villa")
		self.assertEqual(p["status"], "draft")
		self.assertEqual([h["revision"] for h in p["history"]], [1, 2])

	def test_stale_revision_conflicts(self):
		frappe.set_user(self.owner)
		pid = prop_api.create(organization=self.org)["id"]
		prop_api.revise(name=pid, expected_revision=1, changes={"facts": {"titleEn": "A"}})
		with self.assertRaises(AqarConflictError):
			prop_api.revise(name=pid, expected_revision=1, changes={"facts": {"titleEn": "B"}})

	def test_approval_marks_reviewed_and_edit_resets(self):
		frappe.set_user(self.owner)
		pid = prop_api.create(organization=self.org, facts={"titleEn": "Flat", "priceQar": 9000})["id"]
		p = prop_api.revise(name=pid, expected_revision=1, changes={}, action="Approved", approved=True)["property"]
		self.assertEqual(p["status"], "reviewed")
		self.assertTrue(p["source"]["factsReviewed"])
		p = prop_api.revise(name=pid, expected_revision=2, changes={"facts": {"priceQar": 9500}})["property"]
		self.assertEqual(p["status"], "reviewed")
		self.assertTrue(p["source"]["factsReviewed"])
		p = prop_api.revise(name=pid, expected_revision=3, changes={"facts": {"city": "Doha"}})["property"]
		self.assertEqual(p["status"], "draft")
		self.assertFalse(p["source"]["factsReviewed"])

	def test_cross_tenant_write_denied(self):
		frappe.set_user(self.owner)
		pid = prop_api.create(organization=self.org)["id"]
		frappe.set_user(self.other_owner)
		with self.assertRaises(AqarForbiddenError):
			prop_api.revise(name=pid, expected_revision=1, changes={"facts": {"titleEn": "Hijack"}})
		with self.assertRaises(AqarForbiddenError):
			prop_api.create(organization=self.org)
		with self.assertRaises(frappe.PermissionError):
			prop_api.get_property(name=pid)
		self.assertNotIn(pid, frappe.get_list("Aqar Property", pluck="name"))

	def test_agent_cannot_publish_but_can_edit(self):
		agent = add_member(self.org, "agent")
		frappe.set_user(agent)
		pid = prop_api.create(organization=self.org)["id"]
		from aqarpro.api.publishing import approve_and_queue

		with self.assertRaises(AqarForbiddenError):
			approve_and_queue(name=pid, expected_revision=1, destinations=["property-finder"], approved=True)

	def test_denials_are_audited(self):
		frappe.set_user(self.other_owner)
		with self.assertRaises(AqarForbiddenError):
			prop_api.create(organization=self.org)
		frappe.set_user("Administrator")
		self.assertTrue(frappe.db.exists("Aqar Audit Event", {"actor": self.other_owner, "outcome": "denied"}))
