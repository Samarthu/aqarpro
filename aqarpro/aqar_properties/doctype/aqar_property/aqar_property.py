# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import re

import frappe
from frappe.model.document import Document

CLIENT_ID_RE = re.compile(r"^PRP-[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


class AqarProperty(Document):
	def autoname(self):
		# Frontend-generated ids keep optimistic creates stable; otherwise use the naming series.
		if self.client_id and CLIENT_ID_RE.match(self.client_id) and not frappe.db.exists("Aqar Property", self.client_id):
			self.name = self.client_id

	def before_insert(self):
		if not self.reference_code:
			self.reference_code = self.name or ""
		if not self.revision:
			self.revision = 1

	def validate(self):
		if not self.reference_code and self.name:
			self.reference_code = self.name
		for i, row in enumerate(sorted(self.media or [], key=lambda r: r.sort_order or 0)):
			row.sort_order = i
		if self.lifecycle == "archived":
			self.status = "Archived"
