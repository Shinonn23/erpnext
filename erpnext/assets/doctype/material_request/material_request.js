frappe.ui.form.on("Material Request", {
	setup(frm) {
		frm.__last_material_request_type = frm.doc.material_request_type;
		configure_material_request_item_columns(frm);
		const specific_location = () => ({ filters: { is_group: 0 } });
		frm.set_query("target_location", "items", specific_location);
		frm.set_query("customer_location", specific_location);
		frm.set_query("loan_recipient_location", specific_location);
		frm.set_query("recipient_address", () => {
			const customer =
				frm.doc.material_request_type === "Customer Demo"
					? frm.doc.customer
					: frm.doc.loan_recipient_type === "Customer"
					? frm.doc.loan_recipient || frm.doc.customer
					: null;
			const link_doctype = customer ? "Customer" : frm.doc.loan_recipient_type;
			const link_name = customer || frm.doc.loan_recipient;
			if (!link_doctype || !link_name) return { filters: { name: ["=", ""] } };
			return {
				query: "frappe.contacts.doctype.address.address.address_query",
				filters: { link_doctype, link_name },
			};
		});
		set_stock_item_query(frm);
		frm.set_query("asset_item_filter", () => ({
			filters: { is_fixed_asset: 1, disabled: 0 },
		}));
		frm.set_query("asset", "items", (doc, cdt, cdn) => {
			const row = locals[cdt][cdn];
			// Only an Asset Transfer picks Assets; the Stock team picks those of a Demo / Borrow request.
			if (doc.material_request_type !== "Asset Transfer") return { filters: { name: ["=", ""] } };
			return {
				query: "erpnext.assets.doctype.material_request.material_request.asset_query",
				filters: {
					company: doc.company,
					material_request_type: doc.material_request_type,
					location:
						doc.material_request_type === "Asset Transfer" ? doc.asset_source_location : null,
					item_code: row.item_code || doc.asset_item_filter,
				},
			};
		});
		frm.set_query("warehouse", "items", (doc) => ({
			filters: { company: doc.company, is_group: 0 },
		}));
		frm.set_query("contact_person", () => ({
			query: "frappe.contacts.doctype.contact.contact.contact_query",
			filters: { link_doctype: "Customer", link_name: frm.doc.customer },
		}));
		frm.set_query("loan_recipient", () => {
			const filters = {};
			if (frm.doc.loan_recipient_type === "Employee") filters.company = frm.doc.company;
			return { filters };
		});
		frm.set_query("loan_recipient_contact", () => ({
			query: "frappe.contacts.doctype.contact.contact.contact_query",
			filters: {
				link_doctype: frm.doc.loan_recipient_type,
				link_name: frm.doc.loan_recipient,
			},
		}));
	},
	onload(frm) {
		set_stock_item_query(frm);
		configure_material_request_item_columns(frm);
	},
	onload_post_render(frm) {
		set_stock_item_query(frm);
		if (
			frm.is_new() && !frm.doc.responsible_employee &&
			["Customer Demo", "Borrow", "Customer Borrow"].includes(frm.doc.material_request_type)
		) set_responsible_employee(frm);
	},
	material_request_type(frm) {
		const purpose = frm.doc.material_request_type;
		const previous = frm.__last_material_request_type;
		frm.__last_material_request_type = purpose;
		const values = {};
		if (previous && previous !== purpose) {
			values.items = [];
			values.recipient_address = null;
			values.recipient_address_display = null;
		}
		if (purpose !== "Customer Demo") {
			Object.assign(values, {
				customer: null,
				contact_person: null,
				customer_contact_display: null,
				customer_contact_email: null,
				customer_location: null,
				expected_return_date: null,
			});
		}
		if (!["Borrow", "Customer Borrow"].includes(purpose)) {
			Object.assign(values, {
				borrow_item_type: null,
				loan_recipient_type: null,
				loan_recipient: null,
				loan_recipient_location: null,
				loan_recipient_contact: null,
				loan_recipient_contact_display: null,
				loan_recipient_contact_email: null,
			});
		} else if (borrower_type_of(purpose) && frm.doc.loan_recipient_type !== borrower_type_of(purpose)) {
			// the request type names the borrower: Borrow lends to an Employee, Customer Borrow to a Customer
			Object.assign(values, {
				loan_recipient_type: borrower_type_of(purpose),
				loan_recipient: null,
				loan_recipient_contact: null,
			});
		}
		if (purpose !== "Material Transfer") values.set_from_warehouse = null;
		if (purpose !== "Asset Transfer") values.asset_source_location = null;
		if (purpose !== "Asset Transfer") values.asset_transfer_status = null;
		if (purpose !== "Customer Demo" && !["Borrow", "Customer Borrow"].includes(purpose)) {
			values.request_progress_status = null;
			values.request_remarks = null;
		}
		if (purpose !== "Asset Transfer") values.asset_item_filter = null;
		const is_loan = purpose === "Customer Demo" || ["Borrow", "Customer Borrow"].includes(purpose);
		return frm.set_value(values).then(() => {
			if (purpose === "Borrow" && !frm.doc.borrow_item_type) frm.set_value("borrow_item_type", "Stock Item");
			if (is_loan && !frm.doc.responsible_employee) set_responsible_employee(frm);
			sync_borrow_recipient(frm);
			set_stock_item_query(frm);
			configure_material_request_item_columns(frm);
			frm.refresh_fields();
		});
	},
	schedule_date(frm) {
		configure_material_request_item_columns(frm);
	},
	get_assets_from_source_location(frm) {
		let asset_dialog;
		asset_dialog = new frappe.ui.form.MultiSelectDialog({
			doctype: "Asset",
			target: frm,
			size: "large",
			setters: {},
			get_query: () => {
				const filters = {
					company: frm.doc.company,
					material_request_type: frm.doc.material_request_type,
				};
				if (frm.doc.asset_source_location) filters.location = frm.doc.asset_source_location;
				if (frm.doc.asset_item_filter) filters.item_code = frm.doc.asset_item_filter;
				return {
					query: "erpnext.assets.doctype.material_request.material_request.asset_query",
					filters,
				};
			},
			columns: ["name", "asset_serial_number", "asset_name"],
			primary_action_label: __("Add Selected Assets"),
			action: () => {
				const assets = [...asset_dialog.selected_fields]
					.map((name) => asset_dialog.selected_items[name])
					.filter(Boolean);
				if (!assets.length) {
					frappe.msgprint(__("Select at least one Asset."));
					return;
				}

				asset_dialog.dialog.hide();
				const existing_assets = new Set(
					(frm.doc.items || []).map((row) => row.asset).filter(Boolean)
				);
				for (const asset of assets) {
					if (existing_assets.has(asset.name)) continue;
					frm.add_child("items", {
						item_code: asset.item_code,
						asset: asset.name,
						asset_name: asset.asset_name,
						asset_serial_number: asset.asset_serial_number,
						source_location: asset.location,
						target_location:
							frm.doc.material_request_type === "Customer Demo"
								? frm.doc.customer_location
								: null,
						uom: asset.stock_uom,
						stock_uom: asset.stock_uom,
						conversion_factor: 1,
						qty: 1,
						stock_qty: 1,
					});
					existing_assets.add(asset.name);
				}
				frm.refresh_field("items");
			},
		});
	},
	async customer(frm) {
		await frm.set_value({
			recipient_address: null,
			recipient_address_display: null,
			contact_person: null,
			customer_contact_display: null,
			customer_contact_email: null,
		});
		if (!frm.doc.customer) return;
		const customer = frm.doc.customer;
		frappe.call({
			method: "erpnext.assets.doctype.material_request.material_request.get_default_request_address",
			args: { customer },
			callback: (r) => {
				if (r.message && frm.doc.customer === customer) frm.set_value("recipient_address", r.message);
			},
		});
	},
	loan_recipient_type(frm) {
		frm.set_value({
			loan_recipient: null,
			loan_recipient_location: null,
			recipient_address: null,
			recipient_address_display: null,
			loan_recipient_contact: null,
			loan_recipient_contact_display: null,
			loan_recipient_contact_email: null,
			customer: null,
		});
	},
	responsible_employee(frm) {
		sync_borrow_recipient(frm);
	},
	borrow_item_type(frm) {
		set_stock_item_query(frm);
		frm.refresh_fields();
	},
	loan_recipient(frm) {
		if (frm.doc.loan_recipient_type === "Customer" && frm.doc.customer !== frm.doc.loan_recipient) {
			frm.set_value("customer", frm.doc.loan_recipient);
		}
	},
	loan_recipient_contact(frm) {
		if (!frm.doc.loan_recipient_contact) {
			frm.set_value({ loan_recipient_contact_display: null, loan_recipient_contact_email: null });
			return;
		}
		const contact = frm.doc.loan_recipient_contact;
		frappe.call({
			method: "frappe.contacts.doctype.contact.contact.get_contact_details",
			args: { contact },
			callback: (r) => {
				if (!r.message || frm.doc.loan_recipient_contact !== contact) return;
				const details = r.message;
				frm.set_value({
					loan_recipient_contact_display: [
						details.contact_display,
						details.contact_email,
						details.contact_phone || details.contact_mobile,
					]
						.filter(Boolean)
						.join("<br>"),
					loan_recipient_contact_email: details.contact_email,
				});
			},
		});
	},
	recipient_address(frm) {
		if (!frm.doc.recipient_address) {
			frm.set_value("recipient_address_display", null);
			return;
		}
		const address = frm.doc.recipient_address;
		frappe.call({
			method: "frappe.contacts.doctype.address.address.get_address_display",
			args: { address_dict: address },
			callback: (r) => {
				if (frm.doc.recipient_address === address)
					frm.set_value("recipient_address_display", r.message || "");
			},
		});
	},
	contact_person(frm) {
		if (!frm.doc.contact_person) {
			frm.set_value({ customer_contact_display: null, customer_contact_email: null });
			return;
		}
		const contact_person = frm.doc.contact_person;
		frappe.call({
			method: "frappe.contacts.doctype.contact.contact.get_contact_details",
			args: { contact: contact_person },
			callback: (r) => {
				if (!r.message || frm.doc.contact_person !== contact_person) return;
				const details = r.message;
				const display = [
					details.contact_display,
					details.contact_email,
					details.contact_phone || details.contact_mobile,
				]
					.filter(Boolean)
					.join("<br>");
				frm.set_value({
					customer_contact_display: display,
					customer_contact_email: details.contact_email,
				});
			},
		});
	},
	refresh(frm) {
		sync_borrow_recipient(frm);
		set_stock_item_query(frm);
		configure_material_request_item_columns(frm);
		// a Series with a single choice is not asked
		const series = frm.fields_dict.naming_series?.df?.options || "";
		frm.toggle_display("naming_series", series.split("\n").filter(Boolean).length > 1);
		if (frm.doc.docstatus === 0 && frm.doc.workflow_state === "Draft") {
			frm.page.set_indicator(__("Draft"), "orange");
		}
		const request_name = frm.doc.name;
		const is_special_request_type = [
			"Customer Demo",
			"Borrow",
			"Customer Borrow",
			"Asset Transfer",
		].includes(frm.doc.material_request_type);
		const remove_standard_status_actions = () => {
			if (frm.doc.name !== request_name || !is_special_request_type) return;
			frm.remove_custom_button(__("Stop"));
			frm.remove_custom_button(__("Re-open"));
		};
		remove_standard_status_actions();
		if (frm.doc.docstatus !== 1) return;
		const action_refresh_id = (frm.__material_request_action_refresh_id || 0) + 1;
		frm.__material_request_action_refresh_id = action_refresh_id;
		return Promise.resolve(
			frappe.call({
				method: "run_doc_method",
				args: { dt: frm.doc.doctype, dn: request_name, method: "get_post_submit_actions" },
			})
		)
			.then((r) => {
				if (
					frm.doc.name !== request_name ||
					frm.doc.docstatus !== 1 ||
					frm.__material_request_action_refresh_id !== action_refresh_id
				)
					return;
				remove_standard_status_actions();
				const actions = r.message || {};
				// Demo / Borrow preparation is one request-level action, so mixed sets cannot be split here.
				if (actions.asset_movement) {
					frm.add_custom_button(
						__("Asset Movement"),
						() =>
							run_request_method(frm, "make_asset_movement").then((response) =>
								open_generated_doc(response.message)
							),
						__("Create")
					);
				}
			})
			.finally(remove_standard_status_actions);
	},
});

