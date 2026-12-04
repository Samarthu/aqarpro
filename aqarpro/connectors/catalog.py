# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Mapping between AqarPro frontend connector ids and backend connector types.

Mirrors `connectorCatalog` in maxpro/apps/web/src/lib/gemini-product.ts.
"""

from __future__ import annotations

ID_TO_TYPE = {
	"property-finder": "Property Finder",
	"qatar-living": "Qatar Living",
	"bayut-dubizzle": "Bayut / Dubizzle",
	"meta-catalog": "Meta Real Estate Catalog",
	"google-ads": "Google Ads",
	"ga4": "Google Analytics 4",
	"whatsapp": "WhatsApp Business",
	"ai-copy": "OpenAI / LLM",
}
TYPE_TO_ID = {v: k for k, v in ID_TO_TYPE.items()}

PORTAL_IDS = ("property-finder", "qatar-living", "bayut-dubizzle")  # entitlement: portal-quota
OUTBOUND_IDS = ("property-finder", "qatar-living", "bayut-dubizzle", "meta-catalog")
PRO_OR_AGENCY_IDS = ("meta-catalog",)
CONFIRMATION_REQUIRED_IDS = ("bayut-dubizzle",)


def mapping_version(connector_id: str) -> str:
	return f"internal-{connector_id}-2.0" if connector_id in OUTBOUND_IDS else "planning-1.0"


def to_type(connector_id: str) -> str:
	if connector_id in ID_TO_TYPE:
		return ID_TO_TYPE[connector_id]
	if connector_id in TYPE_TO_ID:
		return connector_id
	raise KeyError(connector_id)


def to_id(connector_type: str) -> str | None:
	return TYPE_TO_ID.get(connector_type) or (connector_type if connector_type in ID_TO_TYPE else None)
