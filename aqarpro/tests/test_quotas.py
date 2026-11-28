import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api.billing import apply_plan_change
from aqarpro.api.organizations import change_member, invite_member
from aqarpro.api.publishing import approve_and_queue
from aqarpro.tests.factory import make_org, prepare, ready_property
from aqarpro.utils.errors import AqarCapacityError, AqarConflictError
from aqarpro.utils.quotas import usage


class TestQuotasAndOrganizations(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("starter")

	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.flags.aqar_idempotency_key = None

	def test_starter_portal_quota(self):
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		with self.assertRaises(AqarCapacityError):
			prepare(self.org, "qatar-living")

	def test_starter_excludes_meta(self):
		frappe.set_user(self.owner)
		with self.assertRaises(AqarCapacityError):
			prepare(self.org, "meta-catalog")

	def test_listing_quota(self):
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		for _ in range(3):
			pid = ready_property(self.org)
			frappe.set_user(self.owner)
			result = approve_and_queue(name=pid, expected_revision=1, destinations=["property-finder"], approved=True)
			self.assertEqual(result["jobs"][0]["serverStatus"], "queued")
		pid = ready_property(self.org)
		frappe.set_user(self.owner)
		with self.assertRaises(AqarCapacityError):
			approve_and_queue(name=pid, expected_revision=1, destinations=["property-finder"], approved=True)
		self.assertEqual(usage(self.org)["listings"], 3)

	def test_downgrade_blocked_by_usage(self):
		frappe.set_user("Administrator")
		frappe.db.set_value("Aqar Subscription", {"organization": self.org}, "plan", frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "pro"}))
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		prepare(self.org, "qatar-living")
		with self.assertRaises(AqarCapacityError):
			apply_plan_change(organization=self.org, plan="starter")

	def test_seat_quota_and_last_owner(self):
		frappe.set_user(self.owner)
		with self.assertRaises(AqarCapacityError):
			invite_member(organization=self.org, email="seat2@example.com", role="agent")
		owner_membership = frappe.get_doc("Aqar Membership", {"organization": self.org, "user": self.owner})
		with self.assertRaises(frappe.ValidationError):
			change_member(member_id=owner_membership.name, revision=owner_membership.revision, role="manager", status="active-demo")

	def test_idempotency_replay_and_conflict(self):
		frappe.set_user(self.owner)
		frappe.flags.aqar_idempotency_key = "key-1"
		first = prepare(self.org, "property-finder")
		again = prepare(self.org, "property-finder")
		self.assertEqual(first, again)
		from aqarpro.api.connectors import prepare_connector

		with self.assertRaises(AqarConflictError):
			prepare_connector(organization=self.org, connector_id="ga4", prepared=True, acknowledged=True)
