# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe import _
from frappe.model.document import Document


class AqarConsent(Document):
	def before_save(self):
		if not self.is_new():
			frappe.throw(_("Consent records are immutable."))


def on_doctype_update():
	frappe.db.add_index("Aqar Consent", ["organization", "purpose", "captured_at"])