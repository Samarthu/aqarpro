# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Bilingual AI listing copy (GEM-03, GEM-21). Output is a proposal; nothing is saved
to the canonical property until a human accepts it through property.revise."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import cint

from aqarpro.ai import gateway
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command
from aqarpro.utils.quotas import get_plan_for_org, limit, usage


def _prop_org(kwargs):
	return frappe.db.get_value("Aqar Property", kwargs.get("property_name"), "organization")


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_prop_org)
def generate_listing_copy(property_name: str, expected_revision: int | None = None, tone: str = "professional"):
	ctx = current()
	doc = frappe.get_doc("Aqar Property", property_name)
	if expected_revision is not None and cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Property changed. Reload the current revision."))
	if not (doc.city or doc.district) or not doc.price:
		errors.validation(_("Add at least price and location facts before generating copy."))
	result, provider = gateway.run(
		doc.organization, ctx.user, "listing-copy", doc, lambda p: gateway.listing_copy(p, doc, tone or "professional")
	)
	ctx.audit("ai-listing-copy-proposed", "Aqar Property", doc.name, cint(doc.revision), note=f"provider={provider.kind}")
	return {
		"propertyId": doc.name,
		"propertyRevision": cint(doc.revision),
		"provider": provider.kind,
		"model": provider.model,
		"proposal": result,
		"references": gateway.references(doc, ["titleEn", "titleAr", "purpose", "priceQar", "areaSqm", "beds", "baths", "district", "city", "amenities"]),
		"credits": credit_summary(doc.organization),
	}


def credit_summary(organization: str) -> dict:
	plan = get_plan_for_org(organization)
	return {"used": usage(organization)["credits"], "limit": limit(plan.monthly_ai_credits)}
