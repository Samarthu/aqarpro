# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Agency verification (KYC) gate: portal publishing and ad campaigns wait until AqarPro has approved the
agency's CR, Computer Card and trade license. Drafts, previews and sharing from the member's own WhatsApp
stay open, with or without a plan."""

from __future__ import annotations

import frappe
from frappe import _

from aqarpro.utils import errors

MISSING = "Agency verification"


def is_verified(organization: str | None) -> bool:
	return bool(organization) and (
		frappe.db.get_value("CRM Organization", organization, "custom_verification_status") == "verified"
	)


def message() -> str:
	return _(
		"Verify your agency first: upload your CR, Computer Card and trade license in AqarPro → Verification. "
		"Publishing and ads start as soon as AqarPro approves them."
	)


def require_verified(organization: str) -> None:
	if not is_verified(organization):
		errors.validation(message())
