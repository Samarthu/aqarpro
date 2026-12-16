# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Tokenized partner feeds (GEM-09).

Public URL: /api/method/aqarpro.api.feeds.feed?token=<token>&format=xml|json|csv

- One token per (organization, destination); stored encrypted for display to
  authorized members and as a SHA-256 hash for lookup.
- Rotation immediately invalidates the previous URL.
- Every fetch is logged and rate limited per token.
- Feeds contain only immutable approved snapshots from active publishing jobs.
"""

from __future__ import annotations

import hashlib
import json
import secrets

import frappe
from frappe import _
from frappe.utils import cint, get_url, now_datetime
from frappe.utils.password import get_decrypted_password

from aqarpro.connectors.adapters import render
from aqarpro.connectors.catalog import OUTBOUND_IDS
from aqarpro.serializers import iso
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command, org_read, request_header, safe_commit
from aqarpro.utils.rbac import can, is_platform_admin
from aqarpro.utils.tenant import get_membership

FEED_STATUSES = ("queued", "in-feed", "accepted", "retry-wait")
FORMATS = ("xml", "json", "csv")


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _feed_url(token: str, fmt: str = "xml") -> str:
	return get_url(f"/api/method/aqarpro.api.feeds.feed?token={token}&format={fmt}")


def ensure_feed_access(organization: str, destination: str) -> str:
	name = frappe.db.get_value("Aqar Feed Access", {"organization": organization, "destination": destination, "is_active": 1})
	if name:
		return name
	token = secrets.token_urlsafe(32)
	doc = frappe.get_doc(
		{
			"doctype": "Aqar Feed Access",
			"organization": organization,
			"destination": destination,
			"token": token,
			"token_hash": _hash(token),
			"token_hint": token[-4:],
			"is_active": 1,
			"rotated_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	return doc.name


def _feed_row(organization: str, destination: str, reveal: bool) -> dict:
	name = ensure_feed_access(organization, destination)
	doc = frappe.get_doc("Aqar Feed Access", name)
	token = get_decrypted_password("Aqar Feed Access", name, "token", raise_exception=False) if reveal else None
	items = frappe.db.count("Aqar Publishing Job", {"organization": organization, "destination": destination, "status": ("in", FEED_STATUSES)})
	recent = frappe.get_all(
		"Aqar Feed Fetch Log",
		filters={"feed_access": name},
		fields=["creation", "feed_format", "status_code", "item_count", "user_agent"],
		order_by="creation desc",
		limit_page_length=20,
	)
	return {
		"destination": destination,
		"formats": list(FORMATS),
		"urls": {fmt: _feed_url(token, fmt) for fmt in FORMATS} if token else None,
		"tokenHint": doc.token_hint,
		"rotatedAt": iso(doc.rotated_at),
		"lastFetchAt": iso(doc.last_fetch_at),
		"fetchCount": cint(doc.fetch_count),
		"items": items,
		"recentFetches": [
			{"at": iso(r.creation), "format": r.feed_format, "status": r.status_code, "items": r.item_count, "userAgent": (r.user_agent or "")[:120]}
			for r in recent
		],
	}


@frappe.whitelist()
@org_read
def get_feeds(organization: str):
	membership = get_membership(organization)
	reveal = is_platform_admin() or (membership and can(membership.role, "publish"))
	return [_feed_row(organization, d, bool(reveal)) for d in OUTBOUND_IDS]


@frappe.whitelist(methods=["POST"])
@org_command("publish")
def rotate_feed_token(organization: str, destination: str):
	if destination not in OUTBOUND_IDS:
		errors.validation(_("Unknown feed destination."))
	for name in frappe.get_all("Aqar Feed Access", filters={"organization": organization, "destination": destination, "is_active": 1}, pluck="name"):
		frappe.db.set_value("Aqar Feed Access", name, {"is_active": 0, "token_hash": f"revoked-{name}"})
	ensure_feed_access(organization, destination)
	current().audit("feed-token-rotated", "Aqar Feed Access", destination, note="Previous URL revoked")
	return _feed_row(organization, destination, True)


def _rate_limited(feed_name: str) -> bool:
	limit = cint(frappe.db.get_single_value("Aqar Platform Settings", "feed_rate_limit_per_hour")) or 120
	key = frappe.cache.make_key(f"aqar_feed_rate:{feed_name}:{now_datetime().strftime('%Y%m%d%H')}")
	count = frappe.cache.incrby(key, 1)
	if count == 1:
		frappe.cache.expire(key, 3700)
	return count > limit


def _log(access, fmt, status, count):
	frappe.get_doc(
		{
			"doctype": "Aqar Feed Fetch Log",
			"organization": access.organization,
			"feed_access": access.name,
			"destination": access.destination,
			"feed_format": fmt,
			"status_code": status,
			"item_count": count,
			"ip_address": getattr(frappe.local, "request_ip", None),
			"user_agent": (request_header("User-Agent") or "")[:500],
		}
	).insert(ignore_permissions=True)


@frappe.whitelist(allow_guest=True, methods=["GET"])
def feed(token: str | None = None, format: str = "xml"):  # noqa: A002
	fmt = format if format in FORMATS else "xml"
	if not token or len(token) > 200:
		raise frappe.PermissionError
	name = frappe.db.get_value("Aqar Feed Access", {"token_hash": _hash(token), "is_active": 1})
	if not name:
		frappe.local.response.http_status_code = 403
		raise frappe.PermissionError(_("Invalid or revoked feed token."))
	access = frappe.get_doc("Aqar Feed Access", name)
	org = frappe.db.get_value("CRM Organization", access.organization, ["custom_org_status", "custom_verification_status"], as_dict=True)
	# Agencies AqarPro rejected at verification stop syndicating; pending ones keep jobs queued before the gate.
	if org.custom_org_status == "suspended" or org.custom_verification_status == "rejected":
		_log(access, fmt, 403, 0)
		safe_commit()
		raise frappe.PermissionError(_("Feed unavailable."))
	if _rate_limited(name):
		_log(access, fmt, 429, 0)
		safe_commit()
		raise frappe.RateLimitExceededError(_("Feed rate limit exceeded. Try again later."))

	jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={"organization": access.organization, "destination": access.destination, "status": ("in", FEED_STATUSES)},
		fields=["name", "property", "payload_snapshot", "status"],
		order_by="modified desc",
	)
	items, seen = [], set()
	for job in jobs:
		if job.property in seen or not job.payload_snapshot:
			continue
		seen.add(job.property)
		items.append(json.loads(job.payload_snapshot))
	org_name = frappe.db.get_value("CRM Organization", access.organization, "organization_name")
	content, content_type = render(access.destination, fmt, items, org_name)

	from aqarpro.api.publishing import mark_fetched

	mark_fetched([j.name for j in jobs if j.status == "queued"])
	frappe.db.set_value("Aqar Feed Access", name, {"last_fetch_at": now_datetime(), "fetch_count": cint(access.fetch_count) + 1}, update_modified=False)
	_log(access, fmt, 200, len(items))
	safe_commit()

	frappe.local.response.filename = f"{access.destination}-feed.{fmt}"
	frappe.local.response.filecontent = content
	frappe.local.response.type = "download"
	frappe.local.response.content_type = content_type
	frappe.local.response.display_content_as = "inline"
