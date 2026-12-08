from collections import defaultdict

import frappe
from frappe import _
from frappe.permissions import has_permission

INWARD_ACCOUNT_TYPES = {"Stock", "Fixed Asset", "Capital Work in Progress"}


def add_landed_cost_remarks(rows, company):
	entries = [row for row in rows if row.get("voucher_type") == "Purchase Receipt" and not row.is_reversed]
	if not entries or not all(
		has_permission(doctype, "read", print_logs=False)
		for doctype in ("Purchase Receipt", "Landed Cost Voucher")
	):
		return

	allocations = frappe.get_all(
		"Landed Cost Item",
		filters={
			"parenttype": "Landed Cost Voucher",
			"parentfield": "items",
			"receipt_document_type": "Purchase Receipt",
			"receipt_document": ("in", tuple({row.voucher_no for row in entries})),
			"docstatus": 1,
			"applicable_charges": ("!=", 0),
		},
		fields=["receipt_document", "parent"],
		distinct=True,
		order_by=None,
	)
	if not allocations:
		return

	receipts = set(
		_get_submitted_documents("Purchase Receipt", {row.receipt_document for row in allocations}, company)
	)
	vouchers = _get_submitted_documents(
		"Landed Cost Voucher",
		{row.parent for row in allocations if row.receipt_document in receipts},
		company,
	)
	if not vouchers:
		return

	vouchers_by_receipt = defaultdict(set)
	allowed_vouchers = set(vouchers)
	for allocation in allocations:
		if allocation.receipt_document in receipts and allocation.parent in allowed_vouchers:
			vouchers_by_receipt[allocation.receipt_document].add(allocation.parent)

	descriptions = defaultdict(list)
	for charge in frappe.get_list(
		"Landed Cost Taxes and Charges",
		parent_doctype="Landed Cost Voucher",
		filters={"parent": ("in", vouchers), "parenttype": "Landed Cost Voucher", "parentfield": "taxes"},
		fields=["parent", "expense_account", "description", "amount", "base_amount"],
		order_by="parent, idx",
	):
		if charge.expense_account and (charge.amount or charge.base_amount):
			description = " ".join((charge.description or "").split()) or charge.expense_account
			descriptions[charge.parent, charge.expense_account].append(description)

	inward_accounts = set(
		frappe.get_all(
			"Account",
			filters={"company": company, "account_type": ("in", tuple(INWARD_ACCOUNT_TYPES))},
			pluck="name",
		)
	)
	remarks_length = frappe.get_single_value("Accounts Settings", "general_ledger_remarks_length")
	for row in entries:
		linked_vouchers = sorted(vouchers_by_receipt.get(row.voucher_no, ()))
		if not linked_vouchers:
			continue

		charges = []
		for voucher in linked_vouchers:
			if details := descriptions.get((voucher, row.account)):
				charges.append(f"{voucher} · {', '.join(dict.fromkeys(details))}")

		if charges:
			remark = _("Landed Cost {0}").format(" | ".join(charges))
		elif row.debit > row.credit and row.account in inward_accounts:
			remark = _("Landed Cost on this receipt: {0}").format(", ".join(linked_vouchers))
		else:
			continue

		if row.remarks:
			remark += f" | {row.remarks}"
		row.remarks = remark[:remarks_length] if remarks_length else remark


def _get_submitted_documents(doctype, names, company):
	if not names:
		return []
	return frappe.get_list(
		doctype, filters={"name": ("in", tuple(names)), "company": company, "docstatus": 1}, pluck="name"
	)
