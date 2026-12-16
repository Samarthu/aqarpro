// Copyright (c) 2026, samarth.upare@com and contributors
// For license information, please see license.txt

frappe.ui.form.on("CRM Organization", {
	refresh(frm) {
		if (frm.is_new() || !frappe.model.can_read("Aqar Verification")) return;
		frm.add_custom_button(__("Company papers"), async () => {
			const [latest] = await frappe.db.get_list("Aqar Verification", {
				filters: { organization: frm.doc.name, kind: "Organization" },
				order_by: "creation desc",
				limit: 1,
			});
			if (latest) frappe.set_route("Form", "Aqar Verification", latest.name);
			else frappe.msgprint(__("This company has not sent its papers yet."));
		});
	},
});
