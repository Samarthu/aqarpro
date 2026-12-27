# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import secrets

import frappe
from frappe.model.document import Document


class AqarProject(Document):
	def autoname(self):
		# Random rather than counted: a shared counter makes two people creating at once wait for each other.
		while not self.name or frappe.db.exists("Aqar Project", self.name):
			self.name = f"PJ-{secrets.randbelow(10**9):09d}"
