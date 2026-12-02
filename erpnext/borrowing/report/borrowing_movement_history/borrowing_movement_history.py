import json

import frappe
from frappe.desk.reportview import get_match_cond
from frappe.utils import add_days

from erpnext.borrowing.report.requester import (
	REQUEST_JOIN,
	insert_columns_after,
	requester_columns,
	requester_expressions,
	requester_select,
)
from erpnext.stock.serial_batch_bundle import get_batch_nos


def execute(filters=None):
	filters = frappe._dict(filters or {})
	values = {}
	asset_conditions = [
		"loan.docstatus = 1",
		"movement.docstatus = 1",
		"movement.is_borrowing_transaction = 1",
	]
	stock_conditions = ["loan.docstatus = 1", "entry.docstatus = 1", "entry.is_borrowing_transaction = 1"]
	delivery_conditions = [
		"loan.docstatus = 1",
		"entry.is_borrowing_transaction = 1",
		"""(entry.docstatus = 1 OR (entry.docstatus = 0 AND entry.is_return = 1
			AND entry.borrowing_return_resolution = 'Pending Investigation'))""",
	]
	conditions = (asset_conditions, stock_conditions, delivery_conditions)
	if match := get_match_cond("Borrowing").replace("`tabBorrowing`", "loan").strip():
		for clauses in conditions:
			clauses.append(match.removeprefix("and ").removeprefix("AND "))
	for method in (
		*frappe.get_hooks("permission_query_conditions", {}).get("Borrowing", []),
		*frappe.get_hooks("borrowing_register_query_conditions", []),
	):
		if condition := frappe.call(frappe.get_attr(method), frappe.session.user):
			for clauses in conditions:
				clauses.append(f"({condition.replace('`tabBorrowing`', 'loan')})")
	for field in ("company", "loan_type"):
		if filters.get(field):
			for clauses in conditions:
				clauses.append(f"loan.{field} = %({field})s")
			values[field] = filters[field]
	for bound, operator in (("from_date", ">="), ("to_date", "<=")):
		if filters.get(bound):
			if bound == "to_date":
				asset_conditions.append("movement.transaction_date < %(asset_to_date)s")
				values["asset_to_date"] = add_days(filters[bound], 1)
			else:
				asset_conditions.append(f"movement.transaction_date {operator} %({bound})s")
			stock_conditions.append(f"entry.posting_date {operator} %({bound})s")
			delivery_conditions.append(f"entry.posting_date {operator} %({bound})s")
			values[bound] = filters[bound]

	if filters.get("requested_by"):
		for clauses in conditions:
			clauses.append(f"{requester_expressions()[0]} = %(requested_by)s")
		values["requested_by"] = filters.requested_by
	if filters.get("item_code"):
		asset_conditions.append("item.asset_item_code = %(item_code)s")
		for clauses in (stock_conditions, delivery_conditions):
			clauses.append("item.item_code = %(item_code)s")
		values["item_code"] = filters.item_code
	if filters.get("warehouse"):
		asset_conditions.append("1 = 0")
		stock_conditions.append("%(warehouse)s IN (item.s_warehouse, item.t_warehouse)")
		delivery_conditions.append("%(warehouse)s IN (item.warehouse, item.target_warehouse)")
		values["warehouse"] = filters.warehouse

	asset_rows = frappe.db.sql(
		f"""SELECT movement.transaction_date, loan.name AS loan,
			loan.material_request, loan.loan_type, loan.borrower_type, loan.borrower, {requester_select()},
			'Asset Movement' AS source_doctype, movement.name AS source_document,
			CASE WHEN movement.purpose = 'Receipt' THEN 'Return' ELSE 'Issue' END AS action,
			item.asset_item_code AS item_code, asset.asset_name AS item_name,
			item.asset, asset.asset_serial_number, asset.source_serial_no,
			asset.source_batch_no AS batch_no, 1 AS qty,
			item.source_location AS from_location, item.target_location AS to_location,
			item.from_employee, item.to_employee, movement.company
		FROM `tabAsset Movement` movement
		JOIN `tabBorrowing` loan ON loan.name = movement.borrowing
		{REQUEST_JOIN}
		JOIN `tabAsset Movement Item` item ON item.parent = movement.name
		JOIN `tabAsset` asset ON asset.name = item.asset
		WHERE {" AND ".join(asset_conditions)}""",
		values,
		as_dict=True,
	)
	stock_rows = frappe.db.sql(
		f"""SELECT entry.posting_date AS transaction_date, loan.name AS loan,
			loan.material_request, loan.loan_type, loan.borrower_type, loan.borrower, {requester_select()},
			'Stock Entry' AS source_doctype, entry.name AS source_document,
			CASE WHEN entry.borrowing_source_doctype = 'Borrowing' AND entry.purpose = 'Material Transfer'
				THEN 'Issue'
				WHEN entry.borrowing_source_doctype = 'Borrowing' AND entry.purpose = 'Repack'
				AND COALESCE(item.serial_no, '') != '' THEN 'Serial Swap'
				WHEN entry.borrowing_source_doctype = 'Borrowing' AND entry.purpose = 'Repack' THEN 'Batch Swap'
				ELSE 'Adjustment' END AS action,
			item.item_code, product.item_name, NULL AS asset, NULL AS asset_serial_number,
			item.serial_no AS source_serial_no, item.batch_no, COALESCE(NULLIF(item.transfer_qty, 0), item.qty) AS qty,
			item.s_warehouse AS from_location, item.t_warehouse AS to_location,
			NULL AS from_employee, NULL AS to_employee, entry.company,
			pick.name AS pick_list, item.pick_list_item, item.serial_and_batch_bundle,
			pick.shelf_life_approved_by, pick.shelf_life_approved_at, pick.shelf_life_override_reason,
			pick.shelf_life_approved_batches
		FROM `tabStock Entry` entry
		JOIN `tabBorrowing` loan ON loan.name = entry.borrowing
		{REQUEST_JOIN}
		JOIN `tabStock Entry Detail` item ON item.parent = entry.name
		JOIN `tabItem` product ON product.name = item.item_code
		LEFT JOIN `tabPick List` pick ON pick.name = entry.pick_list AND pick.docstatus = 1
			AND pick.borrowing = loan.name AND pick.company = loan.company
		WHERE {" AND ".join(stock_conditions)}""",
		values,
		as_dict=True,
	)
	delivery_rows = frappe.db.sql(
		f"""SELECT entry.posting_date AS transaction_date, loan.name AS loan,
			loan.material_request, loan.loan_type, loan.borrower_type, loan.borrower, {requester_select()},
			'Delivery Note' AS source_doctype, entry.name AS source_document,
			CASE WHEN entry.docstatus = 0 THEN 'Pending Investigation'
				WHEN item.expected_return_serial IS NOT NULL AND item.expected_return_serial != '' THEN 'Serial Substitution'
				WHEN item.expected_return_batch IS NOT NULL AND item.expected_return_batch != '' THEN 'Batch Substitution'
				WHEN entry.is_return = 1 THEN 'Return' ELSE 'Issue' END AS action,
			item.item_code, product.item_name, NULL AS asset, NULL AS asset_serial_number,
			CASE WHEN entry.docstatus = 0 THEN entry.borrowing_reported_return_serial
				ELSE item.serial_no END AS source_serial_no,
			item.batch_no, CASE WHEN entry.docstatus = 0 THEN 0 ELSE ABS(item.stock_qty) END AS qty,
			CASE WHEN entry.is_return = 1 THEN item.target_warehouse ELSE item.warehouse END AS from_location,
			CASE WHEN entry.is_return = 1 THEN item.warehouse ELSE item.target_warehouse END AS to_location,
			NULL AS from_employee, NULL AS to_employee, entry.company,
			item.expected_return_batch, item.expected_return_serial, entry.borrowing_return_approved_by,
			entry.borrowing_return_approved_at, entry.return_reason, item.quality_inspection,
			inspection.status AS inspection_result,
			pick.name AS pick_list, item.pick_list_item, item.serial_and_batch_bundle,
			pick.shelf_life_approved_by, pick.shelf_life_approved_at, pick.shelf_life_override_reason,
			pick.shelf_life_approved_batches
		FROM `tabDelivery Note` entry
		JOIN `tabBorrowing` loan ON loan.name = entry.borrowing
		{REQUEST_JOIN}
		JOIN `tabDelivery Note Item` item ON item.parent = entry.name
		JOIN `tabItem` product ON product.name = item.item_code
		LEFT JOIN `tabQuality Inspection` inspection ON inspection.name = item.quality_inspection
		LEFT JOIN `tabPick List` pick ON pick.name = item.against_pick_list AND pick.docstatus = 1
			AND pick.borrowing = loan.name AND pick.company = loan.company AND entry.is_return = 0
		WHERE {" AND ".join(delivery_conditions)}""",
		values,
		as_dict=True,
	)
	data = asset_rows + stock_rows + delivery_rows
	for row in data:
		apply_shelf_life_audit(row)
	if filters.get("action"):
		data = [row for row in data if row.action == filters.action]
	if filters.get("shelf_life_exception_only"):
		data = [row for row in data if row.get("shelf_life_approved_by")]
	data.sort(key=lambda row: (str(row.transaction_date or ""), row.source_document or ""), reverse=True)
	columns = [
		{"label": "Date", "fieldname": "transaction_date", "fieldtype": "Datetime", "width": 145},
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
		{"label": "Type", "fieldname": "loan_type", "fieldtype": "Data", "width": 80},
		{"label": "Borrower Type", "fieldname": "borrower_type", "fieldtype": "Data", "width": 110},
		{
			"label": "Borrower",
			"fieldname": "borrower",
			"fieldtype": "Dynamic Link",
			"options": "borrower_type",
			"width": 170,
		},
		{"label": "Source Type", "fieldname": "source_doctype", "fieldtype": "Data", "width": 115},
		{
			"label": "Movement",
			"fieldname": "source_document",
			"fieldtype": "Dynamic Link",
			"options": "source_doctype",
			"width": 155,
		},
		{"label": "Action", "fieldname": "action", "fieldtype": "Data", "width": 90},
		{"label": "Pick List", "fieldname": "pick_list", "fieldtype": "Link", "options": "Pick List", "width": 155},
		{"label": "Item", "fieldname": "item_code", "fieldtype": "Link", "options": "Item", "width": 140},
		{"label": "Item / Asset Name", "fieldname": "item_name", "fieldtype": "Data", "width": 165},
		{"label": "Asset", "fieldname": "asset", "fieldtype": "Link", "options": "Asset", "width": 140},
		{"label": "Serial No", "fieldname": "source_serial_no", "fieldtype": "Data", "width": 135},
		{"label": "Batch", "fieldname": "batch_no", "fieldtype": "Link", "options": "Batch", "width": 105},
		{"label": "Batch Originally Lent", "fieldname": "expected_return_batch", "fieldtype": "Link", "options": "Batch", "width": 155},
		{"label": "Serial Originally Lent", "fieldname": "expected_return_serial", "fieldtype": "Link", "options": "Serial No", "width": 155},
		{"label": "Approved By", "fieldname": "borrowing_return_approved_by", "fieldtype": "Link", "options": "User", "width": 145},
		{"label": "Approved At", "fieldname": "borrowing_return_approved_at", "fieldtype": "Datetime", "width": 145},
		{"label": "Return Reason", "fieldname": "return_reason", "fieldtype": "Data", "width": 180},
		{"label": "Shelf-Life Exception Approved By", "fieldname": "shelf_life_approved_by", "fieldtype": "Data", "width": 145},
		{"label": "Shelf-Life Exception Approved At", "fieldname": "shelf_life_approved_at", "fieldtype": "Datetime", "width": 145},
		{"label": "Shelf-Life Exception Reason", "fieldname": "shelf_life_override_reason", "fieldtype": "Data", "width": 180},
		{"label": "Quality Inspection", "fieldname": "quality_inspection", "fieldtype": "Link", "options": "Quality Inspection", "width": 145},
		{"label": "Inspection Result", "fieldname": "inspection_result", "fieldtype": "Data", "width": 120},
		{"label": "Qty", "fieldname": "qty", "fieldtype": "Float", "width": 75},
		{"label": "From", "fieldname": "from_location", "fieldtype": "Data", "width": 145},
		{"label": "To", "fieldname": "to_location", "fieldtype": "Data", "width": 145},
		{
			"label": "From Employee",
			"fieldname": "from_employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 135,
		},
		{
			"label": "To Employee",
			"fieldname": "to_employee",
			"fieldtype": "Link",
			"options": "Employee",
			"width": 135,
		},
		{"label": "Company", "fieldname": "company", "fieldtype": "Link", "options": "Company", "width": 130},
	]
	columns = insert_columns_after(columns, "borrower", requester_columns())
	return columns, data


def apply_shelf_life_audit(row):
	snapshot = row.pop("shelf_life_approved_batches", None)
	pick_item = row.pop("pick_list_item", None)
	bundle = row.pop("serial_and_batch_bundle", None)
	if snapshot:
		batches = get_batch_nos(bundle) if bundle else (row.batch_no,)
		if any(
			approved["row"] == pick_item and approved["batch_no"] in batches
			for approved in json.loads(snapshot)
		):
			return
	for field in ("shelf_life_approved_by", "shelf_life_approved_at", "shelf_life_override_reason"):
		row.pop(field, None)
