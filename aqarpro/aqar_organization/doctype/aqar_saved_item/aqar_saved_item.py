# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class AqarSavedItem(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("Aqar Saved Item", ["user", "kind", "reference"])
