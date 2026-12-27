# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Canonical property lifecycle (GEM-02, GEM-03, GEM-04)."""

from __future__ import annotations

import json
import os
import uuid

import frappe
from frappe import _
from frappe.utils import cint, flt, now_datetime

from aqarpro.serializers import OVERVIEW, RENTAL_FROM_DTO, property_dto
from aqarpro.utils import errors
from aqarpro.utils.command import current, lock_row, org_command, org_read
from aqarpro.utils.tenant import assert_org_access, get_user_organizations

ROOMS = ("Living room", "Bedroom", "Bathroom", "Kitchen", "Exterior", "Floor plan", "Other")
SOURCE_KINDS = ("manual", "text", "document", "voice", "sample")
MAX_MEDIA = 60
FACT_LIMITS = {"titleEn": 140, "titleAr": 140, "descriptionEn": 12000, "descriptionAr": 12000, "propertyType": 60,
	"city": 100, "district": 100, "permit": 100, "furnishing": 60, "latitude": 30, "longitude": 30}
MARKET_STATUSES = frozenset({"Draft", "Published", "Under Offer", "Archived", "Rented", "Sold", "Expired"})


def _prop_org(kwargs):
	return frappe.db.get_value("Aqar Property", kwargs.get("name"), "organization")


def _parse(value, default=None):
	if value is None:
		return default
	return frappe.parse_json(value) if isinstance(value, str) else value


# ------------------------------------------------------------------ facts


def apply_facts(doc, facts: dict) -> None:
	if not isinstance(facts, dict):
		errors.validation(_("Invalid property facts."))
	for key, max_len in FACT_LIMITS.items():
		if key in facts and (not isinstance(facts[key], str) or len(facts[key]) > max_len):
			errors.validation(_("{0} is too long or invalid.").format(key))
	for key in ("priceQar", "depositQar", "areaSqm", "cheques", "beds", "baths"):
		if key in facts and (not isinstance(facts[key], (int, float)) or facts[key] < 0 or facts[key] > 1e12):
			errors.validation(_("{0} must be a non-negative number.").format(key))
	if "purpose" in facts and facts["purpose"] not in ("rent", "sale"):
		errors.validation(_("Purpose must be rent or sale."))
	if "rentalFrequency" in facts and facts["rentalFrequency"] not in ("month", "year"):
		errors.validation(_("Rental frequency must be month or year."))
	for coord, bound in (("latitude", 90), ("longitude", 180)):
		value = (facts.get(coord) or "").strip() if coord in facts else None
		if value:
			try:
				if abs(float(value)) > bound:
					raise ValueError
			except ValueError:
				errors.validation(_("Enter a valid {0}.").format(coord))

	mapping = {
		"titleEn": "title_en", "titleAr": "title_ar", "descriptionEn": "description_en", "descriptionAr": "description_ar",
		"propertyType": "property_type", "priceQar": "price", "depositQar": "deposit", "cheques": "cheques",
		"areaSqm": "area_sqm", "beds": "bedrooms", "baths": "bathrooms", "city": "city", "district": "district",
		"latitude": "latitude", "longitude": "longitude", "permit": "moj_permit_number", "furnishing": "furnishing",
	}
	for key, field in mapping.items():
		if key in facts:
			value = facts[key]
			doc.set(field, value.strip() if isinstance(value, str) and key not in ("descriptionEn", "descriptionAr") else value)
	if "purpose" in facts:
		doc.purpose = "Sale" if facts["purpose"] == "sale" else "Rent"
	if "rentalFrequency" in facts:
		doc.rental_period = RENTAL_FROM_DTO[facts["rentalFrequency"]]
	if "ownerApproved" in facts:
		doc.owner_approved = 1 if facts["ownerApproved"] else 0
	if "permitExpiry" in facts:
		raw = (facts.get("permitExpiry") or "").strip()
		doc.moj_permit_expiry = raw or None
	for key, (field, values) in OVERVIEW.items():
		if key in facts:
			if facts[key] not in ("", None, *values):
				errors.validation(_("{0} must be one of: {1}.").format(key, ", ".join(values)))
			doc.set(field, facts[key] or None)
	if "amenities" in facts:
		amenities = facts["amenities"]
		if not isinstance(amenities, list) or len(amenities) > 100 or not all(isinstance(a, str) and len(a) <= 140 for a in amenities):
			errors.validation(_("Invalid amenities."))
		doc.set("amenities", [{"amenity_name": a.strip()} for a in dict.fromkeys(amenities) if a.strip()])
	doc.currency = doc.currency or "QAR"


