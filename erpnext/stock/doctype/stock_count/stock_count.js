// Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Stock Count", {
	setup(frm) {
		frm.fields_dict.items.grid.on_row_upload = (row, fieldnames, values) => {
			const counted_qty_index = fieldnames.indexOf("counted_qty");
			if (counted_qty_index < 0) return;
			const quantity = String(values[counted_qty_index] ?? "").trim();
			// Blank quantities stay uncounted; an explicit zero is a completed count.
			if (quantity) {
				const parsed = Number(strip_number_groups(quantity));
				if (!Number.isFinite(parsed) || parsed !== row.counted_qty) {
					row.counted_qty = null;
					row.is_counted = 0;
					row.difference_qty = 0;
					frappe.throw(__("Row {0}: Counted Qty must be a valid finite number.", [row.idx]));
				}
				row.is_counted = 1;
			}
			row.difference_qty = row.is_counted ? flt(row.counted_qty) - flt(row.system_qty) : 0;
		};
		frm.set_query("warehouse", () => ({
			filters: {
				company: frm.doc.company,
				is_group: 0,
				disabled: 0,
			},
		}));
		frm.set_query("lost_warehouse", () => {
			const destination = frm.__loss_defaults;
			const uses_lost_location =
				destination?.lost_storage_location && destination.lost_warehouse === frm.doc.warehouse;
			return {
				filters: {
					company: frm.doc.company,
					is_group: 0,
					disabled: 0,
					...(uses_lost_location ? { name: frm.doc.warehouse } : { warehouse_type: "Lost" }),
				},
			};
		});
		frm.set_query("lost_storage_location", () => ({
			filters: {
				warehouse: frm.doc.lost_warehouse,
				disabled: 0,
			},
		}));
		frm.set_query("scan_storage_location", () => ({
			filters: { warehouse: frm.doc.warehouse, disabled: 0 },
		}));
		const scan_location = frm.fields_dict.scan_storage_location;
		scan_location.validate = (value) => {
			value = (value || "").trim();
			if (!value) return "";
			const pending = { value };
			scan_location.pending_location = pending;
			pending.result = frappe
				.xcall("erpnext.stock.doctype.stock_count.stock_count.resolve_storage_location", {
					warehouse: frm.doc.warehouse,
					value,
				})
				.then((location) => (scan_location.pending_location === pending ? location : null))
				.catch(() => null);
			return pending.result;
		};
		frm.set_query("count_template", () => ({
			filters: {
				company: frm.doc.company,
				disabled: 0,
				warehouse: ["in", ["", frm.doc.warehouse || ""]],
			},
		}));
		frm.set_query("item_code", "selected_items", () => ({
			filters: { is_stock_item: 1, disabled: 0 },
		}));
		frm.set_query("storage_location", "items", (doc, cdt, cdn) =>
			erpnext.queries.storage_location(doc.warehouse, locals[cdt][cdn].item_code)
		);
		frappe.call({
			method: "erpnext.stock.doctype.inventory_dimension.inventory_dimension.get_inventory_dimensions",
			callback(r) {
				const options = (r.message || []).map((d) => d.dimension_name).filter(Boolean);
				frm.fields_dict.dimensions.grid.update_docfield_property(
					"inventory_dimension",
					"options",
					options
				);
			},
		});
		frm.set_query("batch_no", "items", (doc, cdt, cdn) => ({
			filters: { item: locals[cdt][cdn].item_code },
		}));
	},

	validate(frm) {
		for (const row of frm.doc.items || []) {
			if (row.count_input_uom || row.count_extra_uom || row.count_input_qty || row.count_extra_qty) {
				frappe.throw(__("Row {0}: apply or clear the quantities entered in Count in UOM before saving.", [row.idx]));
			}
		}
	},

	refresh(frm) {
		frm.__previous_template = frm.doc.count_template;
		const can_edit = frm.has_perm("write");
		const can_count =
			can_edit &&
			frm.doc.status === "In Progress" &&
			!frm.doc.docstatus &&
			(!frm.doc.workflow_state || ["Draft", "Stock Count Draft"].includes(frm.doc.workflow_state));
		frm.trigger("count_type");
		frm.toggle_display("scan_barcode", can_count);
		frm.toggle_display("scan_storage_location", can_count);
		const scan_location = frm.fields_dict.scan_storage_location;
		if (can_count && scan_location.$input) {
			erpnext.stock_count.setup_location_dropdown(scan_location);
		}
		scan_location.$input
			?.off("input.stock_count awesomplete-selectcomplete.stock_count keydown.stock_count")
			.on("input.stock_count", () => {
				// Editing the location invalidates any lookup that started for the previous input.
				scan_location.pending_location = null;
			})
			.on("awesomplete-selectcomplete.stock_count", (event) => {
				const selected = event.originalEvent.text.value;
				if (scan_location.pending_location?.value !== selected) {
					scan_location.pending_location = null;
				}
			})
			.on("keydown.stock_count", (event) => {
				if (event.key !== "Enter" || event.isComposing || scan_location.inside_change_event) return;
				event.preventDefault();
				scan_location.awesomplete.close();
				scan_location.parse_validate_and_set_in_model(scan_location.get_input_value());
			});
		frm.set_df_property("items", "read_only", !can_count);
		// set_df_property redraws only when the stored value changes: after Prepare Count reloads the form the
		// table kept its read-only drawing until the page was reloaded, so the counter could not type counts.
		frm.refresh_field("items");
		frm.set_df_property("dimensions", "read_only", frm.doc.status !== "Draft");
		frm.set_df_property("warehouse", "read_only", frm.doc.status !== "Draft");
		frm.set_df_property("count_type", "read_only", frm.doc.status !== "Draft");
		frm.set_df_property("item_count", "read_only", frm.doc.status !== "Draft");
		// The selection is frozen once the count is prepared; the server refuses a change as well.
		for (const fieldname of ["item_selection", "count_template", "selected_items"]) {
			frm.set_df_property(fieldname, "read_only", frm.doc.status !== "Draft");
		}
		// the system names the Lost Warehouse (the counted warehouse's own, else the company's LOST); nobody picks it
		frm.set_df_property("lost_warehouse", "read_only", 1);
		frm.set_df_property("lost_storage_location", "read_only", frm.doc.status !== "Draft");
		erpnext.stock_count.fill_loss_warehouses?.(frm);
		erpnext.stock_count.show_review_summary?.(frm);
		erpnext.stock_count.guard_first_counter?.(frm);
		erpnext.stock_count.fill_stock_uoms(frm);
		if (can_count) {
			frm.add_custom_button(__("Count in UOM"), () => erpnext.stock_count.count_in_uom(frm));
			frm.add_custom_button(__("Add Found Item"), () => erpnext.stock_count.add_found_item(frm));
		}
		if (frm.doc.use_row_count_times) {
			const grid = frm.fields_dict.items.grid;
			const has_movements = (frm.doc.items || []).some((row) => row.count_movements);
			grid.df.description = [
				can_count ? __("Select rows and use Count → Start Counts. Enter quantities, then select the rows and use Count → Confirm Counts.") : "",
				has_movements ? __("Use Count → Movement Details to see the vouchers for the selected rows, or for all rows if none are selected.") : "",
			].filter(Boolean).join(" ");
			grid.set_grid_description();
			grid.wrapper.find(".grid-description").toggle(Boolean(grid.df.description));
			if (can_count) {
				frm.add_custom_button(__("Start Counts"), () => erpnext.stock_count.record_times(frm, "start"), __("Count"));
				frm.add_custom_button(__("Confirm Counts"), () => erpnext.stock_count.record_times(frm, "confirm"), __("Count"));
			}
			if (has_movements) {
				frm.add_custom_button(__("Movement Details"), () => erpnext.stock_count.show_movements(frm), __("Count"));
			}
		}

		if (can_count && (frm.doc.items || []).some((row) => !row.is_counted)) {
			// explicit, never automatic: the counter says that what was not found is zero
			frm.add_custom_button(__("Set uncounted rows to 0"), () => {
				let changed = 0;
				for (const row of frm.doc.items || []) {
					if (row.is_counted) continue;
					row.counted_qty = 0;
					row.is_counted = 1;
					row.difference_qty = 0 - flt(row.system_qty);
					changed += 1;
				}
				frm.refresh_field("items");
				if (changed) frm.dirty();
				frappe.show_alert({
					message: __("{0} row(s) set to 0. Save to keep them.", [changed]),
					indicator: "green",
				});
			});
		}
		if (can_edit && !frm.doc.docstatus && frm.doc.status === "Draft" && frm.doc.warehouse) {
			frm.add_custom_button(__("Add Storage Locations"), () =>
				erpnext.stock_count.add_storage_locations(frm)
			);
		}
		if (can_edit && !frm.doc.docstatus && frm.doc.status === "Draft" && !frm.is_new()) {
			frm.add_custom_button(__("Prepare Count"), async () => {
				if (frm.is_dirty()) return frappe.msgprint(__("Save your changes before continuing."));
				await frm.call("prepare_count");
				await frm.reload_doc();
				frm.scroll_to_field("items");
				frappe.show_alert({ message: __("Stock snapshot created."), indicator: "green" });
			});
		}

		if (
			can_edit &&
			frappe.model.can_create("Stock Count Template") &&
			!frm.doc.docstatus &&
			frm.doc.status === "Draft" &&
			!frm.is_new() &&
			frm.doc.count_type === "Monthly" &&
			frm.doc.item_selection === "Selected Items" &&
			(frm.doc.selected_items || []).length
		) {
			frm.add_custom_button(__("Save as Template"), () => {
				frappe.prompt(
					{ fieldname: "title", fieldtype: "Data", label: __("Title"), reqd: 1 },
					async ({ title }) => {
						if (frm.is_dirty()) return frappe.msgprint(__("Save your changes before continuing."));
						const r = await frm.call({
							method: "erpnext.stock.doctype.stock_count.stock_count.make_count_template",
							args: { name: frm.doc.name, title },
						});
						frappe.show_alert({
							message: __("Count Template {0} created.", [r.message]),
							indicator: "green",
						});
					},
					__("Save as Count Template")
				);
			});
		}

		if (frm.doc.stock_entry) {
			frm.add_custom_button(__("Lost Stock Entry"), () =>
				frappe.set_route("Form", "Stock Entry", frm.doc.stock_entry)
			);
		}
		// what a count found beyond the system quantity is counted again first
		if (frm.doc.recount_stock_count) {
			frm.add_custom_button(__("Recount"), () =>
				frappe.set_route("Form", "Stock Count", frm.doc.recount_stock_count)
			);
		}
		if (frm.doc.recount_of) {
			frm.add_custom_button(__("First Count"), () =>
				frappe.set_route("Form", "Stock Count", frm.doc.recount_of)
			);
		}
		if (frm.doc.stock_reconciliation) {
			frm.add_custom_button(__("Stock Reconciliation"), () =>
				frappe.set_route("Form", "Stock Reconciliation", frm.doc.stock_reconciliation)
			);
		}
	},

	count_type(frm) {
		const monthly = frm.doc.count_type === "Monthly";
		erpnext.stock_count.fill_loss_warehouses?.(frm);
		frm.toggle_display("item_count", monthly && frm.doc.item_selection !== "Selected Items");
		frm.toggle_display("lost_warehouse", monthly);
		// the Lost Storage Location is rarely used: shown only when the count names one
		frm.toggle_display("lost_storage_location", monthly && !!frm.doc.lost_storage_location);
		// the series has one option and the counter never chooses it
		frm.toggle_display("naming_series", false);
		// the Accounts, Final and CEO steps exist only on an Annual count (company policy fields)
		for (const stage of ["accounts_approved", "final_approved", "ceo_acknowledged"]) {
			for (const suffix of ["by", "on"]) {
				frm.toggle_display(`${stage}_${suffix}`, !monthly && !!frm.doc[`${stage}_${suffix}`]);
			}
		}
	},

	warehouse(frm) {
		erpnext.stock_count.fill_loss_warehouses?.(frm);
		frm.remove_custom_button(__("Add Storage Locations"));
		if (frm.has_perm("write") && !frm.doc.docstatus && frm.doc.status === "Draft" && frm.doc.warehouse) {
			frm.add_custom_button(__("Add Storage Locations"), () =>
				erpnext.stock_count.add_storage_locations(frm)
			);
		}
	},

	company(frm) {
		erpnext.stock_count.fill_loss_warehouses?.(frm);
	},

	item_selection(frm) {
		frm.trigger("count_type");
	},

	count_template(frm) {
		if (frm.__reverting_template) return;
		if (frm.doc.status !== "Draft" || frm.doc.docstatus || !frm.doc.count_template) {
			frm.__previous_template = frm.doc.count_template;
			return;
		}
		const previous = frm.__previous_template || "";
		const fill = () => {
			frm.__previous_template = frm.doc.count_template;
			frm.clear_table("selected_items");
			frappe.db.get_doc("Stock Count Template", frm.doc.count_template).then((template) => {
				for (const row of template.items || []) {
					frm.add_child("selected_items", { item_code: row.item_code, item_name: row.item_name });
				}
				frm.refresh_field("selected_items");
			});
		};
		const keep_previous = () => {
			frm.__reverting_template = true;
			frm.set_value("count_template", previous).then(() => {
				frm.__reverting_template = false;
			});
		};
		if ((frm.doc.selected_items || []).length) {
			frappe.confirm(
				__("Replace the items already chosen with the items of this template?"),
				fill,
				keep_previous
			);
		} else {
			fill();
		}
	},

	scan_storage_location(frm) {
		if (frm.doc.scan_storage_location) {
			erpnext.stock_count.set_location_prompt(frm, false);
		}
	},

	async scan_barcode(frm) {
		const value = (frm.doc.scan_barcode || "").trim();
		if (!value) return;
		const scan_location = frm.fields_dict.scan_storage_location;
		const typed_location = (scan_location.get_input_value() || "").trim();
		const is_resolving = scan_location.inside_change_event;
		const pending = is_resolving ? scan_location.pending_location : null;
		let location = frm.doc.scan_storage_location;
		const expected_location = is_resolving ? pending?.value : location || "";
		frm.set_value("scan_barcode", "");
		const input_matches = typed_location === expected_location;
		if (input_matches && pending) {
			location = await pending.result;
		}
		if (!input_matches || (pending && scan_location.pending_location !== pending)) {
			frappe.msgprint(__("Select a Scan Storage Location or press Enter to confirm the location code."));
			return;
		}
		if (pending && !location) return;
		return frappe
			.call({
				method: "erpnext.stock.utils.scan_barcode",
				args: { search_value: value, ctx: { company: frm.doc.company } },
			})
			.then((r) => {
				erpnext.stock_count.set_location_prompt(frm, false);
				const scanned = r.message;
				if (!scanned || !scanned.item_code) {
					// say which scan failed and where, and stay long enough to be read
					frappe.show_alert(
						{
							message: location
								? __("Code {0} was not found at {1}.", [value, location])
								: __("Code {0} was not found.", [value]),
							indicator: "red",
						},
						20
					);
					return;
				}

				const rows = frm.doc.items || [];
				const matches = rows.filter(
					(d) =>
						d.item_code === scanned.item_code &&
						(scanned.serial_no
							? d.serial_no === scanned.serial_no &&
							  (!frm.doc.use_row_count_times || !location || d.storage_location === location)
							: !d.serial_no &&
							  (!scanned.batch_no || d.batch_no === scanned.batch_no) &&
							  (!location || d.storage_location === location))
				);
				if (matches.length > 1) {
					if (
						!scanned.serial_no &&
						!location &&
						new Set(matches.map((row) => row.storage_location || "")).size > 1
					) {
						erpnext.stock_count.set_location_prompt(frm, true);
						scan_location.$input?.trigger("focus");
						return;
					}
					frappe.msgprint(
						__(
							"Multiple count rows match this scan. Select a Scan Storage Location and scan the Batch No if needed, or enter the count in the matching row."
						)
					);
					return;
				}
				const row = matches[0];

				if (!row) {
					erpnext.stock_count.add_found_item(frm, {
						item_code: scanned.item_code,
						batch_no: scanned.batch_no,
						serial_no: scanned.serial_no,
						storage_location: location,
					});
					return;
				}

				if (scanned.serial_no) {
					if (flt(row.counted_qty)) {
						frappe.show_alert({
							message: __("Serial No {0} was already counted.", [scanned.serial_no]),
							indicator: "orange",
						});
						return;
					}
					frappe.model.set_value(row.doctype, row.name, "counted_qty", 1);
				} else {
					frappe.model.set_value(row.doctype, row.name, "counted_qty", flt(row.counted_qty) + 1);
				}
				frappe.model.set_value(row.doctype, row.name, "is_counted", 1);
				frm.refresh_field("items");
			});
	},
});

