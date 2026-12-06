# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Session bootstrap for the AqarPro frontend.

Login itself uses Frappe's standard `POST /api/method/login` (usr, pwd), which
sets an HTTP-only `sid` cookie. The frontend reaches Frappe through a same-origin
Next.js rewrite, so no cross-site cookies or CORS credentials are needed.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

import frappe
from frappe import _
from frappe.sessions import get_csrf_token
from frappe.utils import validate_email_address

from aqarpro.utils.rbac import is_platform_admin

LOGIN_LINK_SECONDS = 900
DEFAULT_LOGIN_PATH = "/en/workspace"
LOGIN_CODE_SECONDS = 600
LOGIN_CODE_TRIES = 5
LOGIN_CODE_EMAILS_PER_HOUR = 3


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
		# The web page explains it and offers a new link on WhatsApp or an email code; nobody is signed in.
		locale = "ar" if claimed and str(link.get("path", "")).startswith("/ar/") else "en"
		frappe.local.response["type"] = "redirect"
		frappe.local.response["location"] = f"/{locale}/link-expired"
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


@frappe.whitelist(allow_guest=True, methods=["POST"])
def request_login_code(email: str) -> dict:
	"""Email a 6-digit sign-in code. The answer is the same whether or not the account exists."""
	from aqarpro.assistant import onboarding  # it imports this module

	email = validate_email_address((email or "").strip().lower(), throw=True)
	if onboarding.over_limit(f"login-code:{email}", LOGIN_CODE_EMAILS_PER_HOUR, 3600):
		frappe.throw(_("Too many codes for this email. Try again in an hour."), frappe.TooManyRequestsError)
	user = _code_user(email)
	if user:
		code = onboarding._new_code()
		frappe.cache.set_value(_code_key(email), _code_hash(email, code), expires_in_sec=LOGIN_CODE_SECONDS)
		onboarding._email(email, _("Your AqarPro sign-in code"), _code_email(code), redact=True)
	return {"ok": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def login_with_code(email: str, code: str) -> dict:
	"""Single use; the fifth wrong try burns the code, so guessing a live one is out of reach."""
	from aqarpro.assistant import onboarding

	email = (email or "").strip().lower()
	expected = frappe.cache.get_value(_code_key(email))
	typed = _code_hash(email, onboarding._digits(code or ""))
	user = _code_user(email) if expected and hmac.compare_digest(expected, typed) else None
	if not user:
		if expected and onboarding.over_limit(
			f"login-code-tries:{email}", LOGIN_CODE_TRIES - 1, LOGIN_CODE_SECONDS
		):
			frappe.cache.delete_value(_code_key(email))
		frappe.throw(_("That code is wrong or has expired. Ask for a new one."), frappe.AuthenticationError)
	frappe.cache.delete_value(_code_key(email))
	_sign_in(user)
	return {"ok": True}


def _sign_in(user: str) -> None:
	frappe.local.login_manager.login_as(user)
	# A stale session cookie on this request queued the session cookies for deletion, and Frappe deletes
	# after it sets: keep the ones the new session just set, or the member lands signed out.
	cookies = getattr(frappe.local, "cookie_manager", None)
	if cookies:
		cookies.to_delete = [key for key in cookies.to_delete if key not in cookies.cookies]


def _code_user(email: str) -> str | None:
	user = frappe.db.get_value("User", {"email": email, "enabled": 1}, "name")
	return None if not user or is_platform_admin(user) else user


def _code_key(email: str) -> str:
	return f"aqar_login_code:{email}"


def _code_hash(email: str, code: str) -> str:
	return hashlib.sha256(f"{email}|{code}".encode()).hexdigest()


def _code_email(code: str) -> str:
	return (
		f"<p>Your AqarPro sign-in code is <b>{code}</b>. It works for 10 minutes.</p>"
		f'<p dir="rtl">رمز الدخول إلى عقار برو هو <b>{code}</b>، وهو صالح لمدة 10 دقائق.</p>'
		"<p>If you did not ask for this code, you can ignore this email.</p>"
	)


def _safe_path(path: str | None) -> str:
	"""Same-site paths only: anything else (absolute URLs, //host, /\\host) becomes the workspace."""
	if not path or not path.startswith("/") or path.startswith(("//", "/\\")):
		return DEFAULT_LOGIN_PATH
	return path
