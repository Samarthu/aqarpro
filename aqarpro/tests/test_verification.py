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
from aqarpro.utils.errors import AqarForbiddenError, AqarValidationError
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
			"cr_number": "123456",
			"computer_card_number": "01/23456/78",
			"trade_license_number": "TL-7788",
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
		self.assertEqual(kyc["crNumber"], "123456")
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
