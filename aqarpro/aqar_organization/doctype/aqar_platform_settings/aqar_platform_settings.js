// Copyright (c) 2026, samarth.upare@com and contributors
// For license information, please see license.txt

frappe.ui.form.on("Aqar Platform Settings", {
	refresh(frm) {
		if (!frappe.user.has_role("System Manager")) return;
		frm.add_custom_button(__("Load demo data"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Load AqarPro demo data"),
				fields: [
					{
						fieldtype: "HTML",
						options: `<p class="text-muted">${__(
							"Creates three fictional Doha organizations (Pearl Coast Realty, Lusail Homes Brokerage, Mariam Al-Sulaiti Properties) with users, properties, photos, publishing jobs, leads, viewings and campaigns. Demo users sign in as <b>sara@demo.maxpro.qa</b>, <b>omar@demo.maxpro.qa</b>, <b>aisha@demo.maxpro.qa</b>, <b>karim@demo.maxpro.qa</b>, <b>yousef@demo.maxpro.qa</b> and <b>mariam@demo.maxpro.qa</b>."
						)}</p>`,
					},
					{
						fieldname: "password",
						fieldtype: "Password",
						label: __("Password for the demo users (min. 10 characters)"),
						reqd: 1,
					},
				],
				primary_action_label: __("Create demo data"),
				primary_action({ password }) {
					frappe
						.call({
							method: "aqarpro.demo.load_demo_data",
							args: { password },
							freeze: true,
						})
						.then((r) => {
							d.hide();
							frappe.msgprint(r.message.message);
						});
				},
			});
			d.show();
		});
	},
});
