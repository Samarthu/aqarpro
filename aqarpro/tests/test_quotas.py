import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from aqarpro.api.billing import apply_plan_change, get_entitlements
from aqarpro.api.organizations import change_member, invite_member
from aqarpro.api.publishing import approve_and_queue
from aqarpro.patches.v1_0 import set_assistant_allowance
from aqarpro.tests.factory import make_org, prepare, ready_property, verify_org
from aqarpro.utils.errors import AqarCapacityError, AqarConflictError
from aqarpro.utils.quotas import (
	check_assistant_allowance,
	count_assistant_turn,
	lock_subscription,
	roll_period_if_needed,
	usage,
)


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
		verify_org(self.org)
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
		frappe.db.set_value("Aqar Subscription", {"organization": self.org}, "plan", frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "agency-professional"}))
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		prepare(self.org, "qatar-living")
		with self.assertRaises(AqarCapacityError):
			apply_plan_change(organization=self.org, plan="agency-starter")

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

	def _subscription(self) -> str:
		return frappe.db.get_value("Aqar Subscription", {"organization": self.org})

	def test_assistant_allowance_blocks_at_limit(self):
		frappe.db.set_value("Aqar Subscription", self._subscription(), "assistant_messages_used", 299)
		check_assistant_allowance(self.org)
		frappe.db.set_value("Aqar Subscription", self._subscription(), "assistant_messages_used", 300)
		with self.assertRaises(AqarCapacityError):
			check_assistant_allowance(self.org)

	def test_count_assistant_turn_increments(self):
		count_assistant_turn(self.org)
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self._subscription(), "assistant_messages_used"), 1)

	def test_roll_period_resets_assistant_usage(self):
		frappe.db.set_value(
			"Aqar Subscription",
			self._subscription(),
			{"current_period_end": add_days(today(), -1), "assistant_messages_used": 50},
		)
		roll_period_if_needed(lock_subscription(self.org))
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self._subscription(), "assistant_messages_used"), 0)

	def test_patch_sets_allowance_on_existing_plans(self):
		plans = {
			code: frappe.db.get_value("Aqar Subscription Plan", {"plan_code": code})
			for code in ("starter", "pro", "agency")
		}
		for name in plans.values():
			original = frappe.db.get_value("Aqar Subscription Plan", name, "monthly_assistant_messages")
			self.addCleanup(frappe.db.set_value, "Aqar Subscription Plan", name, "monthly_assistant_messages", original)
		frappe.db.set_value("Aqar Subscription Plan", plans["starter"], "monthly_assistant_messages", 0)
		frappe.db.set_value("Aqar Subscription Plan", plans["pro"], "monthly_assistant_messages", 999)
		frappe.db.set_value("Aqar Subscription Plan", plans["agency"], "monthly_assistant_messages", 0)
		set_assistant_allowance.execute()
		values = {
			code: frappe.db.get_value("Aqar Subscription Plan", name, "monthly_assistant_messages")
			for code, name in plans.items()
		}
		self.assertEqual(values, {"starter": 300, "pro": 999, "agency": 10000})

	def test_entitlements_include_assistant(self):
		self.assertEqual(get_entitlements(organization=self.org)["assistant"], {"used": 0, "limit": 300})
