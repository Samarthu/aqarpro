# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

from __future__ import annotations

import frappe

import requests


def _get_connector(organization: str, connector_type: str):
	return frappe.db.get_value(
		"Aqar Connector Config",
		{"organization": organization, "connector_type": connector_type, "is_active": 1},
		["name", "account_identifier"],
		as_dict=True,
	)


def track_view_item(property_name: str):
	doc = frappe.get_doc("Aqar Property", property_name)
	frappe.enqueue(
		"_send_ga4_event",
		queue="short",
		organization=doc.organization,
		event_name="view_item",
		params={"item_id": doc.name, "value": doc.price},
	)
	frappe.enqueue(
		"_send_meta_capi_event",
		queue="short",
		organization=doc.organization,
		event_name="ViewContent",
		params={"content_ids": [doc.name], "value": doc.price},
	)


def track_generate_lead(lead_name: str):
	lead = frappe.get_doc("CRM Lead", lead_name)
	org = lead.custom_organization
	if not org:
		return
	frappe.enqueue(
		"_send_ga4_event",
		queue="short",
		organization=org,
		event_name="generate_lead",
		params={"lead_id": lead.name},
	)
	frappe.enqueue(
		"_send_meta_capi_event",
		queue="short",
		organization=org,
		event_name="Lead",
		params={"lead_event_source": lead.custom_source_portal},
	)


def _send_ga4_event(organization: str, event_name: str, params: dict):
	cfg = _get_connector(organization, "Google Analytics 4")
	if not cfg or not cfg.account_identifier:
		return
	secret = frappe.get_doc("Aqar Connector Config", cfg.name).get_password("api_secret")
	if not secret:
		return
	payload = {
		"client_id": organization,
		"events": [{"name": event_name, "params": params}],
	}
	url = (
		f"https://www.google-analytics.com/mp/collect"
		f"?measurement_id={cfg.account_identifier}&api_secret={secret}"
	)
	try:
		requests.post(url, json=payload, timeout=10)
	except Exception:
		frappe.log_error(title="GA4 Measurement Protocol failed")


def _send_meta_capi_event(organization: str, event_name: str, params: dict):
	cfg = _get_connector(organization, "Meta Real Estate Catalog")
	if not cfg:
		return
	doc = frappe.get_doc("Aqar Connector Config", cfg.name)
	token = doc.get_password("api_key")
	pixel_id = cfg.account_identifier
	if not token or not pixel_id:
		return
	url = f"https://graph.facebook.com/v19.0/{pixel_id}/events"
	payload = {
		"data": [
			{
				"event_name": event_name,
				"event_time": frappe.utils.now_datetime().timestamp(),
				"custom_data": params,
				"action_source": "website",
			}
		],
		"access_token": token,
	}
	try:
		requests.post(url, json=payload, timeout=10)
	except Exception:
		frappe.log_error(title="Meta CAPI failed")