frappe.ui.form.on("Material Request Item", {
	item_code(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.item_code) return;
		const item_code = row.item_code;
		frappe.db
			.get_value("Item", item_code, ["item_code", "is_stock_item", "is_fixed_asset", "stock_uom"])
			.then(({ message }) => {
				if (!message || row.item_code !== item_code) return;
				if (row.asset && row.item_code !== message.item_code) {
					frappe.model.set_value(cdt, cdn, "asset", null);
				}
				const values = {
					item_type: message.is_stock_item
						? "Stock Item"
						: message.is_fixed_asset
						? "Fixed Asset"
						: "",
					uom: message.stock_uom,
				};
				if (row.asset) {
					values.stock_uom = message.stock_uom;
					values.conversion_factor = 1;
					values.stock_qty = row.qty || 1;
				}
				frappe.model.set_value(cdt, cdn, values);
			});
	},
	asset(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (!row.asset) return;
		const asset_name = row.asset;
		const company = frm.doc.company;
		const purpose = frm.doc.material_request_type;
		return frappe
			.call({
				method: "erpnext.assets.doctype.material_request.material_request.get_asset_request_details",
				args: {
					asset_name,
					company,
					material_request_type: purpose,
					item_code: row.item_code || frm.doc.asset_item_filter,
					acquisition_method: row.demo_acquisition_method,
				},
			})
			.then(({ message }) => {
				if (
					!message ||
					row.asset !== asset_name ||
					frm.doc.company !== company ||
					frm.doc.material_request_type !== purpose
				)
					return;
				return frappe.model.set_value(cdt, cdn, {
					asset_name: message.asset_name,
					asset_serial_number: message.asset_serial_number,
					item_code: message.item_code,
					source_location: message.location,
					target_location:
						frm.doc.material_request_type === "Customer Demo"
							? frm.doc.customer_location
							: ["Borrow", "Customer Borrow"].includes(frm.doc.material_request_type)
							? frm.doc.loan_recipient_location
							: row.target_location,
					qty: 1,
					stock_qty: 1,
					item_type: "Fixed Asset",
					uom: message.stock_uom,
					stock_uom: message.stock_uom,
					conversion_factor: 1,
				});
			});
	},
});

