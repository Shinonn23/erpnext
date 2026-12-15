# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

from erpnext.stock.doctype.purchase_receipt import advance_exchange_rate as fx
from erpnext.stock.doctype.purchase_receipt.free_goods_cost import get_order_cost_plan

FREE_GOODS_FIELDS = ("is_free_item", "allocate_free_goods_cost")


def zero_price(row):
	return not any(flt(row.get(field)) for field in ("rate", "amount", "net_amount", "base_net_amount"))


def has_receipt_or_payment(order, *, lock=False):
	"""Check the whole order, including even a partial delivery or an advance since reconciled."""
	if (
		flt(order.get("advance_paid"))
		or flt(order.get("per_received"))
		or any(flt(row.received_qty) for row in order.get("items"))
		or any(flt(term.paid_amount) for term in order.get("payment_schedule") or ())
	):
		return True

	def exists(query):
		query = query.limit(1)
		return bool((query.for_update() if lock else query).run())

	pr = frappe.qb.DocType("Purchase Receipt Item")
	if exists(
		frappe.qb.from_(pr).select(pr.name).where((pr.purchase_order == order.name) & (pr.docstatus == 1))
	):
		return True

	advance = frappe.qb.DocType("Advance Payment Ledger Entry")
	if exists(
		frappe.qb.from_(advance)
		.select(advance.name)
		.where(
			(advance.against_voucher_type == "Purchase Order")
			& (advance.against_voucher_no == order.name)
			& (advance.delinked == 0)
			& (advance.amount != 0)
		)
	):
		return True

	pi = frappe.qb.DocType("Purchase Invoice")
	item = frappe.qb.DocType("Purchase Invoice Item")
	invoices = (
		frappe.qb.from_(pi)
		.join(item)
		.on(pi.name == item.parent)
		.select(pi.name)
		.where((item.purchase_order == order.name) & (pi.docstatus == 1))
	)
	if exists(
		invoices.where(
			(pi.update_stock == 1)
			| (pi.paid_amount > 0)
			| (pi.total_advance > 0)
			| (pi.status.isin(("Partly Paid", "Paid")) & (pi.grand_total > 0))
		)
	):
		return True

	# A partly settled invoice may still be labelled Overdue. Include active journal payments.
	ledger = frappe.qb.DocType("Payment Ledger Entry")
	if exists(
		frappe.qb.from_(ledger)
		.select(ledger.name)
		.where(
			(ledger.against_voucher_type == "Purchase Invoice")
			& ledger.against_voucher_no.isin(invoices)
			& ledger.voucher_type.isin(("Payment Entry", "Journal Entry"))
			& (ledger.delinked == 0)
			& (ledger.amount_in_account_currency != 0)
		)
	):
		return True

	pe = frappe.qb.DocType("Payment Entry")
	ref = frappe.qb.DocType("Payment Entry Reference")
	return exists(
		frappe.qb.from_(ref)
		.join(pe)
		.on(pe.name == ref.parent)
		.select(ref.name)
		.where(
			(pe.docstatus == 1)
			& (ref.allocated_amount > 0)
			& (
				((ref.reference_doctype == "Purchase Order") & (ref.reference_name == order.name))
				| ((ref.advance_voucher_type == "Purchase Order") & (ref.advance_voucher_no == order.name))
				| ((ref.reference_doctype == "Purchase Invoice") & ref.reference_name.isin(invoices))
			)
		)
	)


def can_edit_submitted_order(order):
	if order.docstatus != 1 or not order.has_permission("write") or not order.has_permission("submit"):
		return False
	workflow = order.meta.get_workflow()
	if not workflow or frappe.session.user == "Administrator":
		return True
	workflow = frappe.get_cached_doc("Workflow", workflow)
	state = order.get(workflow.workflow_state_field)
	return any(row.state == state and row.allow_edit in frappe.get_roles() for row in workflow.states)


def editable_free_goods_rows(order):
	rows = [row.name for row in order.get("items") if zero_price(row)]
	return rows if rows and can_edit_submitted_order(order) and not has_receipt_or_payment(order) else []


def flags_changed(row, old):
	return any(cint(row.get(field)) != cint(old.get(field)) for field in FREE_GOODS_FIELDS)


