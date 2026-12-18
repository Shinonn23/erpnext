# Copyright (c) 2015, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Abs, Sum
from frappe.utils import flt, getdate

from erpnext.stock.report.storage_location_utils import (
	add_location_column,
	apply_location_query,
	location_key,
	show_location_wise_stock,
)
from erpnext.accounts.report.utils import validate_date_range
from erpnext.stock.doctype.company_restriction.company_restriction import get_allowed_masters_condition


def execute(filters=None):
	if not filters:
		filters = {}
	float_precision = frappe.db.get_default("float_precision")

	avg_daily_outgoing = 0
	from_date, to_date = getdate(filters.get("from_date")), getdate(filters.get("to_date"))
	validate_date_range({"from_date": from_date, "to_date": to_date})
	diff = (to_date - from_date).days + 1

	columns = get_columns()
	columns.append(_("Warehouse") + ":Link/Warehouse:150")
	add_location_column(columns, filters)
	items = get_item_info(filters)
	consumed_item_map = get_consumed_items(filters)
	delivered_item_map = get_delivered_items(filters)

	data = []
	keys = consumed_item_map.keys() | delivered_item_map.keys()
	for item in items:
		for key in sorted((key for key in keys if key[0] == item.name), key=str) or [(item.name, None, "")]:
			total_outgoing = flt(consumed_item_map.get(key, 0)) + flt(delivered_item_map.get(key, 0))
			avg_daily_outgoing = flt(total_outgoing / diff, float_precision)
			reorder_level = (avg_daily_outgoing * flt(item.lead_time_days)) + flt(item.safety_stock)

			data.append(
				[
					item.name,
					item.item_name,
					item.item_group,
					item.brand,
					item.description,
					item.safety_stock,
					item.lead_time_days,
					consumed_item_map.get(key, 0),
					delivered_item_map.get(key, 0),
					total_outgoing,
					avg_daily_outgoing,
					reorder_level,
				]
			)
			data[-1].append(key[1])
			if show_location_wise_stock(filters):
				data[-1].append(key[2] or None)

	return columns, data


def get_columns():
	return [
		_("Item") + ":Link/Item:120",
		_("Item Name") + ":Data:120",
		_("Item Group") + ":Link/Item Group:100",
		_("Brand") + ":Link/Brand:100",
		_("Description") + "::160",
		_("Safety Stock") + ":Float:160",
		_("Lead Time Days") + ":Float:120",
		_("Consumed") + ":Float:120",
		_("Delivered") + ":Float:120",
		_("Total Outgoing") + ":Float:120",
		_("Avg Daily Outgoing") + ":Float:160",
		_("Reorder Level") + ":Float:120",
	]


def get_item_info(filters):
	from erpnext.stock.report.stock_ledger.stock_ledger import get_item_group_condition

	item = frappe.qb.DocType("Item")
	query = (
		frappe.qb.from_(item)
		.select(
			item.name,
			item.item_name,
			item.description,
			item.brand,
			item.item_group,
			item.safety_stock,
			item.lead_time_days,
		)
		.where((item.is_stock_item == 1) & (item.disabled == 0))
	)

	if brand := filters.get("brand"):
		query = query.where(item.brand == brand)

	if conditions := get_item_group_condition(filters.get("item_group"), item):
		query = query.where(conditions)

	if condition := get_allowed_masters_condition(item.name, "Item"):
		query = query.where(condition)

	return query.run(as_dict=True)


def get_consumed_items(filters):
	purpose_to_exclude = [
		"Material Transfer for Manufacture",
		"Material Transfer",
		"Send to Subcontractor",
	]

	se = frappe.qb.DocType("Stock Entry")
	scr = frappe.qb.DocType("Subcontracting Receipt")
	sle = frappe.qb.DocType("Stock Ledger Entry")
	query = (
		frappe.qb.from_(sle)
		.left_join(se)
		.on(sle.voucher_no == se.name)
		.select(sle.item_code, sle.warehouse, Abs(Sum(sle.actual_qty)).as_("consumed_qty"))
		.where(
			(sle.actual_qty < 0)
			& (sle.is_cancelled == 0)
			# a Stock Reconciliation recounts stock, it does not consume it
			& (
				sle.voucher_type.notin(
					[
						"Delivery Note",
						"Sales Invoice",
						"Purchase Receipt",
						"Purchase Invoice",
						"Stock Reconciliation",
					]
				)
			)
			& ((se.purpose.isnull()) | (se.purpose.notin(purpose_to_exclude)))
			& ((scr.is_return.isnull()) | (scr.is_return == 0))
		)
		.groupby(sle.item_code, sle.warehouse)
	)
	query = apply_location_query(query, sle, filters, group_by=True)
	query = get_filtered_query(filters, sle, query)

	consumed_items = query.run(as_dict=True)

	consumed_items_map = {
		(item.item_code, item.warehouse, location_key(item, filters)): item.consumed_qty
		for item in consumed_items
	}
	return consumed_items_map


def get_delivered_items(filters):
	parent = frappe.qb.DocType("Delivery Note")
	child = frappe.qb.DocType("Delivery Note Item")
	query = (
		frappe.qb.from_(parent)
		.from_(child)
		.select(child.item_code, child.warehouse, Sum(child.stock_qty).as_("dn_qty"))
		.where((parent.name == child.parent) & (parent.docstatus == 1))
		.groupby(child.item_code, child.warehouse)
	)
	query = apply_location_query(query, child, filters, group_by=True)
	query = get_filtered_query(filters, parent, query)

	dn_items = query.run(as_dict=True)

	parent = frappe.qb.DocType("Sales Invoice")
	child = frappe.qb.DocType("Sales Invoice Item")
	query = (
		frappe.qb.from_(parent)
		.from_(child)
		.select(child.item_code, child.warehouse, Sum(child.stock_qty).as_("si_qty"))
		.where((parent.name == child.parent) & (parent.docstatus == 1) & (parent.update_stock == 1))
		.groupby(child.item_code, child.warehouse)
	)
	query = apply_location_query(query, child, filters, group_by=True)
	query = get_filtered_query(filters, parent, query)

	si_items = query.run(as_dict=True)

	dn_item_map = {}
	for item in dn_items:
		key = (item.item_code, item.warehouse, location_key(item, filters))
		dn_item_map[key] = dn_item_map.get(key, 0) + item.dn_qty

	for item in si_items:
		key = (item.item_code, item.warehouse, location_key(item, filters))
		dn_item_map[key] = dn_item_map.get(key, 0) + item.si_qty

	return dn_item_map


def get_filtered_query(filters, table, query):
	if filters.get("from_date") and filters.get("to_date"):
		query = query.where(table.posting_date.between(filters["from_date"], filters["to_date"]))
	else:
		frappe.throw(_("From and To dates are required"))

	return query
