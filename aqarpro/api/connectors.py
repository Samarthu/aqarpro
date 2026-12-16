# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Connector configuration (GEM-06, GEM-07, GEM-20). Secrets never leave the server."""

from __future__ import annotations

import json

import frappe
from frappe import _
from frappe.utils import cint, now_datetime
from frappe.utils.password import get_decrypted_password

from aqarpro.connectors.catalog import ID_TO_TYPE, PORTAL_IDS, to_id, to_type
from aqarpro.connectors.registry import REGISTRY, playbook_html
from aqarpro.serializers import iso, prepared_connectors
from aqarpro.utils import errors
from aqarpro.utils.command import current, org_command, org_read
from aqarpro.utils.quotas import allowed_connector_ids, check_connector_allowed, get_plan_for_org, reserve_portals
from aqarpro.utils.tenant import assert_org_access

SAFE_FIELDS = ["name", "connector_type", "is_active", "sync_frequency", "account_identifier", "whatsapp_account",
	"agreement_acknowledged", "last_synced_at", "last_sync_status", "last_error"]


def _config(organization: str, connector_id: str):
	return frappe.db.get_value("Aqar Connector Config", {"organization": organization, "connector_type": to_type(connector_id)})


def _row_dto(row) -> dict:
	defn = REGISTRY.get(row.connector_type)
	return {
		"id": to_id(row.connector_type),
		"name": row.name,
		"connectorType": row.connector_type,
		"active": bool(row.is_active),
		"accountIdentifier": row.account_identifier or "",
		"agreementAcknowledged": bool(row.agreement_acknowledged),
		"hasApiKey": bool(row.get("has_api_key")),
		"hasApiSecret": bool(row.get("has_api_secret")),
		"lastSyncedAt": iso(row.last_synced_at),
		"health": row.last_sync_status or "Idle",
		"lastError": row.last_error or "",
		"delivery": defn.delivery if defn else None,
		"setupSteps": list(defn.setup_steps) if defn else [],
	}


@frappe.whitelist()
@org_read
def get_connectors(organization: str):
	rows = frappe.get_all("Aqar Connector Config", filters={"organization": organization}, fields=SAFE_FIELDS, ignore_permissions=True)
	for row in rows:
		row.has_api_key = bool(get_decrypted_password("Aqar Connector Config", row.name, "api_key", raise_exception=False))
		row.has_api_secret = bool(get_decrypted_password("Aqar Connector Config", row.name, "api_secret", raise_exception=False))
	return [_row_dto(r) for r in rows]


@frappe.whitelist()
@org_read
def get_connector_catalog(organization: str):
	plan = get_plan_for_org(organization)
	allowed = allowed_connector_ids(plan)
	configured = {to_id(r.connector_type): r for r in frappe.get_all("Aqar Connector Config", filters={"organization": organization}, fields=SAFE_FIELDS, ignore_permissions=True)}
	out = []
	for cid, ctype in ID_TO_TYPE.items():
		defn = REGISTRY.get(ctype)
		row = configured.get(cid)
		out.append(
			{
				"id": cid,
				"connectorType": ctype,
				"onPlan": cid in allowed,
				"configured": bool(row),
				"active": bool(row and row.is_active),
				"portalQuota": cid in PORTAL_IDS,
				"delivery": defn.delivery if defn else "internal",
				"helpText": defn.help_text if defn else "",
				"setupSteps": list(defn.setup_steps) if defn else [],
			}
		)
	return out


@frappe.whitelist(methods=["POST"])
@org_command("publish")
def prepare_connector(organization: str, connector_id: str, prepared: bool, acknowledged: bool):
	"""Frontend 'prepare' command: activate/deactivate a connector configuration."""
	prepared = bool(frappe.parse_json(prepared) if isinstance(prepared, str) else prepared)
	acknowledged = bool(frappe.parse_json(acknowledged) if isinstance(acknowledged, str) else acknowledged)
	if connector_id not in ID_TO_TYPE:
		errors.validation(_("Unknown connector."))
	if not acknowledged:
		errors.validation(_("Acknowledge the partner requirements before changing configuration."))
	name = _config(organization, connector_id)
	if prepared:
		check_connector_allowed(organization, connector_id)
		if connector_id in PORTAL_IDS:
			reserve_portals(organization, [connector_id])
		doc = frappe.get_doc("Aqar Connector Config", name) if name else frappe.new_doc("Aqar Connector Config")
		doc.organization = organization
		doc.connector_type = to_type(connector_id)
		doc.is_active = 1
		doc.sync_frequency = doc.sync_frequency or "Real-time on Publish"
		doc.last_sync_status = doc.last_sync_status or "Idle"
		doc.save(ignore_permissions=True)
		if connector_id in PORTAL_IDS or connector_id == "meta-catalog":
			from aqarpro.api.feeds import ensure_feed_access

			ensure_feed_access(organization, connector_id)
	elif name:
		frappe.db.set_value("Aqar Connector Config", name, "is_active", 0)
	current().audit("connector-setup", "Aqar Connector Config", connector_id, note="prepared" if prepared else "removed")
	return {"id": connector_id, "preparedConnectors": prepared_connectors(organization)}


