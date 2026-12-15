# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.utils import cint, flt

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
