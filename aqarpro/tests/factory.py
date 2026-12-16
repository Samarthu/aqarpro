# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Test fixtures for MaxPro backend tests (all created inside the test transaction)."""

from __future__ import annotations

import uuid

import frappe

from aqarpro.api.organizations import create_organization_records


def unique(prefix: str) -> str:
	return f"{prefix}-{uuid.uuid4().hex[:8]}"


def make_user(email: str | None = None, full_name: str = "Test User") -> str:
	email = email or f"{unique('user')}@example.com"
	if not frappe.db.exists("User", email):
		frappe.get_doc({"doctype": "User", "email": email, "first_name": full_name, "enabled": 1, "user_type": "System User", "send_welcome_email": 0}).insert(ignore_permissions=True)
	return email


def make_org(plan_code: str = "starter", organization_type: str = "agency") -> tuple[str, str]:
	"""Returns (organization, owner_user)."""
	frappe.set_user("Administrator")
	owner = make_user(full_name="Owner")
	org = create_organization_records(user=owner, email=owner, full_name="Owner", name=unique("Org"), name_ar="", organization_type=organization_type, country="QA")
	if plan_code != "starter":
		plan = frappe.db.get_value("Aqar Subscription Plan", {"plan_code": plan_code})
		frappe.db.set_value("Aqar Subscription", {"organization": org}, "plan", plan)
	frappe.db.set_value(
		"CRM Organization",
		org,
		{"custom_verification_status": "verified", "custom_org_status": "active"},
		update_modified=False,
	)
	return org, owner


def add_member(org: str, role: str = "agent", available: int = 1) -> str:
	frappe.set_user("Administrator")
	user = make_user(full_name=f"Member {role}")
	frappe.get_doc({"doctype": "Aqar Membership", "organization": org, "user": user, "email": user, "full_name": f"{role.title()} {user[:6]}",
		"role": role, "status": "Active", "available": available}).insert(ignore_permissions=True)
	from aqarpro.utils.tenant import clear_membership_cache

	clear_membership_cache()
	return user


def ready_property(org: str) -> str:
	"""A fully reviewed property with uploaded media that passes portal preflight."""
	frappe.set_user("Administrator")
	doc = frappe.get_doc({
		"doctype": "Aqar Property", "organization": org, "lifecycle": "reviewed", "status": "Draft", "revision": 1,
		"title_en": "Marina view apartment", "title_ar": "شقة بإطلالة على المارينا", "description_en": "Bright two bedroom apartment.",
		"description_ar": "شقة مشرقة بغرفتي نوم.", "purpose": "Rent", "property_type": "Apartment", "price": 12000, "currency": "QAR",
		"rental_period": "Monthly", "cheques": 4, "bedrooms": 2, "bathrooms": 2, "area_sqm": 120, "city": "Doha", "district": "The Pearl",
		"latitude": "25.37", "longitude": "51.55", "moj_permit_number": "PERMIT-1", "moj_permit_expiry": "2027-12-31", "owner_approved": 1,
		"facts_reviewed": 1, "copy_reviewed": 1, "ready_to_publish": 1,
		"media": [
			{"media_id": "M1", "room": "Living room", "kind": "image", "availability": "uploaded", "image": "/files/a.jpg", "sort_order": 0, "processing_status": "clean"},
			{"media_id": "M2", "room": "Bedroom", "kind": "image", "availability": "uploaded", "image": "/files/b.jpg", "sort_order": 1, "processing_status": "clean"},
			{"media_id": "M3", "room": "Kitchen", "kind": "image", "availability": "uploaded", "image": "/files/c.jpg", "sort_order": 2, "processing_status": "clean"},
			{"media_id": "M4", "room": "Floor plan", "kind": "floor-plan", "availability": "uploaded", "image": "/files/plan.pdf", "sort_order": 3, "processing_status": "clean"},
		],
	}).insert(ignore_permissions=True)
	return doc.name


def prepare(org: str, connector_id: str):
	from aqarpro.api.connectors import prepare_connector

	return prepare_connector(organization=org, connector_id=connector_id, prepared=True, acknowledged=True)
