# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Developer projects and units (maxpro/openspec/changes/0035-developer-projects)."""

from __future__ import annotations

import io
from unittest.mock import patch

import frappe
from frappe.tests import IntegrationTestCase
from openpyxl import Workbook
from PIL import Image
from werkzeug.test import EnvironBuilder
from werkzeug.wrappers import Request

from aqarpro.api import project as api
from aqarpro.api.crm import intake_lead
from aqarpro.api.webhooks import _organization
from aqarpro.serializers import lead_dto
from aqarpro.tests.factory import add_member, make_org, verify_org
from aqarpro.utils.errors import AqarConflictError, AqarForbiddenError, AqarValidationError

FACTS = {
	"nameEn": "Marina Heights", "nameAr": "مارينا هايتس", "descriptionEn": "Two towers.", "city": "Lusail", "district": "Lusail Marina",
	"licence": "L-1", "construction": "under-construction", "handover": "2028-06-30",
	"payments": [{"en": "Booking", "ar": "الحجز", "percent": 20}, {"en": "Handover", "ar": "", "percent": 80}],
}  # fmt: skip
UNIT = {"number": "1204", "floor": "12", "type": "Apartment", "beds": 2, "baths": 2, "areaSqm": 118, "priceQar": 1_950_000}


def upload(filename: str, content: bytes):
	request = Request(EnvironBuilder(method="POST", data={"file": (io.BytesIO(content), filename)}).get_environ())
	return patch.object(frappe.local, "request", request, create=True)


def photo() -> bytes:
	out = io.BytesIO()
	Image.new("RGB", (40, 30), "green").save(out, "JPEG")
	return out.getvalue()


