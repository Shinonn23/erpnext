# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import frappe
from frappe import _
from frappe.utils import flt, getdate

from erpnext.setup.utils import get_exchange_rate

ZERO = Decimal(0)


@dataclass
class Advance:
	payment: str
	posting_date: date
	amount: Decimal
	rate: Decimal


def decimal(value):
	return Decimal(str(value or 0))


def consume_advances(amount, advances, posting_date, *, spread=False):
	"""Consume the earliest payments first, in order currency."""
	allocations = {}
	base_amount = ZERO
	eligible = [
		advance for advance in advances if advance.posting_date <= posting_date and advance.amount > 0
	]
	remaining_pool = sum(advance.amount for advance in eligible)
	for advance in eligible:
		if spread:
			allocated = min(amount, remaining_pool) * advance.amount / remaining_pool
			remaining_pool -= advance.amount
		else:
			allocated = min(advance.amount, amount)
		if allocated <= 0:
			break
		advance.amount -= allocated
		amount -= allocated
		base_amount += allocated * advance.rate
		allocations[advance.payment] = allocated
	return allocations, base_amount, amount


def set_advance_exchange_rate(receipt, plans=None):
	"""Use one effective document rate without changing prices in supplier currency."""
	from erpnext.stock.doctype.purchase_receipt.free_goods_cost import get_planned_net_amount

	plans = plans or {}
	items = receipt.get("items") or []
	if (
		receipt.is_return
		or receipt.is_internal_transfer()
		or receipt.subcontracting_receipt
		or receipt.docstatus == 2
		or (receipt.docstatus == 1 and receipt.get("_action") != "submit")
		or any(item.purchase_invoice for item in items)
		or not receipt.currency
		or not receipt.posting_date
		or receipt.currency == receipt.company_currency
		or (receipt.grand_total <= 0 and not plans)
	):
		return False

	weights = defaultdict(Decimal)
	planned_amounts = defaultdict(Decimal)
	for item in items:
		order = item.purchase_order
		weights[order] += decimal(item.net_amount)
		if order in plans:
			planned_amounts[order] += get_planned_net_amount(item, plans[order])

	total_weight = sum(weight for weight in weights.values() if weight > 0)
	grand_total = decimal(receipt.grand_total)
	amounts = {
		order: grand_total * weight / total_weight
		for order, weight in weights.items()
		if weight > 0 and order not in plans
	}
	for order, value in planned_amounts.items():
		plan = plans[order]
		if value > 0:
			amounts[order] = value * plan["grand_total"] / plan["net_total"] if plan["net_total"] else value
	orders = sorted(order for order in amounts if order)
	if not orders:
		return False

	posting_date = getdate(receipt.posting_date)
	order_advances = {order: get_order_advances(receipt, order) for order in orders}
	if (
		not plans
		and not any(order_advances.values())
		and not receipt.get("advance_exchange_rate_allocations")
	):
		if receipt.get("_action") == "submit":
			receipt.advance_exchange_rate_allocations = "{}"
		return False

	spot_rate = None
	allocations = {}
	rates = set()
	total_in_company_currency = ZERO
	for order, amount in sorted(amounts.items(), key=lambda pair: pair[0] or ""):
		advances = order_advances.get(order, [])
		plan = plans.get(order)
		spread = bool(plan and sum(advance.amount for advance in advances) >= plan["grand_total"])
		if any(advance.amount > 0 for advance in advances):
			subtract_prior_receipts(receipt, order, advances)
		used, prepaid_value, unpaid = consume_advances(amount, advances, posting_date, spread=spread)
		# Repeating-decimal unit costs can leave a fraction far below currency precision on the last
		# fully covered receipt. It does not represent another unpaid tranche.
		if used and ZERO < unpaid < Decimal("1e-12"):
			unpaid = ZERO
		if used:
			allocations[order] = {payment: str(value) for payment, value in used.items()}
		if unpaid and spot_rate is None:
			spot_rate = decimal(
				get_exchange_rate(receipt.currency, receipt.company_currency, posting_date, "for_buying")
			)
		if unpaid and spot_rate <= 0:
			frappe.throw(
				_(
					"Ask Accounts to add the buying exchange rate from {0} to {1} on {2} for the unpaid amount."
				).format(receipt.currency, receipt.company_currency, receipt.posting_date)
			)
		value = prepaid_value + unpaid * (spot_rate or ZERO)
		rates.add(flt(value / amount, receipt.precision("conversion_rate")))
		total_in_company_currency += value

	# The receipt and its tax calculation share one rate. Averaging different PO rates across
	# items would transfer cost between unrelated orders.
	if len(rates) > 1:
		frappe.throw(
			_("Create separate Purchase Receipts for orders with different effective exchange rates.")
		)

	rate = flt(total_in_company_currency / sum(amounts.values()), receipt.precision("conversion_rate"))
	if receipt.get("flags") is not None:
		receipt.flags.advance_exchange_rate_applied = True
	receipt.use_transaction_date_exchange_rate = 0
	if receipt.get("_action") == "submit":
		receipt.advance_exchange_rate_allocations = frappe.as_json(allocations)
	elif receipt.get("_action") == "save":
		receipt.advance_exchange_rate_allocations = "{}"
	if rate == receipt.conversion_rate:
		return False
	receipt.conversion_rate = rate
	return True