@frappe.whitelist(methods=["POST"])
@org_command("publish")
def save_connector_settings(organization: str, connector_id: str, account_identifier: str = "", api_key: str = "",
	api_secret: str = "", agreement_acknowledged: bool = False, whatsapp_account: str = ""):
	if connector_id not in ID_TO_TYPE:
		errors.validation(_("Unknown connector."))
	check_connector_allowed(organization, connector_id)
	name = _config(organization, connector_id)
	doc = frappe.get_doc("Aqar Connector Config", name) if name else frappe.new_doc("Aqar Connector Config")
	doc.organization = organization
	doc.connector_type = to_type(connector_id)
	doc.account_identifier = (account_identifier or "")[:140]
	doc.agreement_acknowledged = 1 if (frappe.parse_json(agreement_acknowledged) if isinstance(agreement_acknowledged, str) else agreement_acknowledged) else 0
	if whatsapp_account:
		if not frappe.db.exists("WA Account", whatsapp_account):
			errors.validation(_("Unknown WhatsApp account."))
		doc.whatsapp_account = whatsapp_account
	if api_key:
		doc.api_key = api_key
	if api_secret:
		doc.api_secret = api_secret
	if doc.is_new():
		doc.is_active = 0
	doc.save(ignore_permissions=True)
	current().audit("connector-settings-saved", "Aqar Connector Config", doc.name, note=connector_id, diff={"account_identifier": doc.account_identifier, "api_key": "set" if api_key else "unchanged"})
	row = frappe.db.get_value("Aqar Connector Config", doc.name, SAFE_FIELDS, as_dict=True)
	row.has_api_key = bool(get_decrypted_password("Aqar Connector Config", doc.name, "api_key", raise_exception=False))
	row.has_api_secret = bool(get_decrypted_password("Aqar Connector Config", doc.name, "api_secret", raise_exception=False))
	return _row_dto(row)


@frappe.whitelist(methods=["POST"])
def test_connector_handshake(name: str):
	"""Honest connection check. Pull-feed connectors are 'feed ready' (partners pull);
	API connectors verify their credentials against the provider."""
	doc = frappe.get_doc("Aqar Connector Config", name)
	assert_org_access(doc.organization)
	status, message = "Healthy", ""
	cid = to_id(doc.connector_type)
	try:
		if cid in PORTAL_IDS or cid == "meta-catalog":
			from aqarpro.api.feeds import ensure_feed_access

			ensure_feed_access(doc.organization, cid)
			message = _("Feed URL ready. Delivery is confirmed only when the partner fetches the feed.")
		elif cid == "ai-copy":
			from aqarpro.ai.gateway import check_provider

			message = check_provider(doc)
		elif cid == "whatsapp":
			if not doc.whatsapp_account or not frappe.db.exists("WA Account", doc.whatsapp_account):
				raise ValueError(_("Link an approved WA Account first."))
			message = _("WA Account linked.")
		else:
			if not doc.account_identifier:
				raise ValueError(_("Account identifier is required."))
			message = _("Configuration saved; remote verification is not available for this connector.")
	except Exception as exc:  # noqa: BLE001
		status, message = "Failed", str(exc)[:500]
	frappe.db.set_value("Aqar Connector Config", name, {"last_sync_status": status, "last_error": "" if status == "Healthy" else message, "last_synced_at": now_datetime()})
	return {"name": name, "status": status, "message": message}


@frappe.whitelist()
def get_connector_detail(name: str):
	doc = frappe.get_doc("Aqar Connector Config", name)
	assert_org_access(doc.organization)
	defn = REGISTRY.get(doc.connector_type)
	return {
		"name": doc.name,
		"connector_type": doc.connector_type,
		"is_active": doc.is_active,
		"account_identifier": doc.account_identifier,
		"last_sync_status": doc.last_sync_status,
		"last_error": doc.last_error,
		"playbook_html": playbook_html(defn) if defn else "",
	}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def provision_connectors(organization: str):
	"""Create stub connector rows for every catalog channel (one desk action)."""
	created = []
	for connector_id, connector_type in ID_TO_TYPE.items():
		if frappe.db.exists("Aqar Connector Config", {"organization": organization, "connector_type": connector_type}):
			continue
		doc = frappe.get_doc(
			{
				"doctype": "Aqar Connector Config",
				"organization": organization,
				"connector_type": connector_type,
				"is_active": 0,
				"sync_frequency": "Real-time on Publish",
				"last_sync_status": "Idle",
			}
		)
		doc.insert(ignore_permissions=True)
		created.append(to_id(connector_type) or connector_id)
	current().audit("connectors-provisioned", "CRM Organization", organization, None, note=",".join(created))
	return {"created": created}


@frappe.whitelist(methods=["POST"])
@org_command("profile")
def test_connector_for_org(organization: str, connector_id: str):
	"""Run the connector handshake test by catalog id."""
	name = _config(organization, connector_id)
	if not name:
		errors.validation(_("Prepare this connector first."))
	return test_connector_handshake(name)


@frappe.whitelist()
def get_connector_health(organization: str | None = None):
	"""Per-destination job counts (connector health view)."""
	if organization:
		assert_org_access(organization)
	filters = {"organization": organization} if organization else {}
	from aqarpro.utils.rbac import is_platform_admin

	if not organization and not is_platform_admin():
		frappe.throw(_("Not permitted"), frappe.PermissionError)
	rows = frappe.db.get_all(
		"Aqar Publishing Job",
		filters=filters,
		fields=["destination", "status", "count(name) as count"],
		group_by="destination, status",
	)
	return rows
