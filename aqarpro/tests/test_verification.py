"""Agency verification (KYC): documents stay the agency's own, and portals and ads wait for AqarPro's approval."""

import io

import frappe
from frappe.tests import IntegrationTestCase
from pypdf import PdfWriter

from aqarpro.api import campaigns
from aqarpro.api.admin import decide_verification, verification_document
from aqarpro.api.organizations import submit_verification, update_profile
from aqarpro.api.publishing import approve_and_queue, preflight
from aqarpro.serializers import organization_dto
from aqarpro.tests.factory import make_org, prepare, ready_property, verify_org
from aqarpro.tests.test_connector_catalog import campaign_input
from aqarpro.utils.errors import AqarConflictError, AqarForbiddenError, AqarValidationError
from aqarpro.utils.verification import MISSING


def _pdf() -> bytes:
	writer, out = PdfWriter(), io.BytesIO()
	writer.add_blank_page(width=200, height=200)
	writer.add_metadata({"/Title": frappe.generate_hash(length=12)})  # distinct content, so distinct file URLs
	writer.write(out)
	return out.getvalue()


def _document(org: str, name: str, private: int = 1) -> str:
	return (
		frappe.get_doc(
			{
				"doctype": "File",
				"file_name": f"kyc-{frappe.generate_hash(length=6)}-{name}.pdf",
				"attached_to_doctype": "CRM Organization",
				"attached_to_name": org,
				"is_private": private,
				"content": _pdf(),
			}
		)
		.insert(ignore_permissions=True)
		.file_url
	)


