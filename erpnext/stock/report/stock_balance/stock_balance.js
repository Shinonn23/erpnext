// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors and contributors
// For license information, please see license.txt

frappe.query_reports["Stock Balance"] = {
	filters: [
		{
			fieldname: "company",
			label: __("Company"),
			fieldtype: "Link",
			width: "80",
			options: "Company",
			default: frappe.defaults.get_default("company"),
		},
		{
			fieldname: "from_date",
			label: __("From Date"),
			fieldtype: "Date",
			width: "80",
			reqd: 1,
			default: frappe.datetime.add_months(frappe.datetime.get_today(), -1),
		},
		{
			fieldname: "to_date",
			label: __("To Date"),
			fieldtype: "Date",
			width: "80",
			reqd: 1,
			default: frappe.datetime.get_today(),
		},
		{
			fieldname: "item_group",
			label: __("Item Group"),
			fieldtype: "Link",
			width: "80",
			options: "Item Group",
		},
		{
			fieldname: "item_code",
			label: __("Items"),
			fieldtype: "MultiSelectList",
			width: "80",
			options: "Item",
			get_data: async function (txt) {
				let item_group = frappe.query_report.get_filter_value("item_group");

				let filters = {
					...(item_group && { item_group }),
					is_stock_item: 1,
				};

				let { message: data } = await frappe.call({
					method: "erpnext.controllers.queries.item_query",
					args: {
						doctype: "Item",
						txt: txt,
						searchfield: "name",
						start: 0,
						page_len: 10,
						filters: filters,
						as_dict: 1,
					},
				});

				data = data.map(({ name, ...rest }) => {
					return {
						value: name,
						description: Object.values(rest),
					};
				});

				return data || [];
			},
		},
		{
			fieldname: "warehouse",
			label: __("Warehouses"),
			fieldtype: "MultiSelectList",
			width: "80",
			options: "Warehouse",
			get_data: (txt) => {
				let warehouse_type = frappe.query_report.get_filter_value("warehouse_type");
				let company = frappe.query_report.get_filter_value("company");

				let filters = {
					...(warehouse_type && { warehouse_type }),
					...(company && { company }),
				};

				return frappe.db.get_link_options("Warehouse", txt, filters);
			},
		},
		{
			fieldname: "warehouse_type",
			label: __("Warehouse Type"),
			fieldtype: "Select",
			width: "80",
			options: erpnext.utils.warehouse_type_options,
		},
		{
			fieldname: "valuation_field_type",
			label: __("Valuation Field Type"),
			fieldtype: "Select",
			width: "80",
			options: "Currency\nFloat",
			default: "Currency",
		},
		{
			fieldname: "display_uom",
			label: __("Display UOM"),
			fieldtype: "Select",
			options: "Stock UOM\nPurchase UOM",
			get default() {
				const saved = frappe.get_user_settings("Stock Ledger Entry").stock_balance_display_uom;
				return saved === "Purchase UOM" ? saved : "Stock UOM";
			},
			on_change: function (report) {
				const settings = frappe.query_reports["Stock Balance"];
				settings.toggle_uom_filters(report);
				if (report._no_refresh) return;

				const unit = report.get_filter_value("display_uom");
				const save = () =>
					frappe.model.user_settings.save("Stock Ledger Entry", "stock_balance_display_uom", unit);
				// The settings cache updates only after the request finishes. Save changes in order.
				settings.uom_save = (settings.uom_save ? settings.uom_save.then(save) : save()).catch(() =>
					frappe.show_alert(__("Could not save the display unit for next time."))
				);
				report.refresh(true);
				return settings.uom_save;
			},
		},
		{
			fieldname: "include_uom",
			label: __("Include UOM"),
			fieldtype: "Link",
			options: "UOM",
		},
		{
			fieldname: "show_alt_uom_balance",
			label: __("Show Alternate UOM Balance"),
			fieldtype: "Check",
			default: 0,
		},
		{
			fieldname: "show_variant_attributes",
			label: __("Show Variant Attributes"),
			fieldtype: "Check",
		},
		{
			fieldname: "show_stock_ageing_data",
			label: __("Show Stock Ageing Data"),
			fieldtype: "Check",
		},
		{
			fieldname: "ignore_closing_balance",
			label: __("Ignore Closing Balance"),
			fieldtype: "Check",
			default: 0,
		},
		{
			fieldname: "include_zero_stock_items",
			label: __("Include Zero Stock Items"),
			fieldtype: "Check",
			default: 1,
		},
		{
			fieldname: "show_location_wise_stock",
			label: __("Show Storage Location Wise Stock"),
			fieldtype: "Check",
			default: 1,
		},
		{
			fieldname: "show_dimension_wise_stock",
			label: __("Show Dimension Wise Stock"),
			fieldtype: "Check",
			default: 0,
		},
	],

	formatter: function (value, row, column, data, default_formatter) {
		value = default_formatter(value, row, column, data);

		if (column.fieldname == "out_qty" && data && data.out_qty > 0) {
			value = "<span style='color:red'>" + value + "</span>";
		} else if (column.fieldname == "in_qty" && data && data.in_qty > 0) {
			value = "<span style='color:green'>" + value + "</span>";
		}

		return value;
	},

	toggle_uom_filters: function (report) {
		const purchase_uom = report.get_filter_value("display_uom") === "Purchase UOM";
		for (const fieldname of ["include_uom", "show_alt_uom_balance"]) {
			report.toggle_filter_display(fieldname, purchase_uom);
		}
	},

	after_refresh: function (report) {
		// Frappe restores prepared filters after onload. Older snapshots always used stock units.
		if (report.prepared_report_name && report.prepared_report_document?.filters) {
			const filters = JSON.parse(report.prepared_report_document.filters);
			report.get_filter("display_uom").set_input(filters.display_uom || "Stock UOM");
			this.toggle_uom_filters(report);
		}
	},

	onload: function (report) {
		frappe.query_reports["Stock Balance"].toggle_uom_filters(report);

		report.page.add_inner_button(__("View Stock Ledger"), function () {
			var filters = report.get_values();
			delete filters.display_uom;
			frappe.set_route("query-report", "Stock Ledger", filters);
		});
	},
};

erpnext.utils.add_inventory_dimensions("Stock Balance", 8);
