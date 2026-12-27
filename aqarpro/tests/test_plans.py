"""The AqarPro price list (Product and Commercial Blueprint v1): who sees which plan, who may choose it, and the move to it."""

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api.admin import configure_plan
from aqarpro.api.billing import apply_plan_change
from aqarpro.api.organizations import create_organization_records
from aqarpro.api.public import list_plans
from aqarpro.patches.v1_0 import blueprint_plans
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

	def test_pricing_page_shows_the_blueprint_price_list(self):
		frappe.set_user("Guest")
		self.assertEqual(
			[(p["label"], p["monthlyQar"], p["annualQar"], p["priceFrom"]) for p in list_plans()],
			[
				("Freelancer Free", 0, None, False),
				("Freelancer Advance", 199, 1990, False),
				("Freelancer Premium", 399, 3990, False),
				("Agency Advance", 699, 6990, False),
				("Agency Premium", 1299, 12990, False),
				("Agency Custom", 2499, None, True),
				("Developer Custom", None, None, False),
			],
		)

	def test_free_plan_has_no_portal_and_no_ai(self):
		free = next(p for p in list_plans() if p["id"] == "freelancer-starter")
		self.assertEqual((free["connectorLimit"], free["aiCredits"], free["meta"]), (0, 0, False))
		custom = next(p for p in list_plans() if p["id"] == "enterprise")
		self.assertEqual((custom["connectorLimit"], custom["aiCredits"], custom["selfService"]), (None, None, False))

	def test_trial_starts_on_the_smallest_plan_of_the_family(self):
		for organization_type, plan in (
			("landlord", "freelancer-starter"),
			("broker", "freelancer-starter"),
			("agency", "agency-starter"),
			("property-manager", "agency-starter"),
			("developer", "developer"),
		):
			self.assertEqual(organization_dto(self._new(organization_type))["plan"], plan)

	def test_company_chooses_within_its_family_and_custom_needs_aqarpro(self):
		org, owner = make_org("agency-starter")
		frappe.set_user(owner)
		apply_plan_change(organization=org, plan="agency")
		for plan in ("freelancer-starter", "pro", "enterprise", "developer"):
			with self.assertRaises(AqarValidationError):
				apply_plan_change(organization=org, plan=plan)
		frappe.set_user("Administrator")
		apply_plan_change(organization=org, plan="enterprise")
		self.assertEqual(organization_dto(org)["plan"], "enterprise")

	def test_owners_choose_freelancer_plans(self):
		org, owner = make_org("freelancer-starter", organization_type="landlord")
		frappe.set_user(owner)
		apply_plan_change(organization=org, plan="pro")
		with self.assertRaises(AqarValidationError):
			apply_plan_change(organization=org, plan="agency-starter")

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

	def test_blueprint_patch_restores_prices_and_moves_companies_to_their_family(self):
		agency, _owner = make_org("agency")
		owner_org, _owner = make_org("agency-starter", organization_type="landlord")
		developer, _owner = make_org("agency-starter", organization_type="developer")
		frappe.db.set_value("Aqar Subscription Plan", _plan_name("agency"), {"monthly_price_qar": 1999, "weekly_ai_credits": 500})
		blueprint_plans.apply()
		premium = frappe.get_doc("Aqar Subscription Plan", _plan_name("agency"))
		self.assertEqual((premium.name, premium.monthly_price_qar, premium.annual_price_qar, premium.weekly_ai_credits), ("Agency Premium", 1299, 12990, 100))
		self.assertEqual(organization_dto(agency)["plan"], "agency")
		self.assertEqual(organization_dto(owner_org)["plan"], "freelancer-starter")
		self.assertEqual(organization_dto(developer)["plan"], "agency-starter")  # AqarPro agrees Developer Custom first
