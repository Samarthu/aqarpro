# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Organization role → permission matrix.

Server port of `permissionMatrix` in maxpro/apps/web/src/lib/organization-engine.ts.
The frontend copy only drives UI affordances; this module is the authority.
"""

from __future__ import annotations

import frappe

ROLES = ("owner", "manager", "agent", "landlord", "broker")
# What a person can be given inside a company. Landlord and broker belong to accounts of one person.
TEAM_ROLES = ("owner", "manager", "agent")
PERMISSIONS = (
	"property.edit",
	"publish",
	"lead.work",
	"lead.assign",
	"campaign.edit",
	"campaign.approve",
	"billing",
	"team",
	"profile",
	"moderate",
	"admin",
)
_BUSINESS = (
	"property.edit",
	"publish",
	"lead.work",
	"lead.assign",
	"campaign.edit",
	"campaign.approve",
	"billing",
	"team",
	"profile",
)
MATRIX: dict[str, frozenset[str]] = {
	"landlord": frozenset(p for p in _BUSINESS if p != "team"),
	"broker": frozenset(p for p in _BUSINESS if p != "team"),
	"agent": frozenset(("property.edit", "lead.work", "campaign.edit")),
	"manager": frozenset(p for p in _BUSINESS if p != "billing"),
	"owner": frozenset(_BUSINESS),
	"super-admin": frozenset(PERMISSIONS),
}

PLATFORM_ROLES = {"System Manager", "Aqar Platform Admin"}

# Desk roles granted so Frappe CRM / desk screens work for members.
DESK_ROLES = {
	"owner": ("Aqar Agency Admin", "Sales Manager", "Sales User"),
	"manager": ("Aqar Agency Admin", "Sales Manager", "Sales User"),
	"landlord": ("Aqar Agency Admin", "Sales User"),
	"broker": ("Aqar Agency Admin", "Sales User"),
	"agent": ("Aqar Agent", "Sales User"),
}


def is_platform_admin(user: str | None = None) -> bool:
	user = user or frappe.session.user
	if user == "Administrator":
		return True
	if user == "Guest":
		return False
	return bool(set(frappe.get_roles(user)) & PLATFORM_ROLES)


def can(role: str | None, permission: str) -> bool:
	return bool(role) and permission in MATRIX.get(role, frozenset())
