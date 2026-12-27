# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Plans, entitlements and payment-provider webhooks (GEM-18, GEM-19).

Plan changes are applied as `Manual` gateway changes by an owner (no checkout is
built). Downgrades are blocked while current usage exceeds the new plan.
Gateway webhooks only change state after signature verification.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import frappe
from frappe import _

from aqarpro.serializers import ORG_TYPE_TO_DTO, iso, organization_dto
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command, org_read
from aqarpro.utils.quotas import (
	CONTRACT_PLANS,
	ai_usage,
	get_plan_for_org,
	limit,
	lock_subscription,
	plan_audience,
	plan_blockers,
	plan_code,
	plan_terms,
	update_subscription_from_gateway,
	usage,
)
from aqarpro.utils.rbac import is_platform_admin
from aqarpro.utils.tenant import get_membership

CYCLES = ("Monthly", "Annual")

STRIPE_TOLERANCE = 300


def _plan_by_code(code: str):
	name = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": code})
	if not name:
		errors.validation(_("Unknown plan."))
	return frappe.get_cached_doc("Aqar Subscription Plan", name)


def _check_family(organization: str, target) -> None:
	"""A company chooses among the plans made for its kind of account; AqarPro staff can assign any (REG-16, REG-19)."""
	if is_platform_admin():
		return
	if plan_code(target) in CONTRACT_PLANS:
		errors.validation(_("{0} is agreed with AqarPro. Contact us and we set it up for you.").format(target.plan_name))
	org_type = ORG_TYPE_TO_DTO.get(frappe.db.get_value("CRM Organization", organization, "custom_org_type"), "agency")
	if target.audience != plan_audience(org_type):
		errors.validation(_("{0} is not made for this kind of account.").format(target.plan_name))


@frappe.whitelist()
@org_read
def get_entitlements(organization: str):
	sub = frappe.db.get_value(
		"Aqar Subscription",
		{"organization": organization},
		["name", "status", "current_period_start", "current_period_end", "gateway_provider", "assistant_messages_used", "billing_cycle"],
		as_dict=True,
	)
	plan = get_plan_for_org(organization)
	membership = get_membership(organization, frappe.session.user)
	# Everyone sees the company's shared AI pool; owners also see who used it (meeting 17.12.26, point 22).
	owner = is_platform_admin() or (membership and membership.role == "owner")
	return {
		"plan": plan_code(plan),
		"planName": plan.plan_name,
		"terms": plan_terms(plan),
		"usage": usage(organization),
		"ai": ai_usage(organization, with_members=bool(owner)),
		"assistant": {
			"used": int(sub.assistant_messages_used or 0) if sub else 0,
			"limit": limit(plan.monthly_assistant_messages),
		},
		"subscription": {
			"status": sub.status if sub else None,
			"periodStart": iso(sub.current_period_start) if sub else None,
			"periodEnd": iso(sub.current_period_end) if sub else None,
			"gateway": sub.gateway_provider if sub else None,
			"billingCycle": (sub.billing_cycle or "Monthly") if sub else "Monthly",
		},
		"invoices": [],
	}


@frappe.whitelist()
@org_read
def preview_plan_change(organization: str, plan: str):
	target = _plan_by_code(plan)
	return {"plan": plan, "terms": plan_terms(target), "blockers": plan_blockers(organization, target), "usage": usage(organization)}


@frappe.whitelist(methods=["POST"])
@org_command("billing")
def apply_plan_change(organization: str, plan: str, billing_cycle: str = "Monthly"):
	"""billing_cycle: Monthly, or Annual (a year paid at once) where the plan has a yearly price (meeting point 20)."""
	target = _plan_by_code(plan)
	_check_family(organization, target)
	billing_cycle = billing_cycle or "Monthly"
	if billing_cycle not in CYCLES:
		errors.validation(_("Choose monthly or yearly billing."))
	if billing_cycle == "Annual" and not target.annual_price_qar:
		errors.validation(_("{0} has no yearly price. Choose monthly billing, or contact us.").format(target.plan_name))
	sub = lock_subscription(organization)
	blockers = plan_blockers(organization, target)
	if blockers:
		errors.capacity(_("Reduce usage before changing plan: {0}").format(", ".join(blockers)))
	gateway = frappe.db.get_value("Aqar Subscription", sub.name, "gateway_provider") or "Manual"
	frappe.db.set_value("Aqar Subscription", sub.name, {"plan": target.name, "billing_cycle": billing_cycle, "gateway_provider": gateway})
	current().audit("plan-selected", "Aqar Subscription", sub.name, note=f"{plan} ({billing_cycle}); billing settlement handled outside AqarPro until a gateway is approved")
	return {"id": organization, "plan": plan, "organization": organization_dto(organization)}


# ------------------------------------------------------------- gateways


def verify_stripe_signature(payload: bytes, header: str, secret: str) -> bool:
	try:
		parts = dict(item.split("=", 1) for item in header.split(","))
		timestamp = int(parts["t"])
	except (ValueError, KeyError):
		return False
	if abs(time.time() - timestamp) > STRIPE_TOLERANCE:
		return False
	expected = hmac.new(secret.encode(), f"{timestamp}.".encode() + payload, hashlib.sha256).hexdigest()
	signatures = [v for k, v in (item.split("=", 1) for item in header.split(",") if "=" in item) if k == "v1"]
	return any(hmac.compare_digest(expected, s) for s in signatures)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def stripe_webhook():
	secret = frappe.conf.get("stripe_webhook_secret")
	raw = frappe.request.data or b""
	if not secret or not verify_stripe_signature(raw, frappe.get_request_header("Stripe-Signature") or "", secret):
		frappe.throw(_("Invalid Stripe signature."), frappe.AuthenticationError)
	payload = json.loads(raw.decode() or "{}")
	data = payload.get("data", {}).get("object", {})
	org = (data.get("metadata") or {}).get("organization") or data.get("client_reference_id")
	if not org or not frappe.db.exists("CRM Organization", org):
		return {"received": True, "ignored": True}
	status = {
		"customer.subscription.created": "Active",
		"customer.subscription.updated": "Active",
		"customer.subscription.deleted": "Cancelled",
		"invoice.payment_failed": "Past Due",
		"invoice.paid": "Active",
	}.get(payload.get("type"))
	if status:
		update_subscription_from_gateway(
			organization=org,
			status=status,
			gateway_provider="Stripe",
			gateway_customer_id=data.get("customer"),
			gateway_subscription_id=data.get("subscription") if payload.get("type", "").startswith("invoice.") else data.get("id"),
		)
	return {"received": True}


@frappe.whitelist(allow_guest=True, methods=["POST"])
def skipcash_webhook():
	frappe.throw(_("SkipCash integration is not enabled."), frappe.AuthenticationError)


@frappe.whitelist(allow_guest=True, methods=["POST"])
def tap_webhook():
	frappe.throw(_("Tap Payments integration is not enabled."), frappe.AuthenticationError)
