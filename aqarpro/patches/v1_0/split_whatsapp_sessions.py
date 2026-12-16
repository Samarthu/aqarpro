import frappe

OLD = "Aqar WhatsApp Session"
NEW = "Aqar WhatsApp Enquiry Session"


def execute():
	"""The enquiry menu and the AI assistant each shipped a doctype called `Aqar WhatsApp Session`.

	Sites that already have the enquiry one (it has a `phone` column) keep its rows under the new name, which frees
	the old name for the assistant before its model is synced."""
	if not frappe.db.exists("DocType", OLD) or frappe.db.exists("DocType", NEW):
		return
	if not frappe.db.exists("DocField", {"parent": OLD, "fieldname": "phone"}):
		return
	frappe.rename_doc("DocType", OLD, NEW, force=True)
