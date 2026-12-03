# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import frappe
from frappe import _
from frappe.query_builder.functions import Min, Sum
from pypika.terms import Bracket, LiteralValue

from erpnext.accounts.ledger_permissions import _ledger_query_permission_context
from erpnext.accounts.report.dimension_filters import apply_dimension_filters, get_full_balance_filters


def execute(filters=None):
	filters = get_full_balance_filters(frappe._dict(filters or {}))
	columns = [
		{"fieldname": "fiscal_year", "label": _("Fiscal Year"), "fieldtype": "Data", "width": 80},
		{"fieldname": "company", "label": _("Company"), "fieldtype": "Data", "width": 220},
		{"fieldname": "posting_date", "label": _("Posting Date"), "fieldtype": "Date", "width": 100},
		{"fieldname": "account", "label": _("Account"), "fieldtype": "Data", "width": 380},
		{"fieldname": "debit", "label": _("Debit"), "fieldtype": "Currency", "width": 140},
		{"fieldname": "credit", "label": _("Credit"), "fieldtype": "Currency", "width": 140},
		{
			"fieldname": "finance_book",
			"label": _("Finance Book"),
			"fieldtype": "Link",
			"options": "Finance Book",
			"width": 140,
		},
	]
	if not filters.company:
		frappe.throw(_("Company is mandatory"))

	gl = frappe.qb.DocType("GL Entry")
	group_fields = (gl.fiscal_year, gl.company, gl.posting_date, gl.account)
	query = (
		frappe.qb.from_(gl)
		.select(
			*group_fields,
			Sum(gl.debit).as_("debit"),
			Sum(gl.credit).as_("credit"),
			Min(gl.finance_book).as_("finance_book"),
		)
		.where((gl.is_cancelled == 0) & (gl.company == filters.company))
		.groupby(*group_fields)
		.orderby(*group_fields)
	)
	query = apply_dimension_filters(query, gl, filters)
	from frappe.desk.reportview import build_match_conditions

	with _ledger_query_permission_context():
		match_conditions = build_match_conditions("GL Entry")
	if match_conditions:
		query = query.where(Bracket(LiteralValue(match_conditions)))
	return columns, query.run(as_dict=True)
