# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe
from frappe.utils import flt


PREFLIGHT_RULES = {
	"Property Finder": [
		("moj_permit_number", "MOJ permit number is required for Property Finder."),
		("price", "Price must be greater than zero.", lambda d: flt(d.price) > 0),
		("bedrooms", "Bedrooms are required for Property Finder.", lambda d: d.bedrooms is not None),
		("area_sqm", "Area (sqm) is required for Property Finder.", lambda d: flt(d.area_sqm) > 0),
		("district", "District is required for Property Finder."),
	],
	"Qatar Living": [
		("title_en", "English title is required."),
		("price", "Price must be greater than zero.", lambda d: flt(d.price) > 0),
		("district", "District is required."),
	],
	"Meta Real Estate Catalog": [
		("title_en", "English title is required."),
		("price", "Price must be greater than zero.", lambda d: flt(d.price) > 0),
	],
}


def _has_cover_image(doc) -> bool:
	for row in doc.media or []:
		if row.is_cover and row.image:
			return True
	return False


def preflight(property_doc, connector_type: str) -> list[dict]:
	errors: list[dict] = []
	for rule in PREFLIGHT_RULES.get(connector_type, []):
		field = rule[0]
		message = rule[1]
		checker = rule[2] if len(rule) > 2 else None
		value = property_doc.get(field)
		if checker:
			if not checker(property_doc):
				errors.append({"field": field, "message": message})
		elif not value:
			errors.append({"field": field, "message": message})

	if connector_type == "Property Finder" and not _has_cover_image(property_doc):
		errors.append({"field": "media", "message": "At least one cover image is required for Property Finder."})

	return errors


def preflight_all(property_doc, connector_types: list[str]) -> list[dict]:
	errors = []
	for connector_type in connector_types:
		for item in preflight(property_doc, connector_type):
			item["connector_type"] = connector_type
			errors.append(item)
	return errors