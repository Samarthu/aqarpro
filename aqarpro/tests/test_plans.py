"""The AqarPro price list: who sees which plan, who may choose it, and the move from the three example plans."""

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api.admin import configure_plan
from aqarpro.api.billing import apply_plan_change
from aqarpro.api.organizations import create_organization_records
from aqarpro.api.public import list_plans
from aqarpro.patches.v1_0 import qatar_plan_prices
from aqarpro.serializers import organization_dto
from aqarpro.tests.factory import make_org, make_user, unique
from aqarpro.utils.errors import AqarForbiddenError, AqarValidationError


def _plan_name(code: str) -> str:
	return frappe.db.get_value("Aqar Subscription Plan", {"plan_code": code})


class TestPlans(IntegrationTestCase):
	def tearDown(self):
		frappe.set_user("Administrator")
		frappe.db.rollback()  # one test's prices must not reach the next
		frappe.clear_document_cache("Aqar Subscription Plan")  # the rollback does not reach the cache

	def _new(self, organization_type: str) -> str:
		user = make_user()
		return create_organization_records(
			user=user, email=user, full_name="Owner", name=unique("Plan"), name_ar="", organization_type=organization_type, country="QA"
		)

	def test_pricing_page_shows_the_price_list_without_freelancer_plans(self):
		frappe.set_user("Guest")
		self.assertEqual(
			[(p["label"], p["monthlyQar"], p["priceFrom"]) for p in list_plans()],
			[
				("Starter", 179, False),
				("Agency Starter", 499, True),
				("Agency Professional", 999, True),
				("Agency Business", 1999, True),
				("Enterprise", 4000, True),
			],
		)

	def test_trial_starts_on_the_smallest_plan_of_the_family(self):
		for organization_type, plan in (("landlord", "starter"), ("agency", "agency-starter"), ("developer", "agency-starter"), ("property-manager", "agency-starter")):
			self.assertEqual(organization_dto(self._new(organization_type))["plan"], plan)

	def test_company_chooses_within_its_family_and_enterprise_needs_aqarpro(self):
		org, owner = make_org("agency-starter")
		frappe.set_user(owner)
		apply_plan_change(organization=org, plan="agency-professional")
		for plan in ("starter", "pro", "enterprise"):
			with self.assertRaises(AqarValidationError):
				apply_plan_change(organization=org, plan=plan)
		frappe.set_user("Administrator")
		apply_plan_change(organization=org, plan="enterprise")
		self.assertEqual(organization_dto(org)["plan"], "enterprise")

	def test_price_set_by_staff_is_the_price_on_the_website(self):
		plan = next(p for p in list_plans() if p["id"] == "agency-starter")
		terms = {k: plan[k] for k in ("listingLimit", "connectorLimit", "aiCredits", "seats")}
		configure_plan("agency-starter", {**terms, "monthlyQar": 599, "priceFrom": False})
		shown = next(p for p in list_plans() if p["id"] == "agency-starter")
		self.assertEqual((shown["monthlyQar"], shown["priceFrom"], shown["onWebsite"]), (599, False, True))
		with self.assertRaisesRegex(AqarValidationError, "0 means free"):
			configure_plan("agency-starter", {**terms, "monthlyQar": None})
		_org, owner = make_org("agency-starter")
		frappe.set_user(owner)
		with self.assertRaises(AqarForbiddenError):
			configure_plan("agency-starter", {**terms, "monthlyQar": 1})

	def test_old_sites_move_to_the_price_list_and_keep_edited_prices(self):
		agency, _owner = make_org("starter")
		owner_org, _owner = make_org("starter", organization_type="landlord")
		frappe.db.set_value("Aqar Subscription Plan", _plan_name("agency"), {"monthly_price_qar": 1800, "max_active_listings": 0})
		frappe.db.set_value("Aqar Subscription Plan", _plan_name("pro"), {"monthly_price_qar": 800, "max_active_listings": 40})
		qatar_plan_prices.execute()
		business = frappe.get_doc("Aqar Subscription Plan", _plan_name("agency"))
		self.assertEqual((business.name, business.monthly_price_qar, business.max_active_listings), ("Agency Business", 1999, 200))
		edited = frappe.get_doc("Aqar Subscription Plan", _plan_name("pro"))
		self.assertEqual((edited.monthly_price_qar, edited.max_active_listings), (800, 40))
		self.assertEqual(organization_dto(agency)["plan"], "agency-starter")
		self.assertEqual(organization_dto(owner_org)["plan"], "starter")
