# Copyright (c) 2026, samarth.upare@com and contributors
# For license information, please see license.txt

"""Where a property can be seen right now, by the same rule as the public website (api/public._snapshots).

`Aqar Property.status` follows the active jobs only: it stays "Published" for a company that is suspended or whose
papers were rejected, and the WhatsApp assistant was told only the draft's lifecycle ("reviewed"), so neither could
answer "is it live?" (meeting 17.12.26, point 9). This module can.
"""

from __future__ import annotations

import frappe

from aqarpro.connectors.catalog import ID_TO_TYPE
from aqarpro.utils.quotas import ACTIVE_JOB_STATUSES


def publication(doc) -> dict:
	"""live: shown on AqarPro now. destinations: each portal's latest job status (queued, in-feed, accepted,
	retry-wait, withdrawn, failed ...). Nothing here says a portal has displayed the listing."""
	jobs = frappe.get_all(
		"Aqar Publishing Job",
		filters={"property": doc.name},
		fields=["destination", "status"],
		order_by="creation desc",
		ignore_permissions=True,
	)
	latest = {}
	for job in jobs:
		latest.setdefault(job.destination, job)
	org = frappe.db.get_value(
		"CRM Organization", doc.organization, ["custom_org_status", "custom_verification_status"], as_dict=True
	) or frappe._dict()
	shown = org.custom_org_status != "suspended" and org.custom_verification_status != "rejected"
	live = shown and frappe.db.exists(
		"Aqar Publishing Job",
		{"property": doc.name, "status": ("in", ACTIVE_JOB_STATUSES), "payload_snapshot": ("is", "set")},
	)
	return {
		"live": bool(live),
		"state": "live" if live else ("withdrawn" if latest else (doc.lifecycle or "draft")),
		"destinations": {ID_TO_TYPE.get(d, d): j.status for d, j in latest.items()},
	}


def live_properties(organization: str) -> set[str]:
	"""Names of the organization's properties the public website shows now."""
	org = frappe.db.get_value(
		"CRM Organization", organization, ["custom_org_status", "custom_verification_status"], as_dict=True
	)
	if not org or org.custom_org_status == "suspended" or org.custom_verification_status == "rejected":
		return set()
	return set(
		frappe.get_all(
			"Aqar Publishing Job",
			filters={"organization": organization, "status": ("in", ACTIVE_JOB_STATUSES), "payload_snapshot": ("is", "set")},
			pluck="property",
			ignore_permissions=True,
		)
	)