frappe.ui.form.on("Stock Count Dimension", {
	inventory_dimension(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		row.reference_document = "";
		row.dimension_value = "";
		if (!row.inventory_dimension) {
			frm.refresh_field("dimensions");
			return;
		}
		if (row.inventory_dimension === "Storage Location") {
			frappe.model.set_value(cdt, cdn, "reference_document", "Storage Location");
			return;
		}
		frappe.db.get_value("Inventory Dimension", row.inventory_dimension, "reference_document", (r) => {
			frappe.model.set_value(cdt, cdn, "reference_document", r.reference_document);
		});
	},
});

frappe.ui.form.on("Stock Count Item", {
	async form_render(frm, cdt, cdn) {
		const grid = frm.fields_dict.items.grid;
		const grid_row = grid.get_row(cdn);
		if (!grid_row?.grid_form || !grid_row.grid_form.fields_dict.count_uom_section) return;
		const editable = !frm.doc.docstatus && frm.doc.status === "In Progress" && !grid.df.read_only;
		grid_row.toggle_display("count_uom_section", editable);
		if (!editable) return;

		const row = locals[cdt][cdn];
		if (!row.item_code) return;
		grid_row.count_units = await erpnext.stock_count.get_count_units(row.item_code);
		if (!grid_row.count_units) return;
		const options = ["", ...grid_row.count_units.uoms.map((unit) => unit.uom)];
		// The server ignores these inputs. Only the total is saved as the stock count.
		for (const name of ["count_input_qty", "count_input_uom", "count_extra_qty", "count_extra_uom"]) {
			const field = grid_row.grid_form.fields_dict[name];
			field.df = { ...field.df, is_virtual: 0 };
			field.refresh();
		}
		grid_row.set_field_property("count_input_uom", "options", options);
		grid_row.set_field_property("count_extra_uom", "options", options);
	},

	async apply_row_count_uom(frm, cdt, cdn) {
		const grid = frm.fields_dict.items.grid;
		const units = grid.get_row(cdn)?.count_units;
		if (!units || frm.doc.docstatus || frm.doc.status !== "In Progress" || grid.df.read_only) return;
		const row = locals[cdt][cdn];
		const entries = [{ qty: row.count_input_qty, uom: row.count_input_uom }];
		if (row.count_extra_uom || row.count_extra_qty) {
			entries.push({ qty: row.count_extra_qty, uom: row.count_extra_uom });
		}
		if (!(await erpnext.stock_count.apply_count_units(row, units, entries))) return;
		await frappe.model.set_value(cdt, cdn, {
			count_input_qty: null,
			count_input_uom: "",
			count_extra_qty: null,
			count_extra_uom: "",
		});
	},

	counted_qty(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		frappe.model.set_value(cdt, cdn, "is_counted", 1);
		frappe.model.set_value(cdt, cdn, "difference_qty", flt(row.counted_qty) - flt(row.system_qty));
	},

	is_counted(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.is_counted) {
			frappe.model.set_value(cdt, cdn, "difference_qty", flt(row.counted_qty) - flt(row.system_qty));
		}
	},

	item_code(frm, cdt, cdn) {
		const row = locals[cdt][cdn];
		if (row.item_code && !row.system_qty) {
			frappe.db.get_value("Item", row.item_code, "item_name", (r) => {
				frappe.model.set_value(cdt, cdn, "item_name", r.item_name);
			});
		}
	},
});