def get_order_advances(receipt, order, *, preview=False):
	# Take the same order lock as payment schedule updates before a receipt claims an advance.
	if receipt.get("_action") == "submit":
		frappe.db.get_value("Purchase Order", order, "name", for_update=True)

	payment = frappe.qb.DocType("Payment Entry")
	ref = frappe.qb.DocType("Payment Entry Reference")
	query = (
		frappe.qb.from_(payment)
		.join(ref)
		.on(ref.parent == payment.name)
		.select(
			payment.name,
			payment.docstatus,
			payment.posting_date,
			payment.paid_from_account_currency,
			payment.paid_to_account_currency,
			payment.source_exchange_rate,
			payment.target_exchange_rate,
			ref.allocated_amount,
		)
		.where(
			payment.docstatus.isin((1, 2))
			& (payment.posting_date <= receipt.posting_date)
			& (payment.payment_type == "Pay")
			& (payment.party_type == "Supplier")
			& (payment.party == receipt.supplier)
			& (payment.company == receipt.company)
			& (ref.parenttype == "Payment Entry")
			& (ref.allocated_amount > 0)
			& (
				((ref.reference_doctype == "Purchase Order") & (ref.reference_name == order))
				| ((ref.advance_voucher_type == "Purchase Order") & (ref.advance_voucher_no == order))
			)
		)
		.orderby(payment.posting_date, payment.creation, payment.name, ref.idx)
	)
	if receipt.get("_action") == "submit":
		query = query.for_update()

	advances = {}
	for row in query.run(as_dict=True):
		if row.docstatus == 2:
			# Refresh a mapped draft even if its advance was cancelled before the draft was saved.
			advances[row.name] = Advance(row.name, getdate(row.posting_date), ZERO, ZERO)
			continue
		target_rate = decimal(row.target_exchange_rate)
		amount = decimal(row.allocated_amount)
		if row.paid_to_account_currency == receipt.currency:
			rate = target_rate
		elif row.paid_from_account_currency == receipt.currency:
			rate = decimal(row.source_exchange_rate)
			if rate:
				amount = amount * target_rate / rate
		else:
			rate = ZERO
		if not rate or not target_rate:
			# A missing historical rate must not prevent opening the order to investigate it.
			if preview:
				return []
			frappe.throw(
				_("The posted advance for Purchase Order {0} needs a recorded exchange rate in {1}.").format(
					order, receipt.currency
				)
			)
		if row.name in advances:
			advances[row.name].amount += amount
		else:
			advances[row.name] = Advance(row.name, getdate(row.posting_date), amount, rate)
	return list(advances.values())


def subtract_prior_receipts(receipt, order, advances):
	by_payment = {advance.payment: advance for advance in advances}
	prior = get_prior_stock_receipts(receipt, order)
	for entry in prior:
		if entry.allocations:
			for payment, amount in frappe.parse_json(entry.allocations).get(order, {}).items():
				if payment in by_payment:
					by_payment[payment].amount -= decimal(amount)

	# Earlier documents without a snapshot still used part of the order. Replay their coverage
	# against payments posted by the date of those receipts.
	for entry in prior:
		if not entry.allocations and entry.net_total > 0:
			amount = decimal(entry.grand_total) * decimal(entry.order_net_amount) / decimal(entry.net_total)
			consume_advances(amount, advances, getdate(entry.posting_date))


def get_prior_stock_receipts(receipt, order):
	receipts = frappe.qb.DocType("Purchase Receipt")
	receipt_items = frappe.qb.DocType("Purchase Receipt Item")
	invoices = frappe.qb.DocType("Purchase Invoice")
	invoice_items = frappe.qb.DocType("Purchase Invoice Item")

	receipt_query = (
		frappe.qb.from_(receipts)
		.join(receipt_items)
		.on(receipt_items.parent == receipts.name)
		.select(
			receipts.name,
			receipts.posting_date,
			receipts.posting_time,
			receipts.advance_exchange_rate_allocations.as_("allocations"),
			receipts.net_total,
			receipts.grand_total,
			receipt_items.net_amount.as_("order_net_amount"),
		)
		.where(
			(receipt_items.purchase_order == order)
			& (receipts.name != (receipt.name or ""))
			& (receipts.docstatus == 1)
			& (receipts.is_return == 0)
		)
	)
	invoice_query = (
		frappe.qb.from_(invoices)
		.join(invoice_items)
		.on(invoice_items.parent == invoices.name)
		.select(
			invoices.name,
			invoices.posting_date,
			invoices.posting_time,
			invoices.net_total,
			invoices.grand_total,
			invoice_items.net_amount.as_("order_net_amount"),
		)
		.where(
			(invoice_items.purchase_order == order)
			& (invoice_items.purchase_receipt.isnull() | (invoice_items.purchase_receipt == ""))
			& (invoices.docstatus == 1)
			& (invoices.is_return == 0)
			& (invoices.update_stock == 1)
		)
	)
	# A locking read sees claims committed while this submit was waiting for the PO lock.
	if receipt.get("_action") == "submit":
		receipt_query = receipt_query.for_update()
		invoice_query = invoice_query.for_update()

	by_document = {}
	for doctype, query in (("Purchase Receipt", receipt_query), ("Purchase Invoice", invoice_query)):
		for row in query.run(as_dict=True):
			key = (doctype, row.name)
			if key in by_document:
				by_document[key].order_net_amount += row.order_net_amount
			else:
				by_document[key] = row

	return sorted(by_document.values(), key=lambda row: (row.posting_date, row.posting_time, row.name))
