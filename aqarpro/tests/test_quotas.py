import frappe
from frappe.tests import IntegrationTestCase
from frappe.utils import add_days, today

from aqarpro.api.billing import apply_plan_change, get_entitlements
from aqarpro.api.organizations import change_member, invite_member
from aqarpro.api.publishing import approve_and_queue
from aqarpro.patches.v1_0 import set_assistant_allowance
from aqarpro.tests.factory import add_member, make_org, prepare, ready_property, verify_org
from aqarpro.utils.errors import AqarCapacityError, AqarConflictError, AqarValidationError
from aqarpro.utils.quotas import (
	ai_usage,
	ai_warning_level,
	check_assistant_allowance,
	count_assistant_turn,
	lock_subscription,
	reserve_ai_credits,
	roll_all_periods,
	roll_period_if_needed,
	usage,
	week_start,
)


class TestQuotasAndOrganizations(IntegrationTestCase):
	def setUp(self):
		# Freelancer Advance: one portal, one seat, no Meta, 300 assistant messages.
		self.org, self.owner = make_org("pro")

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
		plan = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "pro"})
		frappe.db.set_value("Aqar Subscription Plan", plan, "max_active_listings", 3)
		frappe.clear_document_cache("Aqar Subscription Plan", plan)
		self.addCleanup(frappe.clear_document_cache, "Aqar Subscription Plan", plan)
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
		frappe.db.set_value("Aqar Subscription", {"organization": self.org}, "plan", frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "agency"}))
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
			for code in ("freelancer-starter", "pro", "agency")
		}
		for name in plans.values():
			original = frappe.db.get_value("Aqar Subscription Plan", name, "monthly_assistant_messages")
			self.addCleanup(frappe.db.set_value, "Aqar Subscription Plan", name, "monthly_assistant_messages", original)
		frappe.db.set_value("Aqar Subscription Plan", plans["freelancer-starter"], "monthly_assistant_messages", 0)
		frappe.db.set_value("Aqar Subscription Plan", plans["pro"], "monthly_assistant_messages", 999)
		frappe.db.set_value("Aqar Subscription Plan", plans["agency"], "monthly_assistant_messages", 0)
		set_assistant_allowance.execute()
		values = {
			code: frappe.db.get_value("Aqar Subscription Plan", name, "monthly_assistant_messages")
			for code, name in plans.items()
		}
		self.assertEqual(values, {"freelancer-starter": 100, "pro": 999, "agency": 5000})

	def test_entitlements_include_assistant(self):
		self.assertEqual(get_entitlements(organization=self.org)["assistant"], {"used": 0, "limit": 300})


class TestWeeklyAiCredits(IntegrationTestCase):
	"""Meeting 17.12.26, points 18 and 22: one pool per company, renewed every Sunday, warnings at 75/90/100%."""

	def setUp(self):
		self.org, self.owner = make_org("pro")  # 10 credits a week
		self.sub = frappe.db.get_value("Aqar Subscription", {"organization": self.org})

	def tearDown(self):
		frappe.set_user("Administrator")

	def test_week_starts_on_sunday(self):
		self.assertEqual(str(week_start("2026-12-22")), "2026-12-20")  # Tuesday -> Sunday
		self.assertEqual(str(week_start("2026-12-20")), "2026-12-20")  # Sunday itself
		self.assertEqual(str(week_start("2026-12-26")), "2026-12-20")  # Saturday

	def test_pool_is_shared_and_stops_at_the_limit(self):
		reserve_ai_credits(self.org, 9)
		reserve_ai_credits(self.org, 1)
		with self.assertRaisesRegex(AqarCapacityError, "renew on Sunday"):
			reserve_ai_credits(self.org, 1)
		self.assertEqual(ai_usage(self.org)["left"], 0)

	def test_a_new_week_starts_full(self):
		reserve_ai_credits(self.org, 10)
		frappe.db.set_value("Aqar Subscription", self.sub, "credit_week_start", add_days(week_start(), -7))
		self.assertEqual(usage(self.org)["credits"], 0)
		reserve_ai_credits(self.org, 1)
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self.sub, "ai_credits_used"), 1)

	def test_daily_job_renews_the_pool(self):
		frappe.db.set_value("Aqar Subscription", self.sub, {"credit_week_start": add_days(week_start(), -7), "ai_credits_used": 8})
		roll_all_periods()
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self.sub, ["ai_credits_used", "credit_week_start"]), (0, week_start()))

	def test_owners_are_warned_once_per_level(self):
		self.assertEqual([ai_warning_level(n, 10) for n in (7, 8, 9, 10)], [0, 75, 90, 100])
		reserve_ai_credits(self.org, 8)
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self.sub, "ai_alert_level"), 75)
		reserve_ai_credits(self.org, 1)
		reserve_ai_credits(self.org, 1)
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self.sub, "ai_alert_level"), 100)
		self.assertEqual(ai_usage(self.org)["warning"], 100)

	def test_a_plan_without_credits_refuses(self):
		plan = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "freelancer-starter"})
		frappe.db.set_value("Aqar Subscription", self.sub, "plan", plan)
		with self.assertRaisesRegex(AqarCapacityError, "not included"):
			reserve_ai_credits(self.org, 1)

	def test_owner_sees_credits_per_member(self):
		from aqarpro.ai import gateway

		agent = add_member(self.org, "agent")
		frappe.set_user(agent)
		gateway.run(self.org, agent, "listing-copy", None, lambda provider: ({}, {}), credits=2)
		frappe.set_user(self.owner)
		members = get_entitlements(organization=self.org)["ai"]["members"]
		self.assertEqual([m["credits"] for m in members], [2])
		frappe.set_user(agent)
		self.assertNotIn("members", get_entitlements(organization=self.org)["ai"])

	def test_yearly_billing_needs_a_yearly_price(self):
		frappe.set_user(self.owner)
		apply_plan_change(organization=self.org, plan="agency", billing_cycle="Annual")
		self.assertEqual(frappe.db.get_value("Aqar Subscription", self.sub, "billing_cycle"), "Annual")
		frappe.set_user("Administrator")  # staff may assign Agency Custom, but its yearly price is agreed, not listed
		with self.assertRaisesRegex(AqarValidationError, "no yearly price"):
			apply_plan_change(organization=self.org, plan="enterprise", billing_cycle="Annual")

