# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe import _

from aqarpro.utils.rbac import is_platform_admin

# What AqarPro decides about a company, with the value a new record starts with. The company's own people may edit
# the record in the CRM and through the data API, so these fields are guarded here and not only in the screens.
REVIEW_FIELDS = {"custom_org_status": "onboarding", "custom_subscription": None}
LEGAL_FIELDS = ("custom_business_name", "custom_moj_license")


def ensure_feed_token(doc, method=None):
	if not doc.get("custom_feed_token"):
		doc.custom_feed_token = frappe.generate_hash(length=32)


def protect_review_fields(doc, method=None):
	if doc.flags.ignore_permissions:  # AqarPro's own commands check the role themselves
		return
	before = doc.get_doc_before_save()

	def changed(field, start=None):
		return (doc.get(field) or None) != ((before.get(field) if before else start) or None)

	if changed("custom_verification_status", "verification-pending"):
		frappe.throw(_("A company is verified from its papers: open Company papers and choose Approve, Ask for more or Reject."))
	if is_platform_admin():
		return
	if any(changed(field, start) for field, start in REVIEW_FIELDS.items()):
		frappe.throw(_("Only AqarPro staff can change this."), frappe.PermissionError)
	if before and before.get("custom_verification_status") == "verified" and any(changed(field) for field in LEGAL_FIELDS):
		frappe.throw(_("Change the legal details in AqarPro → Organization. The papers are then checked again."))


def validate_crm_lead(doc, method=None):
	if doc.get("custom_source_portal") and doc.get("custom_source_portal") != "Manual":
		if not doc.get("custom_organization"):
			frappe.throw("Tenant Organization is required for portal-sourced leads.")
