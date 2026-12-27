# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Gaps found on the live site before launch (maxpro/openspec/changes/0033-launch-gaps)."""

from __future__ import annotations

import json
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro import demo
from aqarpro.api import public
from aqarpro.api.account import get_account
from aqarpro.api.onboarding import accept_terms, build_checklist
from aqarpro.api.organizations import become_developer, change_member, invite_member, update_profile, update_settings
from aqarpro.api.project import create as create_project
from aqarpro.api.publishing import approve_and_queue
from aqarpro.serializers import organization_dto
from aqarpro.tests.factory import add_member, make_org, make_user, prepare, ready_property, verify_org
from aqarpro.utils import consent
from aqarpro.utils.errors import AqarForbiddenError, AqarValidationError


class LaunchCase(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("pro")
		frappe.set_user(self.owner)

	def tearDown(self):
		frappe.set_user("Administrator")

	def profile(self, **changes):
		dto = organization_dto(self.org)
		base = {"name": dto["name"], "organization_type": dto["type"], "country": dto["country"]}
		return update_profile(organization=self.org, revision=dto["revision"], **{**base, **changes})

	def settings(self, **changes):
		dto = organization_dto(self.org)
		settings = {"approvalRequired": True, "leadNotifications": True, "locale": "en", **changes}
		return update_settings(organization=self.org, revision=dto["revision"], settings=settings)["organization"]["settings"]


class TestTerms(LaunchCase):
	def step(self):
		return next(s for s in build_checklist(self.org, self.owner)["steps"] if s["id"] == "consent")

	def rows(self):
		return frappe.get_all("Aqar Consent", filters={"organization": self.org}, fields=["user", "purpose", "granted", "source", "source_page", "policy_version"])

	def test_an_older_account_accepts_once(self):
		self.assertEqual((self.step()["done"], self.step()["href"]), (False, "/workspace/setup"))
		for _ in range(2):
			check = accept_terms(organization=self.org, source_page="/en/workspace/setup")
		self.assertTrue(next(s for s in check["steps"] if s["id"] == "consent")["done"])
		self.assertEqual(sorted(r.purpose for r in self.rows()), ["privacy", "terms"])
		for row in self.rows():
			self.assertEqual((row.user, row.granted, row.source, row.source_page), (self.owner, 1, "account", "/en/workspace/setup"))
			self.assertTrue(row.policy_version)

	def test_a_new_text_is_asked_again(self):
		accept_terms(organization=self.org)
		with patch.object(consent, "POLICY_VERSION", "2099-01"):
			self.assertFalse(self.step()["done"])

	def test_both_texts_are_needed(self):
		consent.record_consent(purpose="terms", granted=True, source="signup", user=self.owner, organization=self.org)
		self.assertFalse(self.step()["done"])
		accept_terms(organization=self.org)
		self.assertTrue(self.step()["done"])

	def test_nobody_accepts_for_another_company(self):
		for user in (make_user(), "Administrator"):
			frappe.set_user(user)
			with self.assertRaises(AqarForbiddenError):
				accept_terms(organization=self.org)
		self.assertEqual(self.rows(), [])


class TestRolesAndCountry(LaunchCase):
	def test_only_team_roles_can_be_given(self):
		for role in ("landlord", "broker"):
			with self.assertRaises(AqarValidationError):
				invite_member(organization=self.org, email="someone@example.com", role=role)
		agent = frappe.get_doc("Aqar Membership", {"organization": self.org, "user": add_member(self.org, "agent")})
		frappe.set_user(self.owner)
		with self.assertRaises(AqarValidationError):
			change_member(member_id=agent.name, revision=agent.revision, role="broker", status="active-demo")

	def test_a_member_who_has_an_older_role_keeps_it(self):
		broker = frappe.get_doc("Aqar Membership", {"organization": self.org, "user": add_member(self.org, "broker")})
		frappe.set_user(self.owner)
		member = change_member(member_id=broker.name, revision=broker.revision, role="broker", status="active-demo", available=False)["member"]
		self.assertEqual(member["role"], "broker")

	def test_a_company_cannot_move_out_of_the_launch_country(self):
		for country in ("AE", "SA"):
			with self.assertRaises(AqarValidationError):
				self.profile(country=country)
		frappe.db.set_value("CRM Organization", self.org, "custom_country", "AE")
		self.assertEqual(self.profile(name_ar="عقار")["organization"]["country"], "AE")
		self.assertEqual(self.profile(country="QA")["organization"]["country"], "QA")
		with patch.dict(frappe.local.conf, {"aqarpro_launch_country": ""}):
			self.assertEqual(self.profile(country="SA")["organization"]["country"], "SA")

	def test_an_agency_becomes_a_developer_on_purpose_and_keeps_its_plan(self):
		# openspec 0035: a step of its own, for the owner only.
		verify_org(self.org)
		before = organization_dto(self.org)
		frappe.set_user(add_member(self.org, "manager"))
		with self.assertRaises(AqarForbiddenError):
			become_developer(organization=self.org, revision=before["revision"])
		self.assertFalse(get_account()["canBecomeDeveloper"])
		frappe.set_user(self.owner)
		with self.assertRaises(AqarForbiddenError):
			create_project(organization=self.org, facts={"nameEn": "Too early"})
		self.assertTrue(get_account()["canBecomeDeveloper"])
		after = become_developer(organization=self.org, revision=before["revision"])["organization"]
		self.assertEqual((after["type"], after["plan"], after["verification"]), ("developer", before["plan"], "verified"))
		self.assertFalse(get_account()["canBecomeDeveloper"])
		with self.assertRaises(AqarValidationError):
			become_developer(organization=self.org, revision=after["revision"])
		self.assertEqual(self.profile(organization_type="agency")["organization"]["type"], "agency")  # nothing to lose yet
		become_developer(organization=self.org, revision=organization_dto(self.org)["revision"])
		create_project(organization=self.org, facts={"nameEn": "First Tower"})
		with self.assertRaises(AqarValidationError):
			self.profile(organization_type="agency")

	def test_one_person_accounts_are_not_switched(self):
		owner_org, owner = make_org("pro", organization_type="landlord")
		frappe.set_user(owner)
		self.assertFalse(get_account()["canBecomeDeveloper"])
		with self.assertRaises((AqarValidationError, AqarForbiddenError)):
			become_developer(organization=owner_org, revision=organization_dto(owner_org)["revision"])

	def test_the_profile_form_does_not_make_a_developer(self):
		with self.assertRaises(AqarValidationError):
			self.profile(organization_type="developer")
		self.assertEqual(self.profile(organization_type="broker")["organization"]["type"], "broker")


class TestPublicListing(LaunchCase):
	def setUp(self):
		super().setUp()
		frappe.set_user("Administrator")
		verify_org(self.org)
		self.home = ready_property(self.org)
		agent = add_member(self.org, "agent")
		# Unique per test: the class shares one transaction, and mobile_no is unique.
		self.mobile = "+9745" + str(abs(hash(self.home)))[:7].rjust(7, "0")
		frappe.db.set_value("User", agent, "mobile_no", self.mobile)
		frappe.db.set_value("Aqar Property", self.home, "assigned_agent", agent)
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		approve_and_queue(name=self.home, expected_revision=1, destinations=["property-finder"], approved=True)

	def advertiser(self):
		return public.get_property(self.home)["advertiser"]

	def test_badge_and_number_follow_the_company_not_the_old_snapshot(self):
		self.assertEqual((self.advertiser()["verified"], self.advertiser()["whatsapp"]), (True, None))
		self.assertEqual(self.settings(publicWhatsapp="5551 2345")["publicWhatsapp"], "+97455512345")
		self.assertEqual(self.advertiser()["whatsapp"], "97455512345")
		# An older website does not send the number: saving other settings must not remove it.
		self.assertEqual(self.settings(locale="ar")["publicWhatsapp"], "+97455512345")
		self.assertEqual(self.settings(publicWhatsapp="")["publicWhatsapp"], "")
		frappe.db.set_value("CRM Organization", self.org, "custom_verification_status", "submitted")
		self.assertEqual((self.advertiser()["verified"], self.advertiser()["whatsapp"]), (False, None))

	def test_a_wrong_number_is_refused(self):
		with self.assertRaises(AqarValidationError):
			self.settings(publicWhatsapp="call me")

	def test_no_private_detail_is_published(self):
		self.assertIn(self.mobile[-8:], frappe.db.get_value("Aqar Publishing Job", {"property": self.home}, "payload_snapshot"))
		frappe.set_user("Guest")
		home = public.get_property(self.home)
		self.assertNotIn("agent", home)
		self.assertNotIn(self.mobile[-8:], json.dumps(home, default=str))
		self.assertEqual(set(home["advertiser"]), {"name", "license", "verified", "whatsapp"})

	def test_a_report_reaches_staff_once(self):
		frappe.set_user("Administrator")  # setUp ends as the owner, who may not give roles
		staff = make_user()
		frappe.get_doc("User", staff).add_roles("Aqar Platform Admin")
		frappe.set_user("Guest")
		for details in ("<script>alert(1)</script> wrong rent", "wrong size", "wrong size", ""):
			self.assertEqual(public.report_property(self.home, "details", details), {"ok": True})
		# get_list, not get_all: what this person can really see on the desk.
		frappe.set_user(staff)
		todos = frappe.get_list("ToDo", filters={"description": ("like", f"%Listing report {self.home}%")}, fields=["description", "status", "reference_name"])
		self.assertEqual([(t.status, t.reference_name) for t in todos], [("Open", None)])
		self.assertIn("wrong rent", todos[0].description)
		self.assertEqual(todos[0].description.count("wrong size"), 1)
		self.assertNotIn("<script", todos[0].description)
		frappe.set_user(self.owner)
		self.assertEqual(frappe.get_list("ToDo", filters={"description": ("like", f"%Listing report {self.home}%")}), [])

	def test_a_report_needs_a_published_listing_and_a_known_reason(self):
		frappe.set_user("Guest")
		with self.assertRaises(AqarValidationError):
			public.report_property(self.home, "because")
		with self.assertRaises(frappe.DoesNotExistError):
			public.report_property("AQ-000000000", "details")


class TestDemoListingNumbers(IntegrationTestCase):
	def test_demo_properties_get_short_numbers(self):
		org, owner = make_org("pro")
		frappe.set_user(owner)
		self.addCleanup(frappe.set_user, "Administrator")
		self.assertRegex(demo._build_property(org, demo.PROPERTIES["Pearl Coast Realty"][-1]), r"^AQ-\d{9}$")