def validate_free_goods_update(order):
	# Frappe loads the persisted order FOR UPDATE before this hook. Never trust form counters or onload.
	order.flags.free_goods_changed = False
	previous = order.get_doc_before_save()
	stored = {row.name: row for row in previous.get("items")}
	changed = []
	for row in order.get("items"):
		old = stored.get(row.name)
		if not old:
			frappe.throw(_("Update free goods on existing Purchase Order rows only."))
		if flags_changed(row, old):
			changed.append((row, old))
	if not changed:
		return
	if not can_edit_submitted_order(previous):
		frappe.throw(_("Not permitted to edit this submitted Purchase Order."), frappe.PermissionError)
	if has_receipt_or_payment(previous, lock=True):
		frappe.throw(
			_("Free goods and cost allocation are locked after any receipt or payment on this order.")
		)

	for row, old in changed:
		if not zero_price(old) or not zero_price(row):
			frappe.throw(
				_(
					"Row {0}: only zero-price items can be marked free. Amend and reapprove a price change."
				).format(row.idx)
			)
		if not cint(row.is_free_item) and not cint(old.is_free_item):
			frappe.throw(_("Row {0}: only free items have an allocation option.").format(row.idx))
	order.flags.free_goods_changed = True


def preview_allocated_costs(order):
	"""Show posted unit costs and the remaining advance rate in the protected, read-only Desk field."""
	if order.docstatus != 1 or not any(row.get("allocated_unit_cost") for row in order.get("items")):
		return
	if not order.get("items")[0].has_permlevel_access_to("allocated_unit_cost"):
		return
	if order.currency == order.company_currency or not (plan := get_order_cost_plan(order)):
		return

	received = {}
	for item in frappe.get_all(
		"Purchase Receipt Item",
		filters={"purchase_order": order.name, "docstatus": 1},
		fields=["purchase_order_item", "stock_qty", "base_net_amount", "free_goods_cost_adjustment"],
	):
		# Include signed returns. Landed costs and other later valuation changes are separate.
		qty, value = received.get(item.purchase_order_item, (fx.ZERO, fx.ZERO))
		received[item.purchase_order_item] = (
			qty + fx.decimal(item.stock_qty),
			value + fx.decimal(item.base_net_amount) + fx.decimal(item.free_goods_cost_adjustment),
		)

	rate, basis = remaining_advance_rate(order, plan, received)
	sources = {}
	for row in order.get("items"):
		if row.name not in plan["unit_costs"]:
			continue
		qty, value = received.get(row.name, (fx.ZERO, fx.ZERO))
		if qty > 0:
			row.allocated_unit_cost = flt(value / qty, 6)
			sources[row.name] = "received"
		elif rate:
			row.allocated_unit_cost = flt(plan["unit_costs"][row.name] * rate, 6)
			sources[row.name] = basis
		else:
			sources[row.name] = "estimate"
	order.set_onload("allocated_cost_sources", sources)


def remaining_advance_rate(order, plan, received):
	"""Only quote the covered portion until a receipt fixes the exchange rate for the balance."""
	costs = plan["unit_costs"]
	if all(received.get(key, (0,))[0] > 0 for key in costs):
		return None, None

	context = frappe._dict(
		company=order.company, supplier=order.supplier, currency=order.currency, posting_date=getdate()
	)
	advances = fx.get_order_advances(context, order.name, preview=True)
	spread = sum(a.amount for a in advances) >= plan["grand_total"]
	if received and any(a.amount > 0 for a in advances):
		fx.subtract_prior_receipts(context, order.name, advances)

	remaining = sum(
		costs[row.name] * max(fx.ZERO, fx.decimal(row.stock_qty) - received.get(row.name, (0,))[0])
		for row in order.get("items")
		if row.name in costs
	)
	if plan["net_total"]:
		remaining = remaining * plan["grand_total"] / plan["net_total"]
	_, value, unpaid = fx.consume_advances(remaining, advances, context.posting_date, spread=spread)
	if remaining <= unpaid:
		return None, None
	partial = flt(unpaid, order.precision("grand_total")) > 0
	return value / (remaining - unpaid), "partial" if partial else "advance"


def restore_approved_costs(order):
	"""Never feed a Desk preview back into the weights used to price subsequent receipts."""
	previous = order.get_doc_before_save()
	if not previous:
		return
	stored = {row.name: row.allocated_unit_cost for row in previous.get("items")}
	for row in order.get("items"):
		if row.name in stored:
			row.allocated_unit_cost = stored[row.name]
