# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Six-digit codes by email or text message (AQP-UJ-001 B4).

10 minutes, 5 tries, a new code after 60 seconds, and a 15-minute pause after 5 resends. Codes live
hashed in the cache only.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

import frappe
from frappe import _
from frappe.utils import cint

from aqarpro.utils import errors

CODE_SECONDS = 600
MAX_TRIES = 5
RESEND_SECONDS = 60
MAX_RESENDS = 5
PAUSE_SECONDS = 900
CODES_PER_IP_HOUR = 40


def send(kind: str, value: str, purpose: str = "sign-in", deliver: bool = True) -> dict:
	"""`deliver=False` behaves the same to the caller without sending, so nobody learns why."""
	slot = _slot(kind, value, purpose)
	if frappe.cache.get_value(f"aqar_code_pause:{slot}"):
		frappe.throw(_("Too many codes were requested. Try again in 15 minutes."), frappe.TooManyRequestsError)
	wait = cint(frappe.cache.ttl(frappe.cache.make_key(f"aqar_code_wait:{slot}")))
	if wait > 0:
		frappe.throw(_("Wait {0} seconds before asking for another code.").format(wait), frappe.TooManyRequestsError)
	# Guards what messages cost; in test mode nothing is sent.
	if not test_code() and _count(f"aqar_code_ip:{getattr(frappe.local, 'request_ip', None) or 'local'}", 3600) > CODES_PER_IP_HOUR:
		frappe.throw(_("Too many codes were requested. Try again later."), frappe.TooManyRequestsError)
	if kind == "mobile" and not mobile_available():
		errors.unavailable(_("Text messages are not available right now. Use your email address instead."))

	sent = _count(f"aqar_code_sent:{slot}", 3600)
	code = new_code()
	frappe.cache.set_value(
		f"aqar_code:{slot}", {"id": frappe.generate_hash(length=16), "hash": _hash(slot, code), "live": deliver}, expires_in_sec=CODE_SECONDS
	)
	if deliver and not _deliver(kind, value, code):
		frappe.cache.delete_value(f"aqar_code:{slot}")
		errors.unavailable(_("We could not send the code just now. Try again in a few minutes."))
	frappe.cache.set_value(f"aqar_code_wait:{slot}", 1, expires_in_sec=RESEND_SECONDS)
	if sent > MAX_RESENDS:
		frappe.cache.set_value(f"aqar_code_pause:{slot}", 1, expires_in_sec=PAUSE_SECONDS)
		frappe.cache.delete_value(f"aqar_code_sent:{slot}")
	return {"expiresIn": CODE_SECONDS, "resendIn": RESEND_SECONDS}


def check(kind: str, value: str, typed: str, purpose: str = "sign-in") -> None:
	"""Single use. Raises when the code is wrong, expired or used up."""
	from aqarpro.assistant.onboarding import _digits

	slot = _slot(kind, value, purpose)
	key = f"aqar_code:{slot}"
	saved = frappe.cache.get_value(key)
	if saved:
		# Counted atomically, so parallel guesses can't share one try.
		tries = _count(f"aqar_code_tries:{saved['id']}", CODE_SECONDS)
		right = saved["live"] and hmac.compare_digest(saved["hash"], _hash(slot, _digits(typed or "")))
		# Only the request that removes the code gets to use it.
		if right and tries <= MAX_TRIES and claim(key):
			frappe.cache.delete_value([f"aqar_code_sent:{slot}", f"aqar_code_wait:{slot}"])
			return
		if tries >= MAX_TRIES:
			frappe.cache.delete_value(key)
			frappe.throw(_("That was the last try for this code. Ask for a new one."), frappe.AuthenticationError)
	frappe.throw(_("That code is wrong or has expired."), frappe.AuthenticationError)


def claim(key: str) -> bool:
	"""Delete a cache entry; True for exactly one of several concurrent callers."""
	frappe.local.cache.pop(frappe.cache.make_key(key), None)
	return frappe.cache.delete(frappe.cache.make_key(key)) == 1


def new_code() -> str:
	return test_code() or f"{secrets.randbelow(10**6):06d}"


def test_code() -> str | None:
	"""A fixed code for local testing. Both developer mode and the site config key are needed."""
	code = frappe.conf.get("assistant_test_code") if frappe.conf.developer_mode else None
	return str(code) if code else None


def mobile_available() -> bool:
	return bool(
		test_code() or frappe.get_hooks("send_sms") or frappe.db.get_single_value("SMS Settings", "sms_gateway_url")
	)


def _deliver(kind: str, value: str, code: str) -> bool:
	if test_code():
		return True
	try:
		if kind == "mobile":
			if frappe.get_hooks("send_sms") or frappe.db.get_single_value("SMS Settings", "sms_gateway_url"):
				from frappe.core.doctype.sms_settings.sms_settings import _send_sms

				_send_sms([value], _sms_text(code), success_msg=False)
				return True
		else:
			frappe.sendmail(
				recipients=[value],
				subject=_("Your AqarPro code"),
				message=_email_text(code),
				now=True,
				redact_message_after_send=True,
			)
			return True
	except Exception:
		errors.log_failure("AqarPro code could not be sent")
	return False


def _sms_text(code: str) -> str:
	return f"AqarPro: {code}\nYour code works for 10 minutes. Do not share it.\nرمز عقار برو. لا تشاركه مع أحد."


def _email_text(code: str) -> str:
	return (
		f"<p>Your AqarPro code is <b>{code}</b>. It works for 10 minutes.</p>"
		f'<p dir="rtl">رمز عقار برو هو <b>{code}</b>، وهو صالح لمدة 10 دقائق.</p>'
		"<p>If you did not ask for this code, you can ignore this email.</p>"
	)


def _slot(kind: str, value: str, purpose: str) -> str:
	return hashlib.sha256(f"{purpose}|{kind}|{value}".encode()).hexdigest()[:40]


def _hash(slot: str, code: str) -> str:
	return hashlib.sha256(f"{slot}|{code}|{frappe.local.site}".encode()).hexdigest()


def _count(key: str, seconds: int) -> int:
	cache_key = frappe.cache.make_key(key)
	count = frappe.cache.incrby(cache_key, 1)
	if count == 1:
		frappe.cache.expire(cache_key, seconds)
	return count
