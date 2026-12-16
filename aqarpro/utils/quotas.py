# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Plan entitlements and transactional quota enforcement.

Usage definitions mirror `usage()` in maxpro/apps/web/src/lib/organization-engine.ts:
- listings: distinct properties with an active publishing job
- portals: distinct portal-quota destinations among active connector configs and active jobs
- seats: memberships that are not suspended (invited + active)
- credits: AI credits consumed in the current period

All `reserve_*`/`check_*` helpers lock the organization's subscription row first
(`SELECT ... FOR UPDATE`) so concurrent publish / invite / downgrade commands
serialize instead of over-allocating.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_months, getdate, now_datetime, today

from aqarpro.connectors.catalog import PORTAL_IDS, TYPE_TO_ID, to_type
from aqarpro.utils import errors

ACTIVE_JOB_STATUSES = ("queued", "in-feed", "accepted", "retry-wait")
DEFAULT_PLAN_CODE = "starter"
# The plan a new company starts its trial on, and the family it can choose from later (AQP-UJ-001 3.2, REG-19).
FIRST_PLAN = {"Owner": "starter", "Agency": "agency-starter", "Freelancer": "freelancer-starter"}
CONTRACT_PLANS = frozenset({"enterprise"})  # agreed with AqarPro, never self-service (REG-16)


def lock_subscription(organization: str) -> frappe._dict:
	rows = frappe.db.sql(
		"select name, plan, status, ai_credits_used, current_period_start, current_period_end "
		"from `tabAqar Subscription` where organization=%s for update",
		organization,
		as_dict=True,
	)
	if not rows:
		errors.capacity(_("No subscription found for this organization."))
	return rows[0]


def get_subscription_for_org(organization: str):
	name = frappe.db.get_value("Aqar Subscription", {"organization": organization})
	if not name:
		errors.capacity(_("No subscription found for organization {0}").format(organization))
	return frappe.get_doc("Aqar Subscription", name)


def get_plan_for_org(organization: str):
	plan = frappe.db.get_value("Aqar Subscription", {"organization": organization}, "plan")
	if not plan:
		errors.capacity(_("Subscription has no plan for organization {0}").format(organization))
	return frappe.get_cached_doc("Aqar Subscription Plan", plan)


def plan_code(plan_doc) -> str:
	return plan_doc.get("plan_code") or DEFAULT_PLAN_CODE


def limit(value) -> int | None:
	"""0 or empty means unlimited / negotiated."""
	return int(value) if value else None


def plan_terms(plan_doc) -> dict:
	return {
		"monthlyQar": int(plan_doc.monthly_price_qar or 0),
		"listingLimit": limit(plan_doc.max_active_listings),
		"connectorLimit": limit(plan_doc.max_connectors),
		"aiCredits": limit(plan_doc.monthly_ai_credits),
		"seats": limit(plan_doc.max_team_seats),
	}


def plan_audience(organization_type: str) -> str:
	return {"landlord": "Owner", "broker": "Freelancer"}.get(organization_type, "Agency")


def plan_dto(plan_doc) -> dict:
	return {
		"id": plan_code(plan_doc),
		"label": plan_doc.plan_name,
		"audience": plan_doc.audience,
		"priceFrom": bool(plan_doc.price_from),
		"onWebsite": bool(plan_doc.on_website),
		"selfService": plan_code(plan_doc) not in CONTRACT_PLANS,
		"meta": "meta-catalog" in allowed_connector_ids(plan_doc),
		**plan_terms(plan_doc),
	}


def plan_docs(**filters) -> list:
	names = frappe.get_all("Aqar Subscription Plan", filters={"plan_code": ("is", "set"), **filters}, pluck="name", ignore_permissions=True)
	order = {"Owner": 0, "Agency": 1, "Freelancer": 2}
	docs = [frappe.get_cached_doc("Aqar Subscription Plan", n) for n in names]
	return sorted(docs, key=lambda d: (order.get(d.audience, 9), d.monthly_price_qar or 0))


