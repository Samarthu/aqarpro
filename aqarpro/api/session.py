# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Session bootstrap for the MaxPro frontend.

Login itself uses Frappe's standard `POST /api/method/login` (usr, pwd), which
sets an HTTP-only `sid` cookie. The frontend reaches Frappe through a same-origin
Next.js rewrite, so no cross-site cookies or CORS credentials are needed.
"""

from __future__ import annotations

import secrets

import frappe
from frappe import _
from frappe.sessions import get_csrf_token

from aqarpro.utils.rbac import is_platform_admin

LOGIN_LINK_SECONDS = 900
DEFAULT_LOGIN_PATH = "/en/workspace"


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def get_session():
	user = frappe.session.user
	if user == "Guest":
		return {"authenticated": False, "user": None, "memberships": [], "csrfToken": None}

	memberships = frappe.get_all(
		"Aqar Membership",
		filters={"user": user, "status": "Active"},
		fields=["name", "organization", "role", "revision"],
		order_by="creation asc",
		ignore_permissions=True,
	)
	names = dict(
		frappe.get_all(
			"CRM Organization",
			filters={"name": ("in", [m.organization for m in memberships] or [""])},
			fields=["name", "organization_name"],
			as_list=True,
			ignore_permissions=True,
		)
	)
	default = frappe.db.get_value("User", user, "custom_default_crm_organization")
	orgs = [m.organization for m in memberships]
	platform = is_platform_admin(user)
	if default not in orgs:
		default = orgs[0] if orgs else None
	return {
		"authenticated": True,
		"user": {
			"id": user,
			"fullName": frappe.utils.get_fullname(user),
			"email": frappe.db.get_value("User", user, "email") or user,
			"platformAdmin": platform,
		},
		"memberships": [
			{
				"id": m.name,
				"organizationId": m.organization,
				"organizationName": names.get(m.organization, m.organization),
				"role": m.role,
			}
			for m in memberships
		],
		"defaultOrganizationId": default,
		"csrfToken": get_csrf_token(),
	}


@frappe.whitelist(methods=["POST"])
def logout():
	frappe.local.login_manager.logout()
	frappe.db.commit()
	return {"ok": True}


@frappe.whitelist(methods=["POST"])
def select_organization(organization: str):
	from aqarpro.utils.tenant import get_membership

	if not get_membership(organization) and not is_platform_admin():
		frappe.throw("Not a member of this organization.", frappe.PermissionError)
	frappe.db.set_value("User", frappe.session.user, "custom_default_crm_organization", organization, update_modified=False)
	return {"ok": True, "organizationId": organization}


def make_login_link(user: str, organization: str | None, path: str) -> str:
	"""A single-use sign-in link (15 minutes) for the WhatsApp assistant; the key lives only in the cache."""
	key = secrets.token_urlsafe(32)
	frappe.cache.set_value(
		f"aqar_wa_login:{key}",
		{"user": user, "organization": organization, "path": _safe_path(path)},
		expires_in_sec=LOGIN_LINK_SECONDS,
	)
	base = frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or "http://localhost:3000"
	base = base.rstrip("/")
	return f"{base}/frappe/api/method/aqarpro.api.session.whatsapp_login?key={key}"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def whatsapp_login(key: str) -> None:
	"""Not Frappe's `login_via_key`: its per-IP limit would be shared by every user behind the Next.js proxy."""
	cache_key = f"aqar_wa_login:{key}"
	link = frappe.cache.get_value(cache_key)
	claimed = bool(link) and frappe.cache.delete(frappe.cache.make_key(cache_key)) == 1
	user = link["user"] if claimed else None
	if not user or not frappe.db.get_value("User", user, "enabled") or is_platform_admin(user):
		frappe.respond_as_web_page(
			_("Link expired"),
			_(
				"This sign-in link has expired or was already used. "
				"Send login to the MaxPro WhatsApp assistant for a new one."
			),
			http_status_code=403,
			indicator_color="red",
		)
		return
	frappe.local.login_manager.login_as(user)
	# A stale session cookie on this request queued the session cookies for deletion, and Frappe deletes
	# after it sets: keep the ones the new session just set, or the member lands signed out.
	cookies = getattr(frappe.local, "cookie_manager", None)
	if cookies:
		cookies.to_delete = [key for key in cookies.to_delete if key not in cookies.cookies]
	organization = link.get("organization")
	if organization and frappe.db.exists(
		"Aqar Membership", {"organization": organization, "user": user, "status": "Active"}
	):
		frappe.db.set_value("User", user, "custom_default_crm_organization", organization, update_modified=False)
		frappe.local.flags.commit = True
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = _safe_path(link["path"])


def _safe_path(path: str | None) -> str:
	"""Same-site paths only: anything else (absolute URLs, //host, /\\host) becomes the workspace."""
	if not path or not path.startswith("/") or path.startswith(("//", "/\\")):
		return DEFAULT_LOGIN_PATH
	return path
