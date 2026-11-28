# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe


def ensure_feed_token(doc, method=None):
	if not doc.get("custom_feed_token"):
		doc.custom_feed_token = frappe.generate_hash(length=32)


def validate_crm_lead(doc, method=None):
	if doc.get("custom_source_portal") and doc.get("custom_source_portal") != "Manual":
		if not doc.get("custom_organization"):
			frappe.throw("Tenant Organization is required for portal-sourced leads.")