function run_request_method(frm, method, args) {
	return frappe.call({
		method: "run_doc_method",
		args: { dt: frm.doc.doctype, dn: frm.doc.name, method, args: JSON.stringify(args || {}) },
		freeze: true,
	});
}

function open_generated_doc(doc) {
	if (!doc) return;
	frappe.model.with_doctype(doc.doctype, () => {
		const new_doc = frappe.model.sync(doc)[0];
		frappe.set_route("Form", new_doc.doctype, new_doc.name);
	});
}

function set_stock_item_query(frm) {
	frm.set_query("item_code", "items", (doc) => ({
		query: "erpnext.controllers.queries.item_query",
		filters:
			// A Demo or Borrow request names any Item (Stock or Fixed Asset); the Stock team decides how it is supplied.
			doc.material_request_type === "Borrow"
				? { ...(doc.borrow_item_type === "Asset" ? { is_fixed_asset: 1 } : { is_stock_item: 1 }),
					disabled: 0, has_variants: 0 }
				: ["Customer Demo", "Customer Borrow"].includes(doc.material_request_type)
				? { disabled: 0, has_variants: 0 }
				: doc.material_request_type === "Asset Transfer"
				? { is_fixed_asset: 1, disabled: 0 }
				: doc.material_request_type === "Purchase"
				? { is_purchase_item: 1, disabled: 0 }
				: { is_stock_item: 1, disabled: 0 },
	}));
}