def _kind(room: str, kind: str, name: str) -> str:
	"""A picture named \"Floor plan\" is the floor plan; portals ask for one. A PDF is never anything else."""
	return "floor-plan" if room == "Floor plan" or name.lower().endswith(".pdf") else "image" if kind == "floor-plan" else kind


def apply_media(doc, media: list) -> None:
	"""Reorder / relabel / remove existing media. New files go through attach_media."""
	if not isinstance(media, list) or len(media) > MAX_MEDIA:
		errors.validation(_("Invalid media list."))
	existing = {row.media_id or row.name: row for row in doc.media or []}
	rows = []
	for i, item in enumerate(media):
		if not isinstance(item, dict):
			errors.validation(_("Invalid media item."))
		mid = item.get("id")
		room = item.get("room")
		kind = item.get("kind")
		if room not in ROOMS or kind not in ("image", "floor-plan"):
			errors.validation(_("Choose a valid room and media kind."))
		name = (item.get("name") or "")[:200]
		row = existing.pop(mid, None)
		if row is None:
			# Metadata-only or sample placeholders created in the editor (no binary).
			if item.get("availability") not in ("metadata-only", "sample", "unavailable"):
				errors.validation(_("Upload new files with attach_media."))
			rows.append({"media_id": mid or f"MEDIA-{uuid.uuid4()}", "label": name, "room": room, "kind": kind,
				"availability": item.get("availability"), "sample_key": item.get("sampleKey"), "sort_order": i, "processing_status": "clean"})
			continue
		rows.append({"media_id": row.media_id or row.name, "label": name or row.label, "room": room, "kind": _kind(room, kind, row.image or ""),
			"availability": row.availability, "sample_key": row.sample_key, "image": row.image,
			"watermarked_url": row.watermarked_url, "sort_order": i, "processing_status": row.processing_status})
	removed = [row.image for row in existing.values() if row.image]
	doc.set("media", rows)
	mark_cover(doc)
	for url in removed:
		for file_name in frappe.get_all("File", filters={"file_url": url, "attached_to_doctype": "Aqar Property", "attached_to_name": doc.name}, pluck="name"):
			frappe.delete_doc("File", file_name, ignore_permissions=True)


def mark_cover(doc) -> None:
	"""The cover is the first uploaded photo in the member's order, whatever room it shows; never a floor plan
	(meeting 17.12.26, points 7 and 8)."""
	photos = sorted((row for row in doc.media or [] if row.kind == "image" and row.image), key=lambda row: cint(row.sort_order))
	cover = photos[0] if photos else None
	for row in doc.media or []:
		row.is_cover = 1 if row is cover else 0


def facts_snapshot(doc) -> dict:
	return property_dto(doc, history=False, publications=False)["facts"]


def _duplicate_warning(organization: str, doc) -> str | None:
	from aqarpro.utils.property_edits import find_possible_duplicate

	other = find_possible_duplicate(organization, doc.city, doc.district, doc.moj_permit_number or "", doc.name)
	if other:
		return _("Possible duplicate of listing {0} (same location or permit).").format(other)
	return None


def commit_revision(doc, action: str, approved: bool = False, facts_changed: bool = False) -> None:
	ctx = current()
	if facts_changed and not approved:
		doc.facts_reviewed = 0
		doc.copy_reviewed = 0
		doc.ready_to_publish = 0
		doc.reviewed_at = None
		if doc.lifecycle != "archived":
			doc.lifecycle = "draft"
	if approved:
		doc.facts_reviewed = 1
		doc.copy_reviewed = 1
		doc.ready_to_publish = 1
		doc.reviewed_at = now_datetime()
		doc.lifecycle = "reviewed"
	doc.revision = cint(doc.revision) + 1
	doc.save(ignore_permissions=True)
	frappe.get_doc(
		{
			"doctype": "Aqar Property Revision",
			"organization": doc.organization,
			"property": doc.name,
			"revision": doc.revision,
			"action": (action or "Revised")[:140],
			"actor": ctx.user,
			"snapshot": json.dumps(property_dto(doc, history=False, publications=False), default=str),
		}
	).insert(ignore_permissions=True)
	invalidate_dependents(doc)
	ctx.audit("property-revised", "Aqar Property", doc.name, doc.revision, note=action)


def invalidate_dependents(doc) -> None:
	"""A new canonical revision invalidates moderation and campaign approvals bound to older revisions."""
	for review in frappe.get_all(
		"Aqar Verification",
		filters={"property": doc.name, "kind": "Property", "property_revision": ("!=", doc.revision), "status": ("!=", "verification-pending")},
		pluck="name",
	):
		frappe.db.set_value("Aqar Verification", review, {"status": "verification-pending", "notes": _("Invalidated by canonical revision {0}.").format(doc.revision)})
	from aqarpro.api.campaigns import invalidate_for_property

	invalidate_for_property(doc.name, doc.revision)


