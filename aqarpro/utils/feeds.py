# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import json
from xml.etree.ElementTree import Element, SubElement, tostring

import frappe


def get_published_properties(organization: str) -> list[frappe._dict]:
	return frappe.get_all(
		"Aqar Property",
		filters={"organization": organization, "status": "Published"},
		fields=[
			"name",
			"reference_code",
			"title_en",
			"title_ar",
			"description_en",
			"purpose",
			"property_type",
			"price",
			"currency",
			"bedrooms",
			"bathrooms",
			"area_sqm",
			"city",
			"district",
			"latitude",
			"longitude",
			"moj_permit_number",
		],
	)


def _media_urls(property_name: str) -> list[str]:
	rows = frappe.get_all(
		"Aqar Property Media",
		filters={"parent": property_name, "parenttype": "Aqar Property"},
		fields=["image", "watermarked_url", "is_cover", "sort_order"],
		order_by="sort_order asc",
	)
	urls = []
	for row in rows:
		url = row.watermarked_url or row.image
		if url:
			if url.startswith("/"):
				url = frappe.utils.get_url(url)
			urls.append(url)
	return urls


def property_to_dict(prop) -> dict:
	doc = frappe.get_doc("Aqar Property", prop.name)
	return {
		"id": doc.name,
		"reference_code": doc.reference_code or doc.name,
		"title_en": doc.title_en,
		"title_ar": doc.title_ar,
		"description_en": doc.description_en,
		"description_ar": doc.description_ar,
		"purpose": doc.purpose,
		"property_type": doc.property_type,
		"price": doc.price,
		"currency": doc.currency,
		"bedrooms": doc.bedrooms,
		"bathrooms": doc.bathrooms,
		"area_sqm": doc.area_sqm,
		"city": doc.city,
		"district": doc.district,
		"latitude": doc.latitude,
		"longitude": doc.longitude,
		"moj_permit_number": doc.moj_permit_number,
		"images": _media_urls(doc.name),
	}


def build_universal_json(organization: str) -> str:
	items = [property_to_dict(p) for p in get_published_properties(organization)]
	return json.dumps(items, default=str)


def build_meta_catalog_xml(organization: str) -> bytes:
	root = Element("listings")
	for prop in get_published_properties(organization):
		data = property_to_dict(prop)
		listing = SubElement(root, "listing")
		SubElement(listing, "home_listing_id").text = data["reference_code"]
		SubElement(listing, "name").text = data["title_en"] or data["reference_code"]
		SubElement(listing, "availability").text = "for_rent" if data["purpose"] == "Rent" else "for_sale"
		SubElement(listing, "price").text = f"{data['price']} {data['currency'] or 'QAR'}"
		address = SubElement(listing, "address")
		SubElement(address, "city").text = data["city"] or "Doha"
		SubElement(address, "region").text = data["district"] or ""
		for url in data["images"]:
			image = SubElement(listing, "image")
			SubElement(image, "url").text = url
	return tostring(root, encoding="utf-8", xml_declaration=True)


def build_property_finder_xml(organization: str) -> bytes:
	root = Element("properties")
	for prop in get_published_properties(organization):
		data = property_to_dict(prop)
		item = SubElement(root, "property")
		SubElement(item, "reference_number").text = data["reference_code"]
		SubElement(item, "permit_number").text = data["moj_permit_number"] or ""
		SubElement(item, "offering_type").text = "RR" if data["purpose"] == "Rent" else "CS"
		SubElement(item, "property_type").text = data["property_type"] or ""
		SubElement(item, "price").text = str(data["price"] or 0)
		SubElement(item, "title").text = data["title_en"] or ""
		SubElement(item, "description").text = (data["description_en"] or "")[:5000]
		SubElement(item, "bedrooms").text = str(data["bedrooms"] or 0)
		SubElement(item, "bathrooms").text = str(data["bathrooms"] or 0)
		SubElement(item, "size").text = str(data["area_sqm"] or 0)
		SubElement(item, "city").text = data["city"] or "Doha"
		SubElement(item, "community").text = data["district"] or ""
		for url in data["images"]:
			SubElement(item, "photo").text = url
	return tostring(root, encoding="utf-8", xml_declaration=True)