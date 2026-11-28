# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Multi-tenant helpers scoped by CRM Organization.

Active `Aqar Membership` rows are the source of truth for which organizations a
user may access and with which role. User Permission rows are kept in sync only
so Frappe CRM / desk list views stay scoped.
"""

from __future__ import annotations

import frappe
from frappe import _

from aqarpro.utils.rbac import is_platform_admin


def is_privileged_user(user: str | None = None) -> bool:
	return is_platform_admin(user)


def _memberships(user: str) -> list[frappe._dict]:
	cache = getattr(frappe.local, "aqar_membership_cache", None)
	if cache is None:
		cache = {}
		frappe.local.aqar_membership_cache = cache
	if user not in cache:
		cache[user] = frappe.get_all(
			"Aqar Membership",
			filters={"user": user, "status": "Active"},
			fields=["name", "organization", "role", "revision", "available"],
			ignore_permissions=True,
		)
	return cache[user]


def clear_membership_cache():
	frappe.local.aqar_membership_cache = {}


def get_membership(organization: str, user: str | None = None) -> frappe._dict | None:
	user = user or frappe.session.user
	for row in _memberships(user):
		if row.organization == organization:
			return row
	return None


def get_user_organizations(user: str | None = None) -> list[str]:
	user = user or frappe.session.user
	if is_privileged_user(user):
		return frappe.get_all("CRM Organization", pluck="name", ignore_permissions=True)
	return sorted({row.organization for row in _memberships(user)})


def assert_org_access(organization: str, user: str | None = None) -> None:
	user = user or frappe.session.user
	if not organization:
		frappe.throw(_("Organization is required."), frappe.PermissionError)
	if is_privileged_user(user):
		return
	if not get_membership(organization, user):
		frappe.throw(_("Not permitted for organization {0}").format(organization), frappe.PermissionError)


def get_permission_query_conditions(doctype: str, org_field: str = "organization", user: str | None = None):
	user = user or frappe.session.user
	if is_privileged_user(user):
		return ""

	orgs = get_user_organizations(user)
	if not orgs:
		return f"`tab{doctype}`.`{org_field}` = ''"

	escaped = ", ".join(frappe.db.escape(o) for o in orgs)
	return f"`tab{doctype}`.`{org_field}` in ({escaped})"


def has_org_document_permission(doc, org_field: str = "organization", user: str | None = None) -> bool:
	user = user or frappe.session.user
	if is_privileged_user(user):
		return True
	org = doc.get(org_field)
	return bool(org) and org in get_user_organizations(user)


def assert_same_org(organization: str, doctype: str, name: str | None, org_field: str = "organization") -> None:
	"""Reject linked records that belong to a different tenant."""
	if not name:
		return
	linked = frappe.db.get_value(doctype, name, org_field)
	if linked != organization:
		frappe.throw(_("{0} {1} does not belong to this organization.").format(doctype, name), frappe.PermissionError)
