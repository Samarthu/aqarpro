# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.model.document import Document


class AqarWhatsAppEnquirySession(Document):
	pass


def on_doctype_update():
	frappe.db.add_unique("Aqar WhatsApp Enquiry Session", ["organization", "phone"])