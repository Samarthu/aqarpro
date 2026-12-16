# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Platform administration (GEM-18…20). Every call requires the platform-admin role and
is audited; moderation and plan changes also require a reason/note."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint, now_datetime

from aqarpro.api.organizations import KYC_DOCUMENTS
from aqarpro.serializers import REVIEW_TO_DTO, iso, organization_dto
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command, write_audit
from aqarpro.utils.quotas import plan_dto
from aqarpro.utils.rbac import is_platform_admin

REVIEW_FROM_DTO = {v: k for k, v in REVIEW_TO_DTO.items()}


def _require_admin():
	if not is_platform_admin():
		frappe.throw(_("Platform administrator access required."), errors.AqarForbiddenError)


@frappe.whitelist()
def list_organizations():
	_require_admin()
	return [organization_dto(n) for n in frappe.get_all("CRM Organization", pluck="name", order_by="creation desc", limit_page_length=500)]


@frappe.whitelist(methods=["POST"])
def set_organization_status(organization: str, revision: int, status: str, reason: str = ""):
	_require_admin()
	mapping = {"onboarding": "onboarding", "active-demo": "active", "active": "active", "suspended-demo": "suspended", "suspended": "suspended"}
	if status not in mapping or not reason.strip():
		errors.validation(_("Choose a status and give a reason."))
	doc = frappe.get_doc("CRM Organization", organization)
	if cint(revision) != (cint(doc.custom_revision) or 1):
		errors.conflict(_("Organization changed. Reload."))
	doc.custom_org_status = mapping[status]
	doc.custom_revision = (cint(doc.custom_revision) or 1) + 1
	doc.save(ignore_permissions=True)
	write_audit(organization=organization, actor=frappe.session.user, role="super-admin", action="organization-status", target_doctype="CRM Organization", target_name=organization, revision=doc.custom_revision, note=f"{status}: {reason[:500]}")
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
def configure_plan(plan: str, terms: str | dict, reason: str = ""):
	_require_admin()
	terms = frappe.parse_json(terms) if isinstance(terms, str) else terms
	name = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": plan})
	if not name or not isinstance(terms, dict):
		errors.validation(_("Unknown plan or terms."))
	fields = {"monthlyQar": "monthly_price_qar", "listingLimit": "max_active_listings", "connectorLimit": "max_connectors", "aiCredits": "monthly_ai_credits", "seats": "max_team_seats"}
	if terms.get("monthlyQar") is None:
		errors.validation(_("Enter the monthly price. 0 means free."))
	values = {field: 1 if terms[key] else 0 for key, field in (("priceFrom", "price_from"), ("onWebsite", "on_website")) if key in terms}
	for key, field in fields.items():
		v = terms.get(key)
		if v is not None and (not isinstance(v, int) or v < 0 or v > 1_000_000):
			errors.validation(_("Plan terms must be whole numbers or empty (negotiated)."))
		values[field] = v or 0
	frappe.db.set_value("Aqar Subscription Plan", name, values)
	frappe.clear_document_cache("Aqar Subscription Plan", name)
	write_audit(organization=None, actor=frappe.session.user, role="super-admin", action="plan-configured", target_doctype="Aqar Subscription Plan", target_name=name, note=(reason or "")[:500], diff=terms)
	return {"plan": plan, "terms": plan_dto(frappe.get_doc("Aqar Subscription Plan", name))}


def _prop_org(kwargs):
	return frappe.db.get_value("Aqar Property", kwargs.get("property_name"), "organization")


@frappe.whitelist(methods=["POST"])
@org_command("moderate", org_from=_prop_org)
def review_property(property_name: str, revision: int, status: str, note: str = ""):
	"""Revision-bound moderation decision."""
	ctx = current()
	doc = frappe.get_doc("Aqar Property", property_name)
	if cint(revision) != cint(doc.revision):
		errors.conflict(_("Canonical property changed. Review the current revision."))
	value = REVIEW_FROM_DTO.get(status, status)
	if value not in REVIEW_FROM_DTO.values():
		errors.validation(_("Unknown review status."))
	required = cint(frappe.db.get_single_value("Aqar Platform Settings", "review_note_required"))
	if len(note) > 1000 or (required and not note.strip()):
		errors.validation(_("Add a review note (maximum 1,000 characters)."))
	frappe.get_doc(
		{
			"doctype": "Aqar Verification",
			"organization": doc.organization,
			"kind": "Property",
			"property": doc.name,
			"property_revision": doc.revision,
			"status": value,
			"notes": note,
			"reviewer": ctx.user,
			"reviewed_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	ctx.audit(f"moderation:{value}", "Aqar Property", doc.name, doc.revision, note=note)
	return {"id": doc.name}


REVIEW_STATUS = {"verified": "approved", "rejected": "rejected", "info-requested": "changes-requested"}


@frappe.whitelist(methods=["POST"])
def decide_verification(organization: str, status: str, note: str):
	_require_admin()
	if status not in ("verified", "rejected", "info-requested") or not note.strip():
		errors.validation(_("Choose verified, rejected or more information, and add a note."))
	if status != "rejected" and not frappe.db.exists("Aqar Verification", {"organization": organization, "kind": "Organization", "status": "pending-review"}):
		errors.validation(_("This agency has no documents waiting for review."))
	# "More information" reopens the form with the reviewer's note; the same papers are sent again (REG-20).
	organization_status = "verification-pending" if status == "info-requested" else status
	frappe.db.set_value("CRM Organization", organization, "custom_verification_status", organization_status)
	if status == "verified":
		from aqarpro.api.publishing import activate_pending_portal_jobs

		activate_pending_portal_jobs(organization)
	for name in frappe.get_all("Aqar Verification", filters={"organization": organization, "kind": "Organization", "status": "pending-review"}, pluck="name"):
		frappe.db.set_value("Aqar Verification", name, {"status": REVIEW_STATUS[status], "reviewer": frappe.session.user, "reviewed_at": now_datetime(), "notes": note[:1000]})
	write_audit(organization=organization, actor=frappe.session.user, role="super-admin", action=f"verification:{status}", target_doctype="CRM Organization", target_name=organization, note=note[:1000])
	return {"id": organization, "organization": organization_dto(organization)}


@frappe.whitelist(methods=["GET"])
def verification_document(organization: str, kind: str):
	"""Stream one KYC document of the agency's latest submission to a platform admin (private files are
	otherwise readable only by the agency's own members)."""
	_require_admin()
	field = KYC_DOCUMENTS.get(kind)
	if not field:
		errors.validation(_("Unknown document type."))
	url = frappe.db.get_value("Aqar Verification", {"organization": organization, "kind": "Organization"}, field, order_by="creation desc")
	name = url and frappe.db.get_value("File", {"file_url": url, "is_private": 1, "attached_to_doctype": "CRM Organization", "attached_to_name": organization})
	if not name:
		frappe.throw(_("Document not found."), frappe.DoesNotExistError)
	file = frappe.get_doc("File", name)
	write_audit(organization=organization, actor=frappe.session.user, role="super-admin", action="verification-document-viewed", target_doctype="CRM Organization", target_name=organization, note=kind)
	frappe.local.response.filename = file.file_name
	frappe.local.response.filecontent = file.get_content()
	frappe.local.response.type = "download"


@frappe.whitelist(methods=["POST"])
def set_operations(maintenance: bool, review_note_required: bool):
	_require_admin()
	settings = frappe.get_doc("Aqar Platform Settings")
	settings.maintenance_mode = 1 if frappe.parse_json(maintenance) else 0
	settings.review_note_required = 1 if frappe.parse_json(review_note_required) else 0
	settings.save(ignore_permissions=True)
	write_audit(organization=None, actor=frappe.session.user, role="super-admin", action="operational-settings-updated", note=f"maintenance={settings.maintenance_mode}")
	return {"maintenance": bool(settings.maintenance_mode), "reviewNoteRequired": bool(settings.review_note_required)}


@frappe.whitelist()
def audit_log(organization: str | None = None, limit: int = 200):
	_require_admin()
	filters = {"organization": organization} if organization else {}
	return [
		{**r, "creation": iso(r.creation)}
		for r in frappe.get_all("Aqar Audit Event", filters=filters, fields=["name", "organization", "actor", "role", "action", "target_name", "revision", "outcome", "note", "creation"], order_by="creation desc", limit_page_length=min(cint(limit), 1000))
	]
