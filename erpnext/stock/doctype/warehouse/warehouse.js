// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.ui.form.on("Warehouse", {
	setup: function (frm) {
		frm.set_query("borrowing_responsible_employee", () => ({
			filters: { company: frm.doc.company, status: "Active" },
		}));
		frm.set_query("default_storage_location", () => ({
			filters: {
				warehouse: frm.doc.name,
				disabled: 0,
				location_type: ["not in", ["Quality Inspection", "Damage", "Lost"]],
			},
		}));
		frm.set_query("default_in_transit_warehouse", function (doc) {
			return {
				filters: {
					warehouse_type: "Transit",
					is_group: 0,
					company: doc.company,
				},
			};
		});

		frm.set_query("parent_warehouse", function (doc) {
			return {
				filters: {
					is_group: 1,
					company: doc.company,
				},
			};
		});

		frm.set_query("account", function (doc) {
			return {
				filters: {
					is_group: 0,
					account_type: "Stock",
					company: doc.company,
				},
			};
		});
		set_warehouse_type_options(frm);
	},

	warehouse_type: function (frm) {
		show_warehouse_type_summary(frm);
	},

	company: function (frm) {
		if (frm.doc.account) {
			frm.set_value("account", "");
		}
		set_warehouse_type_options(frm);
	},

	disabled: function (frm) {
		set_warehouse_type_options(frm);
	},

	refresh: function (frm) {
		frm.toggle_display("warehouse_name", frm.doc.__islocal);
		frm.toggle_display(["address_html", "contact_html"], !frm.doc.__islocal);

		if (!frm.is_new()) {
			frappe.contacts.render_address_and_contact(frm);

			if (frm.has_perm("write")) {
				let enable_toggle = frm.doc.disabled ? "Enable" : "Disable";
				frm.add_custom_button(__(enable_toggle), () => {
					frm.set_value("disabled", 1 - frm.doc.disabled);
					frm.save();
				});

				frm.add_custom_button(
					frm.doc.is_group
						? __("Convert to Ledger", null, "Warehouse")
						: __("Convert to Group", null, "Warehouse"),
					function () {
						convert_to_group_or_ledger(frm);
					}
				);
			}

			if ("Stock Balance" in frappe.boot.allowed_reports) {
				frm.add_custom_button(
					__("Stock Balance"),
					function () {
						frappe.set_route("query-report", "Stock Balance", {
							warehouse: frm.doc.name,
							company: frm.doc.company,
						});
					},
					__("View")
				);
			}
		} else {
			frappe.contacts.clear_address_and_contact(frm);
		}

		if (
			!frm.doc.is_group &&
			frm.doc.__onload?.account &&
			"General Ledger" in frappe.boot.allowed_reports
		) {
			frm.add_custom_button(
				__("General Ledger", null, "Warehouse"),
				function () {
					frappe.route_options = {
						account: frm.doc.__onload.account,
						company: frm.doc.company,
					};
					frappe.set_route("query-report", "General Ledger");
				},
				__("View")
			);
		}

		frm.toggle_enable(["is_group", "company"], false);
		set_warehouse_type_options(frm);
		show_warehouse_type_summary(frm);

		if (frm.doc.customer) {
			frm.set_df_property("customer", "read_only", frm.doc.__onload.stock_exists);
		}
	},
});

function set_warehouse_type_options(frm) {
	const request = (frm.__warehouse_type_options_request || 0) + 1;
	frm.__warehouse_type_options_request = request;
	const company = frm.doc.company || null;
	const warehouse = frm.is_new() ? null : frm.doc.name;
	const selected = frm.doc.warehouse_type;
	// Hide unverified legacy choices before the request; preserve the current value while options load.
	frm.set_df_property(
		"warehouse_type",
		"options",
		["", ...(selected ? [selected] : [])].join("\n")
	);
	frm.refresh_field("warehouse_type");
	frappe.call({
		method: "erpnext.stock.doctype.warehouse.warehouse.warehouse_type_options",
		args: { company, warehouse },
		callback: (r) => {
			if (
				request !== frm.__warehouse_type_options_request ||
				company !== (frm.doc.company || null) ||
				warehouse !== (frm.is_new() ? null : frm.doc.name)
			)
				return;
			const choices = [...(r?.message || [])];
			const current = frm.doc.warehouse_type;
			// Keep an in-progress choice visible if company or disabled state changed during the request.
			if (current && !choices.includes(current)) choices.push(current);
			frm.set_df_property("warehouse_type", "options", ["", ...choices].join("\n"));
			frm.refresh_field("warehouse_type");
		},
	});
}

function convert_to_group_or_ledger(frm) {
	frappe.call({
		method: "erpnext.stock.doctype.warehouse.warehouse.convert_to_group_or_ledger",
		args: {
			docname: frm.doc.name,
			is_group: frm.doc.is_group,
		},
		callback: function () {
			frm.refresh();
		},
	});
}

const OPERATION_LABELS = {
	receipt: "Receipt",
	issue: "Issue",
	transfer: "Transfer",
	sales: "Sales",
	loan: "Borrowing",
	reconciliation: "Reconciliation",
};

function render_warehouse_type_summary(summary) {
	if (!summary || !summary.restricted) {
		return __("No Warehouse Type: no restriction");
	}
	const allowed = summary.operations.filter((row) => row.allowed);
	const blocked = summary.operations.filter((row) => !row.allowed);
	const name = (row) =>
		__(OPERATION_LABELS[row.operation] || row.operation, null, "Warehouse Type Operation");
	const parts = [
		allowed.length ? __("Allowed: {0}", [allowed.map(name).join(", ")]) : __("Allowed: nothing"),
	];
	if (blocked.length) {
		parts.push(__("Not allowed: {0}", [blocked.map(name).join(", ")]));
	}
	if (summary.outgoing_role) {
		parts.push(
			__("Moving stock out requires the {0} role", [frappe.utils.escape_html(summary.outgoing_role)])
		);
	}
	if (summary.loan_counts_as_transfer) {
		parts.push(__("Borrowing documents count as Transfer"));
	}
	// the exits the code opens for single documents, so the form tells the whole rule (WP10)
	if ((summary.waivers || []).length) {
		parts.push(
			__("Exceptions: {0}", [summary.waivers.map((text) => frappe.utils.escape_html(text)).join("; ")])
		);
	}
	return parts.join(". ");
}

function original_warehouse_type_description() {
	const df = (frappe.get_meta("Warehouse").fields || []).find(
		(field) => field.fieldname === "warehouse_type"
	);
	return df ? df.description : "";
}

function show_warehouse_type_summary(frm) {
	const current_type = () => (frm.doc.is_group ? null : frm.doc.warehouse_type);
	const warehouse_type = current_type();
	const clear_intro = () => {
		if (frm.__warehouse_type_intro) {
			frm.set_intro("");
			frm.__warehouse_type_intro = false;
		}
	};
	const apply = (summary) => {
		if (warehouse_type !== current_type()) {
			return; // the type changed while the request was running
		}
		clear_intro();
		if (frm.doc.is_group) {
			frm.set_df_property("warehouse_type", "description", original_warehouse_type_description());
			return;
		}
		const line = render_warehouse_type_summary(summary);
		// one line in plain words: the groups of operations, not every document name (Siwat, 6 Nov 2026)
		frm.set_intro(line, "blue");
		frm.__warehouse_type_intro = true;
		frm.set_df_property(
			"warehouse_type",
			"description",
			summary && summary.restricted ? line : original_warehouse_type_description()
		);
	};
	if (!warehouse_type) {
		apply(null);
		return;
	}
	// A failed call keeps the previous state silently.
	frappe.call({
		method: "erpnext.stock.warehouse_policy.get_warehouse_type_summary",
		args: { warehouse_type },
		callback: (r) => r && r.message && apply(r.message),
		error: () => {},
		freeze: false,
	});
}
