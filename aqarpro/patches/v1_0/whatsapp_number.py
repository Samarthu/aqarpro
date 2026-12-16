import frappe

from aqarpro.sign_in_test import PLACEHOLDERS

NUMBER = "+974 6616 2278"  # MaxPro for Software and Technology
SETTINGS = "Aqar Platform Settings"


def execute():
	"""The WhatsApp buttons open this chat and "contact support" names it. Values staff have set stay."""
	for field, value in (("assistant_whatsapp_number", NUMBER), ("assistant_support_contact", f"WhatsApp {NUMBER}")):
		if frappe.db.get_single_value(SETTINGS, field) in (None, "", PLACEHOLDERS[field]):
			frappe.db.set_single_value(SETTINGS, field, value)
