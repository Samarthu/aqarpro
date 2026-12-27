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

PORTALS = ("Property Finder", "Qatar Living", "Bayut / Dubizzle")
NO_META = [c for c in ALL_CONNECTORS if c != "Meta Real Estate Catalog"]
NO_PORTALS = [c for c in NO_META if c not in PORTALS]


def _plan(code, name, audience, price, listings, portals, seats, credits, messages, *, annual=None, price_from=0, on_website=1, meta=True):
	"""portals=None: no property portal is included; 0 = all of them."""
	connectors = ALL_CONNECTORS if meta else NO_META
	return {
		"plan_code": code,
		"plan_name": name,
		"audience": audience,
		"monthly_price_qar": price,
		"annual_price_qar": price * 10 if annual is None else annual,
		"price_from": price_from,
		"on_website": on_website,
		"max_active_listings": listings,
		"max_connectors": portals or 0,
		"max_team_seats": seats,
		"weekly_ai_credits": credits,
		"monthly_assistant_messages": messages,
		"allowed_connectors": [c for c in connectors if c not in PORTALS] if portals is None else connectors,
	}


# Prices: AqarPro Product and Commercial Blueprint v1 (docs/plans.md). A year paid at once costs ten months.
# Limits: the blueprint describes them only as low / higher / negotiated, so the numbers are proposals awaiting
# approval. "Optional" (portals and AI on the Advance plans) is read as a small allowance: one portal, a few credits. 0 = unlimited / agreed, except AI credits, which a standard plan never has unlimited (quotas.ai_credit_limit).
# AI credits are a weekly pool for the whole company. max_connectors counts portal-quota destinations only.
# The codes are older than the names; existing subscriptions point at them.
PLANS = [
	_plan("freelancer-starter", "Freelancer Free", "Freelancer", 0, 3, None, 1, 0, 100, meta=False),
	_plan("pro", "Freelancer Advance", "Freelancer", 199, 25, 1, 1, 10, 300, meta=False),
	_plan("freelancer-premium", "Freelancer Premium", "Freelancer", 399, 50, 2, 1, 30, 1000),
	_plan("agency-starter", "Agency Advance", "Agency", 699, 50, 1, 5, 10, 1500, meta=False),
	_plan("agency", "Agency Premium", "Agency", 1299, 150, 3, 15, 100, 5000),
	_plan("enterprise", "Agency Custom", "Agency", 2499, 0, 0, 0, 0, 0, annual=0, price_from=1),
	_plan("developer", "Developer Custom", "Developer", 0, 0, 0, 0, 0, 0, annual=0),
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
