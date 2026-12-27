import frappe

from aqarpro.install import PLAN_FIELDS, PLANS, seed_subscription_plans
from aqarpro.serializers import ORG_TYPE_TO_DTO
from aqarpro.utils.quotas import CONTRACT_PLANS, FIRST_PLAN, plan_audience

# Plans the Product and Commercial Blueprint v1 dropped, and where their companies go: owners join the freelancer
# plans (meeting 17.12.26), and Agency Professional's companies keep at least the room they had.
RETIRED = {"starter": "freelancer-starter", "agency-professional": "agency"}


def execute():
	"""Bring the plans in line with the blueprint price list. The blueprint replaces every earlier price and limit."""
	frappe.reload_doc("aqar_subscriptions", "doctype", "aqar_subscription_plan")
	frappe.reload_doc("aqar_subscriptions", "doctype", "aqar_subscription")
	apply()


def apply():
	"""The data part, which tests run without the schema reload (a schema change would commit their records)."""
	plan = "Aqar Subscription Plan"
	for spec in PLANS:
		name = frappe.db.get_value(plan, {"plan_code": spec["plan_code"]})
		if not name:
			continue
		doc = frappe.get_doc(plan, name)
		doc.update({k: spec[k] for k in PLAN_FIELDS})
		doc.set("allowed_connectors", [{"connector_type": c} for c in spec["allowed_connectors"]])
		doc.save(ignore_permissions=True)
		if name != spec["plan_name"] and not frappe.db.exists(plan, spec["plan_name"]):
			frappe.rename_doc(plan, name, spec["plan_name"], force=True, show_alert=False)
	seed_subscription_plans()
	frappe.clear_cache(doctype=plan)

	names = dict(frappe.get_all(plan, fields=["plan_code", "name"], as_list=True))
	codes = {name: code for code, name in names.items()}
	audiences = dict(frappe.get_all(plan, fields=["name", "audience"], as_list=True))
	for sub in frappe.get_all("Aqar Subscription", fields=["name", "organization", "plan"]):
		code = codes.get(sub.plan)
		target = RETIRED.get(code)
		org_type = ORG_TYPE_TO_DTO.get(frappe.db.get_value("CRM Organization", sub.organization, "custom_org_type"), "agency")
		audience = plan_audience(org_type)
		# A company on a plan made for another kind of account starts on its own family's first plan.
		# Developers keep the plan they have until AqarPro agrees their Developer Custom terms.
		if not target and code not in CONTRACT_PLANS and audience != "Developer" and audiences.get(sub.plan) != audience:
			target = FIRST_PLAN[audience]
		if target and names.get(target):
			frappe.db.set_value("Aqar Subscription", sub.name, "plan", names[target], update_modified=False)

	for code in RETIRED:
		name = names.get(code)
		if name and not frappe.db.exists("Aqar Subscription", {"plan": name}):
			frappe.delete_doc(plan, name, ignore_permissions=True, force=True)
	frappe.clear_cache(doctype=plan)
