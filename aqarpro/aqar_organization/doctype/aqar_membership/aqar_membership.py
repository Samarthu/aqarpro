# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.model.document import Document

from aqarpro.utils.rbac import DESK_ROLES
from aqarpro.utils.tenant import clear_membership_cache


class AqarMembership(Document):
	def validate(self):
		self.email = (self.email or "").strip().lower()
		duplicate = frappe.db.exists(
			"Aqar Membership",
			{"organization": self.organization, "email": self.email, "name": ("!=", self.name)},
		)
		if duplicate:
			frappe.throw(_("{0} is already a member of this organization.").format(self.email))
		if self.status != "Active":
			self.available = 0
		self.protect_last_owner()

	def protect_last_owner(self):
		if self.is_new():
			return
		before = self.get_doc_before_save()
		was_active_owner = before and before.role == "owner" and before.status == "Active"
		still_active_owner = self.role == "owner" and self.status == "Active"
		if was_active_owner and not still_active_owner:
			others = frappe.db.sql(
				"select name from `tabAqar Membership` where organization=%s and role='owner' "
				"and status='Active' and name!=%s for update",
				(self.organization, self.name),
			)
			if not others:
				frappe.throw(_("Keep at least one active owner."))

	def on_update(self):
		clear_membership_cache()
		if self.user:
			sync_user_access(self.user)

	def on_trash(self):
		if self.role == "owner" and self.status == "Active":
			others = frappe.db.count(
				"Aqar Membership",
				{"organization": self.organization, "role": "owner", "status": "Active", "name": ("!=", self.name)},
			)
			if not others:
				frappe.throw(_("Keep at least one active owner."))
		clear_membership_cache()

	def after_delete(self):
		if self.user:
			sync_user_access(self.user)


def sync_user_access(user: str):
	"""Mirror active memberships into User Permissions and desk roles."""
	if user in ("Administrator", "Guest"):
		return
	active = frappe.get_all(
		"Aqar Membership", filters={"user": user, "status": "Active"}, fields=["organization", "role"], ignore_permissions=True
	)
	orgs = {row.organization for row in active}

	existing = frappe.get_all(
		"User Permission",
		filters={"user": user, "allow": "CRM Organization"},
		fields=["name", "for_value"],
		ignore_permissions=True,
	)
	for perm in existing:
		if perm.for_value not in orgs:
			frappe.delete_doc("User Permission", perm.name, ignore_permissions=True, force=True)
	have = {perm.for_value for perm in existing}
	for org in orgs - have:
		frappe.get_doc(
			{
				"doctype": "User Permission",
				"user": user,
				"allow": "CRM Organization",
				"for_value": org,
				"apply_to_all_doctypes": 1,
			}
		).insert(ignore_permissions=True)

	wanted = set()
	for row in active:
		wanted.update(DESK_ROLES.get(row.role, ()))
	managed = {r for roles in DESK_ROLES.values() for r in roles}
	user_doc = frappe.get_doc("User", user)
	current = {r.role for r in user_doc.roles}
	to_add = [r for r in wanted - current if frappe.db.exists("Role", r)]
	to_remove = (current & managed) - wanted
	if to_add or to_remove:
		user_doc.flags.ignore_permissions = True
		if to_remove:
			user_doc.remove_roles(*to_remove)
		if to_add:
			user_doc.add_roles(*to_add)
	if orgs and not user_doc.get("custom_default_crm_organization") in orgs:
		frappe.db.set_value("User", user, "custom_default_crm_organization", sorted(orgs)[0], update_modified=False)
