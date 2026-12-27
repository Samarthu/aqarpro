# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Post-signup checklist and launch configuration (AQP-UJ-001 B11)."""

from __future__ import annotations

import frappe
from frappe import _
from frappe.utils import now_datetime

from aqarpro.utils import errors, identity, one_time_code
from aqarpro.utils.capabilities import organization_capabilities, org_dto_type
from aqarpro.utils.command import current, org_command, org_read
from aqarpro.utils.consent import POLICY_VERSION, REQUIRED_SIGNUP, accepted_terms, launch_country, record_consent


CHECKLIST_STEP_LINKS = {
	"contacts": "/account",
	"profile": "/workspace/organization",
	"consent": "/workspace/setup",
	"plan": "/workspace/billing",
	"verification": "/workspace/verification",
	"property": "/workspace/inventory/new",
	"team": "/workspace/team",
	"whatsapp": "/workspace/integrations/whatsapp",
	"publish": "/workspace/publish",
}


def _step(step_id: str, label: str, done: bool, href: str) -> dict:
	return {"id": step_id, "label": label, "done": done, "href": href}


def build_checklist(organization: str, user: str) -> dict:
	org = frappe.get_doc("CRM Organization", organization)
	dto_type = org_dto_type(organization)
	profile_done = bool(org.organization_name and org.get("custom_org_type") and org.get("custom_country"))
	consent_done = accepted_terms(user, organization)
	plan_done = bool(frappe.db.exists("Aqar Subscription", {"organization": organization}))
	verification = org.get("custom_verification_status") or "verification-pending"
	verification_done = verification in ("submitted", "verified")
	property_done = bool(frappe.db.exists("Aqar Property", {"organization": organization}))
	members = frappe.db.count("Aqar Membership", {"organization": organization, "status": "Active"})
	team_done = members > 1 or dto_type == "landlord"
	whatsapp_done = bool(
		frappe.db.exists(
			"Aqar Connector Config",
			{"organization": organization, "connector_type": "WhatsApp Business", "is_active": 1},
		)
	)
	publish_done = bool(
		frappe.db.exists("Aqar Syndication Log", {"organization": organization})
	) or bool(frappe.db.exists("Aqar Property", {"organization": organization, "status": "Published"}))

	contact = frappe.db.get_value("User", user, ["custom_email_verified", "custom_verified_mobile"], as_dict=True)
	contacts_done = bool(contact.custom_email_verified and identity.real_email(user)) and bool(
		contact.custom_verified_mobile or not one_time_code.mobile_available()
	)
	steps = [
		_step("contacts", _("Confirm your email and mobile"), contacts_done, CHECKLIST_STEP_LINKS["contacts"]),
		_step("profile", _("Complete organization profile"), profile_done, CHECKLIST_STEP_LINKS["profile"]),
		_step("consent", _("Legal consents on file"), consent_done, CHECKLIST_STEP_LINKS["consent"]),
		_step("plan", _("Subscription plan"), plan_done, CHECKLIST_STEP_LINKS["plan"]),
		_step("verification", _("Business verification"), verification_done, CHECKLIST_STEP_LINKS["verification"]),
		_step("property", _("First property draft"), property_done, CHECKLIST_STEP_LINKS["property"]),
	]
	if dto_type in ("agency", "developer", "property-manager"):
		steps.append(_step("team", _("Invite your team"), team_done, CHECKLIST_STEP_LINKS["team"]))
	steps.extend(
		[
			_step("whatsapp", _("WhatsApp connector"), whatsapp_done, CHECKLIST_STEP_LINKS["whatsapp"]),
			_step("publish", _("Publish or syndicate"), publish_done, CHECKLIST_STEP_LINKS["publish"]),
		]
	)
	completed = sum(1 for s in steps if s["done"])
	dismissed_at = frappe.db.get_value("User", user, "custom_onboarding_dismissed_at")
	email_verified = bool(frappe.db.get_value("User", user, "custom_email_verified"))
	return {
		"steps": steps,
		"completed": completed,
		"total": len(steps),
		"complete": completed == len(steps),
		"dismissed": bool(dismissed_at),
		"emailVerified": email_verified,
		"capabilities": organization_capabilities(organization),
	}


@frappe.whitelist(allow_guest=True)
def get_launch_config():
	return {"launchCountry": launch_country(), "policyVersion": POLICY_VERSION}


@frappe.whitelist()
@org_read
def get_checklist(organization: str):
	return build_checklist(organization, frappe.session.user)


@frappe.whitelist(methods=["POST"])
@org_command()
def accept_terms(organization: str, source_page: str = ""):
	"""For people who joined before acceptance was recorded, or whose company came later. Always their own answer:
	the person is the one signed in, never an argument."""
	ctx = current()
	if not ctx.membership:
		errors.forbidden(_("Only a member of this organization can accept its terms."))
	if not accepted_terms(ctx.user, organization):
		for purpose in sorted(REQUIRED_SIGNUP):
			record_consent(purpose=purpose, granted=True, source="account", user=ctx.user, organization=organization, source_page=source_page)
	return build_checklist(organization, ctx.user)


@frappe.whitelist(methods=["POST"])
def dismiss_checklist():
	frappe.db.set_value("User", frappe.session.user, "custom_onboarding_dismissed_at", now_datetime(), update_modified=False)
	return {"ok": True}
