# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json

import frappe
from frappe import _
from frappe.utils import cint, date_diff, flt, get_datetime, getdate, now_datetime

from erpnext.stock.serial_batch_bundle import get_batch_nos

_APPROVE_SHORT_SHELF_LIFE = object()
_APPROVAL_FIELDS = ("shelf_life_approved_by", "shelf_life_approved_at", "shelf_life_approved_batches")


def minimum_days(item_code):
	return cint(frappe.get_cached_value("Item", item_code, "min_remaining_shelf_life"))


def below_minimum(expiry, as_on, minimum):
	return bool(minimum > 0 and expiry and date_diff(expiry, as_on) < minimum)


def is_delivery_pick(doc):
	return doc.get("purpose") == "Delivery" or bool(doc.get("borrowing"))


def validate_pick(doc):
	as_on = getdate()
	check_minimum = is_delivery_pick(doc)
	approving = (getattr(doc, "flags", {}) or {}).get("shelf_life_approval") is _APPROVE_SHORT_SHELF_LIFE
	requested = bool(doc.get("borrowing") and (doc.get("shelf_life_override_reason") or "").strip())
	if not approving and any(doc.get(field) for field in _APPROVAL_FIELDS):
		frappe.throw(_("Use Approve Shelf Life and Submit to record a shelf-life approval."))
	approved = []

	def accept_short_batch(row, batch_no, qty, expiry, minimum):
		if not requested or (doc.get("docstatus") == 1 and not approving):
			return False
		if approving:
			for location, approved_qty in batch_quantities_by_location(row, batch_no, qty).items():
				approved.append(
					{
						"row": row.name,
						"item_code": row.item_code,
						"warehouse": row.warehouse,
						"storage_location": location,
						"batch_no": batch_no,
						"qty": approved_qty,
						"expiry": str(getdate(expiry)),
						"minimum": minimum,
					}
				)
		return True

	for row in doc.get("locations") or []:
		if row.item_code and flt(row.get("picked_qty")) > 0:
			validate_batches(
				row,
				as_on,
				minimum_days(row.item_code) if check_minimum else 0,
				allow_short=accept_short_batch,
			)
	if approving:
		if not approved:
			frappe.throw(_("This Pick List has no short shelf-life batches to approve."))
		doc.shelf_life_approved_by = frappe.session.user
		doc.shelf_life_approved_at = now_datetime()
		doc.shelf_life_approved_batches = json.dumps(approved, sort_keys=True)


def batch_quantities_by_location(row, batch_no, qty):
	from erpnext.stock.doctype.pick_list.pick_identity import bundle_entries

	if not row.get("serial_and_batch_bundle"):
		return {row.storage_location or "": qty}
	by_location = {}
	for part in bundle_entries(row.serial_and_batch_bundle):
		if part.batch_no == batch_no:
			location = part.storage_location or row.storage_location or ""
			by_location[location] = by_location.get(location, 0) + abs(flt(part.qty))
	return by_location


@frappe.whitelist(methods=["POST"])
def approve_borrowing_pick(name: str, modified: str):
	if "Stock Manager" not in frappe.get_roles():
		frappe.throw(_("Only a Stock Manager can approve short shelf life."), frappe.PermissionError)
	pick = frappe.get_doc("Pick List", name, for_update=True)
	pick.check_permission("write")
	pick.check_permission("submit")
	if pick.docstatus != 0 or not pick.borrowing:
		frappe.throw(_("Approve shelf life on a draft Borrowing Pick List."))
	if get_datetime(pick.modified) != get_datetime(modified):
		frappe.throw(_("The Pick List changed. Reload it and review the batches again."))
	if not (pick.shelf_life_override_reason or "").strip():
		frappe.throw(_("Enter a reason for the shelf-life exception."))

	pick.flags.shelf_life_approval = _APPROVE_SHORT_SHELF_LIFE
	pick.submit()
	return pick.name


def validate_stock_issue(entry):
	if (
		entry.voucher_type not in ("Delivery Note", "Sales Invoice", "POS Invoice", "Stock Entry")
		or flt(entry.actual_qty) >= 0
		or entry.is_cancelled
		or entry.get("via_landed_cost_voucher")
		or frappe.flags.get("stock_control_reposting")
		or not (entry.get("serial_and_batch_bundle") or entry.get("batch_no"))
	):
		return

	if entry.voucher_type == "Stock Entry":
		if is_putaway(entry):
			validate_batches(entry, entry.posting_date, 0)
		else:
			voucher = frappe.db.get_value(
				"Stock Entry",
				entry.voucher_no,
				["purpose", "borrowing_source_doctype", "borrowing", "pick_list"],
				as_dict=True,
			)
			if (
				voucher
				and voucher.purpose == "Material Transfer"
				and voucher.borrowing_source_doctype == "Borrowing"
			):
				validate_borrowing_issue(entry, voucher)
		return

	if entry.voucher_type != "POS Invoice":
		fields = ["is_return", "is_internal_customer", "represents_company"]
		if entry.voucher_type == "Delivery Note":
			fields.append("borrowing")
		voucher = frappe.db.get_value(entry.voucher_type, entry.voucher_no, fields, as_dict=True)
		if voucher and (
			voucher.is_return
			or (
				voucher.is_internal_customer
				and voucher.represents_company == entry.company
				and not voucher.get("borrowing")
			)
		):
			return
		if entry.voucher_type == "Delivery Note" and voucher and voucher.borrowing:
			validate_borrowing_issue(entry, voucher)
			return
	elif frappe.db.get_value("POS Invoice", entry.voucher_no, "is_return"):
		return

	validate_batches(entry, entry.posting_date, minimum_days(entry.item_code))