class TestVerification(IntegrationTestCase):
	def setUp(self):
		self.org, self.owner = make_org("pro")
		self.cr = frappe.generate_hash(length=10)  # one registration belongs to one company
		frappe.set_user(self.owner)
		prepare(self.org, "property-finder")
		self.pid = ready_property(self.org)
		frappe.set_user(self.owner)

	def tearDown(self):
		frappe.set_user("Administrator")

	def _submit(self, org=None, **overrides):
		org = org or self.org
		frappe.set_user("Administrator")
		docs = {key: _document(org, key) for key in ("cr_document", "computer_card_document", "trade_license_document")}
		frappe.set_user(self.owner)
		kwargs = {
			"organization": self.org,
			"revision": organization_dto(self.org)["revision"],
			"business_name": "Lean Real Estate W.L.L.",
			"name_ar": "لين العقارية",
			"cr_number": self.cr,
			"computer_card_number": "01/23456/78",
			"trade_license_number": "TL-7788",
			"signatory_name": "Mariam Al-Thani",
			"id_number": "28463400001",
			**docs,
			**overrides,
		}
		return submit_verification(**kwargs)

	def test_unverified_agency_cannot_publish(self):
		doc = frappe.get_doc("Aqar Property", self.pid)
		self.assertIn(MISSING, preflight(doc, "property-finder"))
		with self.assertRaisesRegex(AqarValidationError, "Verify your agency"):
			approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		self.assertFalse(frappe.db.exists("Aqar Publishing Job", {"property": self.pid}))

	def test_verified_agency_publishes(self):
		verify_org(self.org)
		doc = frappe.get_doc("Aqar Property", self.pid)
		self.assertNotIn(MISSING, preflight(doc, "property-finder"))
		result = approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		self.assertEqual(result["jobs"][0]["serverStatus"], "queued")

	def test_unverified_agency_cannot_send_ads_for_review(self):
		c = campaigns.command(organization=self.org, command={"type": "create", "input": campaign_input(self.pid), "role": "editor"})["campaign"]
		with self.assertRaisesRegex(AqarValidationError, "Verify your agency"):
			campaigns.command(command={"type": "transition", "id": c["id"], "revision": c["revision"], "action": "submit-policy", "role": "editor"})

	def test_submission_records_documents_and_waits_for_review(self):
		out = self._submit()
		self.assertEqual(out["organization"]["verification"], "submitted-demo")
		kyc = out["organization"]["kyc"]
		self.assertEqual(kyc["status"], "pending-review")
		self.assertEqual(kyc["crNumber"], self.cr)
		self.assertTrue(kyc["documents"]["tradeLicense"]["url"].startswith("/private/files/"))
		with self.assertRaises(AqarValidationError):  # still not verified until AqarPro approves
			approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)

	def test_another_agencys_file_is_refused(self):
		other, _owner = make_org("pro")
		frappe.set_user("Administrator")
		foreign = _document(other, "cr")
		with self.assertRaisesRegex(AqarValidationError, "CR document"):
			self._submit(cr_document=foreign)
		self.assertFalse(frappe.db.exists("Aqar Verification", {"organization": self.org}))

	def test_public_file_is_refused(self):
		frappe.set_user("Administrator")
		public = _document(self.org, "cr", private=0)
		with self.assertRaisesRegex(AqarValidationError, "CR document"):
			self._submit(cr_document=public)

	def test_numbers_are_required(self):
		with self.assertRaisesRegex(AqarValidationError, "Computer Card number"):
			self._submit(computer_card_number=" ")

	def test_profile_edit_keeps_verification_unless_legal_details_change(self):
		verify_org(self.org)
		dto = organization_dto(self.org)
		base = {"organization": self.org, "name": dto["name"], "organization_type": dto["type"], "country": "QA", "business_name": dto["businessName"], "license": dto["license"]}
		update_profile(revision=dto["revision"], name_ar="عقار", **base)
		self.assertEqual(organization_dto(self.org)["verification"], "verified")
		update_profile(revision=organization_dto(self.org)["revision"], **{**base, "business_name": "Other Legal Name"})
		self.assertEqual(organization_dto(self.org)["verification"], "verification-pending")

	def test_admin_reads_documents_and_approval_unlocks_publishing(self):
		self._submit()
		with self.assertRaises(AqarForbiddenError):  # agency members can't use the admin download
			verification_document(organization=self.org, kind="cr")
		frappe.set_user("Administrator")
		verification_document(organization=self.org, kind="cr")
		self.assertTrue(frappe.local.response.filecontent.startswith(b"%PDF"))
		self.assertEqual(frappe.local.response.type, "download")
		with self.assertRaises(frappe.DoesNotExistError):
			verification_document(organization=make_org("pro")[0], kind="cr")
		decide_verification(organization=self.org, status="verified", note="Documents match the CR.")
		self.assertEqual(organization_dto(self.org)["kyc"]["status"], "approved")
		frappe.set_user(self.owner)
		result = approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)
		self.assertEqual(result["jobs"][0]["serverStatus"], "queued")

	def test_admin_cannot_approve_without_documents(self):
		frappe.set_user("Administrator")
		with self.assertRaisesRegex(AqarValidationError, "no documents"):
			decide_verification(organization=self.org, status="verified", note="Looks fine.")
		self.assertEqual(organization_dto(self.org)["verification"], "verification-pending")

	# ---------------------------------------------------------------- AQP-UJ-001 B8, REG-07, REG-10, REG-20

	def _decide(self, status: str, note: str = "Please send a clearer copy.") -> None:
		frappe.set_user("Administrator")
		decide_verification(organization=self.org, status=status, note=note)
		frappe.set_user(self.owner)

	def test_one_registration_opens_one_company(self):
		self._submit()
		other, owner = make_org("pro")
		self.org, self.owner = other, owner
		with self.assertRaisesRegex(AqarConflictError, "already registered"):
			self._submit(cr_number=f" {self.cr[:5]}-{self.cr[5:]} ")

	def test_more_information_reopens_the_form_with_the_note(self):
		self._submit()
		self._decide("info-requested")
		dto = organization_dto(self.org)
		self.assertEqual((dto["verification"], dto["kyc"]["status"]), ("verification-pending", "changes-requested"))
		self.assertIn("clearer copy", dto["kyc"]["note"])
		self._submit()

	def test_three_rejections_need_support(self):
		for _ in range(3):
			self._submit()
			self._decide("rejected")
		with self.assertRaisesRegex(AqarValidationError, "rejected 3 times"):
			self._submit()

	def test_company_needs_its_arabic_name(self):
		with self.assertRaisesRegex(AqarValidationError, "Arabic name"):
			self._submit(name_ar="")

	def test_owner_sends_a_qid_and_title_deed_instead_of_company_papers(self):
		org, owner = make_org(organization_type="landlord")
		frappe.set_user("Administrator")
		papers = {key: _document(org, key) for key in ("id_document", "ownership_document")}
		frappe.set_user(owner)
		out = submit_verification(
			organization=org, revision=organization_dto(org)["revision"], id_number="28563412345", **papers
		)
		self.assertEqual(out["organization"]["verification"], "submitted-demo")
		self.assertTrue(out["organization"]["kyc"]["documents"]["ownership"]["url"])

	def test_company_names_its_authorised_signatory(self):
		# Meeting 17.12.26, point 6: the signatory's name and QID number are required; the QID copy is not.
		for missing in ("signatory_name", "id_number"):
			with self.assertRaisesRegex(AqarValidationError, "Authorised signatory"):
				self._submit(**{missing: ""})
		kyc = self._submit()["organization"]["kyc"]
		self.assertEqual((kyc["signatoryName"], kyc["idNumber"]), ("Mariam Al-Thani", "28463400001"))

	def test_freelancer_sends_a_qid_and_maybe_a_licence(self):
		org, owner = make_org(organization_type="broker")
		frappe.set_user("Administrator")
		qid = _document(org, "id_document")
		frappe.set_user(owner)
		revision = organization_dto(org)["revision"]
		with self.assertRaises(AqarValidationError):
			submit_verification(organization=org, revision=revision, id_number="28563400002")
		out = submit_verification(organization=org, revision=revision, id_number="28563400002", id_document=qid, trade_license_number="BRK-11")
		self.assertEqual(out["organization"]["verification"], "submitted-demo")
		self.assertEqual(out["organization"]["kyc"]["tradeLicenseNumber"], "BRK-11")

	def test_publishing_waits_for_a_confirmed_email(self):
		verify_org(self.org)
		frappe.db.set_value("User", self.owner, "custom_email_verified", 0)
		with self.assertRaisesRegex(AqarValidationError, "Confirm your email"):
			approve_and_queue(name=self.pid, expected_revision=1, destinations=["property-finder"], approved=True)

	# ---------------------------------------------------------------- decisions in the desk

	def _as_company_owner(self):
		frappe.get_doc("User", self.owner).add_roles("Sales Manager", "Sales User")
		frappe.clear_cache(user=self.owner)
		frappe.set_user(self.owner)

	def test_company_cannot_verify_itself_through_the_data_api(self):
		self._as_company_owner()
		for field, value in (("custom_verification_status", "verified"), ("custom_org_status", "active")):
			doc = frappe.get_doc("CRM Organization", self.org)
			doc.set(field, value)
			with self.assertRaises((frappe.ValidationError, frappe.PermissionError)):
				doc.save()
		self.assertEqual(organization_dto(self.org)["verification"], "verification-pending")
		doc = frappe.get_doc("CRM Organization", self.org)
		doc.website = "https://example.com"
		doc.save()  # the rest of the record stays theirs

	def test_company_cannot_change_its_subscription_directly(self):
		self._as_company_owner()
		sub = frappe.get_doc("Aqar Subscription", {"organization": self.org})
		sub.status = "Active"
		with self.assertRaises(frappe.PermissionError):
			sub.save()

	def test_legal_details_of_a_verified_company_change_only_in_aqarpro(self):
		verify_org(self.org)
		self._as_company_owner()
		doc = frappe.get_doc("CRM Organization", self.org)
		doc.custom_business_name = "Another company"
		with self.assertRaisesRegex(frappe.ValidationError, "checked again"):
			doc.save()

	def test_staff_decide_with_the_button_not_with_the_status_field(self):
		self._submit()
		frappe.set_user("Administrator")
		record = frappe.get_doc("Aqar Verification", {"organization": self.org, "kind": "Organization"})
		record.status = "approved"
		with self.assertRaisesRegex(frappe.ValidationError, "Approve"):
			record.save()
		company = frappe.get_doc("CRM Organization", self.org)
		company.custom_verification_status = "verified"
		with self.assertRaisesRegex(frappe.ValidationError, "Company papers"):
			company.save()
		self._decide("verified", "The papers are correct.")
		self.assertEqual(organization_dto(self.org)["verification"], "verified")
		self.assertEqual(frappe.db.get_value("Aqar Verification", record.name, "status"), "approved")
