# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""A developer's projects and their units (openspec 0035).

A unit is an ordinary `Aqar Property` with a project, a unit number, a floor and an availability, so photos, portal
publishing and enquiries work as they do for any property.

Visitors see `public_snapshot`, the version somebody with the publish right approved, never a later edit. Availability
is the exception: a reserved or sold unit shows at once.
"""

from __future__ import annotations

import csv
import io
import json
import re
import secrets
import zipfile

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import cint, flt, getdate, now_datetime
from PIL import UnidentifiedImageError
from pypdf.errors import PyPdfError

from aqarpro.api.property import apply_facts, commit_revision, facts_snapshot, mark_cover, strip_image_metadata
from aqarpro.api.public import advertiser_now
from aqarpro.serializers import iso
from aqarpro.utils import errors
from aqarpro.utils.capabilities import org_dto_type
from aqarpro.utils.command import current, lock_row, org_command, org_read, retry_on_deadlock
from aqarpro.utils.tenant import assert_org_access
from aqarpro.utils.verification import is_verified, require_verified, require_verified_contacts

PROJECT, UNIT = "Aqar Project", "Aqar Property"
MAX_PROJECTS, MAX_UNITS, MAX_PHOTOS, MAX_PAYMENTS = 200, 500, 30, 20
MAX_FILE_BYTES, MAX_SHEET_BYTES, MAX_UNPACKED_BYTES = 10 * 1024 * 1024, 2 * 1024 * 1024, 30 * 1024 * 1024
STATUSES = {"available": "Available", "reserved": "Reserved", "sold": "Sold"}
CONSTRUCTION = {"planned": "Planned", "under-construction": "Under construction", "completed": "Completed"}
TYPES = ("Apartment", "Villa", "Townhouse", "Penthouse", "Compound", "Commercial office", "Studio", "Land")
TEXTS = {
	"nameEn": ("name_en", 100),
	"nameAr": ("name_ar", 100),
	"descriptionEn": ("description_en", 12000),
	"descriptionAr": ("description_ar", 12000),
	"city": ("city", 100),
	"district": ("district", 100),
	"latitude": ("latitude", 30),
	"longitude": ("longitude", 30),
	"licence": ("licence_number", 100),
}
# What a spreadsheet may call each column. Letters only, so "Area (sqm)" and "area sqm" are one name.
COLUMNS = {
	"number": ("unit", "unitnumber", "unitno", "number", "رقمالوحدة", "الوحدة"),
	"type": ("type", "propertytype", "unittype", "النوع"),
	"floor": ("floor", "الطابق"),
	"beds": ("bedrooms", "beds", "bedroom", "غرفالنوم"),
	"baths": ("bathrooms", "baths", "bathroom", "الحمامات"),
	"areaSqm": ("area", "areasqm", "areamsq", "size", "sizesqm", "المساحة"),
	"priceQar": ("price", "priceqar", "السعر"),
	"status": ("status", "availability", "الحالة"),
}
STATUS_WORDS = {"متاحة": "available", "متاح": "available", "محجوزة": "reserved", "محجوز": "reserved", "مباعة": "sold", "مباع": "sold"}


def _project_org(kwargs):
	return frappe.db.get_value(PROJECT, kwargs.get("name"), "organization")


def _unit_org(kwargs):
	return frappe.db.get_value(UNIT, {"name": kwargs.get("unit"), "project": ("is", "set")}, "organization")


def _parse(value, kind):
	value = frappe.parse_json(value) if isinstance(value, str) else value
	if not isinstance(value, kind):
		errors.validation(_("Invalid request."))
	return value


def _developers_only(organization: str) -> None:
	if org_dto_type(organization) != "developer":
		errors.forbidden(_("Projects are for developer accounts."))


def _open(name: str, expected_revision: int | None = None):
	lock_row(PROJECT, name)
	doc = frappe.get_doc(PROJECT, name)
	_developers_only(doc.organization)
	if expected_revision is not None and cint(expected_revision) != cint(doc.revision):
		errors.conflict(_("Somebody else changed this project. Reload the page."))
	return doc


def _save(doc, action: str) -> dict:
	doc.revision = cint(doc.revision) + 1
	doc.save(ignore_permissions=True)
	current().audit(action, PROJECT, doc.name, doc.revision)
	return project_dto(doc)


# --------------------------------------------------------------- answers


def _units(project: str, **filters) -> list[frappe._dict]:
	rows = frappe.get_all(
		UNIT,
		filters={"project": project, "lifecycle": ("!=", "archived"), **filters},
		fields=["name", "unit_number", "floor", "unit_status", "property_type", "bedrooms", "bathrooms", "area_sqm", "price"],
		limit_page_length=0,
		ignore_permissions=True,
	)
	return sorted(rows, key=lambda row: _natural(row.unit_number))


def _natural(number: str | None) -> list:
	"""Unit 9 comes before unit 10."""
	return [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in re.findall(r"[0-9]+|[^0-9]+", (number or "").lower())]


def _unit_dto(row) -> dict:
	return {
		"id": row.name,
		"number": row.unit_number or "",
		"floor": row.floor or "",
		"type": row.property_type or "Apartment",
		"beds": cint(row.bedrooms),
		"baths": cint(row.bathrooms),
		"areaSqm": flt(row.area_sqm),
		"priceQar": flt(row.price),
		"status": (row.unit_status or "Available").lower(),
	}


def _facts(doc) -> dict:
	return {
		**{key: doc.get(field) or "" for key, (field, _limit) in TEXTS.items()},
		"construction": next((k for k, v in CONSTRUCTION.items() if v == doc.construction_status), "planned"),
		"handover": str(doc.handover_date or ""),
		"payments": [{"en": row.label_en, "ar": row.label_ar or "", "percent": flt(row.percent)} for row in doc.payment_plan or []],
		"photos": [{"id": row.media_id, "url": row.image} for row in _photos(doc)],
		"brochure": doc.brochure or None,
	}


def _photos(doc) -> list:
	return sorted(doc.media or [], key=lambda row: cint(row.sort_order))


def _public_version(doc, units: list[dict]) -> dict:
	"""Availability is left out: it is always read live."""
	return {**_facts(doc), "units": [{k: v for k, v in unit.items() if k != "status"} for unit in units]}


def missing(doc, units: list[dict]) -> list[str]:
	"""Codes for what the project still needs before it can be published. The website words them."""
	facts, out = _facts(doc), []
	if not facts["descriptionEn"].strip():
		out.append("description")
	if not facts["city"].strip() or not facts["district"].strip():
		out.append("location")
	if not facts["licence"].strip():
		out.append("licence")
	if not facts["photos"]:
		out.append("photo")
	if not units:
		out.append("units")
	elif any(unit["priceQar"] <= 0 or unit["areaSqm"] <= 0 for unit in units):
		out.append("unit-details")
	if facts["payments"] and abs(sum(row["percent"] for row in facts["payments"]) - 100) > 0.01:
		out.append("payment-total")
	if not is_verified(doc.organization):
		out.append("verification")
	return out


def _counts(units: list[dict]) -> dict:
	return {status: sum(unit["status"] == status for unit in units) for status in STATUSES}


def project_dto(doc) -> dict:
	units = [_unit_dto(row) for row in _units(doc.name)]
	return {
		"id": doc.name,
		"organizationId": doc.organization,
		"revision": cint(doc.revision),
		**_facts(doc),
		"published": bool(doc.published),
		"changed": bool(doc.published) and json.loads(doc.public_snapshot or "{}") != _public_version(doc, units),
		"missing": missing(doc, units),
		"units": units,
		"counts": _counts(units),
		"enquiries": frappe.db.count("CRM Lead", {"custom_project": doc.name}),
	}


@frappe.whitelist(methods=["GET"])
@org_read
def list_projects(organization: str) -> list[dict]:
	rows = frappe.get_all(
		PROJECT,
		filters={"organization": organization},
		fields=["name", "name_en", "name_ar", "city", "district", "published", "handover_date"],
		order_by="modified desc",
		limit_page_length=MAX_PROJECTS,
		ignore_permissions=True,
	)
	names = [row.name for row in rows]
	units, covers = {}, {}
	if names:
		for unit in frappe.get_all(
			UNIT,
			filters={"project": ("in", names), "lifecycle": ("!=", "archived")},
			fields=["project", "unit_status"],
			limit_page_length=0,
			ignore_permissions=True,
		):
			units.setdefault(unit.project, []).append({"status": (unit.unit_status or "Available").lower()})
		for photo in frappe.get_all(
			"Aqar Property Media",
			filters={"parenttype": PROJECT, "parent": ("in", names), "is_cover": 1},
			fields=["parent", "image"],
			limit_page_length=0,
			ignore_permissions=True,
		):
			covers[photo.parent] = photo.image
	return [
		{
			"id": row.name,
			"nameEn": row.name_en,
			"nameAr": row.name_ar or "",
			"city": row.city or "",
			"district": row.district or "",
			"published": bool(row.published),
			"handover": str(row.handover_date or ""),
			"cover": covers.get(row.name),
			"counts": _counts(units.get(row.name, [])),
		}
		for row in rows
	]


@frappe.whitelist(methods=["GET"])
def get_project(name: str) -> dict:
	doc = frappe.get_doc(PROJECT, name)
	assert_org_access(doc.organization)
	return project_dto(doc)


# --------------------------------------------------------------- the project


def _apply(doc, facts: dict) -> None:
	for key, (field, limit) in TEXTS.items():
		if key in facts:
			value = facts[key]
			if not isinstance(value, str) or len(value) > limit:
				errors.validation(_("{0} is too long or invalid.").format(key))
			doc.set(field, value.strip())
	if not (doc.name_en or "").strip():
		errors.validation(_("Enter the project name in English."))
	for field, bound in (("latitude", 90), ("longitude", 180)):
		if doc.get(field):
			try:
				# "nan" is a number to Python, and no comparison with it is true.
				if not abs(float(doc.get(field))) <= bound:
					raise ValueError
			except ValueError:
				errors.validation(_("Enter a valid {0}.").format(field))
	if "construction" in facts:
		if facts["construction"] not in CONSTRUCTION:
			errors.validation(_("Choose the construction status."))
		doc.construction_status = CONSTRUCTION[facts["construction"]]
	if "handover" in facts:
		try:
			doc.handover_date = getdate(facts["handover"]) if facts["handover"] else None
		except Exception:
			errors.validation(_("Enter a valid handover date."))
	if "payments" in facts:
		rows = facts["payments"]
		if not isinstance(rows, list) or len(rows) > MAX_PAYMENTS or not all(isinstance(row, dict) for row in rows):
			errors.validation(_("The payment plan can have up to {0} steps.").format(MAX_PAYMENTS))
		plan = []
		for row in rows:
			label, label_ar, percent = row.get("en"), row.get("ar") or "", _number(row.get("percent"), _("Percent"))
			if not isinstance(label, str) or not label.strip() or not isinstance(label_ar, str) or not 0 < percent <= 100:
				errors.validation(_("Give every payment step a name and a percentage."))
			plan.append({"label_en": label.strip()[:140], "label_ar": label_ar.strip()[:140], "percent": percent})
		doc.set("payment_plan", plan)


@frappe.whitelist(methods=["POST"])
@org_command("property.edit")
def create(organization: str, facts: str | dict) -> dict:
	_developers_only(organization)
	if frappe.db.count(PROJECT, {"organization": organization}) >= MAX_PROJECTS:
		errors.capacity(_("You have reached the most projects one company can have."))
	doc = frappe.new_doc(PROJECT)
	doc.organization = organization
	doc.revision = 1
	_apply(doc, _parse(facts, dict))
	doc.insert(ignore_permissions=True)
	current().audit("project-created", PROJECT, doc.name, 1)
	return project_dto(doc)


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org)
def update(name: str, expected_revision: int, facts: str | dict) -> dict:
	doc = _open(name, expected_revision)
	before = _inherited(doc)
	_apply(doc, _parse(facts, dict))
	_pass_on(doc, before)
	return _save(doc, "project-updated")


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_project_org)
def publish(name: str, expected_revision: int) -> dict:
	"""Approve what the project says now. Publishing again replaces what visitors see."""
	doc = _open(name, expected_revision)
	require_verified(doc.organization)
	require_verified_contacts(current().user)
	units = [_unit_dto(row) for row in _units(name)]
	if missing(doc, units):
		errors.validation(_("Complete the project before you publish it."))
	doc.public_snapshot = json.dumps(_public_version(doc, units))
	doc.published = 1
	doc.published_at = doc.published_at or now_datetime()
	doc.published_by = current().user
	return _save(doc, "project-published")


@frappe.whitelist(methods=["POST"])
@org_command("publish", org_from=_project_org)
def unpublish(name: str) -> dict:
	doc = _open(name)
	doc.published = 0
	return _save(doc, "project-unpublished")


# --------------------------------------------------------------- photos and brochure


def _upload(limit: int, endings: tuple[str, ...], refusal: str) -> tuple[str, bytes]:
	upload = frappe.request.files.get("file") if frappe.request else None
	if not upload or not upload.filename:
		errors.validation(_("Choose a file to upload."))
	filename = re.split(r"[/\\]", upload.filename)[-1][-120:]
	if not filename.lower().endswith(endings):
		errors.validation(refusal)
	content = upload.stream.read(limit + 1)
	if not content or len(content) > limit:
		errors.validation(_("The file must be smaller than {0} MB.").format(limit // (1024 * 1024)))
	return filename, content


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org, idempotent=False)
def upload_file(name: str, kind: str) -> dict:
	doc = _open(name)
	unreadable = _("This file cannot be opened. Save it again and upload it once more.")
	if kind == "photo":
		if len(doc.media or []) >= MAX_PHOTOS:
			errors.capacity(_("A project can have up to {0} photos.").format(MAX_PHOTOS))
		filename, content = _upload(MAX_FILE_BYTES, (".jpg", ".jpeg", ".png", ".webp"), _("Upload a JPG, PNG or WebP photo."))
	elif kind == "brochure":
		filename, content = _upload(MAX_FILE_BYTES, (".pdf",), _("Upload the brochure as a PDF."))
		if not content.startswith(b"%PDF-"):
			errors.validation(_("Upload the brochure as a PDF."))
	else:
		errors.validation(_("Invalid request."))
	try:
		file = frappe.get_doc(
			{
				"doctype": "File",
				# Frappe shares one stored file between equal names and contents; a photo is rewritten below, so keep it apart.
				"file_name": f"{secrets.token_hex(4)}-{filename}",
				"attached_to_doctype": PROJECT,
				"attached_to_name": name,
				"is_private": 0,
				"content": content,
			}
		).insert(ignore_permissions=True)
	except PyPdfError:
		errors.validation(_("This PDF is damaged. Save it again and upload it once more."))
	except (UnidentifiedImageError, OSError):
		errors.validation(unreadable)
	if kind == "brochure":
		doc.brochure = file.file_url
		return _save(doc, "project-brochure-uploaded")
	# Also takes out the place and the phone a photo was taken with. What cannot be opened is not a photo.
	if strip_image_metadata(file.name) != "clean":
		file.delete(ignore_permissions=True)
		errors.validation(unreadable)
	doc.append(
		"media",
		{
			"media_id": f"MEDIA-{frappe.generate_hash(length=16)}",
			"label": filename,
			"room": "Exterior",
			"kind": "image",
			"availability": "uploaded",
			"image": file.file_url,
			"sort_order": max([cint(row.sort_order) for row in doc.media or []], default=-1) + 1,
			"processing_status": "clean",
		},
	)
	mark_cover(doc)
	return _save(doc, "project-photo-uploaded")


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org)
def arrange_photos(name: str, expected_revision: int, photos: str | list) -> dict:
	"""The photos in their new order; the ones left out are removed. The first is the cover."""
	doc = _open(name, expected_revision)
	order = _parse(photos, list)
	rows = {row.media_id: row for row in doc.media or []}
	if len(set(map(str, order))) != len(order) or any(photo not in rows for photo in order):
		errors.validation(_("Invalid request."))
	for place, photo in enumerate(order):
		rows[photo].sort_order = place
	doc.set("media", [rows[photo] for photo in order])
	mark_cover(doc)
	# Removed files stay on the server: the published version may still show them.
	return _save(doc, "project-photos-arranged")


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org)
def remove_brochure(name: str, expected_revision: int) -> dict:
	doc = _open(name, expected_revision)
	doc.brochure = None
	return _save(doc, "project-brochure-removed")


# --------------------------------------------------------------- units


def _number(value, label: str) -> float:
	"""12,500 and Arabic digits are numbers too. Empty is zero."""
	if value in (None, ""):
		return 0
	try:
		number = float(re.sub(r"[,٬\s]", "", str(value)).replace("٫", "."))
	except ValueError:
		number = -1
	if isinstance(value, bool) or not 0 <= number <= 1e12:
		errors.validation(_("{0} must be a number.").format(label))
	return number


def _clean_unit(unit: dict) -> dict:
	def text(key: str, limit: int) -> str:
		value = unit.get(key)
		# A spreadsheet hands over 1204 as a number, sometimes as 1204.0.
		value = str(int(value)) if isinstance(value, float) and value.is_integer() else str(value if value is not None else "")
		if len(value.strip()) > limit:
			errors.validation(_("{0} is too long or invalid.").format(key))
		return value.strip()

	number = text("number", 30)
	if not number:
		errors.validation(_("Enter the unit number."))
	kind = next((t for t in TYPES if t.lower() == (text("type", 60) or "Apartment").lower()), None)
	if not kind:
		errors.validation(_("The type must be one of: {0}.").format(", ".join(TYPES)))
	status = text("status", 30).lower()
	status = STATUS_WORDS.get(status, status)
	if status and status not in STATUSES:
		errors.validation(_("The status must be available, reserved or sold."))
	return {
		"number": number,
		"floor": text("floor", 30),
		"type": kind,
		"beds": cint(_number(unit.get("beds"), _("Bedrooms"))),
		"baths": cint(_number(unit.get("baths"), _("Bathrooms"))),
		"areaSqm": _number(unit.get("areaSqm"), _("Area")),
		"priceQar": _number(unit.get("priceQar"), _("Price")),
		"status": status,
	}


def _store_unit(project, unit: dict, name: str | None) -> bool:
	"""Create the unit, or change it when something is different. True when it is new."""
	facts = {"propertyType": unit["type"], "beds": unit["beds"], "baths": unit["baths"], "areaSqm": unit["areaSqm"], "priceQar": unit["priceQar"]}
	if name:
		doc = frappe.get_doc(UNIT, name)
		before = (facts_snapshot(doc), doc.unit_number, doc.floor or "")
		apply_facts(doc, facts)
		doc.unit_number, doc.floor = unit["number"], unit["floor"]
		after = (facts_snapshot(doc), doc.unit_number, doc.floor or "")
		if after != before:
			commit_revision(doc, "Unit changed", facts_changed=after[0] != before[0])
		_set_status(doc, unit["status"])
		return False
	doc = frappe.new_doc(UNIT)
	doc.update(
		{
			"organization": project.organization,
			"client_id": _unit_id(),
			"lifecycle": "draft",
			"status": "Draft",
			"currency": "QAR",
			"revision": 1,
			"cheques": 1,
			"source_kind": "manual",
			"project": project.name,
			"unit_number": unit["number"],
			"floor": unit["floor"],
			"unit_status": STATUSES[unit["status"] or "available"],
			**_inherited(project),
			**_titles(project, unit["number"]),
		}
	)
	apply_facts(doc, {**facts, "purpose": "sale"})
	doc.insert(ignore_permissions=True)
	frappe.get_doc(
		{"doctype": "Aqar Property Revision", "organization": doc.organization, "property": doc.name, "revision": 1, "action": "Unit added", "actor": current().user}
	).insert(ignore_permissions=True)
	return True


def _titles(project, number: str) -> dict:
	return {
		"title_en": f"{project.name_en}, unit {number}"[:140],
		"title_ar": f"{project.name_ar or project.name_en}، وحدة {number}"[:140],
	}


def _inherited(project) -> frappe._dict:
	"""What a unit takes from its project."""
	return frappe._dict({field: project.get(field) or "" for field in ("city", "district", "latitude", "longitude")})


def _pass_on(project, before: dict) -> None:
	"""A new address reaches the units that still have the old one. Units somebody already reviewed are left alone."""
	after = _inherited(project)
	if after == before:
		return
	for unit in frappe.get_all(
		UNIT, filters={"project": project.name, "lifecycle": "draft"}, fields=["name", *before], limit_page_length=0, ignore_permissions=True
	):
		if all((unit.get(field) or "") == value for field, value in before.items()):
			frappe.db.set_value(UNIT, unit.name, dict(after))


def _unit_id() -> str:
	while True:
		name = f"AQ-{secrets.randbelow(10**9):09d}"
		if not frappe.db.exists(UNIT, name):
			return name


def _set_status(doc, status: str) -> None:
	if not status or doc.unit_status == STATUSES[status]:
		return
	# Not a new revision: the reviewed facts are the same, only the availability changed.
	frappe.db.set_value(UNIT, doc.name, "unit_status", STATUSES[status])
	if status == "sold":
		from aqarpro.api.publishing import withdraw_property_jobs

		withdraw_property_jobs(doc.name, reason="Unit sold")


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org, retry=True)
def save_unit(name: str, unit: str | dict, unit_id: str | None = None) -> dict:
	project = _open(name)
	clean = _clean_unit(_parse(unit, dict))
	rows = _units(name)
	if unit_id and unit_id not in {row.name for row in rows}:
		errors.validation(_("This unit is not in the project."))
	if any(row.name != unit_id and (row.unit_number or "").lower() == clean["number"].lower() for row in rows):
		errors.validation(_("Unit {0} is already in this project.").format(clean["number"]))
	if not unit_id and len(rows) >= MAX_UNITS:
		errors.capacity(_("A project can have up to {0} units.").format(MAX_UNITS))
	_store_unit(project, clean, unit_id)
	current().audit("project-unit-saved", PROJECT, name, note=clean["number"])
	return project_dto(project)


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_unit_org, retry=True)
def set_unit_status(unit: str, status: str) -> dict:
	if status not in STATUSES:
		errors.validation(_("The status must be available, reserved or sold."))
	project = _open(frappe.db.get_value(UNIT, unit, "project"))
	doc = frappe.get_doc(UNIT, unit)
	_set_status(doc, status)
	current().audit("project-unit-status", UNIT, unit, note=status)
	return project_dto(project)


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_unit_org, retry=True)
def remove_unit(unit: str) -> dict:
	"""The property is archived, not deleted: enquiries point at it."""
	from aqarpro.api.publishing import withdraw_property_jobs

	project = _open(frappe.db.get_value(UNIT, unit, "project"))
	doc = frappe.get_doc(UNIT, unit)
	doc.lifecycle = "archived"
	commit_revision(doc, "Removed from the project")
	withdraw_property_jobs(unit, reason="Unit removed")
	return project_dto(project)


def _read_sheet(filename: str, content: bytes) -> list[list]:
	try:
		if filename.lower().endswith(".csv"):
			text = content.decode("utf-8-sig")
			return list(csv.reader(io.StringIO(text), delimiter=";" if text.split("\n", 1)[0].count(";") > 1 else ","))
		with zipfile.ZipFile(io.BytesIO(content)) as packed:
			if sum(part.file_size for part in packed.infolist()) > MAX_UNPACKED_BYTES:
				raise ValueError("unpacked size")
		from frappe.utils.xlsxutils import read_xlsx_file_from_attached_file

		return read_xlsx_file_from_attached_file(fcontent=content, read_only=True)
	except Exception:
		errors.validation(_("This file cannot be read. Save it as CSV (UTF-8) or Excel (.xlsx) and try again."))


def read_units(rows: list[list]) -> list[dict]:
	"""Every row is checked before anything is saved, and the message says which row to correct."""
	rows = [(line, row) for line, row in enumerate(rows, 1) if any(str(cell if cell is not None else "").strip() for cell in row)]
	if len(rows) < 2:
		errors.validation(_("The file has no units."))
	keys = {}
	for place, cell in enumerate(rows[0][1]):
		word = re.sub(r"[^a-z\u0621-\u064a]", "", str(cell or "").lower())
		key = next((key for key, names in COLUMNS.items() if word in names), None)
		if key and key not in keys.values():
			keys[place] = key
	if "number" not in keys.values():
		errors.validation(_('The first row must name the columns, and one of them must be "Unit".'))
	if len(rows) - 1 > MAX_UNITS:
		errors.capacity(_("A project can have up to {0} units.").format(MAX_UNITS))
	units, seen = [], set()
	for line, row in rows[1:]:
		unit = {keys[place]: cell for place, cell in enumerate(row) if place in keys}
		try:
			clean = _clean_unit(unit)
			if clean["number"].lower() in seen:
				errors.validation(_("Unit {0} is in the file twice.").format(clean["number"]))
		except errors.AqarValidationError as problem:
			frappe.clear_messages()
			errors.validation(_("Row {0}: {1}").format(line, str(problem)))
		seen.add(clean["number"].lower())
		units.append((clean, set(unit)))
	return units


@frappe.whitelist(methods=["POST"])
@org_command("property.edit", org_from=_project_org, idempotent=False)
def import_units(name: str) -> dict:
	"""Add units from a CSV or Excel file. A unit number that is already there is updated, so a new price list is one upload."""
	units = read_units(_read_sheet(*_upload(MAX_SHEET_BYTES, (".csv", ".xlsx"), _("Upload a CSV or Excel (.xlsx) file."))))
	return retry_on_deadlock(lambda: store_units(_open(name), units))


def store_units(project, units: list) -> dict:
	known = {(row.unit_number or "").lower(): row for row in _units(project.name)}
	if len(known.keys() | {unit["number"].lower() for unit, _given in units}) > MAX_UNITS:
		errors.capacity(_("A project can have up to {0} units.").format(MAX_UNITS))
	added = 0
	for unit, given in units:
		row = known.get(unit["number"].lower())
		if row:
			# A column the file does not have keeps what the unit already says.
			unit = {**unit, **{key: value for key, value in _unit_dto(row).items() if key in unit and key not in given}}
		added += _store_unit(project, unit, row and row.name)
	current().audit("project-units-imported", PROJECT, project.name, note=f"{added} added, {len(units) - added} already there")
	return {"added": added, "updated": len(units) - added, "project": project_dto(project)}


# --------------------------------------------------------------- the public website


def _public(rows: list, full: bool) -> list[dict]:
	"""The approved version with today's availability. A company that is suspended or refused shows nothing."""
	companies = {
		row.name: row
		for row in frappe.get_all(
			"CRM Organization",
			filters={"name": ("in", list({row.organization for row in rows}) or [""])},
			fields=["name", "organization_name", "custom_brand_name", "custom_moj_license", "custom_org_status", "custom_verification_status", "custom_settings"],
			ignore_permissions=True,
		)
		if row.custom_org_status != "suspended" and row.custom_verification_status != "rejected"
	}
	out = []
	for row in rows:
		company = companies.get(row.organization)
		if not company or not row.public_snapshot:
			continue
		facts = json.loads(row.public_snapshot)
		now = {unit.name: (unit.unit_status or "Available").lower() for unit in _units(row.name)}
		units = [{**unit, "status": now[unit["id"]]} for unit in facts.pop("units") if unit["id"] in now]
		prices = [unit["priceQar"] for unit in units if unit["status"] == "available"]
		out.append(
			{
				**facts,
				"id": row.name,
				"photos": [photo["url"] for photo in facts["photos"]],
				"publishedAt": iso(row.published_at),
				"counts": _counts(units),
				"fromPrice": min(prices, default=None),
				"beds": sorted({unit["beds"] for unit in units if unit["status"] == "available" and unit["beds"]}),
				"advertiser": advertiser_now(
					{"advertiser": {"name": company.custom_brand_name or company.organization_name, "license": company.custom_moj_license or ""}}, company
				),
				# The price of a sold unit is between the buyer and the developer.
				**({"units": [{**unit, "priceQar": None if unit["status"] == "sold" else unit["priceQar"]} for unit in units]} if full else {}),
			}
		)
	return out


def _published(**filters) -> list:
	return frappe.get_all(
		PROJECT,
		filters={"published": 1, **filters},
		fields=["name", "organization", "public_snapshot", "published_at"],
		order_by="published_at desc",
		limit_page_length=60,
		ignore_permissions=True,
	)


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def public_projects() -> list[dict]:
	return _public(_published(), full=False)


@frappe.whitelist(allow_guest=True, methods=["GET"])
@rate_limit(limit=300, seconds=60)
def public_project(name: str) -> dict:
	found = _public(_published(name=str(name)), full=True)
	if not found:
		raise frappe.DoesNotExistError
	return found[0]