def validate_borrowing_issue(entry, voucher):
	def allow_short(row, batch_no, qty, expiry, minimum):
		return matches_approved_pick(row, voucher, batch_no, qty, expiry, minimum)

	validate_batches(entry, entry.posting_date, minimum_days(entry.item_code), allow_short=allow_short)


def matches_approved_pick(entry, voucher, batch_no, qty, expiry, minimum):
	if not voucher.borrowing or not entry.get("voucher_detail_no"):
		return False
	is_transfer = entry.voucher_type == "Stock Entry"
	fields = ["pick_list_item"] if is_transfer else ["pick_list_item", "against_pick_list"]
	link = frappe.db.get_value(
		f"{entry.voucher_type} {'Detail' if is_transfer else 'Item'}",
		{"name": entry.voucher_detail_no, "parent": entry.voucher_no},
		fields,
		as_dict=True,
	)
	if not link or not link.pick_list_item:
		return False
	pick_name = voucher.pick_list if is_transfer else link.against_pick_list
	if not pick_name:
		return False
	pick = frappe.db.get_value(
		"Pick List",
		pick_name,
		["docstatus", "company", "borrowing", "shelf_life_override_reason", *_APPROVAL_FIELDS],
		as_dict=True,
	)
	if (
		not pick
		or pick.docstatus != 1
		or pick.company != entry.company
		or pick.borrowing != voucher.borrowing
		or not all(pick.get(field) for field in _APPROVAL_FIELDS)
		or not (pick.shelf_life_override_reason or "").strip()
		or getdate(entry.posting_date) < getdate(pick.shelf_life_approved_at)
	):
		return False
	return any(
		approved["row"] == link.pick_list_item
		and approved["item_code"] == entry.item_code
		and approved["warehouse"] == entry.warehouse
		and approved["storage_location"] == (entry.storage_location or "")
		and approved["batch_no"] == batch_no
		and approved["expiry"] == str(getdate(expiry))
		and approved["minimum"] == minimum
		and 0 < round(qty, 9) <= round(approved["qty"], 9)
		for approved in json.loads(pick.shelf_life_approved_batches)
	)


def is_putaway(entry):
	from erpnext.stock.doctype.storage_location.storage_location import (
		PUTAWAY_LOCATION_TYPES,
		get_location_type,
		receiving_source_locations,
	)

	if not entry.get("voucher_detail_no"):
		return False
	target = frappe.db.get_value(
		"Stock Entry Detail", entry.voucher_detail_no, ["t_warehouse", "to_storage_location"], as_dict=True
	)
	return bool(
		target
		and get_location_type(target.to_storage_location, target.t_warehouse) in PUTAWAY_LOCATION_TYPES
		and receiving_source_locations(entry, entry.warehouse)
	)


def validate_batches(row, as_on, minimum, *, allow_short=None):
	bundle = row.get("serial_and_batch_bundle")
	batches = (
		get_batch_nos(bundle)
		if bundle
		else {row.get("batch_no"): {"qty": row.get("picked_qty") or row.get("actual_qty")}}
	)
	for batch_no, batch_qty in batches.items():
		if not batch_no:
			continue
		batch = frappe.get_cached_value("Batch", batch_no, ["disabled", "expiry_date"], as_dict=True)
		if not batch:
			continue
		if batch.disabled:
			frappe.throw(_("Batch {0} of Item {1} is disabled.").format(batch_no, row.item_code))
		if not batch.expiry_date:
			continue
		remaining = date_diff(batch.expiry_date, as_on)
		if remaining < 0:
			frappe.throw(_("Batch {0} of Item {1} has expired.").format(batch_no, row.item_code))
		if remaining < minimum:
			if allow_short and allow_short(
				row, batch_no, abs(flt(batch_qty.get("qty"))), batch.expiry_date, minimum
			):
				continue
			frappe.throw(
				_(
					"Batch {0} of Item {1} has {2} days of shelf life remaining on {3}. At least {4} days are required."
				).format(batch_no, row.item_code, remaining, as_on, minimum),
				title=_("Minimum Remaining Shelf Life"),
			)
