# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.stock.doctype.purchase_receipt.advance_exchange_rate import decimal


def get_order_cost_plans(receipt):
	"""Convert the approved order allocation into unrounded supplier-currency unit costs."""
	if (
		receipt.is_return
		or receipt.is_internal_transfer()
		or receipt.subcontracting_receipt
		or any(item.purchase_invoice for item in receipt.get("items") or ())
	):
		return {}

	plans = {}
	orders = sorted({row.purchase_order for row in receipt.get("items") if row.purchase_order})
	for order in orders:
		# A locking read also returns the latest row allocations after waiting for a concurrent edit.
		po = frappe.get_doc("Purchase Order", order, for_update=receipt.get("_action") == "submit")
		plan = get_order_cost_plan(po)
		if plan:
			plans[order] = plan
	return plans


def get_order_cost_plan(po):
	"""Share the approved supplier-currency allocation between the order preview and each receipt."""
	items = [row for row in po.get("items") if row.allocated_unit_cost and row.stock_qty > 0]
	if not any(row.is_free_item and row.allocate_free_goods_cost for row in items):
		return
	if has_legacy_receipt(po.name):
		return

	value = sum(decimal(row.net_amount) for row in items)
	weights = {row.name: decimal(row.allocated_unit_cost) * decimal(row.stock_qty) for row in items}
	total_weight = sum(weights.values())
	if value <= 0 or total_weight <= 0:
		return

	return {
		"grand_total": decimal(po.grand_total),
		"net_total": decimal(po.net_total),
		"unit_costs": {
			row.name: value * weights[row.name] / total_weight / decimal(row.stock_qty) for row in items
		},
	}


def has_legacy_receipt(order):
	"""Keep partially received legacy orders on their established actual-receipt allocation."""
	pr = frappe.qb.DocType("Purchase Receipt")
	receipt_item = frappe.qb.DocType("Purchase Receipt Item")
	pi = frappe.qb.DocType("Purchase Invoice")
	invoice_item = frappe.qb.DocType("Purchase Invoice Item")

	return bool(
		frappe.qb.from_(receipt_item)
		.join(pr)
		.on(pr.name == receipt_item.parent)
		.select(pr.name)
		.where(
			(receipt_item.purchase_order == order)
			& (pr.docstatus == 1)
			& (pr.is_return == 0)
			& (pr.free_goods_cost_clearing_data.isnull() | (pr.free_goods_cost_clearing_data == ""))
		)
		.limit(1)
		.run()
		or frappe.qb.from_(invoice_item)
		.join(pi)
		.on(pi.name == invoice_item.parent)
		.select(pi.name)
		.where(
			(invoice_item.purchase_order == order)
			& (pi.docstatus == 1)
			& (pi.update_stock == 1)
			& (pi.is_return == 0)
		)
		.limit(1)
		.run()
	)


def get_planned_net_amount(row, plan):
	if plan and row.purchase_order_item in plan["unit_costs"]:
		return plan["unit_costs"][row.purchase_order_item] * decimal(row.qty) * decimal(row.conversion_factor)
	return decimal(row.net_amount)


def apply_order_costs(receipt, plans):
	rate = decimal(receipt.conversion_rate)
	for row in receipt.get("items"):
		plan = plans.get(row.purchase_order)
		if not plan:
			continue
		if row.purchase_order_item not in plan["unit_costs"]:
			# An order edit may have opted this row out while the receipt was a draft.
			row.free_goods_cost_adjustment = 0
			row.allocated_unit_cost = 0
			continue

		value = get_planned_net_amount(row, plan) * rate
		quantity = decimal(row.qty) * decimal(row.conversion_factor)
		row.free_goods_cost_adjustment = flt(
			value - decimal(row.base_net_amount), row.precision("base_net_amount")
		)
		row.allocated_unit_cost = flt(value / quantity, 6) if quantity else 0


def apply_return_costs(receipt):
	if not receipt.is_return or not receipt.return_against:
		return {}

	original = frappe.get_doc("Purchase Receipt", receipt.return_against)
	clearing = json.loads(original.free_goods_cost_clearing_data or "{}")
	original_items = {row.name: row for row in original.items}
	for row in receipt.get("items"):
		source = original_items.get(row.purchase_receipt_item)
		if source and row.purchase_order in clearing and source.stock_qty:
			row.free_goods_cost_adjustment = flt(
				source.free_goods_cost_adjustment * row.stock_qty / source.stock_qty,
				row.precision("base_net_amount"),
			)
	return {order: detail["account"] for order, detail in clearing.items()}


