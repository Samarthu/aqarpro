import frappe

BASE = "QAR"


def execute():
	"""Without a base currency the CRM counts in USD and asks an outside service for a rate each time a QAR company is
	saved, so nobody could sign up while that service was down. A site that chose a currency keeps it, and so does one
	with records in another currency, whose saved rates would become wrong."""
	if frappe.db.get_single_value("FCRM Settings", "currency"):
		return
	records = ("CRM Organization", "CRM Deal")
	if any(frappe.db.exists(doctype, {"currency": ("not in", (BASE, ""))}) for doctype in records):
		return
	frappe.db.set_single_value("FCRM Settings", "currency", BASE)
	for doctype in records:
		frappe.db.set_value(doctype, {"currency": BASE}, "exchange_rate", 1, update_modified=False)
