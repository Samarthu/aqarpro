import frappe
from frappe.utils import cint


def execute():
	"""Make the first uploaded photo of every property its cover; a floor plan was the cover when it came first."""
	rows = frappe.get_all(
		"Aqar Property Media",
		filters={"parenttype": "Aqar Property"},
		fields=["name", "parent", "kind", "image", "is_cover", "sort_order", "idx"],
		order_by="parent asc, sort_order asc, idx asc",
	)
	by_property: dict[str, list] = {}
	for row in rows:
		by_property.setdefault(row.parent, []).append(row)
	for media in by_property.values():
		cover = next((row for row in media if row.kind == "image" and row.image), None)
		for row in media:
			want = 1 if row is cover else 0
			if cint(row.is_cover) != want:
				frappe.db.set_value("Aqar Property Media", row.name, "is_cover", want, update_modified=False)
