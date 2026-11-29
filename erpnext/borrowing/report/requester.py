"""Requester snapshots and open serial/batch rows shared by Borrowing reports."""

import frappe
from frappe import _

REQUEST_JOIN = "LEFT JOIN `tabMaterial Request` request ON request.name = loan.material_request"


def requester_expressions():
	"""Use recorded requester identities, with optional site-specific legacy resolution."""
	for provider in frappe.get_hooks("borrowing_report_requester_policies"):
		if expressions := frappe.call(provider):
			return expressions
	return (
		"loan.requested_by",
		"loan.requested_by_name",
		"COALESCE(NULLIF(loan.requested_by_user, ''), request.owner)",
	)


def requester_select():
	return ", ".join(
		f"{expression} AS {field}"
		for expression, field in zip(
			requester_expressions(), ("requested_by", "requested_by_name", "requested_by_user"), strict=True
		)
	)


# Values remain those recorded for the loan: later Asset depreciation must not rewrite lending history.
UNIT_VALUE = """(CASE WHEN COALESCE(item.asset, '') != '' THEN COALESCE(
        (SELECT unit_request.rate FROM `tabMaterial Request Item` unit_request
         WHERE unit_request.name = item.material_request_item), 0)
    WHEN item.valuation_rate > 0 THEN item.valuation_rate * COALESCE(NULLIF(
        (SELECT unit_request.conversion_factor FROM `tabMaterial Request Item` unit_request
         WHERE unit_request.name = item.material_request_item), 0), 1)
    ELSE COALESCE((SELECT unit_request.rate FROM `tabMaterial Request Item` unit_request
         WHERE unit_request.name = item.material_request_item), 0) END)"""


def value_columns():
	"""Currency columns: the privacy layer hides them from users who may not see stock value."""
	return [
		{"label": _("Borrowing Value"), "fieldname": "loan_value", "fieldtype": "Currency", "width": 120},
		{
			"label": _("Outstanding Value"),
			"fieldname": "outstanding_value",
			"fieldtype": "Currency",
			"width": 135,
		},
	]


def requester_columns():
	return [
		{
			"label": _("Responsible Employee"),
			"fieldname": "requested_by",
			# Data, not Link: a Link column hides the rows whose Employee the viewer may not read, so the stock team
			# would lose every loan another employee requested (the id and name are all the report shows)
			"fieldtype": "Data",
			"width": 120,
		},
		{
			"label": _("Responsible Employee Name"),
			"fieldname": "requested_by_name",
			"fieldtype": "Data",
			"width": 170,
		},
		{
			"label": _("Requester User"),
			"fieldname": "requested_by_user",
			"fieldtype": "Data",
			"width": 190,
		},
	]


def add_requester_filter(filters, conditions, values):
	if filters.get("requested_by"):
		conditions.append(f"{requester_expressions()[0]} = %(requested_by)s")
		values["requested_by"] = filters.requested_by


def insert_columns_after(columns, fieldname, new_columns):
	index = next(i for i, column in enumerate(columns) if column["fieldname"] == fieldname) + 1
	return columns[:index] + new_columns + columns[index:]


def expand_serial_batches(rows):
	"""One report row per open batch / serial of a tracked loan row, from the loan's Serial / Batch Tracking.

	rows need loan, loan_item and outstanding_qty. A loan whose tracking table is still empty is computed live.
	"""
	from erpnext.borrowing.doctype.borrowing.borrowing_tracking import get_balances

	loan_names = sorted({row.loan for row in rows if row.get("loan_item")})
	tracking = {}
	if loan_names:
		for entry in frappe.get_all(
			"Borrowing Serial Batch",
			filters={"parent": ["in", loan_names], "parenttype": "Borrowing"},
			fields=[
				"parent",
				"borrowing_item",
				"batch_no",
				"serial_no",
				"issued_qty",
				"returned_qty",
				"adjusted_qty",
				"outstanding_qty",
			],
			order_by="parent, idx",
		):
			tracking.setdefault(entry.borrowing_item, []).append(entry)
		live = {row.loan for row in rows if row.get("loan_item") and row.loan_item not in tracking}
		for loan_name in live:
			loan = frappe.get_doc("Borrowing", loan_name)
			if loan.loan_type != "Stock":
				continue
			for entry in get_balances(loan).values():
				tracking.setdefault(entry.borrowing_item, []).append(entry)

	result = []
	for row in rows:
		entries = [entry for entry in tracking.get(row.get("loan_item"), []) if entry.outstanding_qty > 0]
		if not entries:
			result.append(row)
			continue
		for entry in entries:
			expanded = frappe._dict(
				row, batch_no=entry.batch_no, serial_no=entry.serial_no, outstanding_qty=entry.outstanding_qty
			)
			if "unit_value" in row:
				expanded.loan_value = (entry.get("issued_qty") or 0) * (row.unit_value or 0)
				expanded.outstanding_value = (entry.outstanding_qty or 0) * (row.unit_value or 0)
			# the row's own quantities become this batch / serial's
			for field, source in (
				("qty", "issued_qty"),
				("returned_qty", "returned_qty"),
				("adjusted_qty", "adjusted_qty"),
			):
				if field in row:
					expanded[field] = entry.get(source)
			result.append(expanded)
	return result
