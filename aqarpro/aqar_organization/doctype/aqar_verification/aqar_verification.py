# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document


class AqarVerification(Document):
	def validate(self):
		if self.flags.ignore_permissions or self.kind != "Organization":
			return
		before = self.get_doc_before_save()
		if self.status != (before.status if before else "pending-review"):
			# The status alone would look approved while the company stays blocked.
			frappe.throw(_("Use the Approve, Ask for more or Reject button. It also updates the company."))
