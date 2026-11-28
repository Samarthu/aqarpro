# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe

from aqarpro.utils.tenant import assert_org_access, get_user_organizations


@frappe.whitelist()
def list_leads(organization: str | None = None, limit: int = 50):
	orgs = [organization] if organization else get_user_organizations()
	if organization:
		assert_org_access(organization)

	filters = {"custom_organization": ("in", orgs)} if orgs else {}
	return frappe.get_all(
		"CRM Lead",
		filters=filters,
		fields=[
			"name",
			"lead_name",
			"mobile_no",
			"email",
			"status",
			"lead_owner",
			"custom_organization",
			"custom_property",
			"custom_source_portal",
			"custom_whatsapp_notified",
			"creation",
		],
		order_by="creation desc",
		limit=limit,
	)


@frappe.whitelist()
def get_lead_summary(organization: str):
	assert_org_access(organization)
	total = frappe.db.count("CRM Lead", {"custom_organization": organization})
	open_leads = frappe.db.count(
		"CRM Lead",
		{"custom_organization": organization, "converted": 0},
	)
	return {"organization": organization, "total_leads": total, "open_leads": open_leads}