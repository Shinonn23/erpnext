# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Sum

from erpnext.accounts.report.dimension_filters import apply_dimension_filters


def execute(filters=None):
	columns = [
		_("Sales Partner") + ":Link/Sales Partner:220",
		_("Invoiced Amount (Excl. Tax)") + ":Currency:220",
		_("Amount Eligible for Commission") + ":Currency:220",
		_("Total Commission") + ":Currency:170",
		_("Average Commission Rate") + ":Percent:220",
	]

	invoices = (
		get_commission_query("Sales Invoice", filters)
		.union_all(get_commission_query("POS Invoice", filters))
		.as_("commission_invoices")
	)
	invoiced_amount = Sum(invoices.base_net_total)
	eligible_amount = Sum(invoices.amount_eligible_for_commission)
	total_commission = Sum(invoices.total_commission)
	query = (
		frappe.qb.from_(invoices)
		.select(
			invoices.sales_partner,
			invoiced_amount,
			eligible_amount,
			total_commission,
			total_commission * 100 / eligible_amount,
		)
		.groupby(invoices.sales_partner)
	)
	return columns, query.run(as_list=True)


def get_commission_query(doctype, filters):
	invoice = frappe.qb.DocType(doctype)
	query = (
		frappe.qb.from_(invoice)
		.select(
			invoice.sales_partner,
			invoice.base_net_total,
			invoice.amount_eligible_for_commission,
			invoice.total_commission,
		)
		.where((invoice.docstatus == 1) & (invoice.base_net_total > 0) & (invoice.total_commission > 0))
	)
	return apply_dimension_filters(query, invoice, filters)
