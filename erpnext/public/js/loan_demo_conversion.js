// Open the follow-up Asset Borrowing for review before native Save.
frappe.provide("frappe.loan_demo_conversion");
frappe.loan_demo_conversion.API = "erpnext.borrowing.loan_demo_conversion.";

frappe.ui.form.on("Stock to Asset Conversion", {
	async refresh(frm) {
		if (frm.doc.docstatus !== 1 || !frm.doc.borrowing) return;
		const api = frappe.loan_demo_conversion.API;
		const { message: allowed } = await frappe.call({
			method: api + "can_make_asset_loan",
			args: { name: frm.doc.name },
		});
		if (!allowed) return;
		frm.add_custom_button(
			__("Asset Borrowing"),
			async () => {
				const { message: loan } = await frappe.call({
					method: api + "make_asset_loan_doc",
					args: { source_name: frm.doc.name },
				});
				frappe.model.sync(loan);
				frappe.set_route("Form", loan.doctype, loan.name);
			},
			__("Create"),
			"Borrowing"
		);
	},
});