# --------------------------------------------------------------- commands


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", retry=True)
def create(organization: str, client_id: str | None = None, facts: str | dict | None = None):
	if client_id and frappe.db.exists("Aqar Property", {"client_id": client_id}):
		existing = frappe.db.get_value("Aqar Property", {"client_id": client_id}, ["name", "organization"], as_dict=True)
		if existing.organization != organization:
			errors.conflict(_("Client id already used."))
		return {"id": existing.name, "property": property_dto(existing.name)}
	if frappe.db.count("Aqar Property", {"organization": organization}) >= 5000:
		errors.capacity(_("Property capacity reached for this organization."))
	doc = frappe.new_doc("Aqar Property")
	doc.organization = organization
	doc.client_id = client_id
	doc.lifecycle = "draft"
	doc.status = "Draft"
	doc.currency = "QAR"
	doc.city = ""
	doc.revision = 1
	doc.cheques = 1
	doc.source_kind = "manual"
	if facts:
		apply_facts(doc, _parse(facts, {}))
	doc.insert(ignore_permissions=True)
	frappe.get_doc({"doctype": "Aqar Property Revision", "organization": organization, "property": doc.name,
		"revision": 1, "action": "Draft created", "actor": current().user}).insert(ignore_permissions=True)
	current().audit("property-created", "Aqar Property", doc.name, 1)
	warnings = []
	dup = _duplicate_warning(doc.organization, doc)
	if dup:
		warnings.append(dup)
	payload = {"id": doc.name, "property": property_dto(doc)}
	if warnings:
		payload["warnings"] = warnings
	return payload


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_prop_org)
def revise(name: str, expected_revision: int, changes: str | dict, action: str = "Revised", approved: bool = False):
	changes = _parse(changes, {})
	approved = bool(_parse(approved, False))
	lock_row("Aqar Property", name)
	doc = frappe.get_doc("Aqar Property", name)
	if cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Property changed. Reload the current revision."))
	if not isinstance(changes, dict):
		errors.validation(_("Invalid changes."))

	before = facts_snapshot(doc)
	if "facts" in changes:
		apply_facts(doc, changes["facts"])
	if "media" in changes:
		apply_media(doc, changes["media"])
	if "watermark" in changes:
		doc.watermark = 1 if changes["watermark"] else 0
	if "studioStage" in changes:
		doc.studio_stage = min(max(cint(changes["studioStage"]), 0), 5)
	if "proposal" in changes and isinstance(changes["proposal"], dict):
		doc.proposal_description_en = (changes["proposal"].get("descriptionEn") or "")[:12000]
		doc.proposal_description_ar = (changes["proposal"].get("descriptionAr") or "")[:12000]
	if "source" in changes and isinstance(changes["source"], dict):
		src = changes["source"]
		if src.get("kind") in SOURCE_KINDS:
			doc.source_kind = src["kind"]
		if isinstance(src.get("notes"), str):
			doc.source_notes = src["notes"][:12000]
	if "status" in changes:
		status = changes["status"]
		if status == "archived":
			doc.lifecycle = "archived"
		elif status == "draft":
			doc.lifecycle = "draft"
		elif status == "reviewed" and not approved:
			errors.validation(_("Mark the property reviewed through the approval action."))
	if "marketStatus" in changes:
		ms = changes["marketStatus"]
		if ms not in MARKET_STATUSES:
			errors.validation(_("Unknown listing status."))
		doc.status = ms
	if approved:
		missing = []
		if not (doc.title_en or "").strip():
			missing.append(_("English title"))
		if flt(doc.price) <= 0:
			missing.append(_("Price"))
		if missing:
			errors.validation(_("Complete before approving: {0}").format(", ".join(missing)))

	after = facts_snapshot(doc)
	facts_changed = after != before
	safe_only = False
	if facts_changed:
		from aqarpro.utils.property_edits import only_safe_fact_changes, refresh_active_job_snapshots

		safe_only = only_safe_fact_changes(before, after)
	commit_revision(doc, action, approved=approved, facts_changed=facts_changed and not safe_only)
	if safe_only:
		from aqarpro.utils.property_edits import refresh_active_job_snapshots

		refresh_active_job_snapshots(doc)
	if doc.lifecycle == "archived":
		from aqarpro.api.publishing import withdraw_property_jobs

		withdraw_property_jobs(doc.name, reason="Property archived")
	warnings = []
	dup = _duplicate_warning(doc.organization, doc)
	if dup:
		warnings.append(dup)
	payload = {"id": doc.name, "property": property_dto(doc)}
	if warnings:
		payload["warnings"] = warnings
	return payload


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_prop_org)
def attach_media(name: str, expected_revision: int, file_url: str, room: str = "Other", kind: str = "image", label: str = ""):
	"""Attach a file previously uploaded via /api/method/upload_file to this property."""
	lock_row("Aqar Property", name)
	doc = frappe.get_doc("Aqar Property", name)
	if cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Property changed. Reload the current revision."))
	if room not in ROOMS or kind not in ("image", "floor-plan"):
		errors.validation(_("Choose a valid room and media kind."))
	if len(doc.media or []) >= MAX_MEDIA:
		errors.capacity(_("Maximum {0} media items per property.").format(MAX_MEDIA))
	file_doc = frappe.db.get_value(
		"File",
		{"file_url": file_url, "attached_to_doctype": "Aqar Property", "attached_to_name": name},
		["name", "file_url", "is_private"],
		as_dict=True,
	)
	if not file_doc:
		errors.validation(_("Upload the file to this property first."))
	ext = os.path.splitext(file_url)[1].lower()
	if ext not in (".jpg", ".jpeg", ".png", ".webp", ".pdf"):
		errors.validation(_("Use JPG, PNG, WebP or (floor plans only) PDF files."))
	if ext == ".pdf" and kind != "floor-plan":
		errors.validation(_("PDF files are only accepted as floor plans."))
	processing = strip_image_metadata(file_doc.name) if ext != ".pdf" else "clean"
	doc.append(
		"media",
		{
			"media_id": f"MEDIA-{uuid.uuid4()}",
			"label": (label or os.path.basename(file_url))[:200],
			"room": room,
			"kind": _kind(room, kind, file_url),
			"availability": "uploaded",
			"image": file_doc.file_url,
			"sort_order": len(doc.media or []),
			"processing_status": processing,
		},
	)
	mark_cover(doc)
	commit_revision(doc, f"Media uploaded: {room}", facts_changed=False)
	return {"id": doc.name, "property": property_dto(doc)}


