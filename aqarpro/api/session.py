# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Session bootstrap for the MaxPro frontend.

Login itself uses Frappe's standard `POST /api/method/login` (usr, pwd), which
sets an HTTP-only `sid` cookie. The frontend reaches Frappe through a same-origin
Next.js rewrite, so no cross-site cookies or CORS credentials are needed.
"""

from __future__ import annotations

import frappe
from frappe.sessions import get_csrf_token

from aqarpro.api.onboarding import build_checklist
from aqarpro.utils.capabilities import organization_capabilities
from aqarpro.utils.rbac import is_platform_admin
from aqarpro.serializers import ORG_TYPE_TO_DTO


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def get_session():
	user = frappe.session.user
	if user == "Guest":
		return {"authenticated": False, "user": None, "memberships": [], "csrfToken": None}

	memberships = frappe.get_all(
		"Aqar Membership",
		filters={"user": user, "status": "Active"},
		fields=["name", "organization", "role", "revision"],
		order_by="creation asc",
		ignore_permissions=True,
	)
	org_rows = frappe.get_all(
		"CRM Organization",
		filters={"name": ("in", [m.organization for m in memberships] or [""])},
		fields=[
			"name",
			"organization_name",
			"custom_org_status",
			"custom_verification_status",
			"custom_org_type",
			"custom_country",
		],
		ignore_permissions=True,
	)
	names = {r.name: r.organization_name for r in org_rows}
	org_meta = {r.name: r for r in org_rows}
	default = frappe.db.get_value("User", user, "custom_default_crm_organization")
	orgs = [m.organization for m in memberships]
	platform = is_platform_admin(user)
	if default not in orgs:
		default = orgs[0] if orgs else None
	org_snapshot = None
	checklist_summary = None
	if default and default in org_meta:
		row = org_meta[default]
		checklist = build_checklist(default, user)
		checklist_summary = {"completed": checklist["completed"], "total": checklist["total"], "complete": checklist["complete"], "dismissed": checklist["dismissed"]}
		org_snapshot = {
			"id": default,
			"status": row.custom_org_status or "onboarding",
			"verification": row.custom_verification_status or "verification-pending",
			"type": ORG_TYPE_TO_DTO.get(row.custom_org_type, "agency"),
			"country": row.custom_country or "QA",
			"capabilities": organization_capabilities(default),
		}
	return {
		"authenticated": True,
		"user": {
			"id": user,
			"fullName": frappe.utils.get_fullname(user),
			"email": frappe.db.get_value("User", user, "email") or user,
			"platformAdmin": platform,
		},
		"memberships": [
			{
				"id": m.name,
				"organizationId": m.organization,
				"organizationName": names.get(m.organization, m.organization),
				"role": m.role,
			}
			for m in memberships
		],
		"defaultOrganizationId": default,
		"organization": org_snapshot,
		"checklistSummary": checklist_summary,
		"csrfToken": get_csrf_token(),
	}


@frappe.whitelist(methods=["POST"])
def logout():
	frappe.local.login_manager.logout()
	frappe.db.commit()
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def select_organization(organization: str):
	from aqarpro.utils.tenant import get_membership

	if not get_membership(organization) and not is_platform_admin():
		frappe.throw("Not a member of this organization.", frappe.PermissionError)
	frappe.db.set_value("User", frappe.session.user, "custom_default_crm_organization", organization, update_modified=False)
	return {"ok": True, "organizationId": organization}
