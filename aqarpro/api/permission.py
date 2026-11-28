# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe


AQARPRO_MODULES = {"Aqar Properties", "Aqar Connectors", "Aqar Subscriptions", "Aqar Organization", "Aqar CRM", "Aqar Marketing"}
AQARPRO_ROLES = {"Aqar Agency Admin", "Aqar Agent", "Aqar Platform Admin"}


def has_app_permission():
	if frappe.session.user == "Administrator":
		return True

	roles = set(frappe.get_roles())
	if "System Manager" in roles:
		return True

	if roles & AQARPRO_ROLES:
		return True

	from frappe.utils.modules import get_modules_from_all_apps_for_user

	allowed = {m.get("module_name") for m in get_modules_from_all_apps_for_user()}
	return bool(allowed & AQARPRO_MODULES)