function configure_material_request_item_columns(frm) {
	const grid = frm.fields_dict.items?.grid;
	if (!grid) return;

	const purpose = frm.doc.material_request_type;
	const is_loan = ["Customer Demo", "Borrow", "Customer Borrow"].includes(purpose);
	const purpose_columns = {
		Purchase: ["qty", "uom", "warehouse"],
		"Material Transfer": ["qty", "uom", "from_warehouse", "warehouse"],
		"Material Issue": ["qty", "uom", "warehouse"],
		"Asset Transfer": ["asset", "source_location", "target_location"],
	};
	const visible_columns = new Set(["item_code", ...(purpose_columns[purpose] || ["qty", "uom"])]);
	const rows = frm.doc.items || [];
	if (is_loan && rows.some((row) => row.demo_acquisition_method)) {
		visible_columns.add("demo_acquisition_method");
		grid.update_docfield_property("demo_acquisition_method", "hidden", 0);
		if (rows.some((row) => row.asset || row.item_type === "Fixed Asset")) {
			visible_columns.add("asset");
			grid.update_docfield_property("asset", "hidden", 0);
		}
	}
	grid.update_docfield_property("demo_acquisition_method", "label", __("Supply"));

	// The header date is copied to every row by ERPNext's standard handler.
	// Keep the row date visible only when each row may need its own value.
	if (!frm.doc.schedule_date && !is_loan) visible_columns.add("schedule_date");

	const managed_columns = [
		"rate",
		"item_code",
		"asset",
		"demo_acquisition_method",
		"source_location",
		"target_location",
		"qty",
		"warehouse",
		"from_warehouse",
		"storage_location",
		"from_storage_location",
		"schedule_date",
		"uom",
	];
	grid.set_column_disp_in_list_view(
		managed_columns.filter((fieldname) => visible_columns.has(fieldname)),
		true,
		true
	);
	grid.set_column_disp_in_list_view(
		managed_columns.filter((fieldname) => !visible_columns.has(fieldname)),
		false
	);
}

