# Copyright (c) 2024, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _, qb
from frappe.query_builder import CustomFunction
from frappe.query_builder.custom import ConstantColumn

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


def build_payment_entry_dict(row: dict) -> dict:
	row_dict = frappe._dict()
	row_dict.update(
		{
			"payment_document": row.get("doctype"),
			"payment_entry": row.get("name"),
			"posting_date": row.get("posting_date"),
			"clearance_date": row.get("clearance_date"),
		}
	)
	if row.get("payment_type") == "Receive" and row.get("party_type") in ["Customer", "Supplier"]:
		row_dict.update(
			{
				"debit": row.get("amount"),
				"credit": 0,
			}
		)
	else:
		row_dict.update(
			{
				"debit": 0,
				"credit": row.get("amount"),
			}
		)
	return row_dict


def build_journal_entry_dict(row: dict) -> dict:
	row_dict = frappe._dict()
	row_dict.update(
		{
			"payment_document": row.get("doctype"),
			"payment_entry": row.get("name"),
			"posting_date": row.get("posting_date"),
			"clearance_date": row.get("clearance_date"),
			"debit": row.get("debit_in_account_currency"),
			"credit": row.get("credit_in_account_currency"),
		}
	)
	return row_dict


def build_data(filters):
	vouchers = get_amounts_not_reflected_in_system_for_bank_reconciliation_statement(
		filters, filter_dimensions=True
	)
	data = []
	for x in vouchers:
		if x.doctype == "Payment Entry":
			data.append(build_payment_entry_dict(x))
		elif x.doctype == "Journal Entry":
			data.append(build_journal_entry_dict(x))
	return data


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
			jea.debit_in_account_currency,
			jea.credit_in_account_currency,
			je.posting_date,
			je.clearance_date,
		)
		.where(
			je.docstatus.eq(1)
			& jea.account.eq(filters.account)
			& je.posting_date.gt(filters.report_date)
			& je.clearance_date.lte(filters.report_date)
			& (je.is_opening.isnull() | je.is_opening.eq("No"))
		)
	)
	if filter_dimensions:
		journals_query = apply_dimension_filters(journals_query, jea, filters)
	journals = journals_query.run(as_dict=True)

	ifelse = CustomFunction("IF", ["condition", "then", "else"])
	pe = qb.DocType("Payment Entry")
	doctype_name = ConstantColumn("Payment Entry")
	payments_query = (
		qb.from_(pe)
		.select(
			doctype_name.as_("doctype"),
			pe.name,
			ifelse(pe.paid_from.eq(filters.account), pe.paid_amount, pe.received_amount).as_("amount"),
			pe.payment_type,
			pe.party_type,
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

	return journals + payments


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
