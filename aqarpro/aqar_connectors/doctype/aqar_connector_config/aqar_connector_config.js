// Copyright (c) 2026, samarth.upare@com and contributors

frappe.ui.form.on("Aqar Connector Config", {
	refresh(frm) {
		if (!frm.is_new()) {
			frm.add_custom_button(__("Test Handshake"), () => {
				frappe.call({
					method: "aqarpro.api.connectors.test_connector_handshake",
					args: { name: frm.doc.name },
					callback(r) {
						if (!r.exc) {
							frappe.show_alert({
								message: __("Handshake queued"),
								indicator: "green",
							});
						}
					},
				});
			});

			frm.add_custom_button(__("View Syndication Log"), () => {
				frappe.set_route("List", "Aqar Syndication Log", {
					organization: frm.doc.organization,
				});
			});

			frappe.call({
				method: "aqarpro.api.connectors.get_connector_detail",
				args: { name: frm.doc.name },
				callback(r) {
					const feeds = r.message && r.message.feed_urls;
					if (feeds && feeds.url) {
						frm.add_custom_button(__("Copy Feed URL"), () => {
							frappe.utils.copy_to_clipboard(feeds.url);
							frappe.show_alert({ message: __("Feed URL copied"), indicator: "green" });
						});
					}
				},
			});
		}

		frm.set_query("organization", () => ({
			filters: {},
		}));
	},

	connector_type(frm) {
		if (frm.doc.organization && frm.doc.connector_type) {
			frappe.call({
				method: "aqarpro.api.connectors.get_connector_catalog",
				args: { organization: frm.doc.organization },
				callback(r) {
					const row = (r.message || []).find(
						(c) => c.connector_type === frm.doc.connector_type,
					);
					if (row && row.setup_steps) {
						const html =
							"<p>" +
							frappe.utils.escape_html(row.help_text || "") +
							"</p><ol>" +
							row.setup_steps.map((s) => "<li>" + frappe.utils.escape_html(s) + "</li>").join("") +
							"</ol>";
						frm.set_value("setup_notes", html);
					}
				},
			});
		}
	},
});