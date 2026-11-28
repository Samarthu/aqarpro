# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from aqarpro.connectors.registry import REGISTRY, playbook_html


class AqarConnectorConfig(Document):
	def validate(self):
		self._ensure_unique_per_org()
		self._apply_setup_notes()

	def _ensure_unique_per_org(self):
		if not (self.organization and self.connector_type):
			return
		existing = frappe.db.exists(
			"Aqar Connector Config",
			{
				"organization": self.organization,
				"connector_type": self.connector_type,
				"name": ("!=", self.name),
			},
		)
		if existing:
			frappe.throw(
				_("A connector of type {0} already exists for this organization.").format(
					self.connector_type
				)
			)

	def _apply_setup_notes(self):
		defn = REGISTRY.get(self.connector_type)
		if defn:
			self.setup_notes = playbook_html(defn)