// Count a whole zone or a range of locations at once: fills the Inventory Dimensions table with one Storage Location
// row each (Connect Diagnostics, 5 Nov 2026).
frappe.provide("erpnext.stock_count");
erpnext.stock_count.record_times = async (frm, action) => {
	const selected = frm.fields_dict.items.grid.get_selected_children();
	if (!selected.length) return frappe.msgprint(__("Select the rows in Items first."));
	const indices = selected.map((row) => row.idx);
	const record = async () => {
		if (frm.is_dirty()) return frappe.msgprint(__("Save your changes before continuing."));
		const { message: moved } = await frappe.call({
			method: "erpnext.stock.doctype.stock_count.stock_count.record_count_times",
			args: {
				name: frm.doc.name,
				modified: frm.doc.modified,
				row_names: frm.doc.items.filter((row) => indices.includes(row.idx)).map((row) => row.name),
				action,
			},
			freeze: true,
		});
		await frm.reload_doc();
		frm.scroll_to_field("items");
		if (moved.length) {
			frappe.msgprint(__(
				"Stock moved during the count for rows {0}. Use Count → Movement Details to review the vouchers. Recount if you are unsure whether the movement was included in the physical count.",
				[moved.join(", ")]
			));
		} else {
			frappe.show_alert({
				message: action === "start" ? __("Count started.") : __("Count confirmed."),
				indicator: "green",
			});
		}
	};
	if (action === "start" && selected.some((row) => row.count_started_at)) {
		frappe.confirm(__("Start again for the selected rows? This clears their previous confirmation and movement details."), record);
		return;
	}
	await record();
};

erpnext.stock_count.show_movements = (frm) => {
	const selected = frm.fields_dict.items.grid.get_selected_children();
	const rows = selected.length ? selected : frm.doc.items;
	const data = rows.flatMap((row) =>
		JSON.parse(row.count_movements || "[]").map((entry) => ({
			...entry,
			signed_qty: (entry.qty > 0 ? "+" : "") + format_number(entry.qty),
			count_row: row.idx,
			item_code: row.item_code,
			storage_location: row.storage_location,
			batch_no: row.batch_no,
			serial_no: row.serial_no,
			stock_uom: row.stock_uom,
		}))
	);
	if (!data.length) return frappe.msgprint(__("No stock movements during the selected counts."));

	const mobile = frappe.is_mobile();
	const dialog = new frappe.ui.Dialog({
		title: __("Movement Details"),
		size: "extra-large",
		fields: [{
			fieldname: "movements",
			fieldtype: "Table",
			description: mobile ? __("Expand a row for its posting time, voucher type, and item details.") : "",
			data,
			read_only: 1,
			cannot_add_rows: true,
			cannot_delete_rows: true,
			fields: [
				{ fieldname: "voucher_no", label: __("Voucher"), fieldtype: "Dynamic Link", options: "voucher_type", in_list_view: 1, columns: 3 },
				{ fieldname: "signed_qty", label: __("Qty Change"), fieldtype: "Data", in_list_view: 1, columns: 2 },
				{ fieldname: "count_row", label: __("Count Row"), fieldtype: "Int", in_list_view: !mobile, columns: 1 },
				{ fieldname: "posting_datetime", label: __("Posting Time"), fieldtype: "Datetime", in_list_view: !mobile, columns: 3 },
				{ fieldname: "voucher_type", label: __("Voucher Type"), fieldtype: "Data", in_list_view: !mobile, columns: 3 },
				{ fieldname: "item_code", label: __("Item Code"), fieldtype: "Link", options: "Item" },
				{ fieldname: "storage_location", label: __("Storage Location"), fieldtype: "Data", depends_on: "storage_location" },
				{ fieldname: "batch_no", label: __("Batch No"), fieldtype: "Data", depends_on: "batch_no" },
				{ fieldname: "serial_no", label: __("Serial No"), fieldtype: "Data", depends_on: "serial_no" },
				{ fieldname: "stock_uom", label: __("Stock UOM"), fieldtype: "Data" },
			].map((field) => ({ ...field, read_only: 1 })),
		}],
	});
	// The grid handles clicks on read-only rows before a link can navigate.
	dialog.$wrapper[0].addEventListener("click", (event) => {
		const link = event.target.closest("a[data-doctype][data-name]");
		if (!link) return;
		event.stopPropagation();
		if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
		event.preventDefault();
		dialog.hide();
		frappe.set_route("Form", link.dataset.doctype, link.dataset.name);
	}, { capture: true });
	dialog.show();
	dialog.fields_dict.movements.grid.toggle_checkboxes(false);
};

erpnext.stock_count.setup_location_dropdown = (field) => {
	const container = $(field.input_area);
	if (container.find(".stock-count-location-dropdown").length) return;

	container.addClass("d-flex align-items-stretch");
	field.$input.closest(".link-field").addClass("flex-grow-1");
	const button = $(`<button type="button" class="btn btn-default ml-2 flex-shrink-0 stock-count-location-dropdown"
		aria-expanded="false">${frappe.utils.icon("chevron-down", "sm")}</button>`)
		.attr({ "aria-label": __("Show storage locations"), title: __("Show storage locations") })
		.appendTo(container);
	field.$wrapper.find(".help-box").attr("aria-live", "polite");
	field.$input.on("awesomplete-open.stock_count awesomplete-close.stock_count", (event) => {
		button.attr("aria-expanded", event.type === "awesomplete-open");
	});
	button.on("mousedown", (event) => event.preventDefault()).on("click", () => {
		if (field.awesomplete.opened) {
			field.awesomplete.close();
			return;
		}
		const search_on_focus = !field.$input.is(":focus") && !field.get_input_value();
		field.$input.trigger("focus");
		if (!search_on_focus) field.on_input({ target: { value: "" } });
	});
};

erpnext.stock_count.set_location_prompt = (frm, required) => {
	const field = frm.fields_dict.scan_storage_location;
	if (!required && !field.scan_location_required) return;
	field.scan_location_required = required;
	field.$wrapper?.find(".control-label").toggleClass("reqd", required);
	field.$input?.attr("aria-required", required);
	field.set_new_description(
		required
			? __("Multiple count rows match this scan. Choose a storage location, then scan again.")
			: __(field.df.description)
	);
};

