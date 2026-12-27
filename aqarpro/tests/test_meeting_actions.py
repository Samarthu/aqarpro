"""Meeting "AqarPro discussion – User journey – 17.12.26": the points the server answers (openspec 0034)."""

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api import public
from aqarpro.api.account import get_account
from aqarpro.api.property import mark_cover
from aqarpro.api.publishing import approve_and_queue, cancel
from aqarpro.assistant import agent
from aqarpro.tests.factory import make_org, prepare, ready_property, verify_org
from aqarpro.utils.publication import live_properties, publication


class TestPublication(IntegrationTestCase):
	"""Point 9: "published" means what the public website shows, not the status a first publication left behind."""

	def setUp(self):
		self.org, self.owner = make_org()
		verify_org(self.org)
		self.home = ready_property(self.org)
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		self.jobs = approve_and_queue(name=self.home, expected_revision=1, destinations=["property-finder"], approved=True)["jobs"]

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_a_queued_home_is_live_and_a_withdrawn_one_is_not(self):
		doc = frappe.get_doc("Aqar Property", self.home)
		self.assertEqual(publication(doc)["state"], "live")
		self.assertIn(self.home, live_properties(self.org))
		cancel(job_id=self.jobs[0]["id"])
		doc.reload()

		state = publication(doc)
		self.assertEqual((state["live"], state["state"]), (False, "withdrawn"))  # ...the answer does not
		self.assertNotIn(self.home, live_properties(self.org))

	def test_the_assistant_is_told_the_publication(self):
		facts = agent.describe(frappe.get_doc("Aqar Property", self.home))
		self.assertTrue(facts["publication"]["live"])
		self.assertEqual(facts["publication"]["destinations"], {"Property Finder": "queued"})

	def test_a_suspended_company_is_not_live(self):
		frappe.db.set_value("CRM Organization", self.org, "custom_org_status", "suspended")
		self.assertFalse(publication(frappe.get_doc("Aqar Property", self.home))["live"])

	def test_public_homes_say_when_they_were_listed(self):
		frappe.set_user("Guest")
		home = next(p for p in public.list_properties(organization=self.org) if p["id"] == self.home)
		self.assertTrue(home["listed_at"])

	def test_public_homes_name_only_the_portals_they_reached(self):
		frappe.set_user("Guest")
		job = self.jobs[0]["id"]
		for status, portals in (
			("queued", []),
			("retry-wait", []),
			("in-feed", [{"id": "property-finder", "live": False}]),
			("accepted", [{"id": "property-finder", "live": True}]),
		):
			frappe.db.set_value("Aqar Publishing Job", job, "status", status)
			self.assertEqual(public.get_property(self.home)["portals"], portals, status)
		# Meta's catalogue feeds adverts; it is not a place where people look for homes.
		frappe.db.set_value("Aqar Publishing Job", job, "destination", "meta-catalog")
		self.assertEqual(public.get_property(self.home)["portals"], [])


class TestCoverPhoto(IntegrationTestCase):
	"""Points 7 and 8: the first uploaded photo is the cover in any room, never a floor plan."""

	def test_first_photo_in_any_room_is_the_cover(self):
		org, _owner = make_org()
		doc = frappe.get_doc("Aqar Property", ready_property(org))
		for row, (room, kind, order) in zip(doc.media, (("Other", "image", 2), ("Bedroom", "image", 1), ("Kitchen", "image", 3), ("Floor plan", "floor-plan", 0))):
			row.room, row.kind, row.sort_order = room, kind, order
		mark_cover(doc)
		self.assertEqual([row.is_cover for row in doc.media], [0, 1, 0, 0])
		doc.media[1].image = ""  # not uploaded: the next photo takes over
		mark_cover(doc)
		self.assertEqual([row.is_cover for row in doc.media], [1, 0, 0, 0])


class TestAccountCompany(IntegrationTestCase):
	"""Point 11: the account page's assistant works for the member's company."""

	def test_account_names_the_company(self):
		org, owner = make_org()
		frappe.set_user(owner)
		try:
			account = get_account()
		finally:
			frappe.set_user("Administrator")
		self.assertEqual((account["advertiser"], account["organization"]), (True, org))