def strip_image_metadata(file_name: str) -> str:
	"""Re-encode the image without EXIF/GPS metadata. Returns processing status."""
	try:
		from PIL import Image, ImageOps

		file_doc = frappe.get_doc("File", file_name)
		path = file_doc.get_full_path()
		with Image.open(path) as img:
			img = ImageOps.exif_transpose(img)
			fmt = (img.format or os.path.splitext(path)[1].lstrip(".")).upper().replace("JPG", "JPEG")
			if fmt == "JPEG" and img.mode not in ("RGB", "L"):
				img = img.convert("RGB")
			clean = Image.new(img.mode, img.size)
			clean.paste(img)
			if max(clean.size) > 4096:
				clean.thumbnail((4096, 4096))
			clean.save(path, format=fmt if fmt in ("JPEG", "PNG", "WEBP") else "JPEG", quality=88)
		return "clean"
	except Exception:
		frappe.log_error("AqarPro media processing failed")
		return "failed"


# ------------------------------------------------------------------ reads


@frappe.whitelist()
@org_read
def list_properties(organization: str, page: int = 1, page_size: int = 25, search: str | None = None):
	page = max(cint(page), 1)
	page_size = min(max(cint(page_size), 1), 100)
	filters = {"organization": organization}
	or_filters = None
	if search:
		like = f"%{search.strip()[:100]}%"
		or_filters = {"title_en": ("like", like), "title_ar": ("like", like), "name": ("like", like), "district": ("like", like)}
	names = frappe.get_all(
		"Aqar Property",
		filters=filters,
		or_filters=or_filters,
		pluck="name",
		order_by="modified desc",
		limit_start=(page - 1) * page_size,
		limit_page_length=page_size + 1,
		ignore_permissions=True,
	)
	return {
		"items": [property_dto(n, history=False) for n in names[:page_size]],
		"nextCursor": str(page + 1) if len(names) > page_size else None,
	}


@frappe.whitelist()
def get_property(name: str):
	doc = frappe.get_doc("Aqar Property", name)
	assert_org_access(doc.organization)
	return property_dto(doc)


# ---------------------------------------------------- backwards compatible


@frappe.whitelist()
def list_user_properties(page: int = 1, page_size: int = 25):
	orgs = get_user_organizations()
	names = frappe.get_all(
		"Aqar Property",
		filters={"organization": ("in", orgs or [""])},
		pluck="name",
		order_by="modified desc",
		limit_start=(max(cint(page), 1) - 1) * min(cint(page_size), 100),
		limit_page_length=min(cint(page_size), 100),
	)
	return [property_dto(n, history=False) for n in names]