def prepare_cost_clearing(receipt):
	plans = receipt.flags.free_goods_cost_plans or {}
	return_accounts = apply_return_costs(receipt)
	orders = (set(plans) | set(return_accounts)) & {row.purchase_order for row in receipt.get("items")}
	if not orders:
		return

	default_account = frappe.get_cached_value(
		"Company", receipt.company, "free_goods_cost_clearing_account"
	) or frappe.db.get_value(
		"Account", {"company": receipt.company, "account_name": "Free Goods Cost Clearing", "is_group": 0}
	)
	entries = {}
	for order in sorted(orders):
		rows = [row for row in receipt.get("items") if row.purchase_order == order]
		prior = get_prior_clearing(receipt, order)
		delta = flt(
			sum(flt(row.free_goods_cost_adjustment) for row in rows), receipt.precision("base_net_total")
		)
		account = return_accounts.get(order) or (prior[0].account if prior else default_account)
		if delta:
			validate_clearing_account(receipt, account)
		settlement = 0
		if account and not receipt.is_return and purchase_order_complete(order):
			settlement = flt(
				sum(flt(row.credit) - flt(row.debit) for row in prior) + delta,
				receipt.precision("base_net_total"),
			)
		entries[order] = {
			"account": account,
			"adjustment": delta,
			"settlement": settlement,
			"exchange_account": receipt.get_company_default("exchange_gain_loss_account")
			if settlement
			else None,
		}

	receipt.db_set("free_goods_cost_clearing_data", json.dumps(entries), update_modified=False)


def validate_clearing_account(receipt, account):
	values = frappe.db.get_value(
		"Account",
		account or "",
		["company", "root_type", "is_group", "account_currency", "account_type"],
		as_dict=True,
	)
	if (
		not values
		or values.company != receipt.company
		or values.root_type != "Asset"
		or values.is_group
		or values.account_currency != receipt.company_currency
		or values.account_type in ("Bank", "Cash", "Stock", "Receivable", "Payable")
	):
		frappe.throw(_("Set a non-group Free Goods Cost Clearing Account in the company's currency."))


def get_prior_clearing(receipt, order):
	gle = frappe.qb.DocType("GL Entry")
	pr = frappe.qb.DocType("Purchase Receipt")
	return (
		frappe.qb.from_(gle)
		.join(pr)
		.on(pr.name == gle.voucher_no)
		.select(gle.account, gle.debit, gle.credit)
		.where(
			(gle.company == receipt.company)
			& (gle.voucher_type == "Purchase Receipt")
			& (gle.voucher_no != receipt.name)
			& (gle.against_voucher_type == "Purchase Order")
			& (gle.against_voucher == order)
			& (gle.remarks == "Free goods cost clearing")
			& (gle.is_cancelled == 0)
			& (pr.docstatus == 1)
		)
		.orderby(gle.creation)
		.for_update()
	).run(as_dict=True)


def purchase_order_complete(order):
	item = frappe.qb.DocType("Purchase Order Item")
	rows = (
		frappe.qb.from_(item).select(item.qty, item.received_qty).where(item.parent == order).for_update()
	).run(as_dict=True)
	return bool(rows) and all(flt(row.received_qty) + 1e-9 >= flt(row.qty) for row in rows)


def append_cost_clearing_entries(receipt, gl_entries):
	entries = json.loads(receipt.free_goods_cost_clearing_data or "{}")
	for order, detail in entries.items():
		settlement = flt(detail["settlement"])
		item = next(row for row in receipt.get("items") if row.purchase_order == order)
		for account, amount, remarks in (
			(detail["account"], flt(detail["adjustment"]) - settlement, "Free goods cost clearing"),
			(detail["exchange_account"], settlement, "Free goods cost exchange difference"),
		):
			if not amount:
				continue
			gl_entries.append(
				receipt.get_gl_dict(
					{
						"account": account,
						"against": receipt.get_company_default("stock_received_but_not_billed"),
						"against_voucher_type": "Purchase Order",
						"against_voucher": order,
						"debit": max(-amount, 0),
						"credit": max(amount, 0),
						"debit_in_account_currency": max(-amount, 0),
						"credit_in_account_currency": max(amount, 0),
						"cost_center": item.cost_center,
						"project": item.project,
						"remarks": remarks,
						"voucher_detail_no": item.name,
					},
					item=item,
				)
			)
