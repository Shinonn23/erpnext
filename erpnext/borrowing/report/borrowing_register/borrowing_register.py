import frappe
from frappe.desk.reportview import get_match_cond

from erpnext.borrowing.report.requester import (
	REQUEST_JOIN,
	UNIT_VALUE,
	add_requester_filter,
	insert_columns_after,
	requester_columns,
	requester_select,
	value_columns,
)


def execute(filters=None):
	filters = frappe._dict(filters or {})
	conditions = ["loan.docstatus = 1"]
	values = {}
	for field in ("company", "loan_type", "borrower_type", "borrower", "status"):
		if filters.get(field):
			conditions.append(f"loan.{field} = %({field})s")
			values[field] = filters[field]
	if filters.get("from_date"):
		conditions.append("loan.expected_return_date >= %(from_date)s")
		values["from_date"] = filters.from_date
	if filters.get("to_date"):
		conditions.append("loan.expected_return_date <= %(to_date)s")
		values["to_date"] = filters.to_date
	add_requester_filter(filters, conditions, values)
	if filters.get("purpose"):
		conditions.append("request.material_request_type = %(purpose)s")
		values["purpose"] = filters.purpose
	if filters.get("item_code"):
		conditions.append("item.item_code = %(item_code)s")
		values["item_code"] = filters.item_code
	match_conditions = get_match_cond("Borrowing").replace("`tabBorrowing`", "loan")
	# Shares must not widen the requester's report scope beyond the document's query guards.
	for method in (
		*frappe.get_hooks("permission_query_conditions", {}).get("Borrowing", []),
		*frappe.get_hooks("borrowing_register_query_conditions", []),
	):
		if condition := frappe.call(frappe.get_attr(method), frappe.session.user):
			conditions.append(f"({condition.replace('`tabBorrowing`', 'loan')})")

	columns = [
		{
			"label": "Borrowing",
			"fieldname": "loan",
			"fieldtype": "Link",
			"options": "Borrowing",
			"width": 165,
		},
		{
			"label": "Material Request",
			"fieldname": "material_request",
			"fieldtype": "Link",
			"options": "Material Request",
			"width": 165,
		},
		{"label": "Purpose", "fieldname": "purpose", "fieldtype": "Data", "width": 165},
		{"label": "Borrowing Type", "fieldname": "loan_type", "fieldtype": "Data", "width": 90},
		{"label": "Borrower Type", "fieldname": "borrower_type", "fieldtype": "Data", "width": 110},
		{
			"label": "Borrower",
			"fieldname": "borrower",
			"fieldtype": "Dynamic Link",
			"options": "borrower_type",
			"width": 170,
		},
		{"label": "Expected Return", "fieldname": "expected_return_date", "fieldtype": "Date", "width": 115},
		{"label": "Items", "fieldname": "item_count", "fieldtype": "Int", "width": 65},
		{"label": "Prepared Qty", "fieldname": "prepared_qty", "fieldtype": "Float", "width": 100},
		{"label": "Issued Qty", "fieldname": "issued_qty", "fieldtype": "Float", "width": 90},
		{"label": "Returned Qty", "fieldname": "returned_qty", "fieldtype": "Float", "width": 95},
		{"label": "Used Up / Written Off", "fieldname": "adjusted_qty", "fieldtype": "Float", "width": 90},
		{"label": "Sold Qty", "fieldname": "sold_qty", "fieldtype": "Float", "width": 90},
		{"label": "Outstanding", "fieldname": "outstanding_qty", "fieldtype": "Float", "width": 95},
		{"label": "Status", "fieldname": "status", "fieldtype": "Data", "width": 130},
		{
			"label": "Issue Document",
			"fieldname": "issue_document",
			"fieldtype": "Dynamic Link",
			"options": "issue_doctype",
			"width": 165,
		},
		{"label": "Pick List", "fieldname": "pick_list", "fieldtype": "Link", "options": "Pick List", "width": 155},
		{"label": "Shelf-Life Exception Approved By", "fieldname": "shelf_life_approved_by", "fieldtype": "Data", "width": 145},
		{"label": "Shelf-Life Exception Approved At", "fieldname": "shelf_life_approved_at", "fieldtype": "Datetime", "width": 145},
		{"label": "Shelf-Life Exception Reason", "fieldname": "shelf_life_override_reason", "fieldtype": "Data", "width": 180},
		{
			"label": "Borrowing Warehouse",
			"fieldname": "customer_loan_warehouse",
			"fieldtype": "Link",
			"options": "Warehouse",
			"width": 155,
		},
		{
			"label": "Shipment",
			"fieldname": "shipment",
			"fieldtype": "Link",
			"options": "Shipment",
			"width": 145,
		},
		{"label": "Company", "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 130},
		{
			"label": "Currency",
			"fieldname": "currency",
			"fieldtype": "Link",
			"options": "Currency",
			"width": 80,
		},
	]
	columns = insert_columns_after(columns, "borrower", requester_columns())
	columns = insert_columns_after(columns, "outstanding_qty", value_columns())
	for column in columns:
		if column["fieldname"] in ("loan_value", "outstanding_value"):
			column["options"] = "currency"
			column["label"] = (
				"Issued Value (Recorded)"
				if column["fieldname"] == "loan_value"
				else "Outstanding Value (Recorded)"
			)
	data = frappe.db.sql(
		f"""SELECT loan.name AS loan, loan.material_request, request.material_request_type AS purpose, loan.loan_type,
			loan.borrower_type, loan.borrower, {requester_select()}, loan.expected_return_date,
			COUNT(item.name) AS item_count, SUM(item.qty) AS prepared_qty, SUM(item.issued_qty) AS issued_qty,
			SUM(item.returned_qty) AS returned_qty, SUM(item.adjusted_qty) AS adjusted_qty, SUM(item.sold_qty) AS sold_qty,
			SUM(item.outstanding_qty) AS outstanding_qty,
			SUM(item.issued_qty * {UNIT_VALUE}) AS loan_value,
			SUM(item.outstanding_qty * {UNIT_VALUE}) AS outstanding_value, loan.status,
			CASE WHEN loan.loan_type = 'Asset' THEN 'Asset Movement'
				WHEN issue.name IS NOT NULL THEN 'Stock Entry' ELSE 'Delivery Note' END AS issue_doctype,
			CASE WHEN loan.loan_type = 'Asset' THEN loan.asset_movement
				ELSE COALESCE(issue.name, loan.delivery_note) END AS issue_document,
			loan.customer_loan_warehouse, pick.name AS pick_list, pick.shelf_life_approved_by,
			pick.shelf_life_approved_at, pick.shelf_life_override_reason,
			COALESCE(
				(SELECT shipment.name FROM `tabShipment` shipment
				 WHERE shipment.borrowing = loan.name AND shipment.docstatus < 2
				 ORDER BY shipment.modified DESC LIMIT 1),
				delivery_note.borrowing_shipment
			) AS shipment, loan.company, company.default_currency AS currency
		FROM `tabBorrowing` loan
		JOIN `tabCompany` company ON company.name = loan.company
		LEFT JOIN `tabBorrowing Item` item ON item.parent = loan.name
		LEFT JOIN `tabDelivery Note` delivery_note ON delivery_note.name = loan.delivery_note
		LEFT JOIN `tabStock Entry` issue ON issue.name = loan.stock_entry AND issue.docstatus < 2
			AND issue.borrowing = loan.name AND issue.company = loan.company AND loan.loan_type = 'Stock'
		LEFT JOIN `tabPick List` pick ON pick.name = COALESCE(NULLIF(issue.pick_list, ''), loan.pick_list)
			AND pick.borrowing = loan.name AND pick.company = loan.company AND pick.docstatus = 1
		{REQUEST_JOIN}
		WHERE {" AND ".join(conditions)} {match_conditions}
		GROUP BY loan.name
		ORDER BY loan.expected_return_date, loan.material_request, loan.loan_type, loan.name""",
		values,
		as_dict=True,
	)
	if filters.get("summary_by_requester"):
		return summary_by_requester(columns, data)
	return columns, data


def summary_by_requester(columns, data):
	"""Separate each requester's customer, purpose, borrowing type and Company currency."""
	identity = ("requested_by", "requested_by_name", "requested_by_user")
	dimensions = ("borrower_type", "borrower", "purpose", "loan_type", "company", "currency")
	quantities = ("prepared_qty", "issued_qty", "returned_qty", "adjusted_qty", "sold_qty", "outstanding_qty")
	amounts = ("loan_value", "outstanding_value")
	totals = {}
	for row in data:
		key = (row.requested_by or row.requested_by_user, *(row.get(field) for field in dimensions))
		total = totals.setdefault(
			key,
			frappe._dict(
				{field: row.get(field) for field in (*identity, *dimensions)},
				loan_count=0,
				**{field: 0 for field in (*quantities, *amounts)},
			),
		)
		total.loan_count += 1
		for field in (*quantities, *amounts):
			total[field] += row.get(field) or 0
	keep = {*identity, *dimensions}
	summary_columns = [column for column in columns if column["fieldname"] in keep]
	summary_columns.append({"label": "Borrowings", "fieldname": "loan_count", "fieldtype": "Int", "width": 70})
	summary_columns += [column for column in columns if column["fieldname"] in (*quantities, *amounts)]
	return summary_columns, sorted(
		totals.values(),
		key=lambda row: tuple(
			row.get(field) or ""
			for field in ("company", "currency", "requested_by_name", "borrower", "purpose", "loan_type")
		),
	)
