import frappe
from frappe.utils import cint

ATTEMPTS, LOCK_SECONDS = 5, 900


def execute():
	"""Five wrong passwords lock an account for 15 minutes (AQP-UJ-001 REG-21), on Frappe's own login page too.
	A site that already chose a stricter limit keeps it."""
	settings = frappe.get_doc("System Settings")
	attempts = cint(settings.allow_consecutive_login_attempts)
	values = {}
	if not attempts or attempts > ATTEMPTS:
		values["allow_consecutive_login_attempts"] = ATTEMPTS
	if cint(settings.allow_login_after_fail) < LOCK_SECONDS:
		values["allow_login_after_fail"] = LOCK_SECONDS
	if values:
		frappe.db.set_single_value("System Settings", values)
