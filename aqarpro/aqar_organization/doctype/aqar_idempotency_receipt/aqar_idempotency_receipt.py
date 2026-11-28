# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document


class AqarIdempotencyReceipt(Document):
	def validate(self):
		if not self.is_new():
			frappe.throw(frappe._("{0} records are append-only.").format(self.doctype))

	def on_trash(self):
		if not frappe.flags.in_test and frappe.session.user != "Administrator":
			frappe.throw(frappe._("{0} records cannot be deleted.").format(self.doctype))
