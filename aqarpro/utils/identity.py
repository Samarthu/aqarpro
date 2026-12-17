# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Who a person is: one user per verified email address or mobile number (AQP-UJ-001 B3, B4).

A mobile number signs somebody in only after a code sent to it was entered, so it lives in
`User.custom_verified_mobile`. `User.mobile_no` stays the unverified contact number it always was.
"""

from __future__ import annotations

import frappe
import phonenumbers
from frappe import _
from frappe.utils import validate_email_address

from aqarpro.utils import errors

DEFAULT_REGION = "QA"
# Frappe names users by email. People who joined with a mobile number only get an address that can never exist.
PLACEHOLDER_DOMAIN = "users.aqarpro.invalid"


def parse_identifier(value: str | None) -> tuple[str, str]:
	"""("email", address) or ("mobile", E.164)."""
	value = (value or "").strip()
	if "@" in value:
		return "email", clean_email(value)
	return "mobile", clean_mobile(value)


def clean_email(value: str | None) -> str:
	email = (value or "").strip().lower()
	if not email or validate_email_address(email) != email or is_placeholder(email):
		errors.validation(_("Enter a valid email address."))
	return email


def clean_mobile(value: str | None, message: str | None = None) -> str:
	from aqarpro.assistant.onboarding import ARABIC_DIGITS

	raw = (value or "").translate(ARABIC_DIGITS).strip()
	if raw.startswith("00"):
		raw = "+" + raw[2:]
	try:
		number = phonenumbers.parse(raw, DEFAULT_REGION)
	except phonenumbers.NumberParseException:
		number = None
	if not number or not phonenumbers.is_valid_number(number):
		errors.validation(message or _("Enter a valid mobile number or email address."))
	return phonenumbers.format_number(number, phonenumbers.PhoneNumberFormat.E164)


def is_placeholder(email: str | None) -> bool:
	return (email or "").endswith("@" + PLACEHOLDER_DOMAIN)


def placeholder_email() -> str:
	return f"m.{frappe.generate_hash(length=20)}@{PLACEHOLDER_DOMAIN}"


def real_email(user: str) -> str | None:
	email = frappe.db.get_value("User", user, "email") or user
	return None if is_placeholder(email) else email


def find_user(kind: str, value: str) -> str | None:
	field = "email" if kind == "email" else "custom_verified_mobile"
	return frappe.db.get_value("User", {field: value}, "name")


def mask(kind: str, value: str) -> str:
	if kind == "mobile":
		return f"{value[:4]} •••• {value[-4:]}"
	local, _sep, domain = value.partition("@")
	return f"{local[:2]}•••@{domain}"


def mark_verified(user: str, kind: str, value: str, contact: bool = True) -> None:
	"""`contact=False` leaves `mobile_no`, the number lead alerts go to, as it is."""
	if kind == "email":
		frappe.db.set_value("User", user, "custom_email_verified", 1, update_modified=False)
		return
	values = {"custom_verified_mobile": value}
	if contact and not frappe.db.get_value("User", user, "mobile_no") and not frappe.db.exists("User", {"mobile_no": value}):
		values["mobile_no"] = value
	frappe.db.set_value("User", user, values, update_modified=False)


def set_email(user: str, email: str) -> None:
	"""Change the address without renaming the User: a rename rewrites every table and collides with everyone else's
	work, and people who join with a mobile add their email soon after."""
	frappe.db.set_value("User", user, {"email": email, "custom_current_email": email}, update_modified=False)
	for name in frappe.get_all("Aqar Membership", filters={"user": user}, pluck="name", ignore_permissions=True):
		frappe.db.set_value("Aqar Membership", name, "email", email, update_modified=False)


def keep_current_email(doc, _method=None) -> None:
	"""Frappe resets `email` to the record name on every save (User.validate); put the current address back."""
	if doc.get("custom_current_email"):
		doc.email = doc.custom_current_email


def record_name(email: str | None) -> str:
	"""The name for a new User: the email, unless someone who has since moved to another address still holds it."""
	return email if email and not frappe.db.exists("User", email) else placeholder_email()