erpnext.stock_count.add_found_item = (frm, defaults = {}) => {
	const timed = frm.doc.use_row_count_times;
	const dialog = new frappe.ui.Dialog({
		title: __("Add Found Item"),
		fields: [
			{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item", reqd: 1,
				default: defaults.item_code, get_query: () => ({ filters: { is_stock_item: 1, disabled: 0 } }) },
			{ fieldname: "batch_no", label: __("Batch No"), fieldtype: "Data", default: defaults.batch_no },
			{ fieldname: "serial_no", label: __("Serial No"), fieldtype: "Data", default: defaults.serial_no },
			{ fieldname: "storage_location", label: __("Storage Location"), fieldtype: "Link", options: "Storage Location",
				default: defaults.storage_location, get_query: () => ({ filters: { warehouse: frm.doc.warehouse, disabled: 0 } }) },
			{ fieldname: "counted_qty", label: __("Counted Qty"), fieldtype: "Float", reqd: !timed,
				default: !timed || defaults.item_code ? 1 : undefined },
		],
		primary_action_label: __("Add"),
		async primary_action(values) {
			const item = (await frappe.db.get_value("Item", values.item_code, ["item_name", "is_stock_item", "disabled", "has_batch_no", "has_serial_no"])).message;
			if (!item || !item.is_stock_item || item.disabled) return frappe.msgprint(__("Choose an active stock item."));
			values.batch_no = (values.batch_no || "").trim();
			values.serial_no = (values.serial_no || "").trim();
			if (item.has_batch_no && !values.batch_no) return frappe.msgprint(__("Batch No is required for this item."));
			if (item.has_serial_no && !values.serial_no) return frappe.msgprint(__("Serial No is required for this item."));
			const counted = !timed || flt(values.counted_qty) !== 0;
			if (counted && (flt(values.counted_qty) <= 0 || (values.serial_no && flt(values.counted_qty) !== 1))) {
				return frappe.msgprint(__("Enter a positive quantity; a serial number must have quantity 1."));
			}
			const duplicate = (frm.doc.items || []).some((row) =>
				(!timed && values.serial_no && row.serial_no === values.serial_no) ||
				(row.item_code === values.item_code && (row.batch_no || "") === values.batch_no &&
					(row.serial_no || "") === values.serial_no && (row.storage_location || "") === (values.storage_location || ""))
			);
			if (duplicate) return frappe.msgprint(__("This item, batch, serial number and location is already in the count. Use the existing row."));
			frm.add_child("items", { ...values, item_name: item.item_name, system_qty: 0,
				is_counted: counted ? 1 : 0, difference_qty: timed ? 0 : flt(values.counted_qty) });
			frm.refresh_field("items");
			frm.dirty();
			dialog.hide();
		},
	});
	dialog.show();
};

