import frappe

from aqarpro.install import PLANS


def execute():
	"""Seed the assistant allowance on plans that predate it; seeding skips existing plans."""
	for spec in PLANS:
		name = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": spec["plan_code"]})
		if name and not frappe.db.get_value("Aqar Subscription Plan", name, "monthly_assistant_messages"):
			frappe.db.set_value(
				"Aqar Subscription Plan",
				name,
				"monthly_assistant_messages",
				spec["monthly_assistant_messages"],
			)