def allowed_connector_ids(plan_doc) -> set[str]:
	return {TYPE_TO_ID.get(row.connector_type) for row in plan_doc.allowed_connectors or []} - {None}


def usage(organization: str) -> dict:
	jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={"organization": organization, "status": ("in", ACTIVE_JOB_STATUSES)},
		fields=["property", "destination"],
		ignore_permissions=True,
	)
	configs = frappe.get_all(
		"Aqar Connector Config",
		filters={"organization": organization, "is_active": 1},
		pluck="connector_type",
		ignore_permissions=True,
	)
	portals = {TYPE_TO_ID.get(t) for t in configs} | {j.destination for j in jobs}
	seats = frappe.db.count("Aqar Membership", {"organization": organization, "status": ("!=", "Suspended")})
	credits = frappe.db.get_value("Aqar Subscription", {"organization": organization}, "ai_credits_used") or 0
	return {
		"listings": len({j.property for j in jobs}),
		"portals": len({p for p in portals if p in PORTAL_IDS}),
		"seats": seats,
		"credits": int(credits),
		"campaigns": frappe.db.count("Aqar Campaign", {"organization": organization}),
	}


def plan_blockers(organization: str, plan_doc) -> list[str]:
	u = usage(organization)
	terms = plan_terms(plan_doc)
	out = []
	for key, term in (("listings", "listingLimit"), ("portals", "connectorLimit"), ("seats", "seats"), ("credits", "aiCredits")):
		if terms[term] is not None and u[key] > terms[term]:
			out.append(f"{key}: {u[key]} / {terms[term]}")
	return out


# ---------------------------------------------------------------- checks


def check_connector_allowed(organization: str, connector_id: str) -> None:
	plan = get_plan_for_org(organization)
	if connector_id not in allowed_connector_ids(plan):
		errors.capacity(_("{0} is not included in your subscription plan.").format(to_type(connector_id)))


def reserve_portals(organization: str, destinations: list[str]) -> None:
	"""Ensure the set of active portal destinations stays within the plan."""
	lock_subscription(organization)
	plan = get_plan_for_org(organization)
	cap = limit(plan.max_connectors)
	for d in destinations:
		check_connector_allowed(organization, d)
	if cap is None:
		return
	u_jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={"organization": organization, "status": ("in", ACTIVE_JOB_STATUSES)},
		pluck="destination",
		ignore_permissions=True,
	)
	configs = frappe.get_all(
		"Aqar Connector Config", filters={"organization": organization, "is_active": 1}, pluck="connector_type", ignore_permissions=True
	)
	portals = {TYPE_TO_ID.get(t) for t in configs} | set(u_jobs) | set(destinations)
	portals = {p for p in portals if p in PORTAL_IDS}
	if len(portals) > cap:
		errors.capacity(
			_("Your plan includes {0} portal destination(s). Remove a destination or change the plan.").format(cap)
		)


def reserve_listing(organization: str, property_name: str) -> None:
	lock_subscription(organization)
	plan = get_plan_for_org(organization)
	cap = limit(plan.max_active_listings)
	if cap is None:
		return
	active = set(
		frappe.get_all(
			"Aqar Publishing Job",
			filters={"organization": organization, "status": ("in", ACTIVE_JOB_STATUSES)},
			pluck="property",
			ignore_permissions=True,
		)
	)
	if property_name not in active and len(active) >= cap:
		errors.capacity(_("Your plan includes {0} published properties. This listing quota is full.").format(cap))


def reserve_seat(organization: str) -> None:
	lock_subscription(organization)
	plan = get_plan_for_org(organization)
	cap = limit(plan.max_team_seats)
	if cap is None:
		return
	seats = frappe.db.count("Aqar Membership", {"organization": organization, "status": ("!=", "Suspended")})
	if seats >= cap:
		errors.capacity(_("No team seat is free ({0} of {1} in use). Choose a bigger plan or suspend a member.").format(seats, cap))


