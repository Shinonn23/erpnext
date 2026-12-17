# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# For license information, please see license.txt

import frappe
from frappe import _

from erpnext.stock.report.storage_location_utils import add_location_column, split_bin_rows


def execute(filters=None):
	filters = frappe._dict(filters or {})
	columns = [
		{"label": _(label), "fieldname": field, "fieldtype": kind, "options": options, "width": 140}
		for label, field, kind, options in (
			("Item", "item_code", "Link", "Item"),
			("Warehouse", "warehouse", "Link", "Warehouse"),
			("Actual", "actual_qty", "Float", None),
			("Requested", "indented_qty", "Float", None),
			("Reserved", "reserved_qty", "Float", None),
			("Ordered", "ordered_qty", "Float", None),
			("Projected", "projected_qty", "Float", None),
		)
	]
	rows = frappe.get_all(
		"Bin",
		fields=[
			"item_code",
			"warehouse",
			"actual_qty",
			"indented_qty",
			"reserved_qty",
			"ordered_qty",
			"projected_qty",
		],
		filters={"projected_qty": ["<", 0]},
		order_by="projected_qty",
	)
	rows = [row for row in split_bin_rows(rows, filters) if row.projected_qty < 0]
	return add_location_column(columns, filters), rows
def get_columns():
	return [
		{"label": _("Item"), "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 120},
		{
			"label": _("Warehouse"),
			"fieldname": "warehouse",
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 120,
		},
		{"label": _("Actual"), "fieldname": "actual_qty", "fieldtype": "Float", "width": 90},
		{"label": _("Requested"), "fieldname": "indented_qty", "fieldtype": "Float", "width": 90},
		{"label": _("Reserved"), "fieldname": "reserved_qty", "fieldtype": "Float", "width": 90},
		{"label": _("Ordered"), "fieldname": "ordered_qty", "fieldtype": "Float", "width": 90},
		{"label": _("Projected"), "fieldname": "projected_qty", "fieldtype": "Float", "width": 90},
	]


def get_data():
	bin_table = frappe.qb.DocType("Bin")
	item = frappe.qb.DocType("Item")
	query = (
		frappe.qb.from_(bin_table)
		.inner_join(item)
		.on(bin_table.item_code == item.name)
		.select(
			bin_table.item_code,
			bin_table.warehouse,
			bin_table.actual_qty,
			bin_table.indented_qty,
			bin_table.reserved_qty,
			bin_table.ordered_qty,
			bin_table.projected_qty,
		)
		.where((bin_table.projected_qty < 0) & (item.disabled == 0))
		.orderby(bin_table.projected_qty)
	)

	if condition := get_allowed_masters_condition(item.name, "Item"):
		query = query.where(condition)

	return query.run(as_dict=True)

from erpnext.stock.doctype.company_restriction.company_restriction import get_allowed_masters_condition
