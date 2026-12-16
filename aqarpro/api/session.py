# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Session bootstrap for the AqarPro frontend.

Sign-in lives in `api/auth.py` and sets Frappe's HTTP-only `sid` cookie. The frontend reaches Frappe through a same-origin
Next.js rewrite, so no cross-site cookies or CORS credentials are needed.
"""

from __future__ import annotations

import secrets
from urllib.parse import urlencode

import frappe
from frappe.sessions import get_csrf_token

from aqarpro.api.onboarding import build_checklist
from aqarpro.utils import identity, one_time_code, two_factor
from aqarpro.utils.capabilities import organization_capabilities
from aqarpro.utils.command import safe_commit
from aqarpro.utils.rbac import is_platform_admin
from aqarpro.serializers import ORG_TYPE_TO_DTO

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
	org_rows = frappe.get_all(
		"CRM Organization",
		filters={"name": ("in", [m.organization for m in memberships] or [""])},
		fields=[
			"name",
			"organization_name",
			"custom_org_status",
			"custom_verification_status",
			"custom_org_type",
			"custom_country",
		],
		ignore_permissions=True,
	)
	names = {r.name: r.organization_name for r in org_rows}
	org_meta = {r.name: r for r in org_rows}
	default = frappe.db.get_value("User", user, "custom_default_crm_organization")
	orgs = [m.organization for m in memberships]
	platform = is_platform_admin(user)
	if default not in orgs:
		default = orgs[0] if orgs else None
	org_snapshot = None
	checklist_summary = None
	if default and default in org_meta:
		row = org_meta[default]
		checklist = build_checklist(default, user)
		checklist_summary = {"completed": checklist["completed"], "total": checklist["total"], "complete": checklist["complete"], "dismissed": checklist["dismissed"]}
		org_snapshot = {
			"id": default,
			"status": row.custom_org_status or "onboarding",
			"verification": row.custom_verification_status or "verification-pending",
			"type": ORG_TYPE_TO_DTO.get(row.custom_org_type, "agency"),
			"country": row.custom_country or "QA",
			"capabilities": organization_capabilities(default),
		}
	person = frappe.db.get_value(
		"User",
		user,
		["custom_verified_mobile", "custom_email_verified", "custom_two_factor_enabled"],
		as_dict=True,
	)
	return {
		"authenticated": True,
		"user": {
			"id": user,
			"fullName": frappe.utils.get_fullname(user),
			"email": identity.real_email(user),
			"mobile": person.custom_verified_mobile,
			# Publishing waits for it once this site can send text messages (utils/verification.py).
			"mobileNeeded": not person.custom_verified_mobile and one_time_code.mobile_available(),
			"emailVerified": bool(person.custom_email_verified) and identity.real_email(user) is not None,
			"twoFactor": bool(person.custom_two_factor_enabled),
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
		"organization": org_snapshot,
		"checklistSummary": checklist_summary,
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
		# The web page explains it and offers a new link on WhatsApp or an email code; nobody is signed in.
		locale = "ar" if claimed and str(link.get("path", "")).startswith("/ar/") else "en"
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = f"/{locale}/link-expired"
		return
	if two_factor.enabled(user):
		from aqarpro.api.auth import make_ticket

		ticket = make_ticket("second-step", user=user, proof=False)
		locale = "ar" if str(link.get("path", "")).startswith("/ar/") else "en"
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = f"/{locale}/sign-in?" + urlencode(
			{"ticket": ticket, "step": "second-step", "next": _safe_path(link["path"])}
		)
		return
	_sign_in(user)
	organization = link.get("organization")
	if organization and frappe.db.exists(
		"Aqar Membership", {"organization": organization, "user": user, "status": "Active"}
	):
		frappe.db.set_value("User", user, "custom_default_crm_organization", organization, update_modified=False)
		frappe.local.flags.commit = True
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = _safe_path(link["path"])


def _sign_in(user: str) -> None:
	# Two devices of one person at the same moment both update the User row, and MariaDB fails the slower one.
	# A new transaction that starts by locking the row makes them take turns.
	safe_commit()
	frappe.db.get_value("User", user, "name", for_update=True)
	frappe.local.login_manager.login_as(user)
	# A stale session cookie on this request queued the session cookies for deletion, and Frappe deletes
	# after it sets: keep the ones the new session just set, or the member lands signed out.
	cookies = getattr(frappe.local, "cookie_manager", None)
	if cookies:
		cookies.to_delete = [key for key in cookies.to_delete if key not in cookies.cookies]


def keep_signed_in(user: str) -> None:
	"""Frappe ends every session of a person whose user type changes, which a first or last membership does.
	Whoever just did that on purpose goes on working, in a new session."""
	from frappe.sessions import hash_sid

	signed_in = frappe.session.user == user and getattr(frappe.local, "login_manager", None)
	if signed_in and not frappe.db.sql("select 1 from tabSessions where sid=%s", hash_sid(frappe.session.sid)):
		_sign_in(user)


def _safe_path(path: str | None) -> str:
	"""Same-site paths only: anything else (absolute URLs, //host, /\\host) becomes the workspace."""
	if not path or not path.startswith("/") or path.startswith(("//", "/\\")):
		return DEFAULT_LOGIN_PATH
	return path