erpnext.stock_count.add_storage_locations = async (frm) => {
	const method = "erpnext.stock.doctype.stock_count.stock_count.";
	const zones =
		(
			await frappe.call({
				method: method + "get_storage_location_zones",
				args: { warehouse: frm.doc.warehouse },
			})
		).message || [];
	const location_query = () => ({ filters: { warehouse: frm.doc.warehouse, disabled: 0 } });
	const dialog = new frappe.ui.Dialog({
		title: __("Add Storage Locations"),
		fields: [
			{
				fieldname: "by",
				fieldtype: "Select",
				label: __("Choose by"),
				options: [
					{ value: "zone", label: __("Zone") },
					{ value: "range", label: __("Range of locations") },
				],
				default: "zone",
				reqd: 1,
			},
			{
				fieldname: "zone",
				fieldtype: "Select",
				label: __("Zone"),
				options: ["", ...zones],
				depends_on: "eval:doc.by === 'zone'",
			},
			{
				fieldname: "from_location",
				fieldtype: "Link",
				options: "Storage Location",
				label: __("From Location"),
				get_query: location_query,
				depends_on: "eval:doc.by === 'range'",
			},
			{
				fieldname: "to_location",
				fieldtype: "Link",
				options: "Storage Location",
				label: __("To Location"),
				get_query: location_query,
				depends_on: "eval:doc.by === 'range'",
			},
		],
		primary_action_label: __("Add"),
		async primary_action(values) {
			const args = { warehouse: frm.doc.warehouse };
			if (values.by === "zone") {
				if (!values.zone) return frappe.msgprint(__("Choose a Zone."));
				args.zone = values.zone;
			} else {
				if (!values.from_location || !values.to_location) {
					return frappe.msgprint(__("Choose the first and last location of the range."));
				}
				args.from_location = values.from_location;
				args.to_location = values.to_location;
			}
			const locations =
				(await frappe.call({ method: method + "get_count_storage_locations", args, freeze: true }))
					.message || [];
			const present = new Set(
				(frm.doc.dimensions || [])
					.filter((row) => row.inventory_dimension === "Storage Location")
					.map((row) => row.dimension_value)
			);
			let added = 0;
			for (const location of locations) {
				if (present.has(location)) continue;
				const row = frm.add_child("dimensions");
				row.inventory_dimension = "Storage Location";
				row.reference_document = "Storage Location";
				row.dimension_value = location;
				added += 1;
			}
			frm.refresh_field("dimensions");
			if (added) frm.dirty();
			dialog.hide();
			frappe.show_alert({
				message: __("{0} Storage Location(s) added", [added]),
				indicator: added ? "green" : "orange",
			});
		},
	});
	dialog.show();
};

// A Monthly count moves what it did not find to the company's LOST warehouse.
erpnext.stock_count.fill_loss_warehouses = async (frm) => {
	// a saved count keeps what it holds (the server fills a blank on save); opening it never marks it unsaved
	if (
		!frm.is_new() ||
		frm.doc.docstatus ||
		frm.doc.status !== "Draft" ||
		frm.doc.count_type !== "Monthly" ||
		!frm.doc.company
	)
		return;
	const key = `${frm.doc.company}|${frm.doc.warehouse || ""}`;
	if (frm.__loss_warehouses_for === key) return;
	frm.__loss_warehouses_for = key;
	const r = await frappe.call({
		method: "erpnext.stock.doctype.stock_count.stock_count.get_loss_warehouses",
		args: { company: frm.doc.company, warehouse: frm.doc.warehouse || null },
	});
	const found = r?.message || {};
	const before = frm.__loss_defaults || {};
	frm.__loss_defaults = {
		lost_warehouse: found.lost,
		lost_storage_location: found.lost_storage_location,
	};
	for (const [fieldname, value] of [
		["lost_warehouse", found.lost],
		["lost_storage_location", found.lost_storage_location],
	]) {
		// An empty field or a previous default follows the selected Warehouse; a value the user changed stays.
		if (
			value &&
			(!frm.doc[fieldname] ||
				frm.doc[fieldname] === frm.doc.warehouse ||
				frm.doc[fieldname] === before[fieldname])
		)
			await frm.set_value(fieldname, value);
	}
};

// The approver of a counted result sees how far it differs before approving: rows short and over, and the units
// (money is never shown here), on the Review tab, which opens first for the approver's states.
erpnext.stock_count.variance_summary = (rows) => {
	let short = 0;
	let over = 0;
	let short_qty = 0;
	let over_qty = 0;
	for (const row of rows || []) {
		if (!row.is_counted) continue;
		const difference = flt(row.counted_qty) - flt(row.system_qty);
		if (difference < 0) {
			short += 1;
			short_qty += -difference;
		} else if (difference > 0) {
			over += 1;
			over_qty += difference;
		}
	}
	return { short, over, short_qty, over_qty };
};

erpnext.stock_count.show_review_summary = (frm) => {
	const state = frm.doc.workflow_state || "";
	const waiting = !frm.doc.docstatus && frm.doc.status === "In Progress" && /Pending|^Waiting for /.test(state);
	if (!waiting) return;
	const v = erpnext.stock_count.variance_summary(frm.doc.items);
	const moved = (frm.doc.items || []).filter((row) => row.count_movements).map((row) => row.idx);
	const summary = __("{0} row(s) short ({1} units), {2} row(s) over ({3} units) against the system quantity.", [
		v.short,
		v.short_qty,
		v.over,
		v.over_qty,
	]);
	frm.set_intro?.(
		moved.length ? summary + " " + __("Stock moved during the count for rows {0}. See the vouchers under Count → Movement Details.", [moved.join(", ")]) : summary,
		v.short || v.over || moved.length ? "orange" : "green"
	);
	if (!frm.__review_tab_opened) {
		frm.__review_tab_opened = true;
		frm.layout?.tabs?.find((tab) => tab.df.fieldname === "review_tab")?.set_active();
	}
};

