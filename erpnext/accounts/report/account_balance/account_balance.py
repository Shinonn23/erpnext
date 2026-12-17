# Copyright (c) 2013, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt


import frappe
from frappe import _

from erpnext.accounts.report.dimension_filters import get_dimension_filters, get_full_balance_filters
from erpnext.accounts.utils import get_balance_on
from erpnext.accounts.utils import get_fiscal_year


def execute(filters=None):
	filters = get_full_balance_filters(frappe._dict(filters or {}))
	columns = get_columns(filters)
	data = get_data(filters)
	return columns, data


def get_columns(filters):
	columns = [
		{
			"label": _("Account"),
			"fieldtype": "Link",
			"fieldname": "account",
			"options": "Account",
			"width": 200,
		},
		{
			"label": _("Currency"),
			"fieldtype": "Link",
			"fieldname": "currency",
			"options": "Currency",
			"hidden": 1,
			"width": 100,
		},
		{
			"label": _("Balance"),
			"fieldtype": "Currency",
			"fieldname": "balance",
			"options": "currency",
			"width": 100,
		},
	]

	return columns


def get_conditions(filters):
	conditions = {}

	if filters.account_type:
		conditions["account_type"] = filters.account_type

	if filters.company:
		conditions["company"] = filters.company

	if filters.root_type:
		conditions["root_type"] = filters.root_type

	return conditions


def get_data(filters):
	data = []
	dimension_filters = get_dimension_filters(filters)
	conditions = get_conditions(filters)
	accounts = frappe.get_list(
		"Account",
		fields=["name", "account_currency", "report_type", "company"],
		filters=conditions,
		order_by="name",
	)

	for d in accounts:
		balance = get_balance_on(d.name, date=filters.report_date, report_dimension_filters=dimension_filters)
		row = {"account": d.name, "balance": balance, "currency": d.account_currency}

		data.append(row)

	return data


def get_year_start_date(report_date: str, company: str):
	fiscal_year = get_fiscal_year(report_date, company=company, verbose=0, raise_on_missing=False)
	return fiscal_year[1] if fiscal_year else None
