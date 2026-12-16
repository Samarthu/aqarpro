# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _

from aqarpro.serializers import ORG_TYPE_TO_DTO
from aqarpro.utils import errors

AGENCY_LIKE = frozenset({"agency", "developer", "property-manager"})


def org_dto_type(org_name: str) -> str:
	org_type = frappe.db.get_value("CRM Organization", org_name, "custom_org_type")
	return ORG_TYPE_TO_DTO.get(org_type, "agency")


def organization_capabilities(organization: str) -> dict:
	verification = frappe.db.get_value("CRM Organization", organization, "custom_verification_status") or "verification-pending"
	verified = verification == "verified"
	dto_type = org_dto_type(organization)
	return {
		"canPublishPortals": verified,
		"canStartTrial": True,
		"canInviteTeam": dto_type in AGENCY_LIKE,
		"verificationStatus": verification,
		"organizationType": dto_type,
	}


def assert_portal_publish_allowed(organization: str) -> None:
	if not organization_capabilities(organization)["canPublishPortals"]:
		errors.validation(
			_("Portal publishing requires verified business status. Submit verification in MaxPro before syndicating to partners.")
		)