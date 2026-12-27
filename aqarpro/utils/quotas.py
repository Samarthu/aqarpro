# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Plan entitlements and transactional quota enforcement.

Usage definitions mirror `usage()` in maxpro/apps/web/src/lib/organization-engine.ts:
- listings: distinct properties with an active publishing job
- portals: distinct portal-quota destinations among active connector configs and active jobs
- seats: memberships that are not suspended (invited + active)
- credits: AI credits the whole company used this week. Credits are one shared pool, renewed every Sunday
  (meeting 17.12.26, points 18 and 22); assistant messages still renew with the monthly period.

All `reserve_*`/`check_*` helpers lock the organization's subscription row first
(`SELECT ... FOR UPDATE`) so concurrent publish / invite / downgrade commands
serialize instead of over-allocating.
"""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import add_days, add_months, getdate, now_datetime, today

from aqarpro.connectors.catalog import PORTAL_IDS, TYPE_TO_ID, to_type
from aqarpro.utils import errors

ACTIVE_JOB_STATUSES = ("queued", "in-feed", "accepted", "retry-wait")
DEFAULT_PLAN_CODE = "freelancer-starter"
# The plan a new company starts its trial on, and the family it can choose from later (AQP-UJ-001 3.2, REG-19).
# Owners use the freelancer plans (Product and Commercial Blueprint v1; meeting 17.12.26).
FIRST_PLAN = {"Owner": "freelancer-starter", "Freelancer": "freelancer-starter", "Agency": "agency-starter", "Developer": "developer"}
CONTRACT_PLANS = frozenset({"enterprise", "developer"})  # agreed with AqarPro, never self-service (REG-16)
AI_WARNINGS = (75, 90, 100)  # percent of the weekly credits; the owners hear about each once a week


def lock_subscription(organization: str) -> frappe._dict:
	rows = frappe.db.sql(
		"select name, plan, status, ai_credits_used, credit_week_start, ai_alert_level, current_period_start, current_period_end "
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


def ai_credit_limit(plan_doc) -> int | None:
	"""Weekly AI credits. Standard plans never include unlimited AI (Blueprint v1, 9), so 0 there means none;
	on a plan agreed with AqarPro, 0 means as agreed."""
	value = int(plan_doc.get("weekly_ai_credits") or 0)
	if not value and plan_code(plan_doc) in CONTRACT_PLANS:
		return None
	return value


def portal_limit(plan_doc) -> int | None:
	"""Portals the plan may publish to: 0 when it allows none of them, else the cap (empty = all)."""
	if not allowed_connector_ids(plan_doc) & set(PORTAL_IDS):
		return 0
	return limit(plan_doc.max_connectors)


def plan_terms(plan_doc) -> dict:
	price = int(plan_doc.monthly_price_qar or 0)
	on_request = not price and plan_code(plan_doc) in CONTRACT_PLANS
	return {
		"monthlyQar": None if on_request else price,
		"annualQar": int(plan_doc.get("annual_price_qar") or 0) or None,
		"listingLimit": limit(plan_doc.max_active_listings),
		"connectorLimit": portal_limit(plan_doc),
		"aiCredits": ai_credit_limit(plan_doc),
		"seats": limit(plan_doc.max_team_seats),
	}


def plan_audience(organization_type: str) -> str:
	return {"landlord": "Freelancer", "broker": "Freelancer", "developer": "Developer"}.get(organization_type, "Agency")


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
	order = {"Freelancer": 0, "Agency": 1, "Developer": 2, "Owner": 3}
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
	sub = frappe.db.get_value("Aqar Subscription", {"organization": organization}, ["ai_credits_used", "credit_week_start"], as_dict=True)
	credits = int(sub.ai_credits_used or 0) if sub and _same_week(sub.credit_week_start) else 0
	return {
		"listings": len({j.property for j in jobs}),
		"portals": len({p for p in portals if p in PORTAL_IDS}),
		"seats": seats,
		"credits": credits,
		"campaigns": frappe.db.count("Aqar Campaign", {"organization": organization}),
	}


def plan_blockers(organization: str, plan_doc) -> list[str]:
	u = usage(organization)
	terms = plan_terms(plan_doc)
	out = []
	# AI credits used this week never block a change: the new plan's pool applies from the next renewal.
	for key, term in (("listings", "listingLimit"), ("portals", "connectorLimit"), ("seats", "seats")):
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


def week_start(day=None):
	"""The Sunday the current AI credit week began on (Qatar's working week starts on Sunday)."""
	day = getdate(day or today())
	return add_days(day, -((day.weekday() + 1) % 7))


def next_renewal(day=None):
	return add_days(week_start(day), 7)


def _same_week(start) -> bool:
	return bool(start) and getdate(start) == week_start()


def roll_credit_week(sub) -> None:
	"""A new week starts with the full credit pool again."""
	if _same_week(sub.get("credit_week_start")):
		return
	values = {"credit_week_start": week_start(), "ai_credits_used": 0, "ai_alert_level": 0}
	frappe.db.set_value("Aqar Subscription", sub.name, values, update_modified=False)
	sub.update(values)


def reserve_ai_credits(organization: str, credits: int = 1) -> None:
	sub = lock_subscription(organization)
	roll_period_if_needed(sub)
	roll_credit_week(sub)
	plan = get_plan_for_org(organization)
	cap = ai_credit_limit(plan)
	used = int(sub.ai_credits_used or 0)
	if cap == 0:
		errors.capacity(_("AI credits are not included in your plan. Choose a bigger plan to use them."))
	if cap is not None and used + credits > cap:
		errors.capacity(
			_("Your company used all {0} AI credits for this week. They renew on Sunday {1}.").format(cap, frappe.format(next_renewal(), "Date"))
		)
	frappe.db.set_value("Aqar Subscription", sub.name, "ai_credits_used", used + credits, update_modified=False)
	if cap:
		warn_ai_usage(organization, sub, used + credits, cap)


def ai_warning_level(used: int, cap: int | None) -> int:
	"""The highest of 75, 90 and 100 percent reached, or 0."""
	if not cap:
		return 0
	return max((level for level in AI_WARNINGS if used * 100 >= cap * level), default=0)


def warn_ai_usage(organization: str, sub, used: int, cap: int) -> None:
	"""Email the owners once when the company reaches 75, 90 and 100 percent of its weekly credits."""
	level = ai_warning_level(used, cap)
	if level <= int(sub.get("ai_alert_level") or 0):
		return
	frappe.db.set_value("Aqar Subscription", sub.name, "ai_alert_level", level, update_modified=False)
	sub["ai_alert_level"] = level
	owners = frappe.get_all(
		"Aqar Membership",
		filters={"organization": organization, "role": "owner", "status": "Active"},
		pluck="email",
		ignore_permissions=True,
	)
	if not owners:
		return
	org_name = frappe.db.get_value("CRM Organization", organization, "organization_name") or organization
	renewal = frappe.format(next_renewal(), "Date")
	message = (
		_("{0} has used all {1} AI credits for this week. They renew on Sunday {2}. A bigger plan gives more credits.").format(org_name, cap, renewal)
		if level == 100
		else _("{0} has used {1} of its {2} AI credits this week ({3}%). They renew on Sunday {4}.").format(org_name, used, cap, level, renewal)
	)
	try:
		frappe.sendmail(recipients=owners, subject=_("AqarPro AI credits: {0}% used").format(level), message=message, delayed=True)
	except Exception:
		errors.log_failure("AqarPro AI usage warning failed")


def ai_usage(organization: str, with_members: bool = False) -> dict:
	"""The company's shared weekly pool, and with_members the credits each person used this week."""
	plan = get_plan_for_org(organization)
	cap, used = ai_credit_limit(plan), usage(organization)["credits"]
	out = {
		"used": used,
		"limit": cap,
		"left": None if cap is None else max(cap - used, 0),
		"warning": ai_warning_level(used, cap),
		"weekStart": str(week_start()),
		"renewsOn": str(next_renewal()),
	}
	if with_members:
		rows = frappe.db.sql(
			"""select user, sum(credits) as credits from `tabAqar AI Request Log`
			where organization=%s and status in ('reserved', 'succeeded') and creation >= %s and credits > 0
			group by user order by credits desc""",
			(organization, week_start()),
			as_dict=True,
		)
		names = dict(frappe.get_all("Aqar Membership", filters={"organization": organization}, fields=["user", "full_name"], as_list=True))
		out["members"] = [
			{"name": names.get(r.user) or frappe.utils.get_fullname(r.user) or "", "credits": int(r.credits)} for r in rows if r.user
		]
	return out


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
	if not _same_week(sub.credit_week_start):
		return  # reserved last week; this week's pool starts full anyway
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
				"assistant_messages_used": 0,
			},
			update_modified=False,
		)


def roll_all_periods() -> None:
	"""Daily scheduler: renew assistant messages at period ends and AI credits every Sunday."""
	for sub in frappe.get_all(
		"Aqar Subscription",
		filters={"current_period_end": ("<", today())},
		fields=["name", "current_period_end", "ai_credits_used"],
	):
		roll_period_if_needed(sub)
	for sub in frappe.get_all(
		"Aqar Subscription",
		or_filters=[["credit_week_start", "is", "not set"], ["credit_week_start", "<", week_start()]],
		fields=["name", "credit_week_start"],
	):
		roll_credit_week(sub)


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
