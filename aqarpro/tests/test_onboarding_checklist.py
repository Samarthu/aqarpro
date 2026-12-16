# Copyright (c) 2026, samarth.upare@com and contributors

from __future__ import annotations

import frappe
from frappe.tests import IntegrationTestCase

from aqarpro.api.onboarding import build_checklist
from aqarpro.tests.factory import make_org, ready_property


class TestOnboardingChecklist(IntegrationTestCase):
	def test_checklist_steps_progress(self):
		org, owner = make_org()
		check = build_checklist(org, owner)
		ids = {s["id"]: s["done"] for s in check["steps"]}
		self.assertTrue(ids["profile"])
		self.assertTrue(ids["plan"])
		self.assertFalse(ids["consent"])
		self.assertFalse(ids["property"])
		ready_property(org)
		check2 = build_checklist(org, owner)
		property_step = next(s for s in check2["steps"] if s["id"] == "property")
		self.assertTrue(property_step["done"])