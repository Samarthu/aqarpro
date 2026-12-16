# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Organization onboarding, profile, branding and team management (GEM-01, GEM-17)."""

from __future__ import annotations

import hashlib
import json
import re
import secrets

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, add_months, cint, get_datetime, now_datetime, today, validate_email_address

from aqarpro.serializers import (
	MEMBER_STATUS_FROM_DTO,
	ORG_TYPE_FROM_DTO,
	OWNER_ORG_TYPES,
	SIGNUP_BLOCKED_ORG_TYPES,
	member_aliases,
	membership_dto,
	organization_dto,
)
from aqarpro.utils import errors
from aqarpro.utils.consent import assert_launch_country, record_signup_consents, validate_signup_consents
from aqarpro.utils.command import current, org_command, safe_commit
from aqarpro.utils.quotas import reserve_seat
from aqarpro.utils.rbac import ROLES, is_platform_admin

COUNTRIES = ("QA", "AE", "SA")
INVITE_DAYS = 7
DOMAIN_RE = re.compile(r"^(?=.{4,200}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}$")


def _hash(token: str) -> str:
	return hashlib.sha256(token.encode()).hexdigest()


def _text(value, label, max_len=160, required=True) -> str:
	value = (value or "").strip()
	if required and not value:
		errors.validation(_("{0} is required.").format(label))
	if len(value) > max_len:
		errors.validation(_("{0} must be at most {1} characters.").format(label, max_len))
	return value


def _check_revision(doc, revision, field="custom_revision"):
	if revision is not None and cint(revision) != (cint(doc.get(field)) or 1):
		errors.conflict(_("This record changed. Reload the current revision."))


def _bump(doc, field="custom_revision"):
	doc.set(field, (cint(doc.get(field)) or 1) + 1)


def _starter_plan() -> str:
	plan = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": "starter"})
	if not plan:
		frappe.throw(_("Starter plan is not configured. Run bench migrate."))
	return plan


def create_organization_records(
	*,
	user: str,
	email: str,
	full_name: str,
	name: str,
	name_ar: str,
	organization_type: str,
	country: str,
	plan_code: str = "starter",
	for_signup: bool = False,
) -> str:
	if organization_type not in ORG_TYPE_FROM_DTO:
		errors.validation(_("Choose a supported organization type."))
	if for_signup:
		if organization_type in SIGNUP_BLOCKED_ORG_TYPES:
			errors.validation(
				_("Independent broker signup is not open yet. Choose agency, landlord, developer or property manager.")
			)
		assert_launch_country(country)
	if country not in COUNTRIES:
		errors.validation(_("Choose a supported country."))
	name = _text(name, _("Organization name"))
	if frappe.db.exists("CRM Organization", name):
		errors.validation(_("An organization with this name already exists. Choose another name."))

	org = frappe.get_doc(
		{
			"doctype": "CRM Organization",
			"organization_name": name,
			"custom_name_ar": _text(name_ar, _("Arabic name"), required=False),
			"custom_org_type": ORG_TYPE_FROM_DTO[organization_type],
			"custom_country": country,
			"custom_org_status": "onboarding",
			"custom_verification_status": "verification-pending",
			"custom_brand_name": name,
			"custom_settings": json.dumps({"approvalRequired": True, "locale": "en", "leadNotifications": True}),
			"custom_revision": 1,
		}
	).insert(ignore_permissions=True)

	start = today()
	sub = frappe.get_doc(
		{
			"doctype": "Aqar Subscription",
			"organization": org.name,
			"plan": _starter_plan(),
			"status": "Trial",
			"current_period_start": start,
			"current_period_end": add_months(start, 1),
			"gateway_provider": "Manual",
		}
	).insert(ignore_permissions=True)
	if (plan_code or "starter") != "starter":
		plan_doc = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": plan_code})
		if not plan_doc:
			errors.validation(_("Unknown subscription plan."))
		frappe.db.set_value("Aqar Subscription", sub.name, "plan", plan_doc, update_modified=False)
	frappe.db.set_value("CRM Organization", org.name, "custom_subscription", sub.name, update_modified=False)

	role = "owner" if organization_type in OWNER_ORG_TYPES else organization_type
	frappe.get_doc(
		{
			"doctype": "Aqar Membership",
			"organization": org.name,
			"user": user,
			"email": email,
			"full_name": full_name,
			"role": role,
			"status": "Active",
			"available": 0 if organization_type in OWNER_ORG_TYPES else 1,
			"accepted_at": now_datetime(),
		}
	).insert(ignore_permissions=True)
	frappe.get_doc({"doctype": "Aqar Lead Routing", "organization": org.name, "method": "round-robin"}).insert(
		ignore_permissions=True
	)
	frappe.db.set_value("User", user, "custom_default_crm_organization", org.name, update_modified=False)
	return org.name