// A recount is done by another person (the server refuses the first counter at the counted stamp): the first counter
// sees it at once instead of losing the work on Save.
erpnext.stock_count.guard_first_counter = async (frm) => {
	if (!frm.doc.recount_of || frm.doc.docstatus || frm.doc.status === "Completed") return;
	// Administrator does everything (Siwat, 6 Nov 2026): he may count a recount of his own count.
	if (frappe.session.user === "Administrator") return;
	const r = await frappe.db.get_value("Stock Count", frm.doc.recount_of, "counted_by");
	if (r?.message?.counted_by !== frappe.session.user) return;
	frm.set_df_property("items", "read_only", 1);
	frm.remove_custom_button?.(__("Prepare Count"));
	frm.remove_custom_button?.(__("Add Found Item"));
	frm.remove_custom_button?.(__("Count in UOM"));
	frm.remove_custom_button?.(__("Start Counts"), __("Count"));
	frm.remove_custom_button?.(__("Confirm Counts"), __("Count"));
	frm.set_intro?.(__("You counted the first count; another person must do this recount."), "red");
};


// Each entry is a physical quantity; the saved count always uses the item's stock unit.
erpnext.stock_count.count_in_uom = (frm) => {
	const rows = frm.doc.items || [];
	if (!rows.length) return;
	const dialog = new frappe.ui.Dialog({
		title: __("Count in UOM"),
		fields: [
			{ fieldname: "row", label: __("Count Row"), fieldtype: "Select", reqd: 1,
				options: ["", ...rows.map((row) => `${row.idx}: ${row.item_code} — ${row.batch_no || ""} — ${row.storage_location || ""}`)],
				onchange: async () => {
					const row = rows.find((row) => dialog.get_value("row").startsWith(`${row.idx}: `));
					if (!row) return;
					dialog.count_units = null;
					const data = await erpnext.stock_count.get_count_units(row.item_code);
					if (!dialog.get_value("row").startsWith(`${row.idx}: `)) return;
					dialog.count_units = { ...data, row: dialog.get_value("row") };
					dialog.set_df_property("uom", "options", data.uoms.map((unit) => unit.uom));
					dialog.set_value("uom", data.stock_uom);
					dialog.set_value("stock_uom", data.stock_uom);
				} },
			{ fieldname: "qty", label: __("Quantity in Selected UOM"), fieldtype: "Float", reqd: 1 },
			{ fieldname: "uom", label: __("Count UOM"), fieldtype: "Select", reqd: 1 },
			{ fieldname: "stock_uom", label: __("Stock UOM"), fieldtype: "Data", read_only: 1 },
			{ fieldname: "add", label: __("Add to Existing Count"), fieldtype: "Check",
				description: __("For mixed units, set the first quantity, then add the remaining quantities in their units.") },
		],
		primary_action_label: __("Apply Count"),
		async primary_action(values) {
			const row = rows.find((row) => values.row.startsWith(`${row.idx}: `));
			if (dialog.count_units?.row !== values.row) return;
			if (!row || !(await erpnext.stock_count.apply_count_units(row, dialog.count_units, [values], values.add))) return;
			frm.refresh_field("items");
			dialog.hide();
		},
	});
	dialog.show();
};

erpnext.stock_count.get_count_units = async (item_code) => {
	return (await frappe.call({
		method: "erpnext.stock.doctype.stock_count.stock_count.get_count_uoms",
		args: { item_code },
	})).message;
};

erpnext.stock_count.apply_count_units = async (row, units, entries, add = false) => {
	let total = add ? flt(row.counted_qty) : 0;
	for (const { qty, uom } of entries) {
		const unit = units.uoms.find((unit) => unit.uom === uom);
		if (!unit || !Number.isFinite(qty) || qty < 0) {
			frappe.msgprint(__("Enter a non-negative quantity and choose a unit for each count."));
			return false;
		}
		total += flt(qty * unit.factor);
	}
	if (!Number.isFinite(total) || (units.whole_stock && !Number.isInteger(total))) {
		frappe.msgprint(__("The converted count must be a whole number in the Stock UOM."));
		return false;
	}
	if (row.serial_no && total !== 0 && total !== 1) {
		frappe.msgprint(__("A serial number must be counted as 0 or 1."));
		return false;
	}
	await frappe.model.set_value(row.doctype, row.name, "counted_qty", total);
	await frappe.model.set_value(row.doctype, row.name, "stock_uom", units.stock_uom);
	await frappe.model.set_value(row.doctype, row.name, "is_counted", 1);
	return true;
};

// Existing counts predate the displayed unit field; load it without changing their quantities.
erpnext.stock_count.fill_stock_uoms = async (frm) => {
	const items = [...new Set((frm.doc.items || []).filter((row) => !row.stock_uom).map((row) => row.item_code))];
	for (const item_code of items) {
		const item = (await frappe.db.get_value("Item", item_code, "stock_uom")).message;
		if (!item?.stock_uom) continue;
		for (const row of frm.doc.items || []) {
			if (row.item_code === item_code && !row.stock_uom) row.stock_uom = item.stock_uom;
		}
	}
	if (items.length) frm.refresh_field("items");
};
