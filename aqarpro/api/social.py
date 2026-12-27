# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Continue with Google or Apple (AQP-UJ-001 REG-04). A button appears only once its keys are saved:

	Google: Desk > Google Settings (Enable, Client ID, Client Secret)
	Apple:  site config, aqarpro_apple: {"client_id": "<services id>", "team_id": "...", "key_id": "...", "private_key": "-----BEGIN ..."}

Redirect address to register with the provider:
	<public site url>/frappe/api/method/aqarpro.api.social.callback
"""

from __future__ import annotations

import hmac
import secrets
import time
from urllib.parse import urlencode

import frappe
import jwt
import requests
from frappe import _
from frappe.utils.password import get_decrypted_password

from aqarpro.api.auth import _admit, _newcomer, identity_by_provider
from aqarpro.api.session import _safe_path
from aqarpro.serializers import SIGNUP_ORG_TYPES
from aqarpro.utils import errors, identity, one_time_code
from aqarpro.utils.command import retry_on_deadlock

STATE_SECONDS = 600
STATE_COOKIE = "aqar_oauth"
PROVIDERS = {
	"google": {
		"authorize": "https://accounts.google.com/o/oauth2/v2/auth",
		"token": "https://oauth2.googleapis.com/token",
		"keys": "https://www.googleapis.com/oauth2/v3/certs",
		"issuers": ("https://accounts.google.com", "accounts.google.com"),
		"scope": "openid email profile",
		"extra": {"prompt": "select_account"},
		"needs": ("client_id", "client_secret"),
	},
	"apple": {
		"authorize": "https://appleid.apple.com/auth/authorize",
		"token": "https://appleid.apple.com/auth/token",
		"keys": "https://appleid.apple.com/auth/keys",
		"issuers": ("https://appleid.apple.com",),
		"scope": "name email",
		"extra": {"response_mode": "form_post"},
		"needs": ("client_id", "team_id", "key_id", "private_key"),
	},
}


def configured_providers() -> list[str]:
	return [name for name in PROVIDERS if _keys(name)]


def _keys(provider: str) -> dict | None:
	keys = _google_keys() if provider == "google" else frappe.conf.get(f"aqarpro_{provider}") or {}
	return keys if all(keys.get(k) for k in PROVIDERS[provider]["needs"]) else None


def _google_keys() -> dict:
	settings = "Google Settings"
	if not frappe.db.get_single_value(settings, "enable"):
		return {}
	return {
		"client_id": (frappe.db.get_single_value(settings, "client_id") or "").strip(),
		"client_secret": get_decrypted_password(settings, settings, "client_secret", raise_exception=False),
	}


def _redirect_uri() -> str:
	base = frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or "http://localhost:3000"
	return f"{base.rstrip('/')}/frappe/api/method/aqarpro.api.social.callback"


@frappe.whitelist(allow_guest=True, methods=["GET"])
def begin(provider: str, next: str = "", locale: str = "en", joining_as: str = "") -> None:
	"""`joining_as` is what the visitor already chose on our page, so a new person is not asked again afterwards."""
	spec, keys = PROVIDERS.get(provider), provider in PROVIDERS and _keys(provider)
	if not keys:
		frappe.throw(_("This way to sign in is not available."), frappe.ValidationError)
	state, nonce, browser = secrets.token_urlsafe(24), secrets.token_urlsafe(24), secrets.token_urlsafe(24)
	frappe.cache.set_value(
		f"aqar_oauth:{state}",
		{
			"provider": provider,
			"nonce": nonce,
			"browser": browser,
			"next": _safe_path(next) if next else "",
			"locale": "ar" if locale == "ar" else "en",
			"as": joining_as if joining_as in ("seeker", "advertise", *SIGNUP_ORG_TYPES) else "",
		},
		expires_in_sec=STATE_SECONDS,
	)
	frappe.local.cookie_manager.set_cookie(STATE_COOKIE, browser, httponly=True, samesite="Lax", max_age=STATE_SECONDS)
	_redirect(
		spec["authorize"]
		+ "?"
		+ urlencode(
			{
				"client_id": keys["client_id"],
				"redirect_uri": _redirect_uri(),
				"response_type": "code",
				"scope": spec["scope"],
				"state": state,
				"nonce": nonce,
				**spec["extra"],
			}
		)
	)


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
def callback(state: str = "", code: str = "", error: str = "", user: str = "", **_rest) -> None:
	saved = frappe.cache.get_value(f"aqar_oauth:{state}")
	if not saved:
		return _back({"locale": "en"}, error="expired")
	if frappe.request.method == "POST":
		# Apple posts from its own site, and browsers leave our cookie out of that. One step through a normal
		# visit brings it back, so the check below holds for both providers.
		if user:
			frappe.cache.set_value(f"aqar_oauth_name:{state}", user[:2000], expires_in_sec=STATE_SECONDS)
		return _redirect(_redirect_uri() + "?" + urlencode({"state": state, "code": code, "error": error}))
	browser = frappe.request.cookies.get(STATE_COOKIE) or ""
	same_browser = hmac.compare_digest(browser, saved["browser"])
	if not same_browser or not one_time_code.claim(f"aqar_oauth:{state}"):
		return _back(saved, error="expired")
	if error or not code:
		return _back(saved, error="cancelled")
	try:
		person = _person(saved, code)
		posted = frappe.cache.get_value(f"aqar_oauth_name:{state}")
		if posted and not person["full_name"]:
			name = (frappe.parse_json(posted) or {}).get("name") or {}
			person["full_name"] = " ".join(filter(None, (name.get("firstName"), name.get("lastName"))))[:140]
		result = resolve(person)
	except Exception:
		frappe.clear_messages()
		errors.log_failure(f"AqarPro sign-in with {saved['provider']} failed")
		return _back(saved, error="failed")
	return _back(saved, result=result)


def _person(saved: dict, code: str) -> dict:
	provider, spec = saved["provider"], PROVIDERS[saved["provider"]]
	keys = _keys(provider)
	answer = requests.post(
		spec["token"],
		data={
			"grant_type": "authorization_code",
			"code": code,
			"redirect_uri": _redirect_uri(),
			"client_id": keys["client_id"],
			"client_secret": keys.get("client_secret") or _apple_secret(keys),
		},
		timeout=15,
	)
	answer.raise_for_status()
	claims = read_id_token(provider, answer.json()["id_token"], keys["client_id"], saved["nonce"])
	return {
		"provider": provider,
		"sub": claims["sub"],
		# Only an address the provider vouches for may open or link an account.
		"email": claims["email"].strip().lower() if claims.get("email") and _true(claims.get("email_verified")) else None,
		"full_name": (claims.get("name") or "")[:140],
	}


def read_id_token(provider: str, token: str, client_id: str, nonce: str) -> dict:
	spec = PROVIDERS[provider]
	key = jwt.PyJWKClient(spec["keys"], timeout=15).get_signing_key_from_jwt(token).key
	claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id, issuer=list(spec["issuers"]), leeway=30)
	if not hmac.compare_digest(str(claims.get("nonce") or ""), nonce):
		raise frappe.AuthenticationError("nonce does not match")
	return claims


def resolve(person: dict) -> dict:
	"""The same provider account signs in again; a matching verified email links to the existing person."""
	provider, sub, email = person["provider"], person["sub"], person["email"]
	user = identity_by_provider(provider, sub) or (email and identity.find_user("email", email))
	if user:

		def link() -> None:
			frappe.db.set_value("User", user, f"custom_{provider}_sub", sub, update_modified=False)
			if email and email == user:
				identity.mark_verified(user, "email", email)

		retry_on_deadlock(link)
		return _admit(user)
	return _newcomer({k: v for k, v in person.items() if v})


def _apple_secret(keys: dict) -> str:
	now = int(time.time())
	claims = {
		"iss": keys["team_id"],
		"iat": now,
		"exp": now + 300,
		"aud": "https://appleid.apple.com",
		"sub": keys["client_id"],
	}
	return jwt.encode(claims, keys["private_key"], algorithm="ES256", headers={"kid": keys["key_id"]})


def _true(value) -> bool:
	return value is True or str(value).lower() == "true"


def _back(saved: dict, result: dict | None = None, error: str = "") -> None:
	locale, next_path = saved["locale"], saved.get("next")
	query = {key: saved[key] for key in ("next", "as") if saved.get(key)}
	if error:
		query["error"] = error
	elif result["status"] == "signed-in":
		return _redirect(next_path or f"/{locale}{result['home']}")
	else:
		# The ticket names the person on the server; the address bar never shows who they are.
		query.update(ticket=result["ticket"], step=result["status"])
	_redirect(f"/{locale}/sign-in?{urlencode(query)}")


def _redirect(location: str) -> None:
	frappe.local.response["type"] = "redirect"
	frappe.local.response["location"] = location