def _create_user(email: str, full_name: str, password: str) -> str:
	if len(password or "") < 10:
		errors.validation(_("Use a password of at least 10 characters."))
	first, _sep, last = (full_name or email).partition(" ")
	user = frappe.get_doc(
		{
			"doctype": "User",
			"email": email,
			"first_name": first[:140] or email,
			"last_name": last[:140] or None,
			"enabled": 1,
			"user_type": "System User",
			"send_welcome_email": 0,
			"new_password": password,
			"roles": [{"role": "Sales User"}] if frappe.db.exists("Role", "Sales User") else [],
		}
	)
	user.flags.ignore_permissions = True
	user.flags.ignore_password_policy = False
	user.insert()
	return user.name


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=5, seconds=60 * 60)
def signup(
	email: str,
	full_name: str,
	password: str,
	organization_name: str,
	organization_type: str = "agency",
	country: str = "QA",
	organization_name_ar: str = "",
	consents: str | dict | None = None,
	plan_code: str = "starter",
):
	"""Create a user, organization, owner membership and Starter trial atomically, then sign in."""
	if frappe.session.user != "Guest":
		errors.validation(_("You are already signed in. Use 'Create organization' instead."))
	email = validate_email_address((email or "").strip().lower(), throw=True)
	full_name = _text(full_name, _("Full name"), 140)
	if frappe.db.exists("User", email):
		errors.validation(_("An account already exists for this email. Sign in instead."))
	validate_signup_consents(consents)
	plan_code = (plan_code or "starter").strip().lower()

	user = _create_user(email, full_name, password)
	try:
		from aqarpro.utils.security import send_verification_email

		frappe.enqueue(send_verification_email, user=user, queue="short", enqueue_after_commit=True)
	except Exception:
		frappe.log_error(title="AqarPro email verification")
	org = create_organization_records(
		user=user,
		email=email,
		full_name=full_name,
		name=organization_name,
		name_ar=organization_name_ar,
		organization_type=organization_type,
		country=country,
		plan_code=plan_code,
		for_signup=True,
	)
	record_signup_consents(user, org, consents)
	from aqarpro.utils.command import write_audit

	write_audit(organization=org, actor=user, role="owner", action="organization-created", target_doctype="CRM Organization", target_name=org, revision=1)
	safe_commit()
	if getattr(frappe.local, "login_manager", None):
		frappe.local.login_manager.login_as(user)
	return {"ok": True, "organizationId": org, "onboarding": {"nextStep": "checklist"}}


@frappe.whitelist(methods=["POST"])
def create_organization(name: str, organization_type: str = "agency", country: str = "QA", name_ar: str = ""):
	"""Signed-in user creates an additional organization (becomes its owner)."""
	user = frappe.session.user
	if user == "Guest":
		frappe.throw(_("Sign in to continue."), frappe.AuthenticationError)
	org = create_organization_records(
		user=user,
		email=frappe.db.get_value("User", user, "email") or user,
		full_name=frappe.utils.get_fullname(user),
		name=name,
		name_ar=name_ar,
		organization_type=organization_type,
		country=country,
	)
	from aqarpro.utils.command import write_audit

	write_audit(organization=org, actor=user, role="owner", action="organization-created", target_doctype="CRM Organization", target_name=org, revision=1)
	return {"id": org, "organization": organization_dto(org)}


