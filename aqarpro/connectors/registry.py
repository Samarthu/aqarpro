# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Single source of truth for connector types, field requirements, and playbooks."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Category = Literal["syndication", "analytics", "messaging", "ai"]
Delivery = Literal["feed_only", "api_push", "webhook_inbound", "internal"]


@dataclass(frozen=True)
class ConnectorDefinition:
	connector_type: str
	category: Category
	delivery: Delivery
	required_fields: tuple[str, ...]
	optional_fields: tuple[str, ...]
	help_text: str
	setup_steps: tuple[str, ...]
	adapter_class: str | None = None
	has_guest_feed: bool = False
	feed_method: str | None = None


CONNECTOR_TYPES_SELECT = "\n".join(
	[
		"Property Finder",
		"Qatar Living",
		"Bayut / Dubizzle",
		"Meta Real Estate Catalog",
		"Google Ads",
		"Google Analytics 4",
		"OpenAI / LLM",
		"WhatsApp Business",
	]
)


REGISTRY: dict[str, ConnectorDefinition] = {
	"Property Finder": ConnectorDefinition(
		connector_type="Property Finder",
		category="syndication",
		delivery="feed_only",
		required_fields=("account_identifier",),
		optional_fields=("api_key", "api_secret"),
		help_text="Syndicate listings via tokenized Property Finder XML feed.",
		setup_steps=(
			"Open AqarPro → Connector Hub → Feeds and copy the Property Finder XML URL.",
			"Submit the URL to your Property Finder account manager; it is unique and rotatable.",
			"Enter your PF Broker ID in Account Identifier.",
			"Activate after MOJ permits are set on published properties.",
		),
		adapter_class="PropertyFinderAdapter",
		has_guest_feed=True,
		feed_method="aqarpro.api.feeds.feed",
	),
	"Qatar Living": ConnectorDefinition(
		connector_type="Qatar Living",
		category="syndication",
		delivery="feed_only",
		required_fields=(),
		optional_fields=("api_key", "api_secret", "account_identifier"),
		help_text="Publish via universal JSON feed for Qatar Living bridges.",
		setup_steps=(
			"Confirm the accepted transport with Qatar Living, then share the tokenized XML/JSON/CSV feed URL from AqarPro.",
			"Map bridge credentials if your QL partner requires API keys.",
		),
		adapter_class="QatarLivingAdapter",
		has_guest_feed=True,
		feed_method="aqarpro.api.feeds.feed",
	),
	"Meta Real Estate Catalog": ConnectorDefinition(
		connector_type="Meta Real Estate Catalog",
		category="syndication",
		delivery="feed_only",
		required_fields=("account_identifier",),
		optional_fields=("api_key", "api_secret"),
		help_text="Meta Advantage+ catalog XML plus optional CAPI via API Key (access token) + Pixel ID.",
		setup_steps=(
			"Set Account Identifier to your Meta Pixel ID.",
			"Store Graph API access token in API Key for CAPI (optional).",
			"In Meta Commerce Manager create a Home Listings catalog and add the AqarPro Meta XML feed URL as a scheduled feed.",
		),
		adapter_class="MetaCatalogAdapter",
		has_guest_feed=True,
		feed_method="aqarpro.api.feeds.feed",
	),
	"Bayut / Dubizzle": ConnectorDefinition(
		connector_type="Bayut / Dubizzle",
		category="syndication",
		delivery="feed_only",
		required_fields=(),
		optional_fields=("account_identifier",),
		help_text="Partner feed, subject to country eligibility and an approved publishing agreement.",
		setup_steps=(
			"Confirm country and account eligibility with Bayut / Dubizzle.",
			"Tick 'Partner Agreement Acknowledged' only after the agreement is in place.",
			"Share the tokenized feed URL from AqarPro with the partner.",
		),
		has_guest_feed=True,
		feed_method="aqarpro.api.feeds.feed",
	),
	"Google Ads": ConnectorDefinition(
		connector_type="Google Ads",
		category="analytics",
		delivery="internal",
		required_fields=("account_identifier",),
		optional_fields=(),
		help_text="Campaign planning only until an authorized Google Ads account and feed mode are confirmed.",
		setup_steps=("Set Account Identifier to the Google Ads customer ID.", "Confirm real-estate feed eligibility with Google."),
	),
	"Google Analytics 4": ConnectorDefinition(
		connector_type="Google Analytics 4",
		category="analytics",
		delivery="internal",
		required_fields=("account_identifier", "api_secret"),
		optional_fields=(),
		help_text="Server-side GA4 Measurement Protocol for listing views and leads.",
		setup_steps=(
			"Set Account Identifier to Measurement ID (G-XXXX).",
			"Store Measurement Protocol API secret in API Secret.",
		),
	),
	"OpenAI / LLM": ConnectorDefinition(
		connector_type="OpenAI / LLM",
		category="ai",
		delivery="internal",
		required_fields=("api_key",),
		optional_fields=("account_identifier",),
		help_text="Bilingual listing copy generation; uses AI credits from subscription.",
		setup_steps=(
			"Store OpenAI (or compatible) API key in API Key.",
			"Optionally set Account Identifier to model name (default gpt-4o-mini).",
		),
	),
	"WhatsApp Business": ConnectorDefinition(
		connector_type="WhatsApp Business",
		category="messaging",
		delivery="webhook_inbound",
		required_fields=("whatsapp_account",),
		optional_fields=("account_identifier",),
		help_text="Lead alerts and buyer auto-reply via frappe whatsapp (WA Account).",
		setup_steps=(
			"Link an approved WA Account from the WhatsApp app.",
			"Set Account Identifier to your approved buyer welcome template name.",
			"Activate after WhatsApp templates are approved in Meta.",
		),
	),
}


SYNDICATION_TYPES = {
	ctype for ctype, defn in REGISTRY.items() if defn.category == "syndication"
}


def get_definition(connector_type: str) -> ConnectorDefinition:
	if connector_type not in REGISTRY:
		raise KeyError(connector_type)
	return REGISTRY[connector_type]


def list_connector_types() -> list[str]:
	return list(REGISTRY.keys())


def playbook_html(defn: ConnectorDefinition) -> str:
	steps = "".join(f"<li>{step}</li>" for step in defn.setup_steps)
	return f"<p>{defn.help_text}</p><ol>{steps}</ol>"


def syndication_delivery_modes() -> set[str]:
	return {"feed_only", "api_push"}