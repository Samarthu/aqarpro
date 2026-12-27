# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Signed inbound lead webhooks (GEM-13).

Every request must carry:
  X-Aqar-Timestamp: unix seconds (rejected if more than 5 minutes from server time)
  X-Aqar-Signature: hex HMAC-SHA256(secret, f"{timestamp}.{raw_body}")

The secret is `aqarpro_webhook_secret` in site_config.json. If it is not set,
every webhook is rejected (fail closed). Partner-specific signature schemes
(e.g. Meta's X-Hub-Signature-256) are verified by a relay that re-signs with
this contract, or added here per partner once credentials exist.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit

from aqarpro.api.crm import intake_lead
from aqarpro.utils import identity
from aqarpro.utils.command import request_header, retry_on_deadlock
from aqarpro.utils.consent import record_consent

REPLAY_WINDOW = 300


def get_webhook_secret() -> str:
	return frappe.conf.get("aqarpro_webhook_secret") or ""


def sign(secret: str, timestamp: str, body: bytes) -> str:
	return hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()


def _verify_request() -> None:
	secret = get_webhook_secret()
	if not secret:
		frappe.throw(_("Webhooks are disabled until aqarpro_webhook_secret is configured."), frappe.AuthenticationError)
	timestamp = request_header("X-Aqar-Timestamp") or ""
	signature = request_header("X-Aqar-Signature") or ""
	try:
		skew = abs(time.time() - int(timestamp))
	except ValueError:
		skew = REPLAY_WINDOW + 1
	if skew > REPLAY_WINDOW:
		frappe.throw(_("Stale or missing webhook timestamp."), frappe.AuthenticationError)
	expected = sign(secret, timestamp, frappe.request.data or b"")
	if not hmac.compare_digest(expected, signature):
		frappe.throw(_("Invalid webhook signature."), frappe.AuthenticationError)


def _read_body() -> dict:
	raw = frappe.request.data or b"{}"
	if len(raw) > 64_000:
		frappe.throw(_("Payload too large."))
	try:
		body = json.loads(raw.decode())
	except (json.JSONDecodeError, UnicodeDecodeError):
		frappe.throw(_("Invalid JSON payload"))
	if not isinstance(body, dict):
		frappe.throw(_("Invalid JSON payload"))
	return body


def _organization(body: dict) -> str:
	prop = body.get("property") or body.get("property_id")
	org = body.get("organization")
	prop_org = frappe.db.get_value("Aqar Property", prop, "organization") if prop else None
	if not prop and body.get("project"):
		prop_org = frappe.db.get_value("Aqar Project", {"name": str(body["project"]), "published": 1}, "organization")
		if not prop_org:
			frappe.throw(_("Unknown project."))
	if prop and not prop_org:
		frappe.throw(_("Unknown property."))
	if org and prop_org and org != prop_org:
		frappe.throw(_("Property does not belong to the organization."))
	org = org or prop_org
	if not org or not frappe.db.exists("CRM Organization", org):
		frappe.throw(_("organization or property is required"))
	return org


def _tidy_phone(value) -> str | None:
	"""One spelling per number, so a lead finds its person and repeats are noticed; unknown forms stay as sent."""
	if not value:
		return None
	try:
		return identity.clean_mobile(str(value))
	except frappe.ValidationError:
		return str(value)


def _ingest(source: str, *, name, phone, email, event_id, campaign=None, message=None, source_at=None):
	_verify_request()
	body = _read_body()
	org = _organization(body)
	frappe.set_user("Administrator")
	lead = retry_on_deadlock(lambda: intake_lead(
		org,
		source=source,
		external_event_id=str(body.get(event_id) or body.get("id") or "") or None,
		name=str(body.get(name) or body.get("name") or f"{source} enquiry")[:140],
		email=body.get(email),
		phone=_tidy_phone(body.get(phone)),
		property_name=body.get("property") or body.get("property_id"),
		project_name=body.get("project"),
		campaign=body.get(campaign) if campaign else None,
		reply_allowed=bool(body.get("reply_opt_in") or body.get("consent")),
		message=body.get(message) if message else body.get("message"),
		source_at=body.get(source_at) if source_at else None,
	))
	return {"lead": lead}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def property_finder_lead():
	return _ingest("Property Finder", name="name", phone="phone", email="email", event_id="external_id")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def qatar_living_lead():
	return _ingest("Qatar Living", name="name", phone="phone", email="email", event_id="external_id")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=600, seconds=60)
def meta_lead_ads():
	return _ingest("Meta Ads", name="full_name", phone="phone_number", email="email", event_id="leadgen_id", campaign="campaign_reference", source_at="created_time")


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=120, seconds=60)
def direct_inquiry():
	"""Website enquiry; the AqarPro Next.js server signs it (browser never holds the secret)."""
	out = _ingest("Direct Website", name="name", phone="phone", email="email", event_id="inquiry_id")
	_record_enquiry_marketing(_read_body())
	return out


def _record_enquiry_marketing(body: dict) -> None:
	"""News from AqarPro is its own choice, apart from the enquiry (REG-01, B6). An unticked box records nothing."""
	if body.get("marketing") is not True:
		return
	contact = {}
	for key, clean in (("phone", identity.clean_mobile), ("email", identity.clean_email)):
		try:
			contact[key] = clean(str(body.get(key) or ""))
		except frappe.ValidationError:
			continue
	if contact:
		record_consent(
			purpose="marketing", granted=True, source="enquiry", source_page=str(body.get("source_page") or ""), **contact
		)