def reserve_ai_credits(organization: str, credits: int = 1) -> None:
	sub = lock_subscription(organization)
	roll_period_if_needed(sub)
	plan = get_plan_for_org(organization)
	cap = limit(plan.monthly_ai_credits)
	used = int(frappe.db.get_value("Aqar Subscription", sub.name, "ai_credits_used") or 0)
	if cap is not None and used + credits > cap:
		errors.capacity(_("Monthly AI credit limit reached ({0}/{1}).").format(used, cap))
	frappe.db.set_value("Aqar Subscription", sub.name, "ai_credits_used", used + credits, update_modified=False)


def check_assistant_allowance(organization: str) -> None:
	cap = limit(get_plan_for_org(organization).monthly_assistant_messages)
	sub = frappe.db.get_value(
		"Aqar Subscription",
		{"organization": organization},
		["assistant_messages_used", "current_period_end"],
		as_dict=True,
	)
	period_over = sub.current_period_end and getdate(sub.current_period_end) < getdate(today())
	used = 0 if period_over else int(sub.assistant_messages_used or 0)
	if cap is not None and used >= cap:
		errors.capacity(_("Monthly AI assistant limit reached ({0}/{1}).").format(used, cap))


def count_assistant_turn(organization: str) -> None:
	sub = lock_subscription(organization)
	roll_period_if_needed(sub)
	used = int(frappe.db.get_value("Aqar Subscription", sub.name, "assistant_messages_used") or 0)
	frappe.db.set_value("Aqar Subscription", sub.name, "assistant_messages_used", used + 1, update_modified=False)


def refund_ai_credits(organization: str, credits: int = 1) -> None:
	sub = lock_subscription(organization)
	used = int(sub.ai_credits_used or 0)
	frappe.db.set_value("Aqar Subscription", sub.name, "ai_credits_used", max(used - credits, 0), update_modified=False)


def roll_period_if_needed(sub) -> None:
	if sub.current_period_end and getdate(sub.current_period_end) < getdate(today()):
		start = getdate(today())
		frappe.db.set_value(
			"Aqar Subscription",
			sub.name,
			{
				"current_period_start": start,
				"current_period_end": add_months(start, 1),
				"ai_credits_used": 0,
				"assistant_messages_used": 0,
			},
			update_modified=False,
		)


def roll_all_periods() -> None:
	"""Daily scheduler: reset AI credits at period boundaries."""
	for sub in frappe.get_all(
		"Aqar Subscription",
		filters={"current_period_end": ("<", today())},
		fields=["name", "current_period_end", "ai_credits_used"],
	):
		roll_period_if_needed(sub)


# ------------------------------------------------- legacy doc_event hooks


def validate_property(doc, method=None):
	"""Listing quota is enforced when a publishing job is created (api.publishing)."""
	return None


def validate_connector_config(doc, method=None):
	if not doc.is_active:
		return
	before = doc.get_doc_before_save()
	if doc.is_new() or (before and not before.is_active):
		connector_id = TYPE_TO_ID.get(doc.connector_type)
		if connector_id:
			check_connector_allowed(doc.organization, connector_id)
			if connector_id in PORTAL_IDS:
				reserve_portals(doc.organization, [connector_id])


def check_listing_quota(organization: str, exclude_name: str | None = None) -> None:
	reserve_listing(organization, exclude_name or "")


def consume_ai_credit(organization: str) -> None:
	reserve_ai_credits(organization, 1)


def update_subscription_from_gateway(
	organization: str,
	status: str,
	period_start=None,
	period_end=None,
	gateway_customer_id=None,
	gateway_subscription_id=None,
	gateway_provider=None,
):
	subscription = get_subscription_for_org(organization)
	subscription.status = status
	if period_start:
		subscription.current_period_start = period_start
	if period_end:
		subscription.current_period_end = period_end
	if gateway_customer_id:
		subscription.gateway_customer_id = gateway_customer_id
	if gateway_subscription_id:
		subscription.gateway_subscription_id = gateway_subscription_id
	if gateway_provider:
		subscription.gateway_provider = gateway_provider
	subscription.save(ignore_permissions=True)


def track_published_property(doc):
	if doc.status != "Published":
		return False
	doc.published_at = doc.published_at or now_datetime()
	return True
