// A server-side mapper can return several candidates. Only the one chosen enters Desk's local model.
frappe.provide("erpnext.utils");
erpnext.utils.open_prepared_document = async function (frm, target, method, args, dialog) {
	if (frm.is_new() || frm.is_dirty()) {
		return frappe.msgprint(__("Save your changes before continuing."));
	}
	if (!frappe.model.can_create(target)) return;
	const { name, modified } = frm.doc;
	const current = () =>
		frm.doc.name === name && frm.doc.modified === modified && !frm.is_dirty();
	const { message: candidates } = await frappe.call({
		method,
		args: { ...args, save: 0 },
		freeze: true,
	});
	if (!current()) return;
	if (!candidates?.length) return frappe.msgprint(__("No items are available."));
	const open = async (index) => {
		const doc = candidates[index];
		if (doc?.doctype !== target || (doc.name && !doc.__islocal)) {
			frappe.throw(__("Could not prepare {0}. Reload the source document.", [__(target)]));
		}
		await frappe.model.with_doctype(target);
		if (!current()) return;
		dialog?.hide();
		doc.__islocal = 1;
		doc.__unsaved = 1;
		const [local] = frappe.model.sync(doc);
		return frappe.set_route("Form", target, local.name);
	};
	if (candidates.length === 1) return open(0);
	const options = candidates.map((doc, index) => {
		const label =
			doc.supplier ||
			doc.production_item ||
			doc.item_code ||
			__(doc.material_request_type || "");
		const details =
			doc.batch_no ||
			doc.item_serial_no ||
			doc.bom_no ||
			doc.items?.[0]?.sales_order ||
			doc.items?.[0]?.item_code ||
			"";
		return {
			value: String(index + 1),
			label: frappe.utils.escape_html(
				[String(index + 1), label, details].filter(Boolean).join(" · ")
			),
		};
	});
	frappe.prompt(
		[{ fieldname: "choice", fieldtype: "Select", label: __(target), options, reqd: 1 }],
		({ choice }) => open(Number(choice) - 1),
		__("Choose one document to review"),
		__("Continue")
	);
};
