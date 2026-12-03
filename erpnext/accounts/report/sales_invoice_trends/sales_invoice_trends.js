// Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
// License: GNU General Public License v3. See license.txt

frappe.query_reports["Sales Invoice Trends"] = $.extend({}, erpnext.sales_trends_filters);

frappe.query_reports["Sales Invoice Trends"].filters = [...erpnext.sales_trends_filters.filters];
erpnext.utils.add_native_dimension_filters("Sales Invoice Trends");
