# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, qb
from frappe.query_builder import Case
from frappe.query_builder.custom import ConstantColumn
from frappe.utils import flt

from erpnext.accounts.report.bank_reconciliation_statement.bank_reconciliation_statement import (
	get_amount_in_bank_currency,
	get_finance_book_condition,
)

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	company_uses_profit_and_loss_dimensions,
)
from erpnext.accounts.report.dimension_filters import apply_dimension_filters, without_accounting_dimensions


def execute(filters=None):
	filters = frappe._dict(filters or {})
	if filters.account and company_uses_profit_and_loss_dimensions(
		frappe.get_cached_value("Account", filters.account, "company")
	):
		filters = without_accounting_dimensions(filters)

	columns = get_columns()
	data = build_data(filters)
	return columns, data


def build_data(filters):
	vouchers = get_amounts_not_reflected_in_system_for_bank_reconciliation_statement(
		filters, filter_dimensions=True
	)
	return [build_voucher_dict(voucher) for voucher in vouchers]


def get_amounts_not_reflected_in_system_for_bank_reconciliation_statement(
	filters, *, filter_dimensions=False
):
	je = qb.DocType("Journal Entry")
	jea = qb.DocType("Journal Entry Account")
	doctype_name = ConstantColumn("Journal Entry")

	journals_query = (
		qb.from_(je)
		.inner_join(jea)
		.on(je.name == jea.parent)
		.select(
			doctype_name.as_("doctype"),
			je.name,
			jea.debit_in_account_currency.as_("debit"),
			jea.credit_in_account_currency.as_("credit"),
			je.posting_date,
			je.clearance_date,
		)
		.where(
			je.docstatus.eq(1)
			& jea.account.eq(filters.account)
			& get_finance_book_condition(je, filters)
			& je.posting_date.gt(filters.report_date)
			& je.clearance_date.lte(filters.report_date)
			& (je.is_opening.isnull() | je.is_opening.eq("No"))
		)
	)
	if filter_dimensions:
		journals_query = apply_dimension_filters(journals_query, jea, filters)
	journals = journals_query.run(as_dict=True)

	pe = qb.DocType("Payment Entry")
	doctype_name = ConstantColumn("Payment Entry")
	payments_query = (
		qb.from_(pe)
		.select(
			doctype_name.as_("doctype"),
			pe.name,
			Case().when(pe.paid_to.eq(filters.account), pe.received_amount_after_tax).else_(0).as_("debit"),
			Case().when(pe.paid_from.eq(filters.account), pe.paid_amount_after_tax).else_(0).as_("credit"),
			pe.posting_date,
			pe.clearance_date,
		)
		.where(
			pe.docstatus.eq(1)
			& (pe.paid_from.eq(filters.account) | pe.paid_to.eq(filters.account))
			& pe.posting_date.gt(filters.report_date)
			& pe.clearance_date.lte(filters.report_date)
		)
	)
	if filter_dimensions:
		payments_query = apply_dimension_filters(payments_query, pe, filters)
	payments = payments_query.run(as_dict=True)

	return journals + payments + get_paid_purchase_invoices(filters)


def get_paid_purchase_invoices(filters) -> list[dict]:
	pi = qb.DocType("Purchase Invoice")
	paid_amount = get_amount_in_bank_currency(filters, pi.paid_amount, pi.base_paid_amount)
	return (
		qb.from_(pi)
		.select(
			ConstantColumn("Purchase Invoice").as_("doctype"),
			pi.name,
			Case().when(paid_amount < 0, paid_amount * -1).else_(0).as_("debit"),
			Case().when(paid_amount > 0, paid_amount).else_(0).as_("credit"),
			pi.posting_date,
			pi.clearance_date,
		)
		.where(
			pi.docstatus.eq(1)
			& pi.is_paid.eq(1)
			& pi.cash_bank_account.eq(filters.account)
			& pi.posting_date.gt(filters.report_date)
			& pi.clearance_date.lte(filters.report_date)
		)
		.run(as_dict=1)
	)


def get_columns():
	return [
		{
			"fieldname": "payment_document",
			"label": _("Payment Document Type"),
			"fieldtype": "Link",
			"options": "DocType",
			"width": 220,
		},
		{
			"fieldname": "payment_entry",
			"label": _("Payment Document"),
			"fieldtype": "Dynamic Link",
			"options": "payment_document",
			"width": 220,
		},
		{
			"fieldname": "debit",
			"label": _("Debit"),
			"fieldtype": "Currency",
			"options": "account_currency",
			"width": 120,
		},
		{
			"fieldname": "credit",
			"label": _("Credit"),
			"fieldtype": "Currency",
			"options": "account_currency",
			"width": 120,
		},
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date", "width": 110},
		{"fieldname": "clearance_date", "label": _("Clearance Date"), "fieldtype": "Date", "width": 110},
	]


def build_voucher_dict(row: dict) -> dict:
	return frappe._dict(
		{
			"payment_document": row.get("doctype"),
			"payment_entry": row.get("name"),
			"posting_date": row.get("posting_date"),
			"clearance_date": row.get("clearance_date"),
			"debit": flt(row.get("debit")),
			"credit": flt(row.get("credit")),
		}
	)
