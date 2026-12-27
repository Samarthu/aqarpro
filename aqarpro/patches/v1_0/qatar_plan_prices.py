import frappe

from aqarpro.install import PLAN_FIELDS, PLANS, seed_subscription_plans
from aqarpro.serializers import ORG_TYPE_TO_DTO
from aqarpro.utils.quotas import plan_audience

# plan_code: (name before plan codes existed, the price this app used to seed)
OLD = {"starter": ("Starter Landlord", 179), "pro": ("Pro Broker", 725), "agency": ("Agency Enterprise", 1800)}
MOVES = {("Agency", "starter"): "agency-starter", ("Agency", "pro"): "agency-professional", ("Freelancer", "starter"): "freelancer-starter"}


def execute():
	"""Replace the three example plans with the AqarPro price list. Prices and limits staff have changed stay as they are."""
	specs = {spec["plan_code"]: spec for spec in PLANS}
	for code, (legacy, old_price) in OLD.items():
		name = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": code}) or frappe.db.exists("Aqar Subscription Plan", legacy)
		if not name:
			continue
		spec = specs.get(code)
		if not spec:  # retired by the blueprint plans (blueprint_plans.py)
			continue
		untouched = frappe.db.get_value("Aqar Subscription Plan", name, "monthly_price_qar") == old_price
		fields = PLAN_FIELDS if untouched else ("plan_code", "audience", "on_website")
		frappe.db.set_value("Aqar Subscription Plan", name, {k: spec[k] for k in fields})
		if name != spec["plan_name"]:
			frappe.rename_doc("Aqar Subscription Plan", name, spec["plan_name"], force=True, show_alert=False)
	seed_subscription_plans()
	frappe.clear_cache(doctype="Aqar Subscription Plan")

	names = dict(frappe.get_all("Aqar Subscription Plan", fields=["plan_code", "name"], as_list=True))
	codes = {name: code for code, name in names.items()}
	for sub in frappe.get_all("Aqar Subscription", fields=["name", "organization", "plan"]):
		org_type = ORG_TYPE_TO_DTO.get(frappe.db.get_value("CRM Organization", sub.organization, "custom_org_type"), "agency")
		target = MOVES.get((plan_audience(org_type), codes.get(sub.plan)))
		if target and names.get(target):
			frappe.db.set_value("Aqar Subscription", sub.name, "plan", names[target], update_modified=False)
