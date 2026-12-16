// Copyright (c) 2026, samarth.upare@com and contributors
// For license information, please see license.txt

const COMPANY_DECISIONS = [
	{ status: "verified", label: __("Approve"), done: __("Approved. The company can publish now."), color: "green", note: __("The papers are correct.") },
	{ status: "info-requested", label: __("Ask for more"), done: __("Sent back. The company sees your note."), color: "orange" },
	{ status: "rejected", label: __("Reject"), done: __("Rejected. The company sees your note."), color: "red" },
];

const REVIEW_STATE = {
	"pending-review": [__("Waiting for your decision. Open each paper, check it, then choose a button above."), "blue"],
	approved: [__("Approved. The company can publish."), "green"],
	"changes-requested": [__("Sent back for more. The company can send its papers again."), "orange"],
	rejected: [__("Rejected. The company can send its papers again, three times at most."), "red"],
};

frappe.ui.form.on("Aqar Verification", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.kind !== "Organization") return;
		const [text, color] = REVIEW_STATE[frm.doc.status] || [];
		if (text) frm.dashboard.set_headline_alert(text, color);

		const staff = ["System Manager", "Aqar Platform Admin"].some((role) => frappe.user.has_role(role));
		if (!staff || frm.doc.status !== "pending-review") return;
		COMPANY_DECISIONS.forEach((decision) => {
			const button = frm.add_custom_button(decision.label, () => decide(frm, decision));
			if (decision.status === "verified") button.removeClass("btn-default").addClass("btn-primary");
		});
	},
});

function decide(frm, decision) {
	frappe.prompt(
		{
			fieldname: "note",
			fieldtype: "Small Text",
			label: __("Note to the company"),
			description: __("The company reads this in its Verification page."),
			default: decision.note,
			reqd: 1,
		},
		({ note }) =>
			frappe
				.call({
					method: "aqarpro.api.admin.decide_verification",
					args: { organization: frm.doc.organization, status: decision.status, note },
					freeze: true,
				})
				.then(() => {
					frappe.show_alert({ message: decision.done, indicator: decision.color });
					frm.reload_doc();
				}),
		`${decision.label}: ${frm.doc.organization}`,
		decision.label
	);
}
