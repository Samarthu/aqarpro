# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Generic organization-scoped desk permissions for AqarPro DocTypes.

Hooks reference `aqarpro.permissions.org_scoped.<slug>_pqc` / `<slug>_has_permission`.
"""

from aqarpro.utils import tenant

ORG_SCOPED = {
	"aqar_membership": "Aqar Membership",
	"aqar_audit_event": "Aqar Audit Event",
	"aqar_verification": "Aqar Verification",
	"aqar_project": "Aqar Project",
	"aqar_property_revision": "Aqar Property Revision",
	"aqar_publishing_job": "Aqar Publishing Job",
	"aqar_feed_access": "Aqar Feed Access",
	"aqar_feed_fetch_log": "Aqar Feed Fetch Log",
	"aqar_lead_routing": "Aqar Lead Routing",
	"aqar_lead_event_receipt": "Aqar Lead Event Receipt",
	"aqar_lead_assignment": "Aqar Lead Assignment",
	"aqar_lead_message": "Aqar Lead Message",
	"aqar_viewing": "Aqar Viewing",
	"aqar_channel_cost": "Aqar Channel Cost",
	"aqar_campaign": "Aqar Campaign",
	"aqar_ai_request_log": "Aqar AI Request Log",
}


def _make(doctype):
	def pqc(user=None, doctype_=None, **kwargs):
		return tenant.get_permission_query_conditions(doctype, "organization", user)

	def has_permission(doc, ptype=None, user=None, **kwargs):
		return tenant.has_org_document_permission(doc, "organization", user)

	return pqc, has_permission


for _slug, _doctype in ORG_SCOPED.items():
	globals()[f"{_slug}_pqc"], globals()[f"{_slug}_has_permission"] = _make(_doctype)


def crm_lead_pqc(user=None, doctype=None, **kwargs):
	"""Leads created by AqarPro carry custom_organization; legacy/manual CRM leads without it stay visible to CRM roles."""
	user = user
	if tenant.is_privileged_user(user):
		return ""
	orgs = tenant.get_user_organizations(user)
	import frappe

	if not orgs:
		return "(`tabCRM Lead`.`custom_organization` is null or `tabCRM Lead`.`custom_organization` = '')"
	escaped = ", ".join(frappe.db.escape(o) for o in orgs)
	return f"(`tabCRM Lead`.`custom_organization` in ({escaped}) or `tabCRM Lead`.`custom_organization` is null or `tabCRM Lead`.`custom_organization` = '')"


def crm_lead_has_permission(doc, ptype=None, user=None, **kwargs):
	org = doc.get("custom_organization")
	if not org:
		return None  # defer to standard CRM role permissions
	return tenant.has_org_document_permission(doc, "custom_organization", user)
