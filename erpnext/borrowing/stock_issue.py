"""Issue stock against a submitted pick and require receiver confirmation before posting."""

from collections import Counter

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.borrowing.policy import actor_allowed
from erpnext.stock.doctype.pick_list.pick_identity import bundle_entries


def is_issue(doc):
	return (
		doc.doctype == "Stock Entry"
		and doc.get("purpose") == "Material Transfer"
		and doc.get("borrowing_source_doctype") == "Borrowing"
		and doc.get("is_borrowing_transaction")
		and doc.get("borrowing")
	)


def uses_stock_issue(loan):
	return bool(
		loan.loan_type == "Stock"
		and loan.get("material_request")
		and not loan.get("delivery_note")
		and frappe.db.get_value("Material Request", loan.material_request, "uses_responsible_borrowing_warehouse")
	)


def picked_rows(pick):
	from erpnext.borrowing.doctype.borrowing.borrowing_core import normalize_serials

	for row in pick.locations:
		parts = bundle_entries(row.get("serial_and_batch_bundle"))
		if not parts:
			yield row, row.storage_location, row.batch_no, normalize_serials(row.serial_no), flt(row.picked_qty)
			continue
		groups = {}
		for part in parts:
			key = (part.storage_location or row.storage_location, part.batch_no)
			group = groups.setdefault(key, [[], 0.0])
			if part.serial_no:
				group[0].append(part.serial_no)
			group[1] += abs(flt(part.qty))
		for (location, batch), (serials, qty) in groups.items():
			yield row, location, batch, serials, qty


@frappe.whitelist(methods=["POST"])
def prepare(borrowing):
	from erpnext.borrowing.doctype.borrowing import borrowing_core as core
	from erpnext.stock.doctype.storage_location.storage_location import get_default_storage_location

	loan = frappe.get_doc("Borrowing", borrowing)
	loan.check_permission("read")
	core.lock_material_request(loan.material_request)
	loan = frappe.get_doc("Borrowing", borrowing, for_update=True)
	if not actor_allowed("prepare_release", loan):
		frappe.throw(_("Only the warehouse team can prepare a borrowing issue."), frappe.PermissionError)
	frappe.has_permission("Stock Entry", "create", throw=True)
	if loan.docstatus != 1 or not uses_stock_issue(loan):
		frappe.throw(_("Prepare a transfer from a submitted Borrowing for an assigned warehouse."))
	if loan.stock_entry:
		existing = frappe.get_doc("Stock Entry", loan.stock_entry)
		if existing.docstatus < 2:
			existing.check_permission("read")
			return existing.name
	if not loan.pick_list:
		frappe.throw(_("Submit the Pick List first."))
	pick = frappe.get_doc("Pick List", loan.pick_list)
	if pick.docstatus != 1:
		frappe.throw(_("Submit the Pick List first."))
	core.validate_borrowing_pick_list(pick, require_picked_qty=True)
	items = {row.name: row for row in loan.items}
	entry = core.new_stock_entry(loan.company, "Material Transfer")
	entry.flags.ignore_permissions = False
	core.set_loan_transaction_source(entry, loan, loan)
	entry.pick_list = pick.name
	for row, location, batch, serials, qty in picked_rows(pick):
		item = items[row.borrowing_item]
		entry.append("items", {
			"item_code": row.item_code,
			"qty": qty,
			"uom": row.stock_uom,
			"stock_uom": row.stock_uom,
			"conversion_factor": 1,
			"transfer_qty": qty,
			"s_warehouse": row.warehouse,
			"storage_location": location,
			"t_warehouse": loan.customer_loan_warehouse,
			"to_storage_location": get_default_storage_location(loan.customer_loan_warehouse, row.item_code),
			"use_serial_batch_fields": 1,
			"batch_no": batch,
			"serial_no": "\n".join(serials) or None,
			"material_request": loan.material_request,
			"material_request_item": item.material_request_item,
			"borrowing_item": item.name,
			"pick_list_item": row.name,
		})
	entry.insert()
	loan.reload()
	loan.update_status()
	return entry.name


def _key(pick_row, item, warehouse, location, batch, serials, qty):
	return (pick_row, item, warehouse, location or None, batch or None, tuple(sorted(serials)), round(flt(qty), 9))


def validate_issue(doc, loan):
	from erpnext.borrowing.doctype.borrowing import borrowing_core as core

	request = frappe.get_doc("Material Request", loan.material_request)
	if request.docstatus != 1 or request.get("workflow_state") != "Submitted" or not uses_stock_issue(loan):
		frappe.throw(_("A borrowing transfer requires the approved request and its assigned warehouse."))
	loan.validate_responsible_borrowing_warehouse(request)
	if not loan.pick_list or doc.pick_list != loan.pick_list:
		frappe.throw(_("Use the submitted Pick List of this Borrowing."))
	pick = frappe.get_doc("Pick List", doc.pick_list)
	if pick.docstatus != 1 or pick.borrowing != loan.name:
		frappe.throw(_("Use the submitted Pick List of this Borrowing."))
	picked = {row.name: row for row in pick.locations}
	items = {row.name: row for row in loan.items}
	expected = Counter(
		_key(row.name, row.item_code, row.warehouse, location, batch, serials, qty)
		for row, location, batch, serials, qty in picked_rows(pick)
	)
	actual = Counter()
	for row in doc.items:
		source = picked.get(row.pick_list_item)
		item = items.get(row.borrowing_item)
		core.validate_loan_stock_entry_unit(row)
		if (
			not source or not item or source.borrowing_item != item.name
			or row.material_request != request.name or row.material_request_item != item.material_request_item
			or row.t_warehouse != loan.customer_loan_warehouse
		):
			frappe.throw(_("Each transfer row must match its Borrowing Item, Material Request and assigned warehouse."))
		grouped = {}
		for batch, serial, qty in core.transaction_row_entries(row):
			group = grouped.setdefault(batch, [[], 0.0])
			if serial:
				group[0].append(serial)
			group[1] += qty
		for batch, (serials, qty) in grouped.items():
			actual[_key(row.pick_list_item, row.item_code, row.s_warehouse, row.storage_location,
				batch, serials, qty)] += 1
	if actual != expected:
		frappe.throw(_("Transfer exactly the stock, locations, quantities and identifiers on the submitted Pick List."))


def require_receipt(doc, method=None):
	if not is_issue(doc):
		return
	loan = frappe.get_doc("Borrowing", doc.borrowing, for_update=True)
	for hook in frappe.get_hooks("borrowing_issue_receipt_guards"):
		if frappe.get_attr(hook)(doc, loan):
			return
	frappe.throw(_("The assigned receiver must confirm this transfer before it can post."), frappe.PermissionError)