class ProjectCase(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("developer", organization_type="developer")
		frappe.set_user(self.owner)

	def tearDown(self):
		frappe.set_user("Administrator")

	def project(self, **facts) -> dict:
		return api.create(organization=self.org, facts={**FACTS, **facts})

	def ready(self) -> dict:
		verify_org(self.org)
		project = self.project()
		api.save_unit(name=project["id"], unit=UNIT)
		with upload("tower.jpg", photo()):
			return api.upload_file(name=project["id"], kind="photo")

	def live(self) -> dict:
		project = self.ready()
		return api.publish(name=project["id"], expected_revision=project["revision"])


class TestWho(ProjectCase):
	def test_only_developers_have_projects(self):
		agency, owner = make_org("agency", organization_type="agency")
		frappe.set_user(owner)
		with self.assertRaises(AqarForbiddenError):
			api.create(organization=agency, facts=FACTS)

	def test_another_company_sees_and_changes_nothing(self):
		project = self.live()
		_org, stranger = make_org("developer", organization_type="developer")
		frappe.set_user(stranger)
		calls = (
			lambda: api.get_project(name=project["id"]),
			lambda: api.list_projects(organization=self.org),
			lambda: api.update(name=project["id"], expected_revision=project["revision"], facts={"nameEn": "Mine"}),
			lambda: api.save_unit(name=project["id"], unit={**UNIT, "number": "1"}),
			lambda: api.set_unit_status(unit=project["units"][0]["id"], status="sold"),
			lambda: api.remove_unit(unit=project["units"][0]["id"]),
			lambda: api.unpublish(name=project["id"]),
		)
		for call in calls:
			with self.assertRaises(frappe.PermissionError):
				call()

	def test_an_agent_prepares_but_does_not_publish(self):
		project = self.ready()
		frappe.set_user(add_member(self.org, "agent"))
		project = api.update(name=project["id"], expected_revision=project["revision"], facts={"nameEn": "Marina Two"})
		with self.assertRaises(AqarForbiddenError):
			api.publish(name=project["id"], expected_revision=project["revision"])

	def test_a_unit_of_another_project_cannot_be_changed_through_mine(self):
		theirs = self.project()
		unit = api.save_unit(name=theirs["id"], unit=UNIT)["units"][0]["id"]
		mine = self.project(nameEn="Other")
		with self.assertRaises(AqarValidationError):
			api.save_unit(name=mine["id"], unit={**UNIT, "number": "7"}, unit_id=unit)


class TestFacts(ProjectCase):
	def test_facts_come_back_as_sent(self):
		project = self.project()
		self.assertEqual({k: project[k] for k in FACTS}, {**FACTS, "payments": [{**row, "percent": float(row["percent"])} for row in FACTS["payments"]]})
		self.assertEqual(api.list_projects(organization=self.org)[0]["nameEn"], "Marina Heights")

	def test_bad_facts_are_refused(self):
		for facts in ({"nameEn": " "}, {"latitude": "nan"}, {"longitude": "500"}, {"handover": "soon"}, {"construction": "x"},
			{"payments": [{"en": "", "percent": 10}]}, {"payments": [{"en": "A", "percent": 101}]}, {"payments": ["x"]}):  # fmt: skip
			with self.subTest(facts), self.assertRaises(AqarValidationError):
				self.project(**facts)

	def test_two_people_editing_do_not_overwrite_each_other(self):
		project = self.project()
		api.update(name=project["id"], expected_revision=1, facts={"nameEn": "First"})
		with self.assertRaises(AqarConflictError):
			api.update(name=project["id"], expected_revision=1, facts={"nameEn": "Second"})

	def test_a_new_address_reaches_the_units(self):
		project = self.project(city="", district="")
		unit = api.save_unit(name=project["id"], unit=UNIT)["units"][0]["id"]
		api.update(name=project["id"], expected_revision=1, facts={"city": "Doha", "district": "West Bay"})
		self.assertEqual(frappe.db.get_value("Aqar Property", unit, ["city", "district"]), ("Doha", "West Bay"))

	def test_photos_and_brochure(self):
		project = self.ready()
		for name, content, kind in (("a.jpg", b"not a photo", "photo"), ("a.svg", b"<svg/>", "photo"), ("a.pdf", b"<html>", "brochure")):
			with self.subTest(name), upload(name, content), self.assertRaises(AqarValidationError):
				api.upload_file(name=project["id"], kind=kind)
		with upload("b.jpg", photo()):
			project = api.upload_file(name=project["id"], kind="photo")
		first, second = (row["id"] for row in project["photos"])
		project = api.arrange_photos(name=project["id"], expected_revision=project["revision"], photos=[second, first])
		self.assertEqual([row["id"] for row in project["photos"]], [second, first])
		project = api.arrange_photos(name=project["id"], expected_revision=project["revision"], photos=[first])
		self.assertEqual(len(project["photos"]), 1)


class TestUnits(ProjectCase):
	def test_a_unit_is_a_property(self):
		unit = api.save_unit(name=self.project()["id"], unit=UNIT)["units"][0]
		doc = frappe.get_doc("Aqar Property", unit["id"])
		self.assertEqual((doc.organization, doc.purpose, doc.title_en, doc.district), (self.org, "Sale", "Marina Heights, unit 1204", "Lusail Marina"))

	def test_numbers_are_unique_and_sorted(self):
		project = self.project()
		for number in ("10", "9", "A2"):
			project = api.save_unit(name=project["id"], unit={**UNIT, "number": number})
		self.assertEqual([u["number"] for u in project["units"]], ["9", "10", "A2"])
		with self.assertRaises(AqarValidationError):
			api.save_unit(name=project["id"], unit={**UNIT, "number": "a2"})

	def test_removed_units_leave_and_free_their_number(self):
		project = api.save_unit(name=self.project()["id"], unit=UNIT)
		self.assertEqual(api.remove_unit(unit=project["units"][0]["id"])["units"], [])
		self.assertEqual(len(api.save_unit(name=project["id"], unit=UNIT)["units"]), 1)

	def test_import_adds_then_updates(self):
		project = self.project()
		sheet = "Unit,Type,Bedrooms,Area (sqm),Price (QAR),Status\n101,Apartment,1,70,\"900,000\",Available\n102,villa,3,200,2000000,Reserved\n"
		with upload("units.csv", sheet.encode("utf-8-sig")):
			out = api.import_units(name=project["id"])
		self.assertEqual((out["added"], out["updated"]), (2, 0))
		self.assertEqual([(u["type"], u["priceQar"], u["status"]) for u in out["project"]["units"]], [("Apartment", 900000, "available"), ("Villa", 2000000, "reserved")])
		book = Workbook()
		for row in (["Unit", "Price"], [102, 2100000], [103, 5]):
			book.active.append(row)
		content = io.BytesIO()
		book.save(content)
		with upload("prices.xlsx", content.getvalue()):
			out = api.import_units(name=project["id"])
		self.assertEqual((out["added"], out["updated"]), (1, 1))
		unit = out["project"]["units"][1]
		self.assertEqual((unit["priceQar"], unit["beds"], unit["areaSqm"], unit["type"], unit["status"]), (2100000, 3, 200, "Villa", "reserved"))

	def test_a_mistake_in_the_file_saves_nothing_and_names_the_row(self):
		project = self.project()
		for sheet, words in (("Unit,Price\n1,5\n2,abc\n", "Row 3"), ("Unit,Price\n1,5\n1,6\n", "twice"), ("Name,Price\nx,5\n", "Unit"), ("Unit\n", "no units")):
			with self.subTest(sheet), upload("u.csv", sheet.encode()), self.assertRaisesRegex(AqarValidationError, words):
				api.import_units(name=project["id"])
		with upload("u.xlsx", b"PK broken"), self.assertRaisesRegex(AqarValidationError, "cannot be read"):
			api.import_units(name=project["id"])
		self.assertEqual(api.get_project(name=project["id"])["units"], [])


class TestWebsite(ProjectCase):
	def seen(self, project: dict) -> dict:
		frappe.set_user("Guest")
		try:
			return api.public_project(name=project["id"])
		finally:
			frappe.set_user(self.owner)

	def test_what_is_missing_is_named_and_stops_publishing(self):
		project = api.create(organization=self.org, facts={"nameEn": "Bare", "payments": [{"en": "Booking", "percent": 10}]})
		self.assertEqual(project["missing"], ["description", "location", "licence", "photo", "units", "payment-total", "verification"])
		verify_org(self.org)
		with self.assertRaises(AqarValidationError):
			api.publish(name=project["id"], expected_revision=1)
		with self.assertRaises(frappe.DoesNotExistError):
			self.seen(project)

	def test_later_edits_wait_for_approval_but_availability_does_not(self):
		project = self.live()
		self.assertFalse(project["changed"])
		unit = project["units"][0]["id"]
		project = api.save_unit(name=project["id"], unit={**UNIT, "priceQar": 1}, unit_id=unit)
		project = api.update(name=project["id"], expected_revision=project["revision"], facts={"nameEn": "Changed"})
		self.assertTrue(project["changed"])
		seen = self.seen(project)
		self.assertEqual((seen["nameEn"], seen["units"][0]["priceQar"], seen["fromPrice"]), ("Marina Heights", 1_950_000, 1_950_000))
		name = frappe.db.get_value("CRM Organization", self.org, "organization_name")
		self.assertEqual((seen["advertiser"]["name"], seen["advertiser"]["license"], seen["advertiser"]["verified"]), (name, "", True))
		api.set_unit_status(unit=unit, status="sold")
		seen = self.seen(project)
		self.assertEqual((seen["units"][0]["status"], seen["units"][0]["priceQar"], seen["fromPrice"]), ("sold", None, None))
		project = api.get_project(name=project["id"])
		api.publish(name=project["id"], expected_revision=project["revision"])
		self.assertEqual(self.seen(project)["nameEn"], "Changed")

	def test_hidden_when_unpublished_or_the_company_is_suspended(self):
		project = self.live()
		frappe.db.set_value("CRM Organization", self.org, "custom_org_status", "suspended")
		with self.assertRaises(frappe.DoesNotExistError):
			self.seen(project)
		frappe.db.set_value("CRM Organization", self.org, "custom_org_status", "active")
		self.assertTrue(self.seen(project))
		api.unpublish(name=project["id"])
		with self.assertRaises(frappe.DoesNotExistError):
			self.seen(project)

	def test_nothing_internal_is_public(self):
		seen = self.seen(self.live())
		self.assertFalse({"revision", "organizationId", "missing", "enquiries"} & seen.keys())
		self.assertNotIn(self.owner, frappe.as_json(seen))


class TestEnquiries(ProjectCase):
	def lead(self, **about):
		return intake_lead(self.org, source="Direct Website", external_event_id=frappe.generate_hash(), name="Mona", phone="+97455550001", **about)

	def test_an_enquiry_knows_its_project_and_unit(self):
		project = self.live()
		unit = project["units"][0]["id"]
		about_unit, about_project = self.lead(property_name=unit), self.lead(project_name=project["id"])
		self.assertNotEqual(about_unit, about_project)
		self.assertEqual(self.lead(project_name=project["id"]), about_project)
		self.assertEqual(frappe.db.get_value("CRM Lead", about_unit, ["custom_project", "custom_property"]), (project["id"], unit))
		dto = lead_dto(about_project, {})
		self.assertEqual((dto["propertyId"], dto["project"]["en"]), ("", "Marina Heights"))
		self.assertEqual(api.get_project(name=project["id"])["enquiries"], 2)

	def test_only_a_published_project_takes_website_enquiries(self):
		project = self.ready()
		with self.assertRaises(frappe.ValidationError):
			_organization({"project": project["id"]})
		api.publish(name=project["id"], expected_revision=project["revision"])
		self.assertEqual(_organization({"project": project["id"]}), self.org)

	def test_another_company_project_is_refused(self):
		project = self.live()
		other, _owner = make_org("developer", organization_type="developer")
		with self.assertRaises(AqarValidationError):
			intake_lead(other, source="Direct Website", external_event_id=None, name="Mona", project_name=project["id"])
