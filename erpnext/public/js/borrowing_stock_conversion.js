// The borrowing selects a source row. The standard conversion form owns Save and the serial picker.
frappe.ui.form.on("Borrowing", {
	async refresh(frm) {
		const { doc } = frm;
		const target = "Stock to Asset Conversion";
		if (
			doc.docstatus !== 1 ||
			doc.loan_type !== "Stock" ||
			doc.borrower_type !== "Employee" ||
			!frappe.model.can_create(target)
		)
			return;

		const api = "erpnext.borrowing.loan_demo_conversion.";
		const { name } = doc;
		const { message: allowed } = await frappe.call({
			method: api + "can_convert",
			args: { name },
		});
		if (!allowed || frm.doc.name !== name) return;
		frm.add_custom_button(
			__(target),
			async () => {
				const { message: options } = await frappe.call({
					method: api + "options",
					args: { name },
				});
				if (frm.doc.name !== name) return;
				const rows = (options || []).filter((row) => row.serial_nos?.length);
				if (!rows.length)
					return frappe.msgprint(__("No unit of this borrowing can be converted now."));
				frappe.prompt(
					[
						{
							fieldname: "loan_item",
							fieldtype: "Select",
							label: __("Borrowing Item"),
							reqd: 1,
							options: rows.map((row) => ({
								value: row.loan_item,
								label: frappe.utils.escape_html(
									`${row.item_code} · ${row.item_name || ""} (${row.available})`
								),
							})),
							default: rows[0].loan_item,
						},
						{
							fieldname: "qty",
							fieldtype: "Int",
							label: __("Quantity"),
							reqd: 1,
							default: 1,
						},
						{
							fieldname: "customer",
							fieldtype: "Link",
							options: "Customer",
							label: __("Customer"),
						},
					],
					(args) => {
						if (frm.doc.name === name)
							frappe.model.open_mapped_doc({
								frm,
								method: api + "make_conversion_doc",
								args,
							});
					},
					__(target),
					__("Continue")
				);
			},
			__("Create"),
			target
		);
	},
});
