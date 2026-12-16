# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Agency verification (KYC) gate: portal publishing and ad campaigns wait until AqarPro has approved the
agency's CR, Computer Card and trade license. Drafts, previews and sharing from the member's own WhatsApp
stay open, with or without a plan."""

from __future__ import annotations

import frappe
from frappe import _

from aqarpro.utils import errors, identity, one_time_code
from aqarpro.utils.rbac import is_platform_admin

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


def require_verified_contacts(user: str) -> None:
	"""An advertiser confirms both email and mobile before anything goes out (AQP-UJ-001 B4). The mobile half
	waits until this site can send text messages, so a missing gateway never stops publishing."""
	row = frappe.db.get_value("User", user, ["custom_email_verified", "custom_verified_mobile"], as_dict=True)
	if is_platform_admin(user):
		return
	if not row.custom_email_verified or not identity.real_email(user):
		errors.validation(_("Confirm your email address first: Account → Sign-in details."))
	if not row.custom_verified_mobile and one_time_code.mobile_available():
		errors.validation(_("Confirm your mobile number first: Account → Sign-in details."))
