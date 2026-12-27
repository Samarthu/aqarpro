# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""One-call workspace hydration for the AqarPro frontend store.

Returns a `DemoState`-shaped payload (maxpro/apps/web/src/components/gemini/demo-provider.tsx)
for the requested organization, scoped to the caller's membership.
"""

from __future__ import annotations

import frappe
from frappe import _

from aqarpro.serializers import (
	campaign_dto,
	crm_repository,
	job_dto,
	organization_dto,
	organization_repository,
	prepared_connectors,
	property_dto,
	routing_dto,
)
from aqarpro.utils import errors
from aqarpro.utils.rbac import is_platform_admin
from aqarpro.utils.tenant import get_membership

MAX_PROPERTIES = 500


@frappe.whitelist()
def bootstrap(organization: str | None = None):
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)
	platform = is_platform_admin(user)
	member_orgs = [
		m.organization
		for m in frappe.get_all("Aqar Membership", filters={"user": user, "status": "Active"}, fields=["organization"], order_by="creation asc", ignore_permissions=True)
	]
	visible = list(dict.fromkeys(member_orgs + (frappe.get_all("CRM Organization", pluck="name", limit_page_length=200) if platform else [])))
	if not organization:
		organization = frappe.db.get_value("User", user, "custom_default_crm_organization")
		if organization not in visible:
			organization = visible[0] if visible else None
	if organization and organization not in visible:
		frappe.throw(_("Not permitted for organization {0}").format(organization), errors.AqarForbiddenError)

	membership = get_membership(organization, user) if organization else None
	role = membership.role if membership else ("super-admin" if platform else "none")
	repo = organization_repository(user, visible, organization, role)
	if not organization:
		return {"organizationSchemaVersion": 1, "organization": repo, "schemaVersion": 1, "connectorSchemaVersion": 2, "campaignSchemaVersion": 1,
			"crmSchemaVersion": 1, "campaigns": [], "crm": {"version": 1, "leads": [], "receipts": [], "cursor": 0, "unavailableAgents": [], "spend": []},
			"plan": "freelancer-starter", "preparedConnectors": [], "jobs": [], "assignMethod": "round-robin", "fallbackAgent": "", "activeAgents": [], "properties": {}}

	names = frappe.get_all("Aqar Property", filters={"organization": organization}, pluck="name", order_by="modified desc", limit_page_length=MAX_PROPERTIES, ignore_permissions=True)
	properties = {n: property_dto(n) for n in names}
	jobs = [job_dto(n) for n in frappe.get_all("Aqar Publishing Job", filters={"organization": organization}, pluck="name", order_by="creation desc", limit_page_length=500, ignore_permissions=True)]
	campaigns = [campaign_dto(n) for n in frappe.get_all("Aqar Campaign", filters={"organization": organization}, pluck="name", order_by="modified desc", limit_page_length=200, ignore_permissions=True)]
	org = organization_dto(organization)
	return {
		"organizationSchemaVersion": 1,
		"organization": repo,
		"schemaVersion": 1,
		"connectorSchemaVersion": 2,
		"campaignSchemaVersion": 1,
		"crmSchemaVersion": 1,
		"campaigns": campaigns,
		"crm": crm_repository(organization),
		"plan": org["plan"],
		"preparedConnectors": prepared_connectors(organization),
		"jobs": jobs,
		"properties": properties,
		"truncated": len(names) >= MAX_PROPERTIES,
		**routing_dto(organization),
	}
