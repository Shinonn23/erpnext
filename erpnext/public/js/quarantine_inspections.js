// Desk inspection actions open one document; only native Save persists a new inspection.
frappe.provide("erpnext.quarantine_inspections");

erpnext.quarantine_inspections.open = async (frm, child_row_reference) => {
	const api = "erpnext.stock.quarantine.quarantine_inspection.";
	const { doctype, name } = frm.doc;
	const current = () => frm.doc.doctype === doctype && frm.doc.name === name;
	const open_row = async (row_name) => {
		if (!current()) return;
		const { message } = await frappe.call({
			method: api + "make_inspection_doc",
			args: { doctype, name, child_row_reference: row_name },
			freeze: true,
		});
		if (!message || !current()) return;
		await frappe.model.with_doctype(message.doctype);
		if (!current()) return;
		const [doc] = frappe.model.sync(message);
		frappe.set_route("Form", doc.doctype, doc.name);
	};
	if (child_row_reference) return open_row(child_row_reference);
	const { message: rows } = await frappe.call({
		method: api + "inspection_row_choices",
		args: { doctype, name },
	});
	if (!current()) return;
	if (!rows?.length)
		return frappe.msgprint(
			__("No pending receipt rows are assigned to your Quality Inspection team.")
		);
	if (rows.length === 1) return open_row(rows[0].name);
	const dialog = new frappe.ui.Dialog({
		title: __("Select goods to inspect"),
		fields: [
			{
				fieldname: "row_name",
				fieldtype: "Select",
				label: __("Receipt row"),
				reqd: 1,
				options: rows.map((row) => ({
					value: row.name,
					label: frappe.utils.escape_html(`${__("Row")} ${row.idx} · ${row.item_code}`),
				})),
			},
		],
		primary_action_label: __("Open Quality Inspection"),
		async primary_action({ row_name }) {
			await open_row(row_name);
			dialog.hide();
		},
	});
	dialog.show();
};
