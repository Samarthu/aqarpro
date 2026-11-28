from __future__ import annotations

import frappe

from aqarpro.connectors.registry import REGISTRY


class BaseAdapter:
	connector_type: str = ""

	def __init__(self, config: frappe._dict):
		self.config = config

	def transform(self, property_name: str) -> dict:
		doc = frappe.get_doc("Aqar Property", property_name)
		from aqarpro.utils.feeds import property_to_dict

		defn = REGISTRY.get(self.connector_type)
		mode = defn.delivery if defn else "feed"

		return {
			"connector_type": self.connector_type,
			"property": property_to_dict(doc),
			"mode": mode,
		}


class PropertyFinderAdapter(BaseAdapter):
	connector_type = "Property Finder"


class QatarLivingAdapter(BaseAdapter):
	connector_type = "Qatar Living"


class MetaCatalogAdapter(BaseAdapter):
	connector_type = "Meta Real Estate Catalog"


ADAPTER_CLASSES = {
	"PropertyFinderAdapter": PropertyFinderAdapter,
	"QatarLivingAdapter": QatarLivingAdapter,
	"MetaCatalogAdapter": MetaCatalogAdapter,
}


def get_adapter(connector_type: str, config: frappe._dict) -> BaseAdapter:
	defn = REGISTRY.get(connector_type)
	if not defn or not defn.adapter_class:
		raise frappe.ValidationError(f"No syndication adapter for connector type {connector_type}")
	cls = ADAPTER_CLASSES.get(defn.adapter_class)
	if not cls:
		raise frappe.ValidationError(f"Adapter class missing for {connector_type}")
	return cls(config)


def is_syndication_connector(connector_type: str) -> bool:
	defn = REGISTRY.get(connector_type)
	return bool(defn and defn.category == "syndication")