# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe

from aqarpro.patches.v1_0 import crm_base_currency, login_lockout

ALL_CONNECTORS = [
	"Property Finder",
	"Qatar Living",
	"Bayut / Dubizzle",
	"Meta Real Estate Catalog",
	"Google Ads",
	"Google Analytics 4",
	"OpenAI / LLM",
	"WhatsApp Business",
]

NO_META = [c for c in ALL_CONNECTORS if c != "Meta Real Estate Catalog"]


def _plan(code, name, audience, price, listings, portals, seats, credits, messages, *, price_from=1, on_website=1, meta=True):
	return {
		"plan_code": code,
		"plan_name": name,
		"audience": audience,
		"monthly_price_qar": price,
		"price_from": price_from,
		"on_website": on_website,
		"max_active_listings": listings,
		"max_connectors": portals,
		"max_team_seats": seats,
		"monthly_ai_credits": credits,
		"monthly_assistant_messages": messages,
		"allowed_connectors": ALL_CONNECTORS if meta else NO_META,
	}


# Prices: the suggested Qatar launch prices of the AqarPro product plan (docs/plans.md). A range is stored as its
# lowest price and shown as "from". The limits are proposals, because the product plan names none.
# 0 = unlimited / negotiated. max_connectors counts portal-quota destinations only.
# Freelancer plans stay off the website while independent brokers cannot join (AQP-UJ-001 REG-09, REG-13).
# The codes `starter`, `pro` and `agency` are older than these names; existing subscriptions point at them.
PLANS = [
	_plan("starter", "Starter", "Owner", 179, 3, 1, 1, 5, 300, price_from=0, meta=False),
	_plan("agency-starter", "Agency Starter", "Agency", 499, 25, 1, 3, 50, 1500, meta=False),
	_plan("agency-professional", "Agency Professional", "Agency", 999, 75, 2, 10, 150, 4000),
	_plan("agency", "Agency Business", "Agency", 1999, 200, 3, 25, 500, 10000),
	_plan("enterprise", "Enterprise", "Agency", 4000, 0, 0, 0, 0, 0),
	_plan("freelancer-starter", "Freelancer Starter", "Freelancer", 0, 3, 1, 1, 5, 300, price_from=0, on_website=0, meta=False),
	_plan("pro", "Freelancer Pro", "Freelancer", 149, 25, 2, 1, 50, 1500, on_website=0),
	_plan("freelancer-premium", "Freelancer Premium", "Freelancer", 349, 50, 3, 1, 100, 3000, on_website=0),
]
PLAN_FIELDS = tuple(k for k in PLANS[0] if k not in ("plan_name", "allowed_connectors"))

ROLES = ("Aqar Agency Admin", "Aqar Agent", "Aqar Platform Admin")


def after_install():
	create_roles()
	seed_subscription_plans()
	frappe.db.commit()
	# A new site marks patches as done without running them.
	crm_base_currency.execute()
	login_lockout.execute()


def after_migrate():
	create_roles()
	seed_subscription_plans()
	frappe.db.commit()
	from aqarpro.demo import seed_on_migrate

	seed_on_migrate()


def create_roles():
	for role_name in ROLES:
		if frappe.db.exists("Role", role_name):
			continue
		frappe.get_doc({"doctype": "Role", "role_name": role_name, "desk_access": 1}).insert(ignore_permissions=True)


def seed_subscription_plans():
	"""Create plans once; never overwrite terms an administrator has since edited."""
	for spec in PLANS:
		if frappe.db.exists("Aqar Subscription Plan", {"plan_code": spec["plan_code"]}):
			continue
		doc = frappe.new_doc("Aqar Subscription Plan")
		doc.plan_name = spec["plan_name"]
		doc.update({k: spec[k] for k in PLAN_FIELDS})
		doc.set("allowed_connectors", [{"connector_type": c} for c in spec["allowed_connectors"]])
		doc.insert(ignore_permissions=True)
