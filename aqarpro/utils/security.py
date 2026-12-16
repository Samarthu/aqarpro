# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Email verification and login helpers."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import get_url, now_datetime


def send_verification_email(user: str) -> None:
	"""Send a one-click verification link; does not block sign-in."""
	if frappe.db.get_value("User", user, "custom_email_verified"):
		return
	key = frappe.generate_hash(length=32)
	frappe.db.set_value("User", user, "custom_email_verification_key", key, update_modified=False)
	link = get_url(f"/api/method/aqarpro.api.security.verify_email?key={key}")
	frappe.sendmail(
		recipients=[user],
		subject=_("Confirm your AqarPro email"),
		message=_("Please confirm your email address: <a href='{0}'>{0}</a>").format(link),
		now=True,
	)


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def verify_email(key: str | None = None):
	key = (key or frappe.form_dict.get("key") or "").strip()
	if not key:
		frappe.throw(_("Invalid verification link."))
	user = frappe.db.get_value("User", {"custom_email_verification_key": key})
	if not user:
		frappe.throw(_("This verification link is invalid or already used."))
	frappe.db.set_value(
		"User",
		user,
		{"custom_email_verified": 1, "custom_email_verification_key": ""},
		update_modified=False,
	)
	frappe.db.commit()
	frappe.respond_as_web_page(_("Email confirmed"), _("Your email is verified. You can return to MaxPro."), indicator="green")