# ----------------------------------------------------------------- profile


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_profile(
	organization: str,
	revision: int,
	name: str,
	name_ar: str = "",
	organization_type: str = "agency",
	country: str = "QA",
	business_name: str = "",
	license: str = "",
):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	if organization_type not in ORG_TYPE_FROM_DTO or country not in COUNTRIES:
		errors.validation(_("Check organization type and country."))
	doc.organization_name = _text(name, _("Organization name"))
	doc.custom_name_ar = _text(name_ar, _("Arabic name"), required=False)
	doc.custom_org_type = ORG_TYPE_FROM_DTO[organization_type]
	doc.custom_country = country
	doc.custom_business_name = _text(business_name, _("Business name"), required=False)
	doc.custom_moj_license = _text(license, _("License"), 100, required=False)
	if doc.custom_verification_status == "verified":
		doc.custom_verification_status = "verification-pending"
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("profile", "CRM Organization", organization, doc.custom_revision)
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_branding(organization: str, revision: int, brand: str, domain: str = "", preview: bool = False):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	domain = (domain or "").strip().lower()
	if domain and not DOMAIN_RE.match(domain):
		errors.validation(_("Enter a valid domain name such as homes.example.com."))
	doc.custom_brand_name = _text(brand, _("Brand name"))
	changed = domain != (doc.custom_requested_domain or "")
	doc.custom_requested_domain = domain
	# Preview only for an unchanged, already-requested domain; DNS/TLS verification is a separate ops step.
	doc.custom_domain_preview = 0 if changed else cint(frappe.parse_json(preview) if isinstance(preview, str) else preview)
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("branding", "CRM Organization", organization, doc.custom_revision, note=f"domain={domain or '-'}")
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def update_settings(organization: str, revision: int, settings: str | dict):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	settings = frappe.parse_json(settings) if isinstance(settings, str) else settings
	if not isinstance(settings, dict) or settings.get("locale") not in ("en", "ar"):
		errors.validation(_("Invalid organization preference."))
	clean = {
		"approvalRequired": bool(settings.get("approvalRequired")),
		"leadNotifications": bool(settings.get("leadNotifications")),
		"locale": settings["locale"],
	}
	doc.custom_settings = json.dumps(clean)
	_bump(doc)
	doc.save(ignore_permissions=True)
	return {"id": organization, "organization": organization_dto(doc)}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def submit_verification(organization: str, revision: int, evidence: str | None = None, notes: str = ""):
	doc = frappe.get_doc("CRM Organization", organization)
	_check_revision(doc, revision)
	if not (doc.custom_business_name or "").strip() or not (doc.custom_moj_license or "").strip():
		errors.validation(_("Add your legal business name and license before submitting."))
	if evidence:
		file_org = frappe.db.get_value("File", {"file_url": evidence}, ["attached_to_doctype", "attached_to_name", "is_private"], as_dict=True)
		if not file_org or not file_org.is_private:
			errors.validation(_("Upload verification evidence as a private file."))
	frappe.get_doc(
		{
			"doctype": "Aqar Verification",
			"organization": organization,
			"kind": "Organization",
			"status": "pending-review",
			"evidence": evidence,
			"notes": _text(notes, _("Notes"), 1000, required=False),
		}
	).insert(ignore_permissions=True)
	doc.custom_verification_status = "submitted"
	_bump(doc)
	doc.save(ignore_permissions=True)
	current().audit("verification-submitted", "CRM Organization", organization, doc.custom_revision)
	return {"id": organization, "organization": organization_dto(doc)}


# ------------------------------------------------------------------- team


def _invite_url(token: str) -> str:
	base = frappe.db.get_single_value("Aqar Platform Settings", "public_site_url") or "http://localhost:3000"
	return f"{base.rstrip('/')}/en/invite/{token}"


@frappe.whitelist(methods=["POST"])
@org_command("team")
def invite_member(organization: str, email: str, role: str, full_name: str = ""):
	ctx = current()
	email = validate_email_address((email or "").strip().lower(), throw=True)
	if role not in ROLES:
		errors.validation(_("Choose a valid member role."))
	if role == "owner" and ctx.role not in ("owner", "super-admin"):
		errors.forbidden(_("Only an owner can invite owners."))
	if frappe.db.count("Aqar Membership", {"organization": organization}) >= 100:
		errors.capacity(_("Membership capacity reached."))
	if frappe.db.exists("Aqar Membership", {"organization": organization, "email": email}):
		errors.validation(_("{0} is already a member or invited.").format(email))
	reserve_seat(organization)

	token = secrets.token_urlsafe(32)
	existing_user = frappe.db.get_value("User", {"email": email})
	member = frappe.get_doc(
		{
			"doctype": "Aqar Membership",
			"organization": organization,
			"email": email,
			"full_name": _text(full_name, _("Name"), 140, required=False) or (frappe.utils.get_fullname(existing_user) if existing_user else email),
			"role": role,
			"status": "Invited",
			"invite_token_hash": _hash(token),
			"invite_expires": add_days(now_datetime(), INVITE_DAYS),
			"invited_by": ctx.user,
		}
	).insert(ignore_permissions=True)

	url = _invite_url(token)
	org_name = frappe.db.get_value("CRM Organization", organization, "organization_name")
	try:
		frappe.sendmail(
			recipients=[email],
			subject=_("You're invited to {0} on MaxPro").format(org_name),
			message=_("You have been invited to join {0} as {1}. Accept within {2} days: {3}").format(org_name, role, INVITE_DAYS, url),
			delayed=True,
		)
	except Exception:
		frappe.log_error("MaxPro invite email failed")
	ctx.audit("invitation-sent", "Aqar Membership", member.name, 1, note=f"{email} as {role}")
	return {"id": member.name, "inviteUrl": url, "member": membership_dto(member, member_aliases(organization))}


def _membership_by_token(token: str):
	if not token or len(token) > 200:
		errors.validation(_("Invalid invitation link."))
	name = frappe.db.get_value("Aqar Membership", {"invite_token_hash": _hash(token), "status": "Invited"})
	if not name:
		errors.validation(_("This invitation is invalid or was already used."))
	member = frappe.get_doc("Aqar Membership", name)
	if member.invite_expires and get_datetime(member.invite_expires) < now_datetime():
		errors.validation(_("This invitation has expired. Ask for a new one."))
	return member


@frappe.whitelist(allow_guest=True, methods=["GET", "POST"])
@rate_limit(limit=30, seconds=60 * 10)
def get_invite(token: str):
	member = _membership_by_token(token)
	return {
		"organizationName": frappe.db.get_value("CRM Organization", member.organization, "organization_name"),
		"email": member.email,
		"role": member.role,
		"fullName": member.full_name,
		"userExists": bool(frappe.db.exists("User", {"email": member.email})),
		"signedInAs": None if frappe.session.user == "Guest" else frappe.session.user,
	}


