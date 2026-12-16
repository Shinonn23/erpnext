"""Issue stock against a submitted pick and require receiver confirmation before posting."""

from collections import Counter

import frappe
from frappe import _
from frappe.utils import flt

from erpnext.borrowing.policy import actor_allowed
from erpnext.stock.doctype.pick_list.pick_identity import bundle_entries

_LEGACY_PREPARE = object()
_NATIVE_ISSUE_SAVE = object()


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
	entry = _new_issue(loan, pick)
	entry.flags.borrowing_legacy_prepare = _LEGACY_PREPARE
	entry.insert()
	loan.reload()
	loan.update_status()
	return entry.name


def _new_issue(loan, pick):
	from erpnext.borrowing.doctype.borrowing import borrowing_core as core
	from erpnext.stock.doctype.storage_location.storage_location import get_default_storage_location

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
	return entry


def _issue_context(borrowing):
	"""Recheck creation rights and all source invariants without persisting links or documents."""
	from erpnext.borrowing.doctype.borrowing import borrowing_core as core

	loan = frappe.get_doc("Borrowing", borrowing)
	loan.check_permission("read")
	if not loan.material_request:
		frappe.throw(_("A borrowing transfer requires an approved Material Request."))
	request_name = loan.material_request
	core.lock_material_request(request_name)
	loan = frappe.get_doc("Borrowing", borrowing, for_update=True)
	if loan.material_request != request_name:
		frappe.throw(_("The Borrowing request changed. Reload it before preparing the transfer."))
	loan.check_permission("read")
	frappe.has_permission("Stock Entry", "create", throw=True)
	if not actor_allowed("prepare_release", loan):
		frappe.throw(_("Only the warehouse team can prepare a borrowing issue."), frappe.PermissionError)
	if loan.docstatus != 1 or not uses_stock_issue(loan):
		frappe.throw(_("Prepare a transfer from a submitted Borrowing for an assigned warehouse."))
	request = frappe.get_doc("Material Request", loan.material_request)
	request.check_permission("read")
	if request.docstatus != 1 or request.get("workflow_state") != "Submitted" or request.company != loan.company:
		frappe.throw(_("A borrowing transfer requires the approved request and its assigned warehouse."))
	loan.validate_responsible_borrowing_warehouse(request)
	if not loan.pick_list:
		frappe.throw(_("Submit the Pick List first."))
	pick = frappe.get_doc("Pick List", loan.pick_list)
	pick.check_permission("read")
	if pick.docstatus != 1 or pick.borrowing != loan.name:
		frappe.throw(_("Use the submitted Pick List of this Borrowing."))
	core.validate_borrowing_pick_list(pick, require_picked_qty=True, link_source=False)
	filters = {
		"borrowing": loan.name,
		"borrowing_source_doctype": "Borrowing",
		"purpose": "Material Transfer",
		"docstatus": ("<", 2),
	}
	existing = frappe.db.get_value("Stock Entry", filters, "name")
	if loan.stock_entry:
		linked = frappe.db.get_value("Stock Entry", loan.stock_entry, "docstatus")
		if linked in (0, 1):
			existing = loan.stock_entry
	return loan, pick, existing


@frappe.whitelist(methods=["POST"])
def make_stock_entry(borrowing):
	"""Open one existing transfer or an unsaved transfer for native Save."""
	loan, pick, existing = _issue_context(borrowing)
	if existing:
		entry = frappe.get_doc("Stock Entry", existing)
		entry.check_permission("read")
		if (
			not is_issue(entry)
			or entry.borrowing != loan.name
			or entry.get("borrowing_source_name") != loan.name
			or entry.company != loan.company
			or entry.pick_list != pick.name
		):
			frappe.throw(_("The existing Stock Entry does not match this Borrowing and its linked Pick List."))
	else:
		entry = _new_issue(loan, pick)
		validate_issue(entry, loan)
		# The browser receives business data, never authority from a system-generated marker.
		entry.is_system_generated = 0
		entry.set("__islocal", 1)
	return entry.as_dict()


def validate_new_issue(doc):
	"""Authorize every new browser or server issue again at Save, independent of client flags."""
	loan, pick, existing = _issue_context(doc.borrowing)
	if existing:
		frappe.throw(_("An active Stock Entry already exists for this Borrowing: {0}").format(existing))
	if (
		doc.company != loan.company
		or doc.get("borrowing_source_doctype") != "Borrowing"
		or doc.get("borrowing_source_name") != loan.name
		or doc.get("pick_list") != pick.name
	):
		frappe.throw(_("Use the submitted Borrowing and its linked Pick List."))
	validate_issue(doc, loan)
	if doc.flags.get("borrowing_legacy_prepare") is not _LEGACY_PREPARE:
		doc.flags.native_borrowing_issue_save = _NATIVE_ISSUE_SAVE


def update_saved_issue_status(doc, method=None):
	"""Refresh pickup status after native Save has inserted a fully validated borrowing issue."""
	if not is_issue(doc) or doc.flags.get("native_borrowing_issue_save") is not _NATIVE_ISSUE_SAVE:
		return
	from erpnext.borrowing.doctype.borrowing import borrowing_core as core

	core.update_borrowing_status(doc, method)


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