// The Responsible Employee of a Demo / Borrow request is the requester's own Employee unless he names another: the
// system fills it, nobody types it (the server does the same when it is left empty).
function set_responsible_employee(frm) {
	if (!frappe.boot.borrowing_request_policy?.default_responsible_employee) return;
	frappe.db
		.get_value(
			"Employee",
			{ user_id: frappe.session.user, status: "Active", company: frm.doc.company },
			"name"
		)
		.then(({ message }) => {
			if (message && message.name && !frm.doc.responsible_employee) {
				frm.set_value("responsible_employee", message.name);
			}
		});
}

// The Employee who borrows is the Responsible Employee (Siwat, 18 Nov 2026): a Borrow's Recipient follows it.
function sync_borrow_recipient(frm) {
	const recipient_field = frappe.boot.borrowing_request_policy?.recipient_fields?.[frm.doc.material_request_type];
	const is_borrow = Boolean(recipient_field);
	frm.set_df_property("loan_recipient_type", "read_only", Boolean(borrower_type_of(frm.doc.material_request_type)));
	if (!recipient_field && ["Borrow", "Customer Borrow"].includes(frm.doc.material_request_type)) {
		frm.set_df_property("loan_recipient", "depends_on", null);
		frm.set_df_property("loan_recipient", "hidden", 0);
	}
	frm.set_df_property("loan_recipient", "read_only", is_borrow ? 1 : 0);
	if (
		is_borrow &&
		frm.doc.docstatus === 0 &&
		frm.doc.loan_recipient_type === "Employee" &&
		frm.doc.loan_recipient !== frm.doc[recipient_field]
	) {
		frm.set_value("loan_recipient", frm.doc[recipient_field] || null);
	}
}

function borrower_type_of(purpose) {
	return frappe.boot.borrowing_request_policy?.borrower_types?.[purpose];
}
