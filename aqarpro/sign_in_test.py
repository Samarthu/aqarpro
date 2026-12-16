# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Prepare a local site for trying sign-in and the WhatsApp assistant by hand, and tidy up afterwards.

    bench --site aqarpro.local execute aqarpro.sign_in_test.start
    bench --site aqarpro.local execute aqarpro.sign_in_test.finish

Developer mode only. `start` makes every code 123456 and sends nothing. `finish` deletes the people and companies made
since `start` whose name starts with "Test " or "E2E ", and puts the settings back; add `--kwargs "{'everyone': 1}"` to
delete everything made since `start`, whatever its name. The steps are in maxpro/docs/42-sign-in-testing.md."""

from __future__ import annotations

import frappe
from frappe.installer import update_site_config

CODE = "123456"
# The bot simulator introduces itself as "Simulator".
MARKS = ("Test ", "E2E ", "Simulator")
BOT = "AqarPro local test"
BOT_NUMBER = "97400000000"
SETTINGS = "Aqar Platform Settings"
FIELDS = ("assistant_enabled", "assistant_whatsapp_account", "public_site_url")
SAVED = "aqarpro_sign_in_test"
# Used only while the real value is empty, and removed again by `finish`.
PLACEHOLDERS = {"assistant_whatsapp_number": BOT_NUMBER, "assistant_support_contact": "support@example.com"}


def _developer_only() -> None:
	if not frappe.conf.developer_mode:
		frappe.throw("This only runs on a site in developer mode.")


def start(web_url: str = "http://localhost:3001") -> None:
	_developer_only()
	if not frappe.conf.get(SAVED):
		before = {field: frappe.db.get_single_value(SETTINGS, field) for field in FIELDS}
		before["signed_webhooks"] = bool(_webhook_secret())
		before["throttle_user_limit"] = frappe.conf.get("throttle_user_limit")
		before["started"] = str(frappe.utils.now_datetime())
		update_site_config(SAVED, before)
	update_site_config("assistant_test_code", CODE)
	update_site_config("throttle_user_limit", 2000)
	account = frappe.db.get_value("WA Account", {"account_name": BOT}) or _bot_account()
	frappe.db.set_single_value(
		SETTINGS,
		{
			"assistant_enabled": 1,
			"assistant_whatsapp_account": account,
			"public_site_url": web_url,
		},
	)
	for field, placeholder in PLACEHOLDERS.items():
		if not frappe.db.get_single_value(SETTINGS, field):
			frappe.db.set_single_value(SETTINGS, field, placeholder)
	if not _webhook_secret():
		# Nothing can reach a local site; this only lets the bot trust the simulated number.
		frappe.db.set_single_value("WA Settings", "webhook_secret", frappe.generate_hash(length=32))
	frappe.db.commit()
	print(f"Ready. Every code is {CODE} and nothing is sent. Web app: {web_url}")


def finish(everyone: bool = False) -> None:
	"""`everyone` also removes people and companies with ordinary names: everything made since `start`, yours included."""
	_developer_only()
	marks = ("",) if everyone else MARKS
	before = frappe.conf.get(SAVED)
	if not before:
		print("Nothing to tidy: start was not run on this site.")
		return
	people = _made_since(before["started"], marks, "User", "full_name")
	organizations = _made_since(before["started"], marks, "CRM Organization", "organization_name")
	for lead in _made_since(before["started"], marks, "CRM Lead", "lead_name"):
		phone = frappe.db.get_value("CRM Lead", lead, "mobile_no")
		if phone:
			frappe.db.delete("Aqar Consent", {"phone": phone})
		_delete("CRM Lead", lead)
	for profile in _made_since(before["started"], marks, "WA Profile", "profile_name"):
		number = frappe.db.get_value("WA Profile", profile, "phone_number") or ""
		frappe.db.delete("Aqar Consent", {"phone": f"+{number.lstrip('+')}"})
		_delete("WA Profile", profile)
	for organization in organizations:
		_delete("CRM Organization", organization)
	for user in people:
		_delete("User", user)
	# Frappe makes a contact for every person and keeps it when the person goes.
	for contact in _made_since(before["started"], marks, "Contact", "full_name"):
		_delete("Contact", contact)
	frappe.db.set_single_value(SETTINGS, {field: before.get(field) for field in FIELDS})
	for field, placeholder in PLACEHOLDERS.items():
		if frappe.db.get_single_value(SETTINGS, field) == placeholder:
			frappe.db.set_single_value(SETTINGS, field, None)
	if not before["signed_webhooks"]:
		frappe.db.set_single_value("WA Settings", "webhook_secret", None)
	for account in frappe.get_all("WA Account", filters={"account_name": BOT}, pluck="name"):
		# Not delete_doc: that would ask Meta to disconnect an account that does not exist.
		_delete_rows("WA Account", {"name": account})
	update_site_config(SAVED, "None")
	update_site_config("assistant_test_code", "None")
	update_site_config("throttle_user_limit", before["throttle_user_limit"] or "None")
	frappe.db.commit()
	print(f"Removed {len(people)} test people and {len(organizations)} test companies. Codes are real again.")


def _webhook_secret() -> str | None:
	return frappe.db.get_single_value("WA Settings", "webhook_secret")


def _bot_account() -> str:
	account = frappe.get_doc({"doctype": "WA Account", "account_name": BOT, "status": "Active", "phone_id": "local-test",
		"business_id": "local-test", "app_id": "local-test", "access_token": "local-test"})
	return account.insert(ignore_permissions=True).name


def _made_since(started: str, marks: tuple[str, ...], doctype: str, field: str) -> list[str]:
	names = []
	for mark in marks:
		names += frappe.get_all(doctype, filters={field: ("like", f"{mark}%"), "creation": (">=", started)}, pluck="name")
	return names


def _delete(doctype: str, name: str) -> None:
	"""Rows that point at it go first, then the record. Only our own doctypes and the chat and lead tables are touched."""
	fields = frappe.get_all("DocField", filters={"fieldtype": "Link", "options": doctype}, fields=["parent", "fieldname"])
	fields += [frappe._dict(parent=f.dt, fieldname=f.fieldname) for f in frappe.get_all("Custom Field", filters={"fieldtype": "Link", "options": doctype}, fields=["dt", "fieldname"])]
	for field in fields:
		meta = frappe.get_meta(field.parent)
		if not meta.issingle and not meta.istable and (field.parent.startswith(("Aqar ", "WA ")) or field.parent == "CRM Lead"):
			_delete_rows(field.parent, {field.fieldname: name})
	frappe.delete_doc(doctype, name, force=True, ignore_permissions=True, delete_permanently=True)


def _delete_rows(doctype: str, filters: dict) -> None:
	"""Delete rows with their child rows and uploaded files, without running what the doctype does on delete."""
	names = frappe.get_all(doctype, filters=filters, pluck="name")
	if not names:
		return
	for file in frappe.get_all("File", filters={"attached_to_doctype": doctype, "attached_to_name": ("in", names)}, pluck="name"):
		frappe.delete_doc("File", file, force=True, ignore_permissions=True, delete_permanently=True)
	for table in frappe.get_meta(doctype).get_table_fields():
		frappe.db.delete(table.options, {"parenttype": doctype, "parent": ("in", names)})
	frappe.db.delete(doctype, {"name": ("in", names)})
