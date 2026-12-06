import json
from xml.etree import ElementTree

import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils.password import get_decrypted_password

from aqarpro.api import feeds
from aqarpro.api.publishing import approve_and_queue, cancel
from aqarpro.tests.factory import make_org, prepare, ready_property, verify_org


class TestFeeds(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("pro")
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		verify_org(self.org)
		self.pid = ready_property(self.org)
		frappe.set_user(self.owner)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _token(self, destination):
		name = frappe.db.get_value("Aqar Feed Access", {"organization": self.org, "destination": destination, "is_active": 1})
		return get_decrypted_password("Aqar Feed Access", name, "token")

	def _fetch(self, token, fmt="xml"):
		frappe.set_user("Guest")
		try:
			feeds.feed(token=token, format=fmt)
			return frappe.local.response.filecontent
		finally:
			frappe.set_user(self.owner)

	def test_property_finder_feed_contains_queued_snapshot(self):
		result = approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		job_id = result["jobs"][0]["id"]
		xml = self._fetch(self._token("property-finder"))
		root = ElementTree.fromstring(xml)
		self.assertEqual(root.tag, "list")
		self.assertEqual(root.find("property/reference_number").text, self.pid)
		self.assertEqual(root.find("property/offering_type").text, "RR")
		self.assertEqual(frappe.db.get_value("Aqar Publishing Job", job_id, "status"), "in-feed")

	def test_edits_after_approval_do_not_leak(self):
		approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		frappe.db.set_value("Aqar Property", self.pid, "title_en", "Unapproved edit")
		data = json.loads(self._fetch(self._token("property-finder"), "json"))
		self.assertEqual(data["items"][0]["title_en"], "Marina view apartment")

	def test_cancelled_job_leaves_feed(self):
		job = approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)["jobs"][0]
		cancel(job_id=job["id"])
		data = json.loads(self._fetch(self._token("property-finder"), "json"))
		self.assertEqual(data["items"], [])

	def test_rotation_revokes_old_token(self):
		old = self._token("property-finder")
		feeds.rotate_feed_token(organization=self.org, destination="property-finder")
		new = self._token("property-finder")
		self.assertNotEqual(old, new)
		with self.assertRaises(frappe.PermissionError):
			self._fetch(old)
		self.assertTrue(self._fetch(new))

	def test_blocked_destination_creates_blocked_job(self):
		result = approve_and_queue(name=self.pid, expected_revision=1, destinations=["qatar-living"], approved=True)
		job = result["jobs"][0]
		self.assertEqual(job["serverStatus"], "blocked")
		self.assertIn("Connector setup missing", job["missing"])

	def test_csv_injection_guard(self):
		frappe.db.set_value("Aqar Property", self.pid, "title_en", "=HYPERLINK(\"x\")")
		approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		csv = self._fetch(self._token("property-finder"), "csv").decode("utf-8-sig")
		self.assertIn("'=HYPERLINK", csv)

	def test_rejected_agency_leaves_feeds_and_public_pages(self):
		from aqarpro.api import public

		approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		token = self._token("property-finder")
		frappe.db.set_value("CRM Organization", self.org, "custom_verification_status", "rejected")
		with self.assertRaises(frappe.PermissionError):
			self._fetch(token)
		self.assertNotIn(self.org, [p["organizationId"] for p in public.list_properties(limit=50)])
