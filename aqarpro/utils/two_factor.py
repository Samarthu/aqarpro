# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Two-step sign-in with an authenticator app (AQP-UJ-001 B10): optional for advertisers, required for staff
where `aqarpro_require_staff_2fa` is set in site config."""

from __future__ import annotations

import hashlib
import json
import secrets
import time

import frappe
import pyotp
from frappe import _
from frappe.twofactor import get_qr_svg_code
from frappe.utils import cint
from frappe.utils.password import get_decrypted_password, remove_encrypted_password, set_encrypted_password

from aqarpro.utils.one_time_code import _count
from aqarpro.utils.rbac import is_platform_admin

SECRET_FIELD = "aqar_totp_secret"
PENDING_FIELD = "aqar_totp_pending"
RECOVERY_CODES = 8
TRIES, LOCK_SECONDS = 5, 900


def enabled(user: str) -> bool:
	return bool(cint(frappe.db.get_value("User", user, "custom_two_factor_enabled")))


def must_enrol(user: str) -> bool:
	return bool(frappe.conf.get("aqarpro_require_staff_2fa")) and is_platform_admin(user) and not enabled(user)


def begin(user: str) -> dict:
	"""A fresh secret, unused until `confirm` proves the app has it."""
	secret = pyotp.random_base32()
	set_encrypted_password("User", user, secret, PENDING_FIELD)
	label = frappe.db.get_value("User", user, "custom_verified_mobile") if user.endswith(".invalid") else user
	uri = pyotp.TOTP(secret).provisioning_uri(name=label or "AqarPro account", issuer_name="AqarPro")
	svg = get_qr_svg_code(uri)
	return {"secret": secret, "uri": uri, "qr": svg.decode() if isinstance(svg, bytes) else svg}


def confirm(user: str, code: str) -> list[str]:
	"""Turn it on and return the recovery codes, shown once."""
	secret = get_decrypted_password("User", user, PENDING_FIELD, raise_exception=False)
	if not secret or not _matches(user, secret, code):
		frappe.throw(_("That code does not match. Check the time on your phone and try the next code."), frappe.AuthenticationError)
	codes = ["-".join((secrets.token_hex(2), secrets.token_hex(2))) for _i in range(RECOVERY_CODES)]
	set_encrypted_password("User", user, secret, SECRET_FIELD)
	remove_encrypted_password("User", user, PENDING_FIELD)
	frappe.db.set_value(
		"User",
		user,
		{"custom_two_factor_enabled": 1, "custom_recovery_codes": json.dumps([_hash(user, c) for c in codes])},
		update_modified=False,
	)
	return codes


def turn_off(user: str) -> None:
	remove_encrypted_password("User", user, SECRET_FIELD)
	frappe.db.set_value(
		"User", user, {"custom_two_factor_enabled": 0, "custom_recovery_codes": None}, update_modified=False
	)


def check(user: str, code: str) -> None:
	"""An app code or an unused recovery code; five misses lock this step for 15 minutes."""
	if _count(f"aqar_2fa_tries:{user}", LOCK_SECONDS) > TRIES:
		frappe.throw(_("Too many wrong codes. Try again in 15 minutes."), frappe.TooManyRequestsError)
	secret = get_decrypted_password("User", user, SECRET_FIELD, raise_exception=False)
	if not (secret and _matches(user, secret, code)) and not _use_recovery_code(user, code):
		frappe.throw(_("That code does not match. Try the next one from your app."), frappe.AuthenticationError)
	frappe.cache.delete_value(f"aqar_2fa_tries:{user}")


def _matches(user: str, secret: str, code: str) -> bool:
	from aqarpro.assistant.onboarding import _digits

	typed, totp, now = _digits(code or ""), pyotp.TOTP(secret), int(time.time())
	for step in (now // 30, now // 30 - 1, now // 30 + 1):
		if len(typed) == 6 and secrets.compare_digest(totp.at(step * 30), typed):
			# Each 30-second code works once, so one read over a shoulder is already spent.
			return _count(f"aqar_2fa_used:{user}:{secret[:4]}:{step}", 120) == 1
	return False


def _use_recovery_code(user: str, code: str) -> bool:
	hashes = json.loads(frappe.db.get_value("User", user, "custom_recovery_codes", for_update=True) or "[]")
	typed = _hash(user, (code or "").strip().lower())
	if typed not in hashes:
		return False
	hashes.remove(typed)
	frappe.db.set_value("User", user, "custom_recovery_codes", json.dumps(hashes), update_modified=False)
	return True


def _hash(user: str, code: str) -> str:
	return hashlib.sha256(f"{frappe.local.site}|{code.replace('-', '')}".encode()).hexdigest()


def enforce(login_manager) -> None:
	"""`on_login` hook. Every sign-in passes here (password form, Desk, links), so none can skip the second step."""
	user = login_manager.user
	if frappe.flags.aqar_second_step_done == user or user == "Guest":
		return
	if enabled(user) or must_enrol(user):
		frappe.throw(_("This account uses two-step sign-in. Sign in on the AqarPro website."), frappe.AuthenticationError)