@frappe.whitelist(allow_guest=True, methods=["POST"])
@rate_limit(limit=10, seconds=60 * 10)
def accept_invite(token: str, full_name: str = "", password: str = ""):
	member = _membership_by_token(token)
	existing_user = frappe.db.get_value("User", {"email": member.email})
	session_user = frappe.session.user

	if existing_user:
		# Never set a password on an existing account from an invite link.
		if session_user != existing_user:
			errors.forbidden(_("Sign in as {0} to accept this invitation.").format(member.email))
		user = existing_user
	else:
		if session_user != "Guest":
			errors.forbidden(_("Sign out first: this invitation is for {0}.").format(member.email))
		user = _create_user(member.email, _text(full_name or member.full_name, _("Full name"), 140), password)

	seats_cap = frappe.db.get_value(
		"Aqar Subscription Plan",
		frappe.db.get_value("Aqar Subscription", {"organization": member.organization}, "plan"),
		"max_team_seats",
	)
	member.user = user
	member.full_name = full_name.strip() or member.full_name or frappe.utils.get_fullname(user)
	member.status = "Active"
	member.invite_token_hash = None
	member.accepted_at = now_datetime()
	member.revision = cint(member.revision) + 1
	member.save(ignore_permissions=True)
	from aqarpro.utils.command import write_audit

	write_audit(organization=member.organization, actor=user, role=member.role, action="invitation-accepted", target_doctype="Aqar Membership", target_name=member.name, revision=member.revision, note=f"seat cap {seats_cap or 'unlimited'}")
	frappe.db.set_value("User", user, "custom_default_crm_organization", member.organization, update_modified=False)
	safe_commit()
	if session_user == "Guest" and getattr(frappe.local, "login_manager", None):
		frappe.local.login_manager.login_as(user)
	return {"ok": True, "organizationId": member.organization}


def _member_org(kwargs):
	return frappe.db.get_value("Aqar Membership", kwargs.get("member_id"), "organization")


@frappe.whitelist(methods=["POST"])
@org_command("team", org_from=_member_org)
def change_member(member_id: str, revision: int, role: str, status: str, available: bool = False):
	ctx = current()
	member = frappe.get_doc("Aqar Membership", member_id)
	if cint(revision) != cint(member.revision):
		errors.conflict(_("Membership changed. Reload."))
	status = MEMBER_STATUS_FROM_DTO.get(status, status)
	if role not in ROLES or status not in ("Invited", "Active", "Suspended"):
		errors.validation(_("Invalid role or membership status."))
	if status == "Active" and not member.user:
		errors.validation(_("The member must accept the invitation before activation."))
	if status == "Invited" and member.status != "Invited":
		errors.validation(_("An accepted membership cannot return to invited."))
	if ctx.role not in ("owner", "super-admin") and (member.role == "owner" or role == "owner"):
		errors.forbidden(_("Only an owner can manage owners."))
	if member.status == "Suspended" and status != "Suspended":
		reserve_seat(member.organization)
	available = frappe.parse_json(available) if isinstance(available, str) else available
	member.role = role
	member.status = status
	member.available = 1 if (status == "Active" and available) else 0
	member.revision = cint(member.revision) + 1
	member.save(ignore_permissions=True)
	ctx.audit("membership-updated", "Aqar Membership", member.name, member.revision, note=f"{role} / {status}")
	return {"id": member.name, "member": membership_dto(member, member_aliases(member.organization))}


@frappe.whitelist(methods=["POST"])
@org_command("team", org_from=_member_org)
def revoke_invite(member_id: str):
	member = frappe.get_doc("Aqar Membership", member_id)
	if member.status != "Invited":
		errors.validation(_("Only pending invitations can be revoked."))
	frappe.delete_doc("Aqar Membership", member.name, ignore_permissions=True)
	current().audit("invitation-revoked", "Aqar Membership", member_id)
	return {"id": member_id}


@frappe.whitelist(methods=["POST"])
def set_my_availability(organization: str, available: bool):
	"""Agents may toggle their own lead availability without the team permission."""
	from aqarpro.utils.tenant import get_membership

	membership = get_membership(organization)
	if not membership:
		frappe.throw(_("Not a member of this organization."), frappe.PermissionError)
	available = frappe.parse_json(available) if isinstance(available, str) else available
	doc = frappe.get_doc("Aqar Membership", membership.name)
	doc.available = 1 if available else 0
	doc.revision = cint(doc.revision) + 1
	doc.save(ignore_permissions=True)
	return {"id": doc.name, "available": bool(doc.available), "platformAdmin": is_platform_admin()}
