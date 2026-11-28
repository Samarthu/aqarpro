# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Versioned feed adapters.

Each publishing job stores an immutable `payload_snapshot` (the normalized export
of the approved property revision). Feeds are rendered from those snapshots, so
later edits never leak into a partner feed until they are re-approved.

Field layouts follow the publicly documented partner formats as understood on
2026-11; confirm the exact schema version with each partner during onboarding
(the version string is emitted in every feed).
"""

from __future__ import annotations

import csv
import io
import json
import re
from xml.etree.ElementTree import Element, SubElement, tostring

import frappe
from frappe.utils import cint, flt, get_url, now_datetime

from aqarpro.connectors.catalog import mapping_version

SQM_TO_SQFT = 10.7639
_XML_BAD = re.compile("[^\u0009\u000a\u000d -퟿-�\U00010000-\U0010ffff]")

PF_TYPES = {
	"apartment": "AP", "villa": "VH", "townhouse": "TH", "penthouse": "PH", "office": "OF", "commercial office": "OF",
	"land": "LP", "compound": "CD", "studio": "AP", "duplex": "DX", "shop": "SH", "warehouse": "WH",
}
META_TYPES = {
	"apartment": "apartment", "studio": "apartment", "penthouse": "apartment", "villa": "house", "townhouse": "townhouse",
	"compound": "house", "land": "land", "duplex": "house",
}


def clean(value) -> str:
	return _XML_BAD.sub("�", str(value if value is not None else ""))


def public_site_url() -> str:
	return (frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or get_url()).rstrip("/")


def absolute(url: str | None) -> str | None:
	if not url:
		return None
	return url if url.startswith("http") else get_url(url)


def build_snapshot(doc, destination: str) -> dict:
	"""Normalized export of a property revision (mirrors normalizeProperty in connector-engine.ts)."""
	agent = None
	if doc.assigned_agent:
		agent = frappe.db.get_value("User", doc.assigned_agent, ["full_name", "email", "mobile_no"], as_dict=True)
	org = frappe.db.get_value(
		"CRM Organization", doc.organization, ["organization_name", "custom_brand_name", "custom_moj_license"], as_dict=True
	)
	media = sorted(doc.media or [], key=lambda r: cint(r.sort_order))
	images = [absolute(r.watermarked_url or r.image) for r in media if r.availability == "uploaded" and r.kind == "image" and r.image]
	floor_plans = [absolute(r.image) for r in media if r.availability == "uploaded" and r.kind == "floor-plan" and r.image]
	rent = doc.purpose != "Sale"
	return {
		"property_id": doc.name,
		"reference": doc.reference_code or doc.name,
		"revision": cint(doc.revision),
		"destination": destination,
		"mapping_version": mapping_version(destination),
		"title_en": doc.title_en or "",
		"title_ar": doc.title_ar or "",
		"description_en": doc.description_en or "",
		"description_ar": doc.description_ar or "",
		"purpose": "rent" if rent else "sale",
		"property_type": doc.property_type or "",
		"currency": "QAR",
		"price_qar": flt(doc.price) or None,
		"rental_frequency": ("year" if doc.rental_period == "Yearly" else "month") if rent else None,
		"deposit_qar": flt(doc.deposit) if rent else None,
		"cheques": cint(doc.cheques) if rent else None,
		"furnishing": doc.furnishing or "",
		"amenities": [r.amenity_name for r in doc.amenities or [] if r.amenity_name],
		"area_sqm": flt(doc.area_sqm) or None,
		"bedrooms": cint(doc.bedrooms),
		"bathrooms": cint(doc.bathrooms),
		"city": doc.city or "",
		"district": doc.district or "",
		"latitude": doc.latitude or None,
		"longitude": doc.longitude or None,
		"permit": doc.moj_permit_number or "",
		"images": images,
		"floor_plans": floor_plans,
		"landing_page": f"{public_site_url()}/en/properties/{doc.name}",
		"advertiser": {
			"name": (org or {}).get("custom_brand_name") or (org or {}).get("organization_name") or "",
			"license": (org or {}).get("custom_moj_license") or "",
		},
		"agent": {"name": agent.full_name, "email": agent.email, "phone": agent.mobile_no or ""} if agent else None,
		"snapshot_at": str(now_datetime()),
	}


def _text(parent, tag, value, **attrs):
	el = SubElement(parent, tag, **attrs)
	el.text = clean(value)
	return el


def render_property_finder_xml(items: list[dict]) -> bytes:
	root = Element("list", last_update=str(now_datetime()), listing_count=str(len(items)), mapping_version="pf-xml-2026.11")
	for p in items:
		el = SubElement(root, "property", last_update=p.get("snapshot_at", ""))
		_text(el, "reference_number", p["reference"])
		_text(el, "permit_number", p["permit"])
		kind = (p.get("property_type") or "").lower()
		residential = kind not in ("office", "commercial office", "shop", "warehouse")
		_text(el, "offering_type", ("R" if residential else "C") + ("R" if p["purpose"] == "rent" else "S"))
		_text(el, "property_type", PF_TYPES.get(kind, "AP"))
		_text(el, "price_on_application", "No")
		price = SubElement(el, "price")
		if p["purpose"] == "rent":
			_text(price, "yearly" if p.get("rental_frequency") == "year" else "monthly", int(p["price_qar"] or 0))
		else:
			price.text = clean(int(p["price_qar"] or 0))
		_text(el, "city", p["city"])
		_text(el, "community", p["district"])
		_text(el, "title_en", p["title_en"])
		_text(el, "title_ar", p["title_ar"])
		_text(el, "description_en", p["description_en"][:8000])
		_text(el, "description_ar", p["description_ar"][:8000])
		_text(el, "private_amenities", ",".join(p.get("amenities") or []))
		_text(el, "size", round((p.get("area_sqm") or 0) * SQM_TO_SQFT))
		_text(el, "bedroom", "studio" if kind == "studio" else p.get("bedrooms") or 0)
		_text(el, "bathroom", p.get("bathrooms") or 0)
		_text(el, "furnished", {"furnished": "Yes", "semi-furnished": "Partly"}.get((p.get("furnishing") or "").lower(), "No"))
		if p.get("cheques"):
			_text(el, "cheques", p["cheques"])
		if p.get("latitude") and p.get("longitude"):
			_text(el, "geopoints", f"{p['longitude']},{p['latitude']}")
		if p.get("agent"):
			agent = SubElement(el, "agent")
			_text(agent, "name", p["agent"]["name"])
			_text(agent, "email", p["agent"]["email"])
			_text(agent, "phone", p["agent"]["phone"])
		photo = SubElement(el, "photo")
		for url in p.get("images") or []:
			_text(photo, "url", url, last_update=p.get("snapshot_at", ""))
		if p.get("floor_plans"):
			plans = SubElement(el, "floor_plan")
			for url in p["floor_plans"]:
				_text(plans, "url", url)
	return tostring(root, encoding="utf-8", xml_declaration=True)


def render_meta_home_listing_xml(items: list[dict], organization_name: str) -> bytes:
	root = Element("listings", mapping_version="meta-home-listing-2026.11")
	_text(root, "title", f"{organization_name} home listings")
	for p in items:
		el = SubElement(root, "listing")
		_text(el, "home_listing_id", p["reference"])
		_text(el, "name", p["title_en"] or p["reference"])
		_text(el, "availability", "for_rent" if p["purpose"] == "rent" else "for_sale")
		_text(el, "listing_type", "for_rent_by_agent" if p["purpose"] == "rent" else "for_sale_by_agent")
		address = SubElement(el, "address", format="simple")
		_text(address, "component", p["district"] or p["city"], name="addr1")
		_text(address, "component", p["city"], name="city")
		_text(address, "component", p["city"], name="region")
		_text(address, "component", "Qatar", name="country")
		_text(address, "component", "00000", name="postal_code")
		_text(el, "neighborhood", p["district"])
		if p.get("latitude") and p.get("longitude"):
			_text(el, "latitude", p["latitude"])
			_text(el, "longitude", p["longitude"])
		_text(el, "description", p["description_en"][:5000])
		_text(el, "price", f"{int(p['price_qar'] or 0)} QAR")
		_text(el, "num_beds", p.get("bedrooms") or 0)
		_text(el, "num_baths", p.get("bathrooms") or 0)
		_text(el, "property_type", META_TYPES.get((p.get("property_type") or "").lower(), "other"))
		_text(el, "area_size", int(p.get("area_sqm") or 0))
		_text(el, "area_unit", "sq_m")
		_text(el, "url", p["landing_page"])
		for url in (p.get("images") or [])[:20]:
			image = SubElement(el, "image")
			_text(image, "url", url)
	return tostring(root, encoding="utf-8", xml_declaration=True)


FLAT_FIELDS = (
	"reference", "revision", "title_en", "title_ar", "description_en", "description_ar", "purpose", "property_type",
	"currency", "price_qar", "rental_frequency", "deposit_qar", "cheques", "furnishing", "amenities", "area_sqm",
	"bedrooms", "bathrooms", "city", "district", "latitude", "longitude", "permit", "images", "floor_plans", "landing_page",
)


def _flat(p: dict) -> dict:
	out = {k: p.get(k) for k in FLAT_FIELDS}
	out["amenities"] = " | ".join(p.get("amenities") or [])
	out["images"] = " ".join(p.get("images") or [])
	out["floor_plans"] = " ".join(p.get("floor_plans") or [])
	return out


def csv_cell(value) -> str:
	s = "" if value is None else str(value)
	if re.match(r"^[\s﻿]*[=+\-@]", s) or re.match(r"^[\t\r\n]", s):
		s = "'" + s
	return s


def render_universal(items: list[dict], destination: str, fmt: str) -> tuple[bytes, str]:
	meta = {"contract": "maxpro-universal-1", "destination": destination, "mapping_version": mapping_version(destination), "generated_at": str(now_datetime())}
	if fmt == "json":
		return json.dumps({**meta, "items": items}, default=str, ensure_ascii=False).encode(), "application/json; charset=utf-8"
	if fmt == "csv":
		buf = io.StringIO()
		writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
		writer.writerow(FLAT_FIELDS)
		for p in items:
			row = _flat(p)
			writer.writerow([csv_cell(row[k]) for k in FLAT_FIELDS])
		return buf.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8"
	root = Element("feed", **{k: clean(v) for k, v in meta.items()})
	for p in items:
		el = SubElement(root, "property")
		for k, v in _flat(p).items():
			_text(el, k, "" if v is None else v)
	return tostring(root, encoding="utf-8", xml_declaration=True), "application/xml; charset=utf-8"


def render(destination: str, fmt: str, items: list[dict], organization_name: str) -> tuple[bytes, str]:
	if fmt == "xml" and destination == "property-finder":
		return render_property_finder_xml(items), "application/xml; charset=utf-8"
	if fmt == "xml" and destination == "meta-catalog":
		return render_meta_home_listing_xml(items, organization_name), "application/xml; charset=utf-8"
	return render_universal(items, destination, fmt)
