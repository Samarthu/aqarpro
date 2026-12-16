// Copyright (c) 2026, samarth.upare@com and contributors
// For license information, please see license.txt

frappe.listview_settings["Aqar Verification"] = {
	get_indicator(doc) {
		const [label, color] = {
			"pending-review": [__("Waiting for review"), "blue"],
			approved: [__("Approved"), "green"],
			"changes-requested": [__("Sent back"), "orange"],
			rejected: [__("Rejected"), "red"],
			"verification-pending": [__("Review again"), "gray"],
		}[doc.status] || [doc.status, "gray"];
		return [label, color, `status,=,${doc.status}`];
	},
};
