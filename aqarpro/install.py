# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

import frappe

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

# Mirrors geminiPlans in maxpro/apps/web/src/lib/gemini-product.ts (illustrative pending commercial approval).
# 0 = unlimited / negotiated. max_connectors counts portal-quota destinations only.
PLANS = [
	{
		"plan_code": "starter",
		"plan_name": "Starter",
		"legacy": "Starter Landlord",
		"monthly_price_qar": 179,
		"max_active_listings": 3,
		"max_connectors": 1,
		"monthly_ai_credits": 5,
		"monthly_assistant_messages": 300,
		"max_team_seats": 1,
		"allowed_connectors": [c for c in ALL_CONNECTORS if c != "Meta Real Estate Catalog"],
	},
	{
		"plan_code": "pro",
		"plan_name": "Pro",
		"legacy": "Pro Broker",
		"monthly_price_qar": 725,
		"max_active_listings": 25,
		"max_connectors": 2,
		"monthly_ai_credits": 50,
		"monthly_assistant_messages": 1500,
		"max_team_seats": 1,
		"allowed_connectors": ALL_CONNECTORS,
	},
	{
		"plan_code": "agency",
		"plan_name": "Agency / Enterprise",
		"legacy": "Agency Enterprise",
		"monthly_price_qar": 1800,
		"max_active_listings": 0,
		"max_connectors": 0,
		"monthly_ai_credits": 500,
		"monthly_assistant_messages": 10000,
		"max_team_seats": 25,
		"allowed_connectors": ALL_CONNECTORS,
	},
]

ROLES = ("Aqar Agency Admin", "Aqar Agent", "Aqar Platform Admin")


def after_install():
	create_roles()
	seed_subscription_plans()


def after_migrate():
	create_roles()
	seed_subscription_plans()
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
		name = spec["legacy"] if frappe.db.exists("Aqar Subscription Plan", spec["legacy"]) else None
		doc = frappe.get_doc("Aqar Subscription Plan", name) if name else frappe.new_doc("Aqar Subscription Plan")
		if not name:
			doc.plan_name = spec["plan_name"]
		doc.update({k: spec[k] for k in ("plan_code", "monthly_price_qar", "max_active_listings", "max_connectors", "monthly_ai_credits", "monthly_assistant_messages", "max_team_seats")})
		doc.set("allowed_connectors", [{"connector_type": c} for c in spec["allowed_connectors"]])
		doc.save(ignore_permissions=True)
	frappe.db.commit()
