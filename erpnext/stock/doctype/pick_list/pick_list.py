# Copyright (c) 2019, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
import re
from collections import OrderedDict, defaultdict
from itertools import groupby

import frappe
from frappe import _, bold
from frappe.model.document import Document
from frappe.model.mapper import map_child_doc
from frappe.query_builder import Case
from frappe.query_builder.custom import GROUP_CONCAT
from frappe.query_builder.functions import Coalesce, Locate, Replace, Sum
from frappe.utils import cint, cstr, floor, flt, get_link_to_form, now_datetime
from frappe.utils.nestedset import get_descendants_of
from pypika.terms import CustomFunction
from frappe.query_builder.functions import Round
from frappe.utils import ceil
from pypika.terms import ExistsCriterion

from erpnext.selling.doctype.sales_order.sales_order import (
	make_delivery_note as create_delivery_note_from_sales_order,
)
from erpnext.selling.doctype.sales_order.sales_order import (
	make_sales_invoice as create_sales_invoice_from_sales_order,
)
from erpnext.stock.doctype.packed_item.packed_item import (
	get_component_stock_qty_per_unit,
	get_ordered_qty_per_unit,
	get_packed_items_of_order_rows,
	get_product_bundle_items,
	pop_order_packed_item,
)
from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
	get_auto_batch_nos,
	get_available_serial_nos,
)
from erpnext.stock.doctype.storage_location.storage_location import is_receiving_location
from erpnext.stock.get_item_details import get_company_total_stock, get_conversion_factor
from erpnext.stock.serial_batch_bundle import (
	SerialBatchCreation,
	get_batches_from_bundle,
	get_serial_nos_from_bundle,
)
from erpnext.stock.utils import get_stock_balance
from erpnext.utilities.query import get_user_permission_conditions_qb
from erpnext.utilities.transaction_base import TransactionBase


class MissingWarehouseValidationError(frappe.ValidationError):
	pass


class IncorrectWarehouseValidationError(frappe.ValidationError):
	pass


# TODO: Prioritize SO or WO group warehouse


class PickList(TransactionBase):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.stock.doctype.pick_list_item.pick_list_item import PickListItem

		amended_from: DF.Link | None
		company: DF.Link
		consider_rejected_warehouses: DF.Check
		borrowing: DF.Link | None
		customer: DF.Link | None
		customer_name: DF.Data | None
		delivery_status: DF.Literal["Not Delivered", "Fully Delivered", "Partly Delivered"]
		for_qty: DF.Float
		group_same_items: DF.Check
		ignore_pricing_rule: DF.Check
		locations: DF.Table[PickListItem]
		material_request: DF.Link | None
		naming_series: DF.Literal["STO-PICK-.YYYY.-"]
		parent_warehouse: DF.Link | None
		per_delivered: DF.Percent
		pick_manually: DF.Check
		prompt_qty: DF.Check
		purpose: DF.Literal["Material Transfer for Manufacture", "Material Transfer", "Delivery"]
		scan_barcode: DF.Data | None
		scan_mode: DF.Check
		status: DF.Literal[
			"Draft", "Open", "Partly Delivered", "Partially Transferred", "Completed", "Cancelled", "Closed"
		]
		work_order: DF.Link | None
	# end: auto-generated types

	def __init__(self, *args, **kwargs):
		super().__init__(*args, **kwargs)
		self.status_updater = [
			{
				"source_dt": "Pick List Item",
				"target_dt": "Material Request Item",
				"target_field": "picked_qty",
				"target_parent_dt": "Material Request",
				"target_parent_field": "",
				"join_field": "material_request_item",
				"target_ref_field": "stock_qty",
				"source_field": "picked_qty",
				"validate_overflow": False,
			}
		]

	def onload(self) -> None:
		if frappe.get_cached_value("Stock Settings", None, "enable_stock_reservation"):
			if self.has_unreserved_stock():
				self.set_onload("has_unreserved_stock", True)

		if self.has_reserved_stock():
			self.set_onload("has_reserved_stock", True)

		if self.docstatus.is_draft() and not hasattr(self, "_action"):
			company = self.company

			for item in self.get("locations"):
				details = get_item_details(item.item_code, item.uom, item.warehouse, company)
				# validate sets it, from the ordered row when there is one
				details.pop("conversion_factor", None)
				item.update(details)

	def validate(self):
		from erpnext.stock.minimum_shelf_life import validate_pick
		from erpnext.stock.warehouse_policy import validate_document_policy

		validate_document_policy(self)
		self.keep_manual_picking()
		for row in self.locations:
			if (row.serial_no or row.batch_no) and not row.serial_and_batch_bundle:
				row.use_serial_batch_fields = 1
		self.validate_picked_serial_batch()
		self.validate_customer_demo_workflow()
		self.validate_borrowing()
		if self.docstatus == 0:
			validate_pick(self)
		self.validate_for_qty()
		self.validate_stock_qty()
		self.check_serial_no_status()
		self.validate_with_previous_doc()

	def keep_manual_picking(self):
		"""The automatic pick runs only from the Auto Pick button (Connect Diagnostics, Siwat, 5 Nov 2026, relayed by
		the user: one press picks everything; nothing picks on save). Pick Manually stays on and hidden, so a save
		never overwrites what the picker chose."""
		if self.docstatus == 0 and not cint(self.pick_manually):
			self.pick_manually = 1

	def validate_picked_serial_batch(self):
		"""Every picked row of a batch or serial item names what was picked, every time (Connect Diagnostics,
		Siwat, 5 Nov 2026, relayed by the user): the Batch No, and one Serial No per unit picked, or a Serial and
		Batch Bundle that carries them."""
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		if self.docstatus == 2 or getattr(self, "_action", None) == "update_after_submit":
			return
		problems = []
		for row in self.get("locations"):
			if flt(row.picked_qty) <= 0 or not row.item_code or row.get("serial_and_batch_bundle"):
				continue
			item = frappe.get_cached_value(
				"Item", row.item_code, ["has_batch_no", "has_serial_no"], as_dict=True
			)
			if not item:
				continue
			if item.has_batch_no and not row.batch_no:
				problems.append(
					_("Row {0}: enter the Batch No of {1}").format(row.idx, frappe.bold(row.item_code))
				)
			if item.has_serial_no:
				serials = [serial for serial in get_serial_nos(row.serial_no or "") if serial]
				if len(serials) != flt(row.picked_qty) or len(set(serials)) != len(serials):
					problems.append(
						_("Row {0}: enter one Serial No for each of the {1} {2} picked ({3} entered)").format(
							row.idx, flt(row.picked_qty), frappe.bold(row.item_code), len(set(serials))
						)
					)
		if problems:
			frappe.throw(problems, title=_("Enter the Batch and Serial Nos picked"), as_list=True)

	def validate_borrowing(self):
		if not self.get("borrowing"):
			if any(row.get("borrowing_item") for row in self.locations):
				frappe.throw(_("Borrowing Pick List rows must have a linked Borrowing"))
			return

		from erpnext.borrowing.doctype.borrowing.borrowing_core import validate_borrowing_pick_list

		validate_borrowing_pick_list(self)

	def validate_customer_demo_workflow(self):
		request_type = (
			frappe.db.get_value("Material Request", self.material_request, "material_request_type")
			if self.material_request
			else None
		)
		# A Demo row lent as Stock is picked for its Borrowing (Connect Diagnostics, Siwat, 5 Nov 2026).
		if (
			request_type == "Customer Demo"
			and self.pick_list_type != "Customer Demo - Asset Conversion"
			and not self.get("borrowing")
		):
			frappe.throw(
				_("Pick Lists linked to a Customer Demo request must use Customer Demo - Asset Conversion")
			)
		if self.pick_list_type == "Asset Conversion":
			self.validate_asset_conversion_workflow()
			return
		if self.pick_list_type != "Customer Demo - Asset Conversion":
			return
		if self.purpose != "Material Transfer" or not self.material_request:
			frappe.throw(
				_("Customer Demo - Asset Conversion requires Material Transfer and a Material Request")
			)
		request = frappe.db.get_value(
			"Material Request",
			self.material_request,
			["docstatus", "company", "material_request_type"],
			as_dict=True,
		)
		if (
			not request
			or request.docstatus != 1
			or request.company != self.company
			or request.material_request_type != "Customer Demo"
		):
			frappe.throw(_("Select a submitted Customer Demo request for the same Company"))
		if not self.locations:
			frappe.throw(_("Add the Stock Items needed to fulfill the Customer Demo request"))
		picked_by_request_item = defaultdict(float)
		for location in self.locations:
			request_item = frappe.db.get_value(
				"Material Request Item",
				location.material_request_item,
				["parent", "item_code", "item_type", "from_warehouse", "qty", "fulfilled_qty"],
				as_dict=True,
			)
			if (
				not request_item
				or request_item.parent != self.material_request
				or request_item.item_type != "Stock Item"
				or request_item.item_code != location.item_code
				or request_item.from_warehouse != location.warehouse
			):
				frappe.throw(
					_(
						"Pick List row {0} must match a Stock Item and Source Warehouse on the linked request"
					).format(location.idx)
				)
			picked_by_request_item[location.material_request_item] += flt(
				location.picked_qty or location.stock_qty
			)
			available_qty = flt(request_item.qty) - flt(request_item.fulfilled_qty)
			if picked_by_request_item[location.material_request_item] > max(available_qty, 0):
				frappe.throw(
					_("Pick List row {0}: Picked Qty exceeds the unfulfilled request quantity").format(
						location.idx
					)
				)

	def validate_asset_conversion_workflow(self):
		if self.purpose != "Material Transfer":
			frappe.throw(_("Asset Conversion Pick List requires Material Transfer"))
		if not self.locations:
			frappe.throw(_("Add the Stock Items to convert"))

		request = None
		if self.material_request:
			request = frappe.db.get_value(
				"Material Request",
				self.material_request,
				["docstatus", "company", "material_request_type"],
				as_dict=True,
			)
			if not request or request.docstatus != 1 or request.company != self.company:
				frappe.throw(_("Select a submitted Material Request for the same Company"))
			if request.material_request_type == "Customer Demo":
				frappe.throw(_("Customer Demo requests must use Customer Demo - Asset Conversion"))

		picked_by_request_item = defaultdict(float)
		for location in self.locations:
			if not frappe.db.get_value("Item", location.item_code, "is_stock_item"):
				frappe.throw(_("Pick List row {0} must be a Stock Item").format(location.idx))
			if not request:
				if location.material_request_item:
					frappe.throw(
						_("Pick List row {0} has a Material Request Item but no linked request").format(
							location.idx
						)
					)
				continue
			request_item = frappe.db.get_value(
				"Material Request Item",
				location.material_request_item,
				["parent", "item_code", "item_type", "from_warehouse", "qty", "stock_qty", "fulfilled_qty"],
				as_dict=True,
			)
			if (
				not request_item
				or request_item.parent != self.material_request
				or request_item.item_type != "Stock Item"
				or request_item.item_code != location.item_code
				or request_item.from_warehouse != location.warehouse
			):
				frappe.throw(
					_(
						"Pick List row {0} must match a Stock Item and Source Warehouse on the linked request"
					).format(location.idx)
				)
			picked_by_request_item[location.material_request_item] += flt(
				location.picked_qty or location.stock_qty
			)
			available_qty = flt(request_item.stock_qty or request_item.qty) - flt(request_item.fulfilled_qty)
			if picked_by_request_item[location.material_request_item] > max(available_qty, 0):
				frappe.throw(
					_("Pick List row {0}: Picked Qty exceeds the unfulfilled request quantity").format(
						location.idx
					)
				)

	def set_stock_qty(self):
		if not self.docstatus.is_draft() and getattr(self, "_action", None) != "submit":
			return

		conversion_factors = get_uom_conversion_factors(
			{row.item_code for row in self.locations if row.item_code}
		)
		ordered_conversion_factors = self.get_ordered_conversion_factors()
		for row in self.locations:
			if not row.item_code:
				continue

			stock_uom = frappe.get_cached_value("Item", row.item_code, "stock_uom")
			row.stock_uom = stock_uom
			row.uom = row.uom or stock_uom
			ordered_row = not row.product_bundle_item and (row.sales_order_item or row.material_request_item)
			if row.uom == stock_uom:
				row.conversion_factor = 1
			elif (ordered_row, row.item_code, row.uom) in ordered_conversion_factors:
				row.conversion_factor = ordered_conversion_factors[(ordered_row, row.item_code, row.uom)]
			elif (row.item_code, row.uom) in conversion_factors:
				row.conversion_factor = conversion_factors[(row.item_code, row.uom)]

			row.stock_qty = flt(flt(row.qty) * flt(row.conversion_factor), row.precision("stock_qty"))

	def get_ordered_conversion_factors(self) -> dict:
		"""Conversion factors of the Sales Order and Material Request rows, keyed by row name, item and UOM."""
		conversion_factors = {}
		for doctype, field in (
			("Sales Order Item", "sales_order_item"),
			("Material Request Item", "material_request_item"),
		):
			names = {row.get(field) for row in self.locations if row.get(field)}
			if not names:
				continue

			for row in frappe.get_all(
				doctype,
				filters={"name": ("in", list(names))},
				fields=["name", "item_code", "uom", "conversion_factor"],
			):
				conversion_factors[(row.name, row.item_code, row.uom)] = flt(row.conversion_factor)

		return conversion_factors

	def before_save(self):
		self.update_status()
		if not self.pick_manually:
			self.set_item_locations()

		if self.get("locations"):
			self.validate_sales_order_percentage()
			self.validate_warehouses()

	def validate_stock_qty(self):
		from erpnext.stock.doctype.batch.batch import get_batch_qty

		for row in self.get("locations"):
			if not row.picked_qty:
				continue

			if row.batch_no and row.picked_qty:
				batch_qty = get_batch_qty(
					row.batch_no,
					row.warehouse,
					row.item_code,
					inventory_dimensions_dict={"storage_location": row.storage_location}
					if row.storage_location
					else None,
				)

				if row.picked_qty > batch_qty:
					frappe.throw(
						_(
							"At Row #{0}: The picked quantity {1} for the item {2} is greater than available stock {3} for the batch {4} in the warehouse {5}. Please restock the item."
						).format(
							row.idx,
							row.picked_qty,
							row.item_code,
							batch_qty,
							row.batch_no,
							bold(row.warehouse),
						),
						title=_("Insufficient Stock"),
					)

				continue

			bin_qty = (
				get_stock_balance(
					row.item_code,
					row.warehouse,
					inventory_dimensions_dict={"storage_location": row.storage_location},
				)
				if row.storage_location
				else flt(
					frappe.db.get_value(
						"Bin",
						{"item_code": row.item_code, "warehouse": row.warehouse},
						"actual_qty",
					)
				)
			)

			if row.picked_qty > bin_qty:
				frappe.throw(
					_(
						"At Row #{0}: The picked quantity {1} for the item {2} is greater than available stock {3} in the warehouse {4}."
					).format(row.idx, row.picked_qty, bold(row.item_code), bin_qty, bold(row.warehouse)),
					title=_("Insufficient Stock"),
				)

	def get_qty_to_pick(self, row):
		if row.picked_qty or self.scan_mode or not self.docstatus.is_submitted():
			return flt(row.picked_qty)

		return flt(row.stock_qty)

	def validate_warehouses(self):
		for location in self.locations:
			if not location.warehouse:
				frappe.throw(
					_("Row {0}: Warehouse is required").format(location.idx),
					title=_("Missing Warehouse"),
					exc=MissingWarehouseValidationError,
				)

			company = frappe.get_cached_value("Warehouse", location.warehouse, "company")

			if company != self.company:
				frappe.throw(
					_(
						"Row {0}: Warehouse {1} is linked to company {2}. Please select a warehouse belonging to company {3}."
					).format(
						location.idx,
						frappe.bold(location.warehouse),
						frappe.bold(company),
						frappe.bold(self.company),
					),
					title=_("Incorrect Warehouse"),
					exc=IncorrectWarehouseValidationError,
				)

			if location.storage_location:
				from erpnext.stock.doctype.storage_location.storage_location import (
					validate_storage_location_warehouse,
				)

				validate_storage_location_warehouse(
					location.storage_location, location.warehouse, item_code=location.item_code
				)

	def check_serial_no_status(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		for row in self.get("locations"):
			if row.storage_location and row.serial_and_batch_bundle:
				bundle_storage_locations = frappe.get_all(
					"Serial and Batch Entry",
					filters={"parent": row.serial_and_batch_bundle},
					pluck="storage_location",
				)
				if any(
					storage_location != row.storage_location for storage_location in bundle_storage_locations
				):
					frappe.throw(
						_("Serial and Batch Bundle at Row #{0} does not match Storage Location {1}.").format(
							row.idx, frappe.bold(row.storage_location)
						)
					)

			if not row.serial_no:
				continue

			picked_serial_nos = get_serial_nos(row.serial_no)
			if row.storage_location:
				available_serial_nos = get_available_serial_nos(
					frappe._dict(
						{
							"item_code": row.item_code,
							"warehouse": row.warehouse,
							"company": self.company,
							"based_on": frappe.get_single_value(
								"Stock Settings", "pick_serial_and_batch_based_on"
							),
							"posting_datetime": now_datetime(),
							"inventory_dimensions_dict": {"storage_location": row.storage_location},
						}
					)
				)
				validated_serial_nos = [serial.serial_no for serial in available_serial_nos]
			else:
				validated_serial_nos = frappe.get_all(
					"Serial No",
					filters={"name": ("in", picked_serial_nos), "warehouse": row.warehouse},
					pluck="name",
				)

			incorrect_serial_nos = set(picked_serial_nos) - set(validated_serial_nos)
			if incorrect_serial_nos:
				frappe.throw(
					_("The Serial No at Row #{0}: {1} is not available in warehouse {2}.").format(
						row.idx, ", ".join(incorrect_serial_nos), row.warehouse
					),
					title=_("Incorrect Warehouse"),
				)

	def validate_with_previous_doc(self):
		super().validate_with_previous_doc(
			{
				"Sales Order": {
					"ref_dn_field": "sales_order",
					"compare_fields": [
						["company", "="],
					],
				},
			}
		)

	def validate_sales_order_percentage(self):
		# set percentage picked in SO
		for location in self.get("locations"):
			if (
				location.sales_order
				and frappe.db.get_value("Sales Order", location.sales_order, "per_picked", cache=True) == 100
			):
				frappe.throw(
					_("Row #{}: item {} has been picked already.").format(location.idx, location.item_code)
				)

	def before_submit(self):
		from erpnext.stock.minimum_shelf_life import validate_pick

		self.validate_sales_order()
		self.validate_picked_items()
		validate_pick(self)
		if self.get("borrowing"):
			self.validate_stock_qty()
			from erpnext.borrowing.doctype.borrowing.borrowing_core import validate_borrowing_pick_list

			validate_borrowing_pick_list(self, require_picked_qty=True)

	def before_cancel(self):
		if self.status == "Closed" and not self.orders_all_cancelled():
			frappe.throw(_("Closed Pick List cannot be cancelled. Reopen it to cancel."))

		from erpnext.stock.warehouse_policy import validate_document_policy

		validate_document_policy(self)
		if self.get("borrowing"):
			from erpnext.borrowing.doctype.borrowing.borrowing_core import validate_borrowing_pick_list

			validate_borrowing_pick_list(self, cancelling=True)

	def orders_all_cancelled(self) -> bool:
		"""A Closed pick with a cancelled order can never be reopened (Reopen refuses a cancelled order), so it may
		be cancelled as it is, whatever its other orders are."""
		orders = {row.sales_order for row in self.get("locations") if row.get("sales_order")}
		for order in orders:
			values = frappe.db.get_value("Sales Order", order, ["status", "docstatus"], as_dict=True)
			if values and (values.docstatus == 2 or values.status == "Cancelled"):
				return True
		return False

	def validate_sales_order(self):
		"""Raises an exception if the `Sales Order` has reserved stock."""

		if self.purpose != "Delivery":
			return

		for so in {location.sales_order for location in self.locations if location.sales_order}:
			validate_no_reserved_stock(so)

	def validate_picked_items(self):
		for item in self.locations:
			if self.scan_mode and item.picked_qty < item.stock_qty:
				frappe.throw(
					_(
						"Row {0} picked quantity is less than the required quantity, additional {1} {2} required."
					).format(item.idx, item.stock_qty - item.picked_qty, item.stock_uom),
					title=_("Pick List Incomplete"),
				)

			if not self.scan_mode and not item.picked_qty:
				# if the user has not entered any picked qty, set it to stock_qty, before submit
				item.picked_qty = item.stock_qty

	def validate_picked_serial_and_batch(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		bundle_qty = self.get_bundle_qty()
		for row in self.locations:
			selected_qty = bundle_qty.get(row.serial_and_batch_bundle) or len(get_serial_nos(row.serial_no))
			precision = row.precision("picked_qty")
			if selected_qty and flt(selected_qty, precision) != flt(row.picked_qty, precision):
				frappe.throw(
					_(
						"Row #{0}: the selected serial / batch qty is {1} but the picked qty is {2}. Select only what was picked."
					).format(row.idx, selected_qty, row.picked_qty),
					title=_("Selected Qty Does Not Match Picked Qty"),
				)

	def get_bundle_qty(self):
		bundles = [row.serial_and_batch_bundle for row in self.locations if row.serial_and_batch_bundle]
		if not bundles:
			return {}

		return {
			bundle.name: abs(bundle.total_qty)
			for bundle in frappe.get_all(
				"Serial and Batch Bundle",
				filters={"name": ("in", bundles)},
				fields=["name", "total_qty"],
			)
		}

	def on_submit(self):
		self.validate_serial_and_batch_bundle()
		self.make_bundle_using_old_serial_batch_fields()
		self.update_status()
		self.update_reference_qty()
		self.update_bundle_picked_qty()
		self.update_sales_order_picking_status()
		self.update_picked_qty_in_work_order()
		self.update_prevdoc_status()
		if self.get("borrowing"):
			from erpnext.borrowing.doctype.borrowing.borrowing_core import (
				update_borrowing_pick_list_status,
			)

			update_borrowing_pick_list_status(self)

	@frappe.whitelist()
	def make_stock_to_asset_conversion(self):
		self.check_permission("read")
		if (
			self.docstatus != 1
			or self.purpose != "Material Transfer"
			or self.pick_list_type not in ("Customer Demo - Asset Conversion", "Asset Conversion")
		):
			frappe.throw(
				_("Submit an Asset Conversion Pick List before creating a Stock to Asset Conversion")
			)
		if self.pick_list_type == "Customer Demo - Asset Conversion" and not self.material_request:
			frappe.throw(_("Customer Demo Pick List must be linked to a Material Request"))
		request = frappe.get_doc("Material Request", self.material_request) if self.material_request else None
		if request and (request.docstatus != 1 or request.company != self.company):
			frappe.throw(_("Pick List must be linked to a submitted Material Request for the same Company"))
		if (
			request
			and self.pick_list_type == "Customer Demo - Asset Conversion"
			and request.material_request_type != "Customer Demo"
		):
			frappe.throw(_("Customer Demo Pick List must use a Customer Demo request"))
		existing = frappe.db.get_value(
			"Stock to Asset Conversion", {"pick_list": self.name, "docstatus": ["<", 2]}, "name"
		)
		if existing:
			return frappe.get_doc("Stock to Asset Conversion", existing).as_dict()
		frappe.throw(_("Create Stock to Asset Conversions directly without a Pick List."))

	def make_bundle_using_old_serial_batch_fields(self):
		from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos

		for row in self.locations:
			if (not row.serial_no and not row.batch_no) or row.serial_and_batch_bundle:
				continue

			if not row.use_serial_batch_fields and (row.serial_no or row.batch_no):
				frappe.throw(_("Please enable Use Old Serial / Batch Fields to make_bundle"))

			if row.use_serial_batch_fields and (not row.serial_and_batch_bundle):
				sn_doc = SerialBatchCreation(
					{
						"item_code": row.item_code,
						"warehouse": row.warehouse,
						"storage_location": row.storage_location,
						"voucher_type": self.doctype,
						"voucher_no": self.name,
						"voucher_detail_no": row.name,
						"qty": row.picked_qty,
						"type_of_transaction": "Outward",
						"company": self.company,
						"serial_nos": get_serial_nos(row.serial_no) if row.serial_no else None,
						"batches": frappe._dict({row.batch_no: row.picked_qty}) if row.batch_no else None,
						"batch_no": row.batch_no,
					}
				).make_serial_and_batch_bundle()

				row.serial_and_batch_bundle = sn_doc.name
				row.db_set("serial_and_batch_bundle", sn_doc.name)

	def on_update_after_submit(self) -> None:
		if self.status == "Closed":
			frappe.throw(_("A closed Pick List cannot be changed. Reopen it first."))

		if self.has_reserved_stock():
			msg = _(
				"The Pick List having Stock Reservation Entries cannot be updated. If you need to make changes, we recommend canceling the existing Stock Reservation Entries before updating the Pick List."
			)
			frappe.throw(msg)

	def on_cancel(self):
		self.ignore_linked_doctypes = tuple(
			set(self.get("ignore_linked_doctypes") or ())
			| {
				"Serial and Batch Bundle",
				"Stock Reservation Entry",
				"Delivery Note",
			}
		)

		self.cancel_open_stock_reservation_entries()
		self.update_status()
		self.update_reference_qty()
		self.update_bundle_picked_qty()
		self.update_sales_order_picking_status()
		self.update_picked_qty_in_work_order()
		self.delink_serial_and_batch_bundle()
		self.update_prevdoc_status()
		if self.get("borrowing"):
			from erpnext.borrowing.doctype.borrowing.borrowing_core import (
				update_borrowing_pick_list_status,
			)

			update_borrowing_pick_list_status(self)

	def cancel_open_stock_reservation_entries(self):
		from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
			cancel_stock_reservation_entries,
		)

		cancel_stock_reservation_entries(
			from_voucher_type="Pick List", from_voucher_no=self.name, notify=False
		)

	def delink_serial_and_batch_bundle(self):
		for row in self.locations:
			if (
				row.serial_and_batch_bundle
				and frappe.db.get_value("Serial and Batch Bundle", row.serial_and_batch_bundle, "docstatus")
				== 1
			):
				frappe.db.set_value(
					"Serial and Batch Bundle",
					row.serial_and_batch_bundle,
					{"is_cancelled": 1, "voucher_no": ""},
				)

				frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle).cancel()
				row.db_set("serial_and_batch_bundle", None)

	def on_update(self):
		if self.get("locations"):
			self.linked_serial_and_batch_bundle()

	def linked_serial_and_batch_bundle(self):
		for row in self.get("locations"):
			if row.serial_and_batch_bundle:
				frappe.get_doc(
					"Serial and Batch Bundle", row.serial_and_batch_bundle
				).set_serial_and_batch_values(self, row)

	def on_trash(self):
		self.remove_serial_and_batch_bundle()

	def remove_serial_and_batch_bundle(self):
		for row in self.locations:
			if row.serial_and_batch_bundle:
				frappe.delete_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)

	def validate_serial_and_batch_bundle(self):
		for row in self.locations:
			if row.serial_and_batch_bundle:
				doc = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
				if doc.docstatus == 0:
					doc.submit()

	def can_be_closed(self) -> bool:
		"""A submitted Delivery Pick List of Sales Order goods that is still open: not a Borrowing's, not delivered
		completely."""
		return (
			self.docstatus == 1
			and self.purpose == "Delivery"
			and not self.get("borrowing")
			and self.status in ("Open", "Partly Delivered")
		)

	def close(self):
		"""Status > Close (Connect Diagnostics, Siwat, 17 Nov 2026): the Pick List stops holding stock, as a closed
		Sales Order stops holding its quantities. Its Stock Reservation Entries are cancelled first, so a refusal
		of that leaves the Pick List open. The record, its Quality Inspections and its Delivery Notes stay."""
		if not self.can_be_closed():
			frappe.throw(
				_(
					"Only a submitted Delivery Pick List that is Open or Partly Delivered can be closed, not {0}."
				).format(_(self.status))
			)

		record_released_reservations(self)
		if self.has_reserved_stock():
			self.cancel_stock_reservation_entries(notify=False)

		self.db_set("status", "Closed")
		self.update_reference_qty()
		recount_bundle_picked_qty(self)
		self.update_sales_order_picking_status()
		self.update_prevdoc_status()
		self.add_comment("Label", _("Closed"))

	def reopen(self):
		"""Status > Reopen: the Pick List holds its stock again. Refused, with nothing reserved, naming each row
		that is short, when what it picked is no longer there for it."""
		if self.docstatus != 1 or self.status != "Closed":
			frappe.throw(_("Only a closed Pick List can be reopened."))

		# the life of a pick follows its order: an order that is Closed or Cancelled cannot deliver
		for order in sorted({row.sales_order for row in self.get("locations") if row.get("sales_order")}):
			order_status = frappe.db.get_value("Sales Order", order, ["status", "docstatus"], as_dict=True)
			if order_status and (order_status.docstatus == 2 or order_status.status == "Cancelled"):
				frappe.throw(_("Sales Order {0} is cancelled.").format(frappe.bold(order)))
			if order_status and order_status.status == "Closed":
				frappe.throw(_("Reopen Sales Order {0} first.").format(frappe.bold(order)))
			if order_fully_delivered(order):
				frappe.throw(_("Sales Order {0} is fully delivered.").format(frappe.bold(order)))

		shortages = get_reopen_shortages(self)
		if shortages:
			frappe.throw(
				_("Pick List {0} cannot be reopened, the stock it picked is no longer free:").format(
					self.name
				)
				+ "<br>"
				+ "<br>".join(shortages),
				title=_("Not Enough Stock"),
			)

		over = get_reopen_over_picks(self)
		if over:
			frappe.throw(
				_("Pick List {0} cannot be reopened, its Sales Order needs less than is picked:").format(
					self.name
				)
				+ "<br>"
				+ "<br>".join(over),
				title=_("Already Picked"),
			)

		had_reservations = was_reserved_by(self.name)
		self.db_set("status", "Open")
		self.update_status()
		self.update_reference_qty()
		recount_bundle_picked_qty(self)
		self.update_sales_order_picking_status()
		self.update_prevdoc_status()
		if had_reservations and frappe.get_cached_value("Stock Settings", None, "enable_stock_reservation"):
			self.reload()
			self.create_stock_reservation_entries(notify=False)
			short = get_reopen_unreserved(self)
			if short:
				# the reservation is all or nothing: the request is rolled back, nothing stays reserved
				frappe.throw(
					_("Pick List {0} cannot be reopened, its stock could not be reserved in full:").format(
						self.name
					)
					+ "<br>"
					+ "<br>".join(short),
					title=_("Not Enough Stock"),
				)
		self.add_comment("Label", _("Reopened"))

	def update_status(self, status=None, update_modified=True):
		if not status:
			status = self.get_status().get("status")

		if status:
			self.db_set("status", status)

	def stock_entry_exists(self):
		if self.docstatus != 1:
			return False

		if self.purpose == "Delivery":
			return False

		return stock_entry_exists(self.name)

	def get_transfer_status(self):
		"""Return the pick list's transfer progress based on how much of the picked qty has been
		moved into submitted Stock Entries (tracked on Pick List Item.transferred_qty).

		Only applies to purposes that move stock via Stock Entry; the Delivery purpose is tracked
		via delivery_status instead. Returns "Completed", "Partially Transferred" or None."""
		if self.purpose == "Delivery":
			return None

		total_picked = sum(flt(row.picked_qty) for row in self.locations)
		if not total_picked:
			return None

		total_transferred = sum(flt(row.transferred_qty) for row in self.locations)
		if total_transferred <= 0:
			return None

		if all(flt(row.transferred_qty) >= flt(row.picked_qty) for row in self.locations):
			return "Completed"

		return "Partially Transferred"

	def is_fully_transferred(self):
		return self.get_transfer_status() == "Completed"

	def is_partially_transferred(self):
		return self.get_transfer_status() == "Partially Transferred"

	def update_reference_qty(self):
		packed_items = []
		so_items = []

		for item in self.locations:
			if item.product_bundle_item:
				packed_items.append(item.product_bundle_item)
			elif item.sales_order_item:
				so_items.append(item.sales_order_item)

		if packed_items:
			self.update_packed_items_qty(packed_items)

		if so_items:
			self.update_sales_order_item_qty(so_items)

	def update_packed_items_qty(self, packed_items):
		picked_items = get_picked_items_qty(packed_items, contains_packed_items=True)
		self.validate_picked_qty(picked_items, "Packed Item")

		doc_updates = {item: {"picked_qty": 0} for item in set(packed_items)}
		for d in picked_items:
			doc_updates[d.product_bundle_item] = {"picked_qty": flt(d.picked_qty)}

		if doc_updates:
			frappe.db.bulk_update("Packed Item", doc_updates, update_modified=False)

	def update_sales_order_item_qty(self, so_items):
		picked_items = get_picked_items_qty(so_items)
		self.validate_picked_qty(picked_items)

		doc_updates = {item: {"picked_qty": 0} for item in set(so_items)}
		for d in picked_items:
			doc_updates[d.sales_order_item] = {"picked_qty": flt(d.picked_qty)}

		if doc_updates:
			frappe.db.bulk_update("Sales Order Item", doc_updates, update_modified=False)

	def update_sales_order_picking_status(self) -> None:
		sales_orders = []
		for row in self.locations:
			if row.sales_order and row.sales_order not in sales_orders:
				sales_orders.append(row.sales_order)

		for sales_order in sales_orders:
			frappe.get_doc("Sales Order", sales_order, for_update=True).update_picking_status()

	def update_picked_qty_in_work_order(self):
		if not self.work_order:
			return

		frappe.get_doc("Work Order", self.work_order).update_picked_qty_for_required_items()

	@frappe.whitelist(methods=["POST"])
	def create_stock_reservation_entries(self, notify=True) -> None:
		"""Creates Stock Reservation Entries for Sales Order Items against Pick List.

		A bundle component reserves against its Packed Item, because the bundle itself
		is a non-stock Sales Order Item and can never hold reserved stock.
		"""
		self.check_permission("write")

		delivered, moved, held = {}, {}, {}
		if self.status == "Closed":
			frappe.throw(_("Closed Pick List cannot reserve stock. Reopen it first."))
		if self.status in ("Open", "Partly Delivered"):
			# what a Close or a delivery left: only what is still to deliver is reserved, never a delivered unit
			from erpnext.stock.outgoing_inspection import rejected_moved_by_row

			delivered = delivered_by_row(self)
			moved = rejected_moved_by_row(self.name)
			held = open_reservations_by_row(self.name)

		so_items_details_map = {}
		for location in self.locations:
			if location.warehouse and location.sales_order and location.sales_order_item:
				item_details = {
					"sales_order_item": location.product_bundle_item or location.sales_order_item,
					"item_code": location.item_code,
					"warehouse": location.warehouse,
					"qty_to_reserve": self.qty_to_reserve(location, delivered, moved, held),
					"from_voucher_no": location.parent,
					"from_voucher_detail_no": location.name,
					"serial_and_batch_bundle": location.serial_and_batch_bundle,
				}
				so_items_details_map.setdefault(location.sales_order, []).append(item_details)

		if so_items_details_map:
			for so, items_details in so_items_details_map.items():
				so_doc = frappe.get_doc("Sales Order", so)
				so_doc._create_stock_reservation_entries(
					items_details=items_details,
					from_voucher_type="Pick List",
					notify=notify,
				)

	def qty_to_reserve(self, location, delivered, moved, held) -> float:
		"""Still to deliver (picked less delivered, less what a rejected movement took out) less what is held now."""
		if location.name in delivered:
			needed = flt(location.picked_qty) - delivered[location.name] - moved.get(location.name, 0)
			return max(needed, 0) - held.get(location.name, 0)
		return flt(location.picked_qty) - flt(location.stock_reserved_qty)

	@frappe.whitelist(methods=["POST"])
	def cancel_stock_reservation_entries(self, notify=True) -> None:
		"""Cancel Stock Reservation Entries for Sales Order Items created against Pick List."""
		self.check_permission("write")

		from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
			cancel_stock_reservation_entries,
		)

		cancel_stock_reservation_entries(
			from_voucher_type="Pick List", from_voucher_no=self.name, notify=notify
		)

	def validate_picked_qty(self, data, ordered_doctype="Sales Order Item"):
		allowance = 1 + flt(frappe.get_single_value("Stock Settings", "over_picking_allowance")) / 100
		qty_field = "qty" if ordered_doctype == "Packed Item" else "stock_qty"
		reference_field = "product_bundle_item" if ordered_doctype == "Packed Item" else "sales_order_item"
		ordered_qty = dict(
			frappe.get_all(
				ordered_doctype,
				filters={"name": ("in", [row.get(reference_field) for row in data])},
				fields=["name", qty_field],
				as_list=True,
			)
		)

		for row in data:
			ordered = flt(ordered_qty.get(row.get(reference_field)))
			if ordered and flt(row.picked_qty, 6) > flt(ordered * allowance, 6):
				frappe.throw(
					_(
						"You are picking more than required quantity for the item {0}. Check if there is any other pick list created for the sales order {1}."
					).format(row.item_code, row.sales_order)
				)

	@frappe.whitelist(methods=["POST"])
	def set_item_locations(self, save=False):
		"""The Auto Pick button: fill every row's warehouse, storage location, batch and serial numbers."""
		# gate up front, but only for a saved list: the mappers reach this on an unsaved one.
		# Test the record, not is_new() -- `__islocal` arrives in the client's own JSON.
		if self.name and frappe.db.exists("Pick List", self.name):
			self.check_permission("write")
		self.validate_for_qty()
		items = self.aggregate_item_qty()
		picked_items_details = self.get_picked_items_details(items)
		self.item_location_map = frappe._dict()

		from_warehouses = []
		if self.parent_warehouse:
			from_warehouses = [self.parent_warehouse]

		elif self.work_order:
			root_warehouse = frappe.db.get_value(
				"Warehouse", {"company": self.company, "parent_warehouse": ["IS", "NOT SET"], "is_group": 1}
			)

			from_warehouses = [root_warehouse]

		if from_warehouses:
			from_warehouses.extend(get_descendants_of("Warehouse", from_warehouses[0]))

		item_warehouse_dict = frappe._dict()
		if self.work_order:
			item_warehouse_list = frappe.get_all(
				"Work Order Item",
				filters={"parent": self.work_order},
				fields=["item_code", "source_warehouse"],
			)
			if item_warehouse_list:
				item_warehouse_dict = {item.item_code: item.source_warehouse for item in item_warehouse_list}

		# Create replica before resetting, to handle empty table on update after submit.
		locations_replica = self.get("locations")
		own_vouchers = self.get_own_vouchers()

		# reset
		reset_rows = []
		for row in self.get("locations"):
			if not row.picked_qty:
				reset_rows.append(row)

		for row in reset_rows:
			self.remove(row)

		updated_locations = frappe._dict()
		len_idx = len(self.get("locations")) or 0
		excluded_warehouses = self.get_excluded_warehouses()
		for item_doc in items:
			item_code = item_doc.item_code
			storage_location = item_doc.get("storage_location")
			availability_key = (item_code, storage_location or "")
			priority_warehouses = []

			source_warehouse = item_doc.get("warehouse") or item_warehouse_dict.get(item_code)
			if self.work_order and source_warehouse:
				priority_warehouses = [source_warehouse]
				priority_warehouses.extend(get_descendants_of("Warehouse", source_warehouse))
				from_warehouses = list(dict.fromkeys(priority_warehouses + from_warehouses))

			if storage_location:
				storage_location_warehouse = frappe.get_cached_value(
					"Storage Location", storage_location, "warehouse"
				)
				available_warehouses = [storage_location_warehouse]
			else:
				available_warehouses = from_warehouses

			if availability_key not in self.item_location_map:
				self.item_location_map[availability_key] = get_available_item_locations(
					item_code,
					available_warehouses,
					self.item_count_map.get(availability_key),
					self.company,
					picked_item_details=picked_items_details.get(item_code),
					consider_rejected_warehouses=self.consider_rejected_warehouses,
					priority_warehouses=priority_warehouses,
					inventory_dimensions_dict={"storage_location": storage_location}
					if storage_location
					else None,
				)

			locations = get_items_with_location_and_quantity(
				item_doc, self.item_location_map, self.docstatus, availability_key
			)

			item_doc.idx = None
			item_doc.name = None

			for row in locations:
				location = item_doc.as_dict()
				location.update(row)
				key = (
					location.item_code,
					location.warehouse,
					location.storage_location,
					location.uom,
					location.batch_no,
					location.serial_no,
					location.sales_order_item or location.material_request_item,
					location.product_bundle_item,
				)

				if key not in updated_locations:
					updated_locations.setdefault(key, location)
				else:
					updated_locations[key].qty += location.qty
					updated_locations[key].stock_qty += location.stock_qty

		for location in updated_locations.values():
			if location.picked_qty > location.stock_qty:
				location.picked_qty = location.stock_qty

			len_idx += 1
			location.idx = len_idx
			self.append("locations", location)

		# If table is empty on update after submit, set stock_qty, picked_qty to 0 so that indicator is red
		# and give feedback to the user. This is to avoid empty Pick Lists.
		if not self.get("locations") and self.docstatus == 1:
			for location in locations_replica:
				location.stock_qty = 0
				location.picked_qty = 0

				len_idx += 1
				location.idx = len_idx
				self.append("locations", location)

			frappe.msgprint(
				_(
					"Please Restock Items and Update the Pick List to continue. To discontinue, cancel the Pick List."
				),
				title=_("Out of Stock"),
				indicator="red",
			)

		if save:
			self.save()

	def get_excluded_warehouses(self) -> set:
		excluded = set(
			frappe.get_all(
				"Warehouse", filters={"company": self.company, "warehouse_type": "Transit"}, pluck="name"
			)
		)
		if self.work_order and (
			wip_warehouse := frappe.db.get_value("Work Order", self.work_order, "wip_warehouse")
		):
			excluded.add(wip_warehouse)

		return excluded

	def aggregate_item_qty(self):
		locations = self.get("locations")
		self.item_count_map = {}
		# aggregate qty for same item
		item_map = OrderedDict()
		for item in locations:
			if item.picked_qty:
				continue

			if not item.item_code:
				frappe.throw(f"Row #{item.idx}: Item Code is Mandatory")
			if not cint(
				frappe.get_cached_value("Item", item.item_code, "is_stock_item")
			) and not frappe.db.exists("Product Bundle", {"new_item_code": item.item_code, "disabled": 0}):
				continue
			item_code = item.item_code
			reference = item.sales_order_item or item.material_request_item
			key = (item_code, item.uom, item.warehouse, item.storage_location, item.batch_no, reference)

			item.idx = None
			item.name = None

			if item_map.get(key):
				item_map[key].qty += item.qty
				item_map[key].stock_qty += flt(item.stock_qty, item.precision("stock_qty"))
			else:
				item_map[key] = item

			# maintain count of each item (useful to limit get query)
			availability_key = (item_code, item.storage_location or "")
			self.item_count_map.setdefault(availability_key, 0)
			self.item_count_map[availability_key] += flt(item.stock_qty, item.precision("stock_qty"))
		return item_map.values()

	def validate_for_qty(self):
		if self.purpose == "Material Transfer for Manufacture" and (
			self.for_qty is None or self.for_qty == 0
		):
			frappe.throw(_("Qty of Finished Goods Item should be greater than 0."))

	def before_print(self, settings=None):
		if self.group_same_items:
			self.group_similar_items()

	def group_similar_items(self):
		group_item_qty = defaultdict(float)
		group_picked_qty = defaultdict(float)

		for item in self.locations:
			key = (item.item_code, item.warehouse, item.storage_location)
			group_item_qty[key] += item.qty
			group_picked_qty[key] += item.picked_qty

		duplicate_list = []
		for item in self.locations:
			key = (item.item_code, item.warehouse, item.storage_location)
			if key in group_item_qty:
				item.qty = group_item_qty[key]
				item.picked_qty = group_picked_qty[key]
				item.stock_qty = group_item_qty[key]
				del group_item_qty[key]
			else:
				duplicate_list.append(item)

		for item in duplicate_list:
			self.remove(item)

		for idx, item in enumerate(self.locations, start=1):
			item.idx = idx

	def update_bundle_picked_qty(self):
		"""Set each bundle's Picked Qty to the whole bundles that all Pick Lists picked of its stock components."""
		product_bundles = self._get_product_bundles()
		product_bundle_qty_map = self._get_product_bundle_qty_map(product_bundles)
		for so_row, packed_items in get_packed_items_of_order_rows(product_bundles).items():
			picked_qty = defaultdict(float)
			for row in packed_items:
				picked_qty[row.item_code] += flt(row.picked_qty)

			bundle_qty = min(
				(
					get_whole_bundle_count(picked_qty[item_code], qty_per_bundle)
					for item_code, qty_per_bundle in product_bundle_qty_map[so_row].items()
				),
				default=0,
			)
			frappe.db.set_value("Sales Order Item", so_row, "picked_qty", bundle_qty)

	def get_own_vouchers(self):
		"""Vouchers whose stock reservations this pick list may pick."""
		vouchers = {row.sales_order for row in self.locations if row.sales_order}
		if self.work_order:
			vouchers.add(self.work_order)

		return vouchers

	def get_picked_items_details(self, items):
		picked_items = frappe._dict()

		if not items:
			return picked_items

		items_data = self._get_pick_list_items(items)

		for item_data in items_data:
			key = get_picked_items_key(item_data.warehouse, item_data.storage_location, item_data.batch_no)
			serial_no = [x for x in item_data.serial_no.split("\n") if x] if item_data.serial_no else None

			if item_data.item_code not in picked_items:
				picked_items[item_data.item_code] = {}

			if item_data.serial_and_batch_bundle:
				if not serial_no:
					serial_no = get_serial_nos_from_bundle(item_data.serial_and_batch_bundle)

				if not item_data.batch_no and not serial_no:
					bundle_batches = get_batches_from_bundle(item_data.serial_and_batch_bundle)
					for batch_no, batch_qty in bundle_batches.items():
						batch_qty = abs(batch_qty)

						key = get_picked_items_key(item_data.warehouse, item_data.storage_location, batch_no)
						if key not in picked_items[item_data.item_code]:
							picked_items[item_data.item_code][key] = frappe._dict({"picked_qty": 0})
						picked_items[item_data.item_code][key]["picked_qty"] += batch_qty

					continue

			if key not in picked_items[item_data.item_code]:
				picked_items[item_data.item_code][key] = frappe._dict(
					{
						"picked_qty": 0,
						"serial_no": [],
						"batch_no": item_data.batch_no or "",
						"warehouse": item_data.warehouse,
						"storage_location": item_data.storage_location,
					}
				)

			picked_items[item_data.item_code][key]["picked_qty"] += item_data.picked_qty
			if serial_no:
				picked_items[item_data.item_code][key]["serial_no"].extend(serial_no)

		self.update_picked_item_from_current_pick_list(picked_items)
		return picked_items

	def update_picked_item_from_current_pick_list(self, picked_items):
		for row in self.locations:
			if flt(row.picked_qty) > 0:
				key = get_picked_items_key(row.warehouse, row.storage_location, row.batch_no)
				serial_no = [x for x in row.serial_no.split("\n") if x] if row.serial_no else None
				if row.item_code not in picked_items:
					picked_items[row.item_code] = {}

				if key not in picked_items[row.item_code]:
					picked_items[row.item_code][key] = frappe._dict(
						{
							"picked_qty": 0,
							"serial_no": [],
							"batch_no": row.batch_no or "",
							"warehouse": row.warehouse,
							"storage_location": row.storage_location,
						}
					)

				picked_items[row.item_code][key]["picked_qty"] += flt(row.stock_qty) or flt(row.picked_qty)
				if serial_no:
					picked_items[row.item_code][key]["serial_no"].extend(serial_no)

	def _get_pick_list_items(self, items):
		pi = frappe.qb.DocType("Pick List")
		pi_item = frappe.qb.DocType("Pick List Item")
		pending_qty = pi_item.picked_qty - pi_item.delivered_qty - pi_item.transferred_qty
		is_picked = (pi_item.picked_qty > 0) & (pi_item.docstatus == 1)
		query = (
			frappe.qb.from_(pi)
			.inner_join(pi_item)
			.on(pi.name == pi_item.parent)
			.select(
				pi_item.item_code,
				pi_item.warehouse,
				pi_item.storage_location,
				pi_item.batch_no,
				pi_item.serial_and_batch_bundle,
				pi_item.serial_no,
				pi_item.sales_order_item,
				pi_item.product_bundle_item,
				(
					Case()
					.when(is_picked & (pending_qty > 0), pending_qty)
					.when(is_picked, 0)
					.else_(pi_item.stock_qty)
				).as_("picked_qty"),
			)
			.where(
				(pi_item.item_code.isin([x.item_code for x in items]))
				& ((pi_item.picked_qty > 0) | (pi_item.stock_qty > 0))
				& (pi.status != "Completed")
				& (pi.status != "Cancelled")
				& (pi.status != "Closed")
				& (pi_item.docstatus != 2)
				& ExistsCriterion(get_settled_sales_order_item_query(pi_item)).negate()
				& ExistsCriterion(get_settled_material_request_item_query(pi_item)).negate()
			)
			.orderby(pi.creation)
			.orderby(pi_item.idx)
		)

		if self.name:
			query = query.where(pi_item.parent != self.name)

		rows = cap_holds_to_pending_order_qty(query.for_update().run(as_dict=True), "picked_qty")
		# a row holding nothing keeps its serial nos only when its hold was capped
		return [row for row in rows if row.picked_qty or row.hold_capped]

	def _get_product_bundles(self) -> list[str]:
		"""Sales Order rows of the bundles picked in this list, in location order."""
		so_item_names = list(
			dict.fromkeys(item.sales_order_item for item in self.locations if item.product_bundle_item)
		)
		if not so_item_names:
			return []

		existing = set(
			frappe.get_all("Sales Order Item", filters={"name": ("in", so_item_names)}, pluck="name")
		)
		return [name for name in so_item_names if name in existing]

	def _get_product_bundle_qty_map(self, so_rows) -> dict[str, dict[str, list[float]]]:
		"""Stock component qty per bundle of each packed row, by Sales Order row and item, as a delivery packs it."""
		bundles = get_packed_items_of_order_rows(so_rows)
		if not bundles:
			return {}

		item_codes = {row.item_code for packed_items in bundles.values() for row in packed_items}
		stock_items = set(
			frappe.get_all(
				"Item", filters={"name": ("in", list(item_codes)), "is_stock_item": 1}, pluck="name"
			)
		)
		components = {}
		qty_map = defaultdict(lambda: defaultdict(list))
		for so_row, packed_items in bundles.items():
			parent_item = packed_items[0].parent_item
			if parent_item not in components:
				components[parent_item] = [
					(component, get_component_stock_qty_per_unit(component, None))
					for component in get_product_bundle_items(parent_item)
				]

			for component, qty_per_unit in components[parent_item]:
				packed_item = pop_order_packed_item(packed_items, parent_item, component.item_code)
				if packed_item and component.item_code in stock_items:
					qty_map[so_row][component.item_code].append(
						get_ordered_qty_per_unit(qty_per_unit, packed_item)
					)

		return qty_map

	def _compute_picked_qty_for_bundle(self, bundle_row, bundle_items, pending_only=False) -> int:
		"""Whole bundles this Pick List's own rows picked (or left undelivered) of every stock component."""
		picked_qty = defaultdict(float)
		for item in self.locations:
			if item.sales_order_item == bundle_row:
				picked_qty[item.item_code] += flt(item.picked_qty) - (
					flt(item.delivered_qty) if pending_only else 0
				)

		return min(
			(get_whole_bundle_count(picked_qty[item_code], qty) for item_code, qty in bundle_items.items()),
			default=0,
		)

	def update_bundle_delivered_qty(self):
		bundle_locations = defaultdict(list)
		for location in self.locations:
			if location.product_bundle_item:
				bundle_locations[
					(
						location.sales_order_item,
						location.item_code,
						location.warehouse,
						location.batch_no or "",
					)
				].append(location)

		if not bundle_locations:
			return

		delivered_qty_by_key, delivered_serial_nos = get_delivered_bundle_component_qty(
			self.name, {bundle_key[0] for bundle_key in bundle_locations}
		)
		updates = {}
		for bundle_key, locations in bundle_locations.items():
			qty_by_location = self._get_bundle_location_delivered_qty(
				locations, delivered_qty_by_key.get(bundle_key, 0), delivered_serial_nos[bundle_key]
			)
			for location in locations:
				precision = location.precision("delivered_qty")
				delivered_qty = flt(qty_by_location[location.name], precision)
				if flt(location.delivered_qty, precision) == delivered_qty:
					continue

				location.delivered_qty = delivered_qty
				updates[location.name] = {"delivered_qty": delivered_qty}

		if updates:
			frappe.db.bulk_update("Pick List Item", updates, update_modified=False)

		self._set_delivery_status_from_items()

	@staticmethod
	def _get_bundle_location_delivered_qty(locations, delivered_qty, delivered_serial_nos):
		"""Rows take their picked serial nos that were delivered, then the rest of the delivered qty by picked qty."""
		qty_by_location = {
			location.name: len(
				{number.lower() for number in get_serial_nos(location.serial_no)} & delivered_serial_nos
			)
			for location in locations
		}
		remaining_qty = max(delivered_qty - sum(qty_by_location.values()), 0)
		for location in locations:
			qty = min(flt(location.picked_qty) - qty_by_location[location.name], remaining_qty)
			qty_by_location[location.name] += qty
			remaining_qty -= qty

		return qty_by_location

	def _set_delivery_status_from_items(self):
		per_delivered = self._calculate_target_parent_percentage(
			self.name, "Pick List", "Pick List Item", "picked_qty", "delivered_qty"
		)
		delivery_status = self._determine_status(per_delivered, "Delivered")
		self.per_delivered = per_delivered
		self.delivery_status = delivery_status
		self.db_set(
			{"per_delivered": per_delivered, "delivery_status": delivery_status},
			update_modified=False,
		)

	def has_unreserved_stock(self):
		if self.purpose == "Delivery":
			for location in self.locations:
				if (
					location.sales_order
					and location.sales_order_item
					and (flt(location.picked_qty) - flt(location.stock_reserved_qty)) > 0
				):
					return True

		return False

	def has_reserved_stock(self):
		if self.purpose == "Delivery":
			for location in self.locations:
				if (
					location.sales_order
					and location.sales_order_item
					and flt(location.stock_reserved_qty) > 0
				):
					return True

		return False


def validate_no_reserved_stock(sales_order: str) -> None:
	"""Raise if the Sales Order has reserved stock, on its rows or on bundle components."""
	from erpnext.stock.doctype.stock_reservation_entry.stock_reservation_entry import (
		get_sre_reserved_qty_details_for_voucher,
	)

	if get_sre_reserved_qty_details_for_voucher("Sales Order", sales_order):
		frappe.throw(
			_(
				"Cannot create a pick list for Sales Order {0} because it has reserved stock. Please unreserve the stock in order to create a pick list."
			).format(frappe.bold(sales_order))
		)


def update_pick_list_status(pick_list):
	if pick_list:
		doc = frappe.get_doc("Pick List", pick_list)
		doc.update_bundle_delivered_qty()
		doc.run_method("update_status")
		if doc.status == "Closed":
			# a Delivery Note of a closed pick was submitted or cancelled: the order counts what was delivered
			doc.update_reference_qty()
			recount_bundle_picked_qty(doc)
			doc.update_sales_order_picking_status()


@frappe.whitelist(methods=["POST"])
def close_pick_list(name):
	"""Status > Close. Anyone who may submit a Pick List (Stock User, Stock Manager)."""
	pick = frappe.get_doc("Pick List", name, for_update=True)
	pick.check_permission("submit")
	pick.close()
	return pick.status


@frappe.whitelist(methods=["POST"])
def reopen_pick_list(name):
	"""Status > Reopen. Refused, naming each short row, when the picked stock is no longer free."""
	pick = frappe.get_doc("Pick List", name, for_update=True)
	pick.check_permission("submit")
	pick.reopen()
	return pick.status


RELEASED_BY_CLOSE = "Reserved stock released by Close:"


def record_released_reservations(pick) -> None:
	"""Close writes which Stock Reservation Entries it is about to cancel (none, when the pick held nothing), so
	Reopen retakes only what the Close released and never a reservation a user took off by hand."""
	names = frappe.get_all(
		"Stock Reservation Entry",
		filters={"from_voucher_type": "Pick List", "from_voucher_no": pick.name, "docstatus": 1},
		fields=["name", "reserved_qty", "delivered_qty"],
	)
	names = sorted(e.name for e in names if flt(e.delivered_qty) < flt(e.reserved_qty))
	pick.add_comment("Info", RELEASED_BY_CLOSE + " " + (", ".join(names) or "-"))


def released_by_last_close(pick_list) -> list[str]:
	content = frappe.get_all(
		"Comment",
		filters={
			"reference_doctype": "Pick List",
			"reference_name": pick_list,
			"comment_type": "Info",
			"content": ["like", RELEASED_BY_CLOSE + "%"],
		},
		fields=["content"],
		order_by="creation desc",
		limit=1,
	)
	if not content:
		return []
	tail = cstr(content[0].content).split(":", 1)[-1]
	return [name.strip() for name in re.sub(r"<[^>]+>", "", tail).split(",") if name.strip() not in ("", "-")]


def was_reserved_by(pick_list):
	"""The last Close of this Pick List cancelled Stock Reservation Entries (it recorded them) and no submitted
	one with something left to deliver holds stock for it now. An entry that is fully delivered stays submitted
	after a Close and does not count either way."""
	released = released_by_last_close(pick_list)
	if not released:
		return False
	entries = frappe.get_all(
		"Stock Reservation Entry",
		filters={"from_voucher_type": "Pick List", "from_voucher_no": pick_list, "docstatus": ["in", [1, 2]]},
		fields=["name", "docstatus", "reserved_qty", "delivered_qty"],
	)
	open_ = [e for e in entries if flt(e.delivered_qty) < flt(e.reserved_qty)]
	return any(e.docstatus == 2 and e.name in released for e in open_) and not any(
		e.docstatus == 1 for e in open_
	)


def open_reservations_by_row(pick_list) -> dict[str, float]:
	"""What the submitted Stock Reservation Entries of a Pick List still hold for each of its rows."""
	held = {}
	for entry in frappe.get_all(
		"Stock Reservation Entry",
		filters={"from_voucher_type": "Pick List", "from_voucher_no": pick_list, "docstatus": 1},
		fields=["from_voucher_detail_no", "reserved_qty", "delivered_qty"],
	):
		held[entry.from_voucher_detail_no] = held.get(entry.from_voucher_detail_no, 0) + (
			flt(entry.reserved_qty) - flt(entry.delivered_qty)
		)
	return held


def get_reopen_unreserved(pick) -> list[str]:
	"""One line for each row of a Pick List whose reservation, after a Reopen, holds more or less than the row still
	has to deliver (picked less delivered, less what a rejected movement took out): it holds exactly that."""
	from erpnext.stock.outgoing_inspection import rejected_moved_by_row

	moved = rejected_moved_by_row(pick.name)
	delivered = delivered_by_row(pick)
	held = open_reservations_by_row(pick.name)

	lines = []
	for row in pick.get("locations"):
		if not (row.get("warehouse") and row.get("sales_order") and row.get("sales_order_item")):
			continue
		needed = max(flt(row.picked_qty) - delivered[row.name] - moved.get(row.name, 0), 0)
		if abs(held.get(row.name, 0) - needed) > 1e-9:
			lines.append(
				_("Row {0}: {1} in {2}: {3} to reserve, {4} reserved").format(
					row.idx, row.item_code, row.warehouse, flt(needed), flt(held.get(row.name, 0))
				)
			)
	return lines


def order_fully_delivered(order) -> bool:
	values = frappe.db.get_value("Sales Order", order, ["status", "per_delivered"], as_dict=True)
	return bool(values) and (flt(values.per_delivered) >= 100 or values.status in ("To Bill", "Completed"))


def bundle_ratio(parent) -> dict[str, float]:
	"""Quantity of each part in one bundle of a Sales Order Item, read from the Packed Item rows of the order (they
	record the makeup the order was made with, so a Product Bundle disabled or edited since changes nothing)."""
	stock_qty = flt(frappe.db.get_value("Sales Order Item", parent, "stock_qty"))
	ratio = {}
	if stock_qty:
		for row in frappe.get_all(
			"Packed Item",
			filters={"parent_detail_docname": parent, "parenttype": "Sales Order"},
			fields=["item_code", "qty"],
		):
			ratio[row.item_code] = ratio.get(row.item_code, 0) + flt(row.qty) / stock_qty
	return ratio


def bundle_state(rows, ratio) -> tuple[float, float]:
	"""(complete bundles picked, complete bundles delivered) of one Pick List and one bundle parent.

	A Delivery Note writes the number of bundles it delivered to ONE Pick List Item of the bundle
	(`add_product_bundles_to_target` points the parent row at the last component row), so `delivered_qty` of a
	component row is bundles, not parts, and the delivered bundles are the sum over the rows of the pick."""
	packed, delivered = {}, 0
	for row in rows:
		if not ratio.get(row.get("item_code")):
			continue
		key = row.get("product_bundle_item")
		packed[key] = packed.get(key, 0) + flt(row.get("picked_qty")) / ratio[row.get("item_code")]
		delivered += flt(row.get("delivered_qty"))
	complete = int(round(min(packed.values()), 6)) if packed else 0
	return complete, min(complete, delivered)


def delivered_by_row(pick) -> dict[str, float]:
	"""Delivered quantity of each Pick List Item row in its own unit. A plain row keeps its `delivered_qty`; the
	rows of a Product Bundle are given the parts of the delivered bundles (see bundle_state), in row order."""
	result = {}
	bundles = {}
	for row in pick.get("locations"):
		if row.get("product_bundle_item"):
			bundles.setdefault(row.get("sales_order_item"), []).append(row)
		else:
			result[row.name] = flt(row.delivered_qty)

	for parent, rows in bundles.items():
		ratio = bundle_ratio(parent)
		_complete, delivered = bundle_state(rows, ratio)
		left = {item: delivered * qty for item, qty in ratio.items()}
		for row in rows:
			taken = min(flt(row.picked_qty), left.get(row.item_code, 0))
			left[row.item_code] = left.get(row.item_code, 0) - taken
			result[row.name] = taken
	return result


def recount_bundle_picked_qty(pick):
	"""Product Bundle parents of a Sales Order: `picked_qty` of the parent row is the number of complete bundles
	its Pick Lists hold. A Closed Pick List holds only the bundles it delivered, so Close gives the rest back and
	Reopen takes it again (the rows of the Packed Items are recounted by update_reference_qty)."""
	parents = sorted(
		{row.sales_order_item for row in pick.get("locations") if row.get("product_bundle_item")}
	)
	for parent in parents:
		ratio = bundle_ratio(parent)

		per_pick = {}
		for row in frappe.get_all(
			"Pick List Item",
			filters={"sales_order_item": parent, "docstatus": 1, "product_bundle_item": ["is", "set"]},
			fields=["parent", "item_code", "product_bundle_item", "picked_qty", "delivered_qty"],
		):
			per_pick.setdefault(row.parent, []).append(row)

		total = 0
		for name, rows in per_pick.items():
			complete, delivered = bundle_state(rows, ratio)
			closed = frappe.db.get_value("Pick List", name, "status") == "Closed"
			total += delivered if closed else complete
		frappe.db.set_value("Sales Order Item", parent, "picked_qty", total, update_modified=False)


def _row_serials(row):
	serials = [line.strip() for line in cstr(row.get("serial_no")).splitlines() if line.strip()]
	if not serials and row.get("serial_and_batch_bundle"):
		serials = list(get_serial_nos_from_bundle(row.get("serial_and_batch_bundle")) or [])
	return serials


def get_reopen_over_picks(pick) -> list[str]:
	"""One line for each Sales Order Item that an open Pick List (another one, made after this was closed) already
	picks for, so that the remaining quantity of this closed pick would make the order picked twice. The Sales Order
	Item's picked quantity no longer counts this pick's remainder while it is closed."""
	from erpnext.stock.outgoing_inspection import rejected_moved_by_row

	moved = rejected_moved_by_row(pick.name)
	delivered = delivered_by_row(pick)
	remaining = {}
	rows = {}
	bundles = {}
	for row in pick.get("locations"):
		if not row.get("sales_order_item"):
			continue
		if row.get("product_bundle_item"):
			bundles.setdefault(row.sales_order_item, []).append(row)
			continue
		quantity = flt(row.picked_qty) - delivered[row.name] - moved.get(row.name, 0)
		if quantity > 1e-9:
			remaining[row.sales_order_item] = remaining.get(row.sales_order_item, 0) + quantity
			rows.setdefault(row.sales_order_item, []).append(row.idx)

	# a bundle parent counts complete bundles: what the pick still holds is picked less delivered bundles
	for parent, parts in bundles.items():
		complete, done = bundle_state(parts, bundle_ratio(parent))
		if complete - done > 1e-9:
			remaining[parent] = complete - done
			rows[parent] = [part.idx for part in parts]

	lines = []
	for order_item, quantity in remaining.items():
		values = frappe.db.get_value(
			"Sales Order Item",
			order_item,
			["stock_qty", "picked_qty", "delivered_qty", "conversion_factor", "parent", "item_code"],
			as_dict=True,
		)
		if not values:
			continue
		# picked_qty and stock_qty are in the stock UOM, delivered_qty in the sales UOM
		delivered_stock = flt(values.delivered_qty) * (flt(values.conversion_factor) or 1)
		room = flt(values.stock_qty) - max(flt(values.picked_qty), delivered_stock)
		if room + 1e-9 < quantity:
			others = frappe.get_all(
				"Pick List Item",
				filters={
					"sales_order_item": order_item,
					"docstatus": 1,
					"parent": ["!=", pick.name],
				},
				pluck="parent",
			)
			others = [
				name
				for name in sorted(set(others))
				if frappe.db.get_value("Pick List", name, "status") in ("Open", "Partly Delivered")
			]
			lines.append(
				_("Row {0}: {1} of {2}: {3} to hold, {4} still needed{5}").format(
					", ".join(str(idx) for idx in rows[order_item]),
					values.item_code,
					values.parent,
					flt(quantity),
					flt(max(room, 0)),
					(" (" + _("picked by {0}").format(", ".join(others)) + ")") if others else "",
				)
			)
	return lines


def get_reopen_shortages(pick) -> list[str]:
	"""One line for each row of a closed Pick List whose remaining quantity (picked less delivered) is not free any
	more: the warehouse, Storage Location, Batch and Serial Nos it names, less what other open Pick Lists hold.
	Empty when everything is still there."""
	from erpnext.stock.outgoing_inspection import rejected_moved_by_row

	from erpnext.stock.doctype.storage_location.storage_location import location_stock

	moved = rejected_moved_by_row(pick.name)
	delivered = delivered_by_row(pick)
	rows = [
		row
		for row in pick.get("locations")
		if flt(row.picked_qty) - delivered[row.name] - moved.get(row.name, 0) > 1e-9
	]
	if not rows:
		return []

	others = pick._get_pick_list_items(rows)
	for other in others:
		other["serials"] = set(_row_serials(other))

	needed, labels = {}, {}
	shortages = []
	for row in rows:
		remaining = flt(row.picked_qty) - delivered[row.name] - moved.get(row.name, 0)
		place = ", ".join(part for part in (row.warehouse, row.storage_location, row.batch_no) if part)
		serials = _row_serials(row)
		if serials:
			held = set().union(
				*(
					other["serials"]
					for other in others
					if other.item_code == row.item_code and other.warehouse == row.warehouse
				)
			)
			free = [
				serial
				for serial in frappe.get_all(
					"Serial No",
					filters={"name": ["in", serials], "warehouse": row.warehouse},
					pluck="name",
				)
				if serial not in held
			]
			if len(free) + 1e-9 < remaining:
				shortages.append(
					_("Row {0}: {1} in {2}: {3} needed, {4} free").format(
						row.idx, row.item_code, place, flt(remaining), len(free)
					)
				)
			continue

		key = (row.item_code, row.warehouse, row.storage_location or "", row.batch_no or "")
		needed[key] = needed.get(key, 0) + remaining
		labels.setdefault(key, []).append(row.idx)

	for key, quantity in needed.items():
		item_code, warehouse, location, batch_no = key
		located = location_stock(item_code, warehouse, batch_no or None)
		if location:
			available = flt(located.get(location))
		else:
			available = sum(located.values()) + sum(
				location_stock(item_code, warehouse, batch_no or None, unlocated=True).values()
			)
		held = sum(
			flt(other.picked_qty)
			for other in others
			if other.item_code == item_code
			and other.warehouse == warehouse
			and (not location or other.storage_location == location)
			and (not batch_no or other.batch_no == batch_no)
			and not other["serials"]
		)
		free = available - held
		if free + 1e-9 < quantity:
			place = ", ".join(part for part in (warehouse, location, batch_no) if part)
			shortages.append(
				_("Row {0}: {1} in {2}: {3} needed, {4} free").format(
					", ".join(str(idx) for idx in labels[key]), item_code, place, flt(quantity), flt(free)
				)
			)
	return shortages


def close_open_picks_of_order(sales_order, cancelling=False):
	"""A Sales Order was closed or is being cancelled: close its open Delivery Pick Lists, each only when every one
	of its rows belongs to an order that is now Closed or Cancelled (the order being cancelled counts as
	cancelled). Returns (closed, shared): the Pick Lists closed, and those left because they also serve an order
	that is still open (a Stock User closes those by hand)."""
	names = frappe.get_all(
		"Pick List Item", filters={"sales_order": sales_order, "docstatus": 1}, pluck="parent"
	)
	closed, shared = [], []
	for name in sorted(set(names)):
		values = frappe.db.get_value(
			"Pick List", name, ["docstatus", "purpose", "borrowing", "status"], as_dict=True
		)
		if (
			not values
			or values.docstatus != 1
			or values.purpose != "Delivery"
			or values.borrowing
			or values.status not in ("Open", "Partly Delivered")
		):
			continue

		orders = {
			order
			for order in frappe.get_all("Pick List Item", filters={"parent": name}, pluck="sales_order")
			if order
		}
		states = {
			order: "Cancelled"
			if cancelling and order == sales_order
			else (
				"Closed"
				if order_fully_delivered(order) and order != sales_order
				else frappe.db.get_value("Sales Order", order, "status")
			)
			for order in orders
		}
		if any(state not in ("Closed", "Cancelled") for state in states.values()):
			shared.append(name)
			continue

		pick = frappe.get_doc("Pick List", name, for_update=True)
		pick.flags.ignore_permissions = True
		try:
			pick.close()
		except frappe.ValidationError:
			# goods rejected by an outgoing inspection and not yet moved: a Stock User settles those first
			frappe.clear_last_message()
			shared.append(name)
			continue
		closed.append(name)
	return closed, shared


def get_picked_items_qty(items, contains_packed_items=False) -> list[dict]:
	pi = frappe.qb.DocType("Pick List")
	pi_item = frappe.qb.DocType("Pick List Item")

	# A closed Pick List counts only what it delivered: it no longer holds the rest
	query = (
		frappe.qb.from_(pi_item)
		.inner_join(pi)
		.on(pi.name == pi_item.parent)
		.select(
			pi_item.sales_order_item,
			pi_item.product_bundle_item,
			pi_item.item_code,
			pi_item.sales_order,
			Sum(pi_item.stock_qty).as_("stock_qty"),
			Sum(
				Case()
				.when(
					pi.status == "Closed",
					CustomFunction("LEAST", ["a", "b"])(pi_item.picked_qty, pi_item.delivered_qty),
				)
				.else_(pi_item.picked_qty)
			).as_("picked_qty"),
		)
		.where(pi_item.docstatus == 1)
		.for_update()
	)

	if contains_packed_items:
		query = query.groupby(
			pi_item.product_bundle_item,
			pi_item.sales_order,
		).where(pi_item.product_bundle_item.isin(items))
	else:
		query = query.groupby(
			pi_item.sales_order_item,
			pi_item.sales_order,
		).where(pi_item.sales_order_item.isin(items))

	from erpnext.stock.outgoing_inspection import adjust_picked_totals

	return adjust_picked_totals(query.run(as_dict=True), contains_packed_items)


@frappe.whitelist()
def scan_pick_list_barcode(search_value, ctx=None):
	from erpnext.stock.doctype.storage_location.storage_location import serial_locations
	from erpnext.stock.utils import scan_barcode

	frappe.has_permission("Pick List", ptype="write", throw=True)
	ctx = frappe.parse_json(ctx) if ctx else {}
	data = scan_barcode(search_value, ctx)
	if data.get("serial_no"):
		warehouse = frappe.db.get_value("Serial No", data["serial_no"], "warehouse")
		if not warehouse or frappe.db.get_value("Warehouse", warehouse, "company") != ctx.get("company"):
			frappe.throw(_("Serial No {0} is not available in this company.").format(data["serial_no"]))
		locations = serial_locations([data["serial_no"]], warehouse)
		if len(locations) > 1:
			frappe.throw(
				_("Serial No {0} has stock in multiple locations. Check its stock ledger.").format(
					data["serial_no"]
				)
			)
		data["serial_warehouse"] = warehouse
		data["serial_storage_location"] = next(iter(locations), None)
	return data


def validate_item_locations(pick_list):
	if not pick_list.locations:
		frappe.throw(_("Add items in the Item Locations table"))


def get_picked_items_key(warehouse, storage_location=None, batch_no=None):
	if storage_location:
		return (warehouse, storage_location, batch_no) if batch_no else (warehouse, storage_location)
	return (warehouse, batch_no) if batch_no else warehouse


def get_items_with_location_and_quantity(item_doc, item_location_map, docstatus, availability_key):
	available_locations = item_location_map.get(availability_key)
	locations = []

	# if stock qty is zero on submitted entry, show positive remaining qty to recalculate in case of restock.
	remaining_stock_qty = item_doc.qty if (docstatus == 1 and item_doc.stock_qty == 0) else item_doc.stock_qty

	precision = frappe.get_precision("Pick List Item", "qty")
	while flt(remaining_stock_qty, precision) > 0 and available_locations:
		item_location = available_locations.pop(0)
		item_location = frappe._dict(item_location)

		stock_qty = remaining_stock_qty if item_location.qty >= remaining_stock_qty else item_location.qty
		qty = stock_qty / (item_doc.conversion_factor or 1)

		uom_must_be_whole_number = frappe.get_cached_value("UOM", item_doc.uom, "must_be_whole_number")
		if uom_must_be_whole_number:
			qty = floor(qty)
			stock_qty = qty * item_doc.conversion_factor
			if not stock_qty:
				break

		serial_nos = None
		if item_location.serial_nos:
			serial_nos = "\n".join(item_location.serial_nos[0 : cint(stock_qty)])

		locations.append(
			frappe._dict(
				{
					"qty": qty,
					"stock_qty": stock_qty,
					"warehouse": item_location.warehouse,
					"storage_location": item_location.get("storage_location"),
					"serial_no": serial_nos,
					"batch_no": item_location.batch_no,
					"use_serial_batch_fields": 1,
				}
			)
		)

		remaining_stock_qty -= stock_qty

		qty_diff = item_location.qty - stock_qty
		# if extra quantity is available push current warehouse to available locations
		if qty_diff > 0:
			item_location.qty = qty_diff
			if item_location.serial_no:
				# set remaining serial numbers
				item_location.serial_no = item_location.serial_no[-int(qty_diff) :]
			available_locations = [item_location, *available_locations]

	# update available locations for the item and its selected inventory dimensions
	item_location_map[availability_key] = available_locations
	return locations


def get_whole_bundle_count(qty: float, qty_per_bundle: list[float]) -> int:
	"""Most whole bundles that fit in ``qty``, with each packed row's qty rounded the way a delivery packs it."""
	precision = frappe.get_precision("Packed Item", "qty")
	qty = flt(qty, precision)
	bundles = int(qty / sum(qty_per_bundle))
	while get_packed_bundle_qty(bundles + 1, qty_per_bundle, precision) <= qty:
		bundles += 1

	while bundles and get_packed_bundle_qty(bundles, qty_per_bundle, precision) > qty:
		bundles -= 1

	return bundles


def get_packed_bundle_qty(bundles: int, qty_per_bundle: list[float], precision: int) -> float:
	return sum(flt(bundles * qty_per_unit, precision) for qty_per_unit in qty_per_bundle)


def get_settled_sales_order_item_query(pi_item):
	"""Sales Order rows delivered in full or of a closed order, whose pick list rows no longer hold stock."""
	so = frappe.qb.DocType("Sales Order")
	so_item = frappe.qb.DocType("Sales Order Item")
	return (
		frappe.qb.from_(so_item)
		.inner_join(so)
		.on(so.name == so_item.parent)
		.select(so_item.name)
		.where(
			(so_item.name == pi_item.sales_order_item)
			& ((so_item.delivered_qty >= so_item.qty) | (so.status == "Closed"))
		)
	)


def get_settled_material_request_item_query(pi_item):
	"""Material Request rows fully transferred or of a stopped request, whose pick list rows no longer hold stock."""
	mr = frappe.qb.DocType("Material Request")
	mr_item = frappe.qb.DocType("Material Request Item")
	precision = frappe.get_precision("Material Request Item", "ordered_qty")
	return (
		frappe.qb.from_(mr_item)
		.inner_join(mr)
		.on(mr.name == mr_item.parent)
		.select(mr_item.name)
		.where(
			(mr_item.name == pi_item.material_request_item)
			& (
				(Round(mr_item.ordered_qty, precision) >= Round(mr_item.stock_qty, precision))
				| (mr.status == "Stopped")
			)
		)
	)


def cap_holds_to_pending_order_qty(rows, qty_field):
	"""Pick rows of a Sales Order row that hold more than it still needs, plus the over-picking
	allowance, are cut to that, oldest pick first. Only order rows picked at one location are cut:
	with more, which location lost the stock is not known."""
	rows_by_order_item = get_rows_picked_at_one_location(rows)
	precision = frappe.get_precision("Pick List Item", "stock_qty")
	for order_item, qty_to_hold in get_qty_to_hold(rows_by_order_item, qty_field).items():
		for row in rows_by_order_item[order_item]:
			held_qty = flt(min(flt(row[qty_field]), qty_to_hold), precision)
			row.hold_capped = held_qty < flt(row[qty_field])
			row[qty_field] = held_qty
			qty_to_hold -= held_qty

	return rows


def get_rows_picked_at_one_location(rows):
	"""Pick rows by Sales Order row, for order rows picked at one warehouse, or one batch in it."""
	rows_by_order_item = defaultdict(list)
	for row in rows:
		if row.sales_order_item and not row.product_bundle_item:
			rows_by_order_item[row.sales_order_item].append(row)

	# a bundle row of a batch item without a batch no can hold several batches
	bundle_items = {row.item_code for row in rows if row.serial_and_batch_bundle and not row.batch_no}
	batch_items = bundle_items and set(
		frappe.get_all("Item", filters={"name": ("in", bundle_items), "has_batch_no": 1}, pluck="name")
	)

	return {
		order_item: group
		for order_item, group in rows_by_order_item.items()
		if len({(row.warehouse, row.batch_no) for row in group}) == 1
		and not any(
			row.serial_and_batch_bundle and not row.batch_no and row.item_code in batch_items for row in group
		)
	}


def get_qty_to_hold(rows_by_order_item, qty_field):
	"""Qty each Sales Order row still needs, for the rows whose pick rows hold more than that."""
	if not rows_by_order_item:
		return {}

	order_qty = get_order_stock_qty(list(rows_by_order_item))
	allowance = flt(frappe.db.get_single_value("Stock Settings", "over_picking_allowance")) / 100
	precision = frappe.get_precision("Pick List Item", "stock_qty")
	to_hold = {}
	for order_item, group in rows_by_order_item.items():
		if order_item not in order_qty:
			continue

		# same allowance validate_picked_qty grants: a share of the ordered qty on top of what is pending
		ordered_qty, pending_qty = order_qty[order_item]
		qty = flt(max(pending_qty + ordered_qty * allowance, 0), precision)
		if flt(sum(flt(row[qty_field]) for row in group), precision) > qty:
			to_hold[order_item] = qty

	return to_hold


def get_order_stock_qty(order_items):
	"""Ordered and still pending stock qty of Sales Order rows."""
	precision = frappe.get_precision("Sales Order Item", "stock_qty")
	return {
		row.name: (
			flt(row.stock_qty),
			flt(flt(row.stock_qty) - flt(row.delivered_qty) * flt(row.conversion_factor), precision),
		)
		for row in frappe.get_all(
			"Sales Order Item",
			filters={"name": ("in", order_items)},
			fields=["name", "stock_qty", "delivered_qty", "conversion_factor"],
		)
	}


def get_uom_conversion_factors(item_codes) -> dict:
	if not item_codes:
		return {}

	return {
		(row.parent, row.uom): flt(row.conversion_factor)
		for row in frappe.get_all(
			"UOM Conversion Detail",
			filters={"parent": ("in", list(item_codes)), "parenttype": "Item"},
			fields=["parent", "uom", "conversion_factor"],
		)
	}


def get_available_item_locations(
	item_code,
	from_warehouses,
	required_qty,
	company,
	ignore_validation=False,
	picked_item_details=None,
	consider_rejected_warehouses=False,
	priority_warehouses=None,
	inventory_dimensions_dict=None,
):
	locations = []

	has_serial_no = frappe.get_cached_value("Item", item_code, "has_serial_no")
	has_batch_no = frappe.get_cached_value("Item", item_code, "has_batch_no")

	if is_receiving_location((inventory_dimensions_dict or {}).get("storage_location")):
		# Stock at a Receiving location is never picked: it leaves only by a Stock Entry (Siwat, 17 Nov 2026)
		pass
	elif has_batch_no and has_serial_no:
		locations = get_available_item_locations_for_serial_and_batched_item(
			item_code,
			from_warehouses,
			required_qty,
			company,
			consider_rejected_warehouses=consider_rejected_warehouses,
			inventory_dimensions_dict=inventory_dimensions_dict,
		)
	elif has_serial_no:
		locations = get_available_item_locations_for_serialized_item(
			item_code,
			from_warehouses,
			company,
			consider_rejected_warehouses=consider_rejected_warehouses,
			inventory_dimensions_dict=inventory_dimensions_dict,
		)
	elif has_batch_no:
		locations = get_available_item_locations_for_batched_item(
			item_code,
			from_warehouses,
			company,
			consider_rejected_warehouses=consider_rejected_warehouses,
			inventory_dimensions_dict=inventory_dimensions_dict,
		)
	else:
		locations = get_available_item_locations_for_other_item(
			item_code,
			from_warehouses,
			company,
			consider_rejected_warehouses=consider_rejected_warehouses,
			inventory_dimensions_dict=inventory_dimensions_dict,
		)

	if picked_item_details:
		locations = filter_locations_by_picked_materials(locations, picked_item_details)

	if locations:
		locations = get_locations_based_on_required_qty(locations, required_qty, priority_warehouses)

	if not ignore_validation:
		validate_picked_materials(
			item_code,
			required_qty,
			locations,
			picked_item_details,
			show_warning=not frappe.flags.get("pick_list_custom_shortage_warning"),
		)

	return locations


def prioritize_locations(locations, priority_warehouses):
	if not priority_warehouses:
		return locations

	priority_locations = [loc for loc in locations if loc.warehouse in priority_warehouses]
	fallback_locations = [loc for loc in locations if loc.warehouse not in priority_warehouses]
	return priority_locations + fallback_locations


def get_locations_based_on_required_qty(locations, required_qty, priority_warehouses):
	filtered_locations = []

	for location in prioritize_locations(locations, priority_warehouses):
		if location.qty >= required_qty:
			location.qty = required_qty
			filtered_locations.append(location)
			break

		required_qty -= location.qty
		filtered_locations.append(location)

	return filtered_locations


def validate_picked_materials(
	item_code, required_qty, locations, picked_item_details=None, show_warning=True
):
	for location in list(locations):
		if location["qty"] < 0:
			locations.remove(location)

	total_qty_available = sum(location.get("qty") for location in locations)
	remaining_qty = required_qty - total_qty_available

	if remaining_qty > 0 and show_warning:
		if picked_item_details:
			frappe.msgprint(
				_(
					"{0} units of Item {1} is not available in any of the warehouses. Other Pick Lists exist for this item."
				).format(remaining_qty, get_link_to_form("Item", item_code)),
				title=_("Already Picked"),
			)
		else:
			frappe.msgprint(
				_("{0} units of Item {1} is not available in any of the warehouses.").format(
					remaining_qty, get_link_to_form("Item", item_code)
				),
				title=_("Insufficient Stock"),
			)


def filter_locations_by_picked_materials(locations, picked_item_details) -> list[dict]:
	filterd_locations = []
	precision = frappe.get_precision("Pick List Item", "qty")
	for row in locations:
		key = get_picked_items_key(row.warehouse, row.get("storage_location"), row.get("batch_no"))

		if key not in picked_item_details:
			filterd_locations.append(row)
			continue

		# a reduced hold of 0 still keeps its picked serial nos away from other picks
		picked_qty = picked_item_details[key]["picked_qty"]
		if picked_qty > row.qty:
			picked_item_details[key]["picked_qty"] -= row.qty
			row.qty = 0
		else:
			row.qty -= picked_qty
			picked_item_details[key]["picked_qty"] = 0.0
			if row.serial_nos:
				picked_serial_nos = set(picked_item_details[key].get("serial_no") or [])
				row.serial_nos = [
					serial_no for serial_no in row.serial_nos if serial_no not in picked_serial_nos
				]
				# a partly moved pick list row can still list more serial nos than it holds
				row.qty = min(row.qty, len(row.serial_nos))

		if flt(row.qty, precision) > 0:
			filterd_locations.append(row)

	return filterd_locations


def remove_serial_nos_reserved_for_others(item_code, locations, own_vouchers=None):
	reserved_serial_nos = {
		row.serial_no
		for row in get_reserved_serial_nos_for_sre(frappe._dict(item_code=item_code))
		if row.voucher_no not in (own_vouchers or ())
	}
	if not reserved_serial_nos:
		return locations

	for location in locations:
		serial_nos = [sn for sn in location.serial_nos if sn not in reserved_serial_nos]
		location.qty -= len(location.serial_nos) - len(serial_nos)
		location.serial_nos = serial_nos

	return [location for location in locations if location.qty > 0]


def get_available_item_locations_for_serial_and_batched_item(
	item_code,
	from_warehouses,
	required_qty,
	company,
	consider_rejected_warehouses=False,
	inventory_dimensions_dict=None,
):
	# Get batch nos by FIFO
	locations = get_available_item_locations_for_batched_item(
		item_code,
		from_warehouses,
		company,
		consider_rejected_warehouses=consider_rejected_warehouses,
		inventory_dimensions_dict=inventory_dimensions_dict,
	)

	if locations:
		sn = frappe.qb.DocType("Serial No")
		conditions = (sn.item_code == item_code) & (sn.company == company)

		for location in locations:
			location.qty = (
				required_qty if location.qty > required_qty else location.qty
			)  # if extra qty in batch

			if inventory_dimensions_dict:
				serial_nos = get_available_serial_nos(
					frappe._dict(
						{
							"item_code": item_code,
							"warehouse": location.warehouse,
							"company": company,
							"batches": [location.batch_no],
							"has_batch_no": True,
							"based_on": frappe.get_single_value(
								"Stock Settings", "pick_serial_and_batch_based_on"
							),
							"posting_datetime": now_datetime(),
							"inventory_dimensions_dict": inventory_dimensions_dict,
						}
					)
				)
				serial_nos = [
					row.serial_no
					for row in serial_nos
					if row.warehouse == location.warehouse and row.batch_no == location.batch_no
				]
			else:
				serial_nos = (
					frappe.qb.from_(sn)
					.select(sn.name)
					.where(
						(conditions)
						& (sn.batch_no == location.batch_no)
						& (sn.warehouse == location.warehouse)
					)
					.orderby(sn.creation)
				).run(as_dict=True)

				serial_nos = [sn.name for sn in serial_nos]
			location.serial_nos = serial_nos
			location.qty = len(serial_nos)

	return locations


def get_available_item_locations_for_serialized_item(
	item_code,
	from_warehouses,
	company,
	consider_rejected_warehouses=False,
	inventory_dimensions_dict=None,
):
	if inventory_dimensions_dict:
		serial_nos = get_available_serial_nos(
			frappe._dict(
				{
					"item_code": item_code,
					"warehouse": from_warehouses,
					"company": company,
					"based_on": frappe.get_single_value("Stock Settings", "pick_serial_and_batch_based_on"),
					"posting_datetime": now_datetime(),
					"inventory_dimensions_dict": inventory_dimensions_dict,
				}
			)
		)
		available_serial_nos = [row.serial_no for row in serial_nos]
		serial_rows = frappe.get_all(
			"Serial No",
			filters={"name": ["in", available_serial_nos], "company": company},
			fields=["name", "warehouse"],
			order_by="creation",
		)
		serial_no_warehouses = {row.name: row.warehouse for row in serial_rows}
		rejected_warehouses = set() if consider_rejected_warehouses else set(get_rejected_warehouses())
		warehouse_serial_nos_map = frappe._dict()
		for serial_no in serial_nos:
			warehouse = serial_no_warehouses.get(serial_no.serial_no)
			if not warehouse or warehouse in rejected_warehouses:
				continue
			warehouse_serial_nos_map.setdefault(warehouse, []).append(serial_no.serial_no)

		return [
			frappe._dict(
				{
					"qty": len(serial_numbers),
					"warehouse": warehouse,
					"storage_location": inventory_dimensions_dict.get("storage_location"),
					"item_code": item_code,
					"serial_nos": serial_numbers,
				}
			)
			for warehouse, serial_numbers in warehouse_serial_nos_map.items()
		]

	sn = frappe.qb.DocType("Serial No")
	query = (
		frappe.qb.from_(sn)
		.select(sn.name, sn.warehouse)
		.where(sn.item_code == item_code)
		.orderby(sn.creation)
	)

	if from_warehouses:
		query = query.where(sn.warehouse.isin(from_warehouses))
	else:
		query = query.where(Coalesce(sn.warehouse, "") != "")
		query = query.where(sn.company == company)

	if not consider_rejected_warehouses:
		if rejected_warehouses := get_rejected_warehouses():
			query = query.where(sn.warehouse.notin(rejected_warehouses))

	serial_nos = query.run(as_list=True)

	warehouse_serial_nos_map = frappe._dict()
	for serial_no, warehouse in serial_nos:
		warehouse_serial_nos_map.setdefault(warehouse, []).append(serial_no)

	locations = []

	for warehouse, serial_nos in warehouse_serial_nos_map.items():
		qty = len(serial_nos)

		locations.append(
			frappe._dict(
				{
					"qty": qty,
					"warehouse": warehouse,
					"item_code": item_code,
					"serial_nos": serial_nos,
				}
			)
		)

	return locations


def get_available_item_locations_for_batched_item(
	item_code,
	from_warehouses,
	company,
	consider_rejected_warehouses=False,
	inventory_dimensions_dict=None,
):
	locations = []
	data = get_auto_batch_nos(
		frappe._dict(
			{
				"item_code": item_code,
				"warehouse": from_warehouses,
				"company": company,
				"based_on": frappe.get_single_value("Stock Settings", "pick_serial_and_batch_based_on"),
				"inventory_dimensions_dict": inventory_dimensions_dict or {},
			}
		)
	)

	warehouse_wise_batches = frappe._dict()
	rejected_warehouses = get_rejected_warehouses()

	for d in data:
		if not consider_rejected_warehouses and rejected_warehouses and d.warehouse in rejected_warehouses:
			continue

		if d.warehouse not in warehouse_wise_batches:
			warehouse_wise_batches.setdefault(d.warehouse, defaultdict(float))

		warehouse_wise_batches[d.warehouse][d.batch_no] += d.qty

	for warehouse, batches in warehouse_wise_batches.items():
		for batch_no, qty in batches.items():
			locations.append(
				frappe._dict(
					{
						"qty": qty,
						"warehouse": warehouse,
						"storage_location": (inventory_dimensions_dict or {}).get("storage_location"),
						"item_code": item_code,
						"batch_no": batch_no,
					}
				)
			)

	return locations


def get_available_item_locations_for_other_item(
	item_code,
	from_warehouses,
	company,
	consider_rejected_warehouses=False,
	inventory_dimensions_dict=None,
):
	if inventory_dimensions_dict:
		warehouses = from_warehouses or frappe.get_all(
			"Warehouse", filters={"company": company, "is_group": 0}, pluck="name"
		)
		locations = []
		for warehouse in warehouses:
			if not consider_rejected_warehouses and warehouse in get_rejected_warehouses():
				continue

			qty = get_stock_balance(item_code, warehouse, inventory_dimensions_dict=inventory_dimensions_dict)
			if qty > 0:
				locations.append(
					frappe._dict(
						{
							"warehouse": warehouse,
							"storage_location": inventory_dimensions_dict.get("storage_location"),
							"item_code": item_code,
							"qty": qty,
						}
					)
				)

		return locations

	bin = frappe.qb.DocType("Bin")
	query = (
		frappe.qb.from_(bin)
		.select(bin.warehouse, bin.actual_qty.as_("qty"))
		.where((bin.item_code == item_code) & (bin.actual_qty > 0))
		.orderby(bin.creation)
	)

	if from_warehouses:
		query = query.where(bin.warehouse.isin(from_warehouses))
	else:
		wh = frappe.qb.DocType("Warehouse")
		query = query.from_(wh).where((bin.warehouse == wh.name) & (wh.company == company))

	if not consider_rejected_warehouses:
		if rejected_warehouses := get_rejected_warehouses():
			query = query.where(bin.warehouse.notin(rejected_warehouses))

	item_locations = query.run(as_dict=True)

	return item_locations


@frappe.whitelist()
def create_delivery_note(source_name, target_doc=None):
	return create_delivery(source_name, target_doc, "Delivery Note")


@frappe.whitelist()
def get_existing_drafts(source_name: str, target_doctype: str) -> list[str]:
	if target_doctype not in {"Delivery Note", "Sales Invoice"}:
		frappe.throw(_("Unsupported target document type"))

	pick_list = frappe.get_doc("Pick List", source_name)
	pick_list.check_permission("read")

	return frappe.get_list(
		target_doctype,
		filters={"docstatus": 0, "against_pick_list": source_name},
		pluck="name",
		order_by="name",
	)


@frappe.whitelist()
def create_delivery(
	source_name: str, target_doc: str | dict | Document | None = None, target: str | None = None
):
	pick_list = frappe.get_doc("Pick List", source_name)
	pick_list.check_permission("read")
	if pick_list.status == "Closed":
		frappe.throw(_("Pick List {0} is closed. Reopen it to deliver from it.").format(bold(pick_list.name)))
	target = target or (frappe.flags.args or {}).get("target") or "Delivery Note"
	if pick_list.get("borrowing"):
		if target != "Delivery Note":
			frappe.throw(_("A Borrowing Pick List can only create a Delivery Note"))
		borrowing = frappe.get_doc("Borrowing", pick_list.borrowing)
		return borrowing.make_delivery_note(source_pick_list=pick_list.name)

	validate_item_locations(pick_list)
	sales_dict = dict()
	documents = []
	sales_orders = get_sales_order_headers({location.sales_order for location in pick_list.locations})

	for key, rows in groupby(sorted(sales_orders, key=get_header_key), key=get_header_key):
		sales_dict[key] = {row.sales_order for row in rows}

	if sales_dict:
		documents.extend(create_delivery_with_so(sales_dict, pick_list, target))

	if any(
		not row.sales_order and flt(row.picked_qty) > flt(row.delivered_qty) for row in pick_list.locations
	):
		documents.append(create_delivery_wo_so(pick_list, target, target_doc).save())

	if not documents:
		frappe.throw(_("Nothing picked in this Pick List is left to deliver."))

	if len(documents) == 1:
		return documents[0]
	else:
		from frappe.utils import comma_and

		doc_list = [get_link_to_form(target, p.name) for p in documents]
		frappe.msgprint(_("{0} created").format(comma_and(doc_list)))


SALES_ORDER_HEADER_FIELDS = (
	"customer",
	"company_address",
	"dispatch_address_name",
	"shipping_address_name",
	"customer_address",
	"currency",
	"selling_price_list",
	"taxes_and_charges",
	"apply_discount_on",
	"additional_discount_percentage",
	"discount_amount",
	"tc_name",
	"terms",
	"payment_terms_template",
)

SALES_ORDER_TAX_KEY_FIELDS = (
	"charge_type",
	"account_head",
	"rate",
	"row_id",
	"included_in_print_rate",
	"cost_center",
)


def get_header_key(sales_order):
	key = tuple(cstr(sales_order.get(field)) for field in SALES_ORDER_HEADER_FIELDS)
	key += (
		tuple(
			tuple(cstr(tax.get(field)) for field in SALES_ORDER_TAX_KEY_FIELDS) for tax in sales_order.taxes
		),
	)
	if has_order_specific_amounts(sales_order):
		key += (sales_order.sales_order,)

	return key


def has_order_specific_amounts(sales_order):
	if flt(sales_order.discount_amount) and not flt(sales_order.additional_discount_percentage):
		return True

	return any(tax.charge_type == "Actual" for tax in sales_order.taxes)


def get_sales_order_headers(sales_orders):
	sales_orders = [so for so in sales_orders if so]
	if not sales_orders:
		return []

	headers = frappe.get_all(
		"Sales Order",
		filters={"name": ("in", sales_orders)},
		fields=["name as sales_order", *SALES_ORDER_HEADER_FIELDS],
	)
	taxes = get_sales_order_taxes(sales_orders)
	for header in headers:
		header.taxes = taxes.get(header.sales_order, [])

	return headers


def get_sales_order_taxes(sales_orders):
	tax = frappe.qb.DocType("Sales Taxes and Charges")
	rows = (
		frappe.qb.from_(tax)
		.select(tax.parent, *[tax[field] for field in SALES_ORDER_TAX_KEY_FIELDS])
		.where((tax.parenttype == "Sales Order") & (tax.parent.isin(sales_orders)))
		.orderby(tax.parent)
		.orderby(tax.idx)
	).run(as_dict=True)

	taxes = {}
	for row in rows:
		taxes.setdefault(row.parent, []).append(row)

	return taxes


def create_dn_wo_so(pick_list, delivery_note=None):
	return create_delivery_wo_so(pick_list, "Delivery Note", delivery_note).save()


def create_delivery_wo_so(pick_list, target, target_doc=None, selected_locations=None):
	if not target_doc:
		# currency comes from the customer or company, not the global default
		target_doc = frappe.new_doc(target, currency=None)

	target_doc.company = pick_list.company

	if not target_doc.customer:
		target_doc.customer = pick_list.customer

	item_table_mapper_without_so = {
		"doctype": f"{target} Item",
		"field_map": {
			"rate": "rate",
			"name": "name",
			"parent": "",
		},
	}
	map_pl_locations(pick_list, item_table_mapper_without_so, target_doc)
	if target == "Delivery Note":
		from erpnext.stock.outgoing_inspection import prepare_delivery

		prepare_delivery(target_doc, pick_list)
	target_doc.flags.ignore_mandatory = True
	if target == "Sales Invoice":
		target_doc.update_stock = 1

	return target_doc


@frappe.whitelist()
def create_dn_for_pick_lists(
	source_name: str, target_doc: str | dict | Document | None = None, kwargs: str | dict | None = None
):
	"""Get Items from Multiple Pick Lists and create a Delivery Note for filtered customer"""
	if kwargs is None:
		kwargs = {}
	if isinstance(kwargs, str):
		kwargs = json.loads(kwargs)

	pick_list = frappe.get_doc("Pick List", source_name)
	pick_list.check_permission("read")
	validate_item_locations(pick_list)

	sales_order_arg = kwargs.get("sales_order")
	customer_arg = kwargs.get("customer")

	if sales_order_arg:
		sales_orders = {sales_order_arg}
	else:
		sales_orders = {row.sales_order for row in pick_list.locations if row.sales_order}

		if customer_arg:
			sales_orders = frappe.get_all(
				"Sales Order",
				filters={"customer": customer_arg, "name": ["in", list(sales_orders)]},
				pluck="name",
			)

	delivery_note = create_delivery_from_so(
		pick_list, sales_orders, "Delivery Note", target_doc=target_doc, kwargs=kwargs
	)

	# rows without a Sales Order belong to the Pick List's own customer, if it has one
	is_other_customer = customer_arg and pick_list.customer and customer_arg != pick_list.customer
	if (
		not sales_order_arg
		and not is_other_customer
		and not all(item.sales_order for item in pick_list.locations)
	):
		if isinstance(delivery_note, str | dict):
			delivery_note = frappe.get_doc(frappe.parse_json(delivery_note))

		delivery_note = create_delivery_wo_so(
			pick_list, "Delivery Note", delivery_note, set(kwargs.get("filtered_children") or [])
		)

	return delivery_note


def create_dn_with_so(sales_dict, pick_list):
	return create_delivery_with_so(sales_dict, pick_list, "Delivery Note")


def create_delivery_with_so(sales_dict, pick_list, target):
	"""Create target document for each customer (based on SO) in a Pick List."""
	documents = []

	for key in sales_dict:
		document = create_delivery_from_so(pick_list, sales_dict[key], target)
		if document:
			if target == "Delivery Note":
				from erpnext.stock.outgoing_inspection import prepare_delivery

				prepare_delivery(document, pick_list)
			document.flags.ignore_mandatory = True
			# updates packed_items on save
			# save as multiple customers are possible
			if target == "Sales Invoice":
				document.update_stock = 1
			document.save()
			documents.append(document)

	return documents


def create_dn_from_so(pick_list, sales_order_list, delivery_note=None, kwargs=None):
	return create_delivery_from_so(
		pick_list, sales_order_list, "Delivery Note", target_doc=delivery_note, kwargs=kwargs
	)


def create_delivery_from_so(pick_list, sales_order_list, target, target_doc=None, kwargs=None):
	if not sales_order_list:
		return target_doc

	if kwargs is None:
		kwargs = {}

	item_table_mapper = {
		"doctype": f"{target} Item",
		"field_map": {
			"rate": "rate",
			"name": "so_detail",
			"parent": "against_sales_order" if target == "Delivery Note" else "sales_order",
		},
		"condition": lambda doc: abs(doc.delivered_qty) < abs(doc.qty) and doc.delivered_by_supplier != 1,
	}
	selected_locations = set(kwargs.get("filtered_children") or [])

	mapper_kwargs = {"skip_item_mapping": True, "ignore_pricing_rule": pick_list.ignore_pricing_rule}

	target_doc = (
		create_delivery_note_from_sales_order(next(iter(sales_order_list)), target_doc, kwargs=mapper_kwargs)
		if target == "Delivery Note"
		else create_sales_invoice_from_sales_order(
			next(iter(sales_order_list)), target_doc, args=mapper_kwargs
		)
	)

	if not target_doc:
		return

	for so in sales_order_list:
		map_pl_locations(pick_list, item_table_mapper, target_doc, so, selected_locations)

	return target_doc


def map_pl_locations(pick_list, item_mapper, target_doc, sales_order=None, selected_locations=None):
	sales_order_items = (
		{d.name: d for d in frappe.get_doc("Sales Order", sales_order).items} if sales_order else {}
	)
	condition = item_mapper.get("condition")
	# an emptied Sales Order link is stored as ""
	locations = [row for row in pick_list.locations if (row.sales_order or None) == sales_order]
	moved_serial_nos = get_moved_serial_nos(locations)

	for location in locations:
		if location.product_bundle_item:
			continue

		if flt(location.picked_qty) - flt(location.delivered_qty) <= 0:
			continue

		if selected_locations and location.name not in selected_locations:
			continue

		sales_order_item = sales_order_items.get(location.sales_order_item)
		if sales_order_item and condition and not condition(sales_order_item):
			continue

		source_doc = sales_order_item or location

		child_item = map_child_doc(source_doc, target_doc, item_mapper)

		if child_item:
			child_item.against_pick_list = pick_list.name
			child_item.pick_list_item = location.name
			child_item.warehouse = location.warehouse
			child_item.storage_location = location.storage_location
			child_item.qty = flt(location.picked_qty - location.delivered_qty) / (
				flt(child_item.conversion_factor) or 1
			)
			child_item.batch_no = location.batch_no
			child_item.serial_no = get_pending_serial_nos(location, moved_serial_nos)
			child_item.use_serial_batch_fields = location.use_serial_batch_fields

			if not child_item.qty:
				target_doc.items.remove(child_item)
				continue

	add_product_bundles_to_target(pick_list, target_doc, item_mapper, sales_order)
	set_target_missing_values(target_doc)

	target_doc.company = pick_list.company
	if sales_order:
		target_doc.customer = frappe.get_value("Sales Order", sales_order, "customer")


def get_moved_serial_nos(locations, moved_qty_field="delivered_qty"):
	"""Return the lower-cased serial nos that earlier deliveries or transfers of the partly moved rows took."""
	moved = get_moved_entries([row.name for row in locations if row.serial_no and row.get(moved_qty_field)])
	return {
		row: {entry.serial_no.lower() for entry in entries if entry.serial_no}
		for row, entries in moved.items()
	}


def get_pending_serial_nos(location, moved_serial_nos, moved_qty_field="delivered_qty"):
	"""Return the serial nos a partly moved row still has to move, capped at its pending qty."""
	if not location.get(moved_qty_field):
		return location.serial_no

	moved = moved_serial_nos.get(location.name, set())
	pending_serial_nos = [
		number for number in get_serial_nos(location.serial_no) if number.lower() not in moved
	]
	pending_qty = max(cint(flt(location.picked_qty) - flt(location.get(moved_qty_field))), 0)
	return "\n".join(pending_serial_nos[:pending_qty])


def get_moved_entries(pick_list_items):
	"""Return the serial and batch entries that submitted vouchers of the pick list rows took, by row."""
	if not pick_list_items:
		return {}

	pick_list_item_by_voucher_detail = {}
	for doctype in ("Delivery Note Item", "Sales Invoice Item", "Stock Entry Detail"):
		pick_list_item_by_voucher_detail.update(
			frappe.get_all(
				doctype,
				filters={"pick_list_item": ("in", pick_list_items), "docstatus": 1},
				fields=["name", "pick_list_item"],
				as_list=True,
			)
		)
	if not pick_list_item_by_voucher_detail:
		return {}

	bundle = frappe.qb.DocType("Serial and Batch Bundle")
	entry = frappe.qb.DocType("Serial and Batch Entry")
	entries = (
		frappe.qb.from_(entry)
		.join(bundle)
		.on(entry.parent == bundle.name)
		.select(bundle.voucher_detail_no, entry.serial_no, entry.batch_no, entry.qty)
		.where(
			bundle.voucher_detail_no.isin(list(pick_list_item_by_voucher_detail))
			& (bundle.type_of_transaction == "Outward")
			& (bundle.docstatus == 1)
			& (bundle.is_cancelled == 0)
		)
	).run(as_dict=True)

	moved = defaultdict(list)
	for row in entries:
		moved[pick_list_item_by_voucher_detail[row.voucher_detail_no]].append(row)

	return moved


def add_product_bundles_to_delivery_note(
	pick_list: "PickList", delivery_note, item_mapper, sales_order=None
) -> None:
	return add_product_bundles_to_target(pick_list, delivery_note, item_mapper, sales_order)


def add_product_bundles_to_target(
	pick_list, target_doc, item_mapper, sales_order=None, selected_locations=None
) -> None:
	"""Add product bundles found in pick list to target document.

	When mapping pick list items, the bundle item itself isn't part of the
	locations. Dynamically fetch and add parent bundle item into target document."""
	product_bundles = pick_list._get_product_bundles()
	if selected_locations:
		selected_bundles = {
			row.sales_order_item
			for row in pick_list.locations
			if row.product_bundle_item and row.name in selected_locations
		}
		product_bundles = [so_row for so_row in product_bundles if so_row in selected_bundles]

	product_bundle_qty_map = pick_list._get_product_bundle_qty_map(product_bundles)

	for so_row in product_bundles:
		sales_order_item = frappe.get_doc("Sales Order Item", so_row)
		if sales_order and sales_order_item.parent != sales_order:
			continue

		pending_qty = pick_list._compute_picked_qty_for_bundle(
			so_row, product_bundle_qty_map.get(so_row, {}), pending_only=True
		)
		if not pending_qty:
			continue

		target_bundle_item = map_child_doc(sales_order_item, target_doc, item_mapper)
		target_bundle_item.qty = flt(
			pending_qty / (flt(target_bundle_item.conversion_factor) or 1),
			target_bundle_item.precision("qty"),
		)
		target_bundle_item.against_pick_list = pick_list.name


@frappe.whitelist()
def create_stock_entry(pick_list: str | dict):
	pick_list = frappe.get_doc(frappe.parse_json(pick_list))
	pick_list.check_permission("read")
	if pick_list.get("pick_list_type") in ("Customer Demo - Asset Conversion", "Asset Conversion"):
		frappe.throw(
			_(
				"Create a Stock to Asset Conversion from this Pick List. It will consume the picked stock and create the Assets."
			)
		)
	validate_item_locations(pick_list)

	stock_entry = frappe.new_doc("Stock Entry")
	stock_entry.pick_list = pick_list.get("name")
	stock_entry.purpose = pick_list.get("purpose")
	stock_entry.company = pick_list.get("company")

	job_card = pick_list.get("material_request") and frappe.db.get_value(
		"Material Request", pick_list.get("material_request"), "job_card"
	)

	if job_card:
		stock_entry = update_stock_entry_based_on_job_card(pick_list, stock_entry, job_card)
	elif pick_list.get("work_order"):
		stock_entry = update_stock_entry_based_on_work_order(pick_list, stock_entry)
	elif pick_list.get("material_request"):
		stock_entry = update_stock_entry_based_on_material_request(pick_list, stock_entry)
	else:
		stock_entry = update_stock_entry_items_with_no_reference(pick_list, stock_entry)

	stock_entry.set_stock_entry_type()

	if not stock_entry.get("items"):
		return frappe.msgprint(_("All picked items have already been transferred against this Pick List"))

	stock_entry.set_missing_values()

	return stock_entry.as_dict()


@frappe.whitelist()
def get_pending_work_orders(doctype, txt, searchfield, start, page_length, filters, as_dict):
	# same guard as the sibling get_pick_list_query; a Work Order guard would lose Stock and Manufacturing Manager
	frappe.has_permission("Pick List", throw=True)
	check_pick_list_company(filters.get("company"))

	wo = frappe.qb.DocType("Work Order")
	return (
		frappe.qb.from_(wo)
		.select(wo.name, wo.company, wo.planned_start_date)
		.where(
			(wo.status.notin(["Completed", "Stopped"]))
			& (wo.qty > wo.material_transferred_for_manufacturing)
			& (wo.docstatus == 1)
			& (wo.company == filters.get("company"))
			& (wo.name.like(f"%{txt}%"))
		)
		.orderby(Case().when(Locate(txt, wo.name) > 0, Locate(txt, wo.name)).else_(99999))
		.orderby(wo.name)
		.limit(cint(page_length))
		.offset(start)
	).run(as_dict=as_dict)


@frappe.whitelist()
def get_item_details(item_code, uom=None, warehouse=None, company=None, storage_location=None):
	frappe.has_permission("Pick List", throw=True)
	details = frappe.db.get_value("Item", item_code, "stock_uom", as_dict=1)
	details.uom = uom or details.stock_uom
	if uom:
		details.update(get_conversion_factor(item_code, uom))

	if warehouse:
		details.actual_qty = flt(
			get_stock_balance(
				item_code,
				warehouse,
				inventory_dimensions_dict={"storage_location": storage_location},
			)
			if storage_location
			else get_actual_qty(item_code, warehouse)
		)

	if company:
		details.company_total_stock = get_company_total_stock(item_code, company)

	return details


def get_actual_qty(item_code, warehouse):
	return frappe.db.get_value(
		"Bin",
		{"item_code": item_code, "warehouse": warehouse},
		"actual_qty",
	)


def set_delivery_note_missing_values(target):
	return set_target_missing_values(target)


def set_target_missing_values(target):
	target.run_method("set_missing_values")
	target.run_method("set_po_nos")
	target.run_method("calculate_taxes_and_totals")


def stock_entry_exists(pick_list_name):
	return frappe.db.exists("Stock Entry", {"pick_list": pick_list_name})


def update_stock_entry_based_on_job_card(pick_list, stock_entry, job_card):
	job_card = frappe.db.get_value(
		"Job Card",
		job_card,
		[
			"name",
			"work_order",
			"bom_no",
			"semi_fg_bom",
			"for_quantity",
			"transferred_qty",
			"wip_warehouse",
			"wip_storage_location",
			"project",
		],
		as_dict=True,
	)

	stock_entry.purpose = "Material Transfer for Manufacture"
	stock_entry.job_card = job_card.name
	stock_entry.work_order = job_card.work_order
	stock_entry.from_bom = 1
	stock_entry.bom_no = job_card.semi_fg_bom or job_card.bom_no
	stock_entry.fg_completed_qty = max(flt(job_card.for_quantity) - flt(job_card.transferred_qty), 0)
	stock_entry.to_warehouse = job_card.wip_warehouse
	stock_entry.project = job_card.project

	job_card_items = get_job_card_items_by_material_request_item(pick_list)

	moved_serial_nos = get_moved_serial_nos(pick_list.locations, "transferred_qty")
	for location in pick_list.locations:
		if get_pending_transfer_stock_qty(location) <= 0:
			continue
		item = frappe._dict()
		update_common_item_properties(item, location, moved_serial_nos)
		item.t_warehouse = job_card.wip_warehouse
		item.to_storage_location = job_card.wip_storage_location
		item.job_card_item = job_card_items.get(location.material_request_item)
		stock_entry.append("items", item)

	return stock_entry


def get_job_card_items_by_material_request_item(pick_list):
	material_request_items = [
		location.material_request_item for location in pick_list.locations if location.material_request_item
	]
	if not material_request_items:
		return {}

	return dict(
		frappe.get_all(
			"Material Request Item",
			filters={"name": ["in", material_request_items]},
			fields=["name", "job_card_item"],
			as_list=True,
		)
	)


def update_stock_entry_based_on_work_order(pick_list, stock_entry):
	work_order = frappe.get_doc("Work Order", pick_list.get("work_order"))

	stock_entry.purpose = "Material Transfer for Manufacture"
	stock_entry.work_order = work_order.name
	stock_entry.company = work_order.company
	stock_entry.from_bom = 1
	stock_entry.bom_no = work_order.bom_no
	stock_entry.use_multi_level_bom = work_order.use_multi_level_bom
	stock_entry.fg_completed_qty = 0
	if work_order.bom_no:
		stock_entry.inspection_required = frappe.db.get_value("BOM", work_order.bom_no, "inspection_required")

	is_wip_warehouse_group = frappe.db.get_value("Warehouse", work_order.wip_warehouse, "is_group")
	if not (is_wip_warehouse_group and work_order.skip_transfer):
		wip_warehouse = work_order.wip_warehouse
	else:
		wip_warehouse = None
	stock_entry.to_warehouse = wip_warehouse

	stock_entry.project = work_order.project

	moved_serial_nos = get_moved_serial_nos(pick_list.locations, "transferred_qty")
	for location in pick_list.locations:
		if get_pending_transfer_stock_qty(location) <= 0:
			continue
		item = frappe._dict()
		update_common_item_properties(item, location, moved_serial_nos)
		item.t_warehouse = wip_warehouse
		item.to_storage_location = (
			work_order.wip_storage_location if wip_warehouse == work_order.wip_warehouse else None
		)

		stock_entry.append("items", item)

	return stock_entry


def update_stock_entry_based_on_material_request(pick_list, stock_entry):
	moved_serial_nos = get_moved_serial_nos(pick_list.locations, "transferred_qty")
	for location in pick_list.locations:
		if get_pending_transfer_stock_qty(location) <= 0:
			continue
		target_warehouse = None
		target_storage_location = None
		if location.material_request_item:
			request_item = frappe.get_value(
				"Material Request Item",
				location.material_request_item,
				["warehouse", "storage_location"],
				as_dict=True,
			)
			if request_item:
				target_warehouse = request_item.warehouse
				target_storage_location = request_item.storage_location
		item = frappe._dict()
		update_common_item_properties(item, location, moved_serial_nos)
		item.t_warehouse = target_warehouse
		item.to_storage_location = target_storage_location
		stock_entry.append("items", item)

	return stock_entry


def update_stock_entry_items_with_no_reference(pick_list, stock_entry):
	moved_serial_nos = get_moved_serial_nos(pick_list.locations, "transferred_qty")
	for location in pick_list.locations:
		if get_pending_transfer_stock_qty(location) <= 0:
			continue
		item = frappe._dict()
		update_common_item_properties(item, location, moved_serial_nos)

		stock_entry.append("items", item)

	return stock_entry


def get_pending_transfer_stock_qty(location):
	"""Stock qty of this pick list row still to be moved into a Stock Entry."""
	return flt(location.picked_qty) - flt(location.transferred_qty)


def update_common_item_properties(item, location, moved_serial_nos):
	pending_stock_qty = get_pending_transfer_stock_qty(location)
	item.item_code = location.item_code
	item.item_name = location.item_name
	item.s_warehouse = location.warehouse
	item.storage_location = location.storage_location
	item.transfer_qty = pending_stock_qty
	item.qty = flt(pending_stock_qty / (location.conversion_factor or 1), location.precision("qty"))
	item.uom = location.uom
	item.conversion_factor = location.conversion_factor
	item.stock_uom = location.stock_uom
	item.material_request = location.material_request
	item.serial_no = get_pending_serial_nos(location, moved_serial_nos, "transferred_qty")
	item.batch_no = location.batch_no
	item.use_serial_batch_fields = location.use_serial_batch_fields
	item.material_request_item = location.material_request_item
	item.pick_list_item = location.name


def get_rejected_warehouses():
	if not hasattr(frappe.local, "rejected_warehouses"):
		frappe.local.rejected_warehouses = []

	if not frappe.local.rejected_warehouses:
		frappe.local.rejected_warehouses = frappe.get_all(
			"Warehouse", filters={"is_rejected_warehouse": 1}, pluck="name"
		)

	return frappe.local.rejected_warehouses


def check_pick_list_company(company: str | None) -> None:
	if company is not None and not isinstance(company, str):
		frappe.throw(_("Company must be text"), frappe.ValidationError)

	if not company:
		return

	from erpnext.stock.doctype.company_restriction.company_restriction import get_allowed_companies

	allowed_companies = get_allowed_companies(frappe.session.user, "Pick List")
	if allowed_companies and company not in allowed_companies:
		frappe.throw(_("Not permitted for {0}").format(company), frappe.PermissionError)


@frappe.whitelist()
def get_pick_list_query(doctype, txt, searchfield, start, page_len, filters):
	frappe.has_permission("Pick List", throw=True)

	if not filters.get("company"):
		frappe.throw(_("Please select a Company"))

	check_pick_list_company(filters.get("company"))

	PICK_LIST = frappe.qb.DocType("Pick List")
	PICK_LIST_ITEM = frappe.qb.DocType("Pick List Item")
	SALES_ORDER = frappe.qb.DocType("Sales Order")

	# rows without a Sales Order belong to the Pick List's own customer
	customer = Coalesce(SALES_ORDER.customer, PICK_LIST.customer)
	query = (
		frappe.qb.from_(PICK_LIST)
		.join(PICK_LIST_ITEM)
		.on(PICK_LIST.name == PICK_LIST_ITEM.parent)
		.left_join(SALES_ORDER)
		.on(PICK_LIST_ITEM.sales_order == SALES_ORDER.name)
		.select(
			PICK_LIST.name,
			customer.as_("customer"),
			Replace(GROUP_CONCAT(PICK_LIST_ITEM.sales_order).distinct(), ",", "<br>").as_("sales_order"),
		)
		.where(PICK_LIST.docstatus == 1)
		.where(PICK_LIST.purpose == "Delivery")
		.where(PICK_LIST.status.isin(["Open", "Partly Delivered"]))
		.where(PICK_LIST.company == filters.get("company"))
		.where(customer == filters.get("customer"))
		.groupby(PICK_LIST.name)
	)

	for permission_doctype, table in (("Pick List", PICK_LIST), ("Sales Order", SALES_ORDER)):
		for condition in get_user_permission_conditions_qb(permission_doctype, table):
			query = query.where(condition)

	if filters.get("sales_order"):
		query = query.where(PICK_LIST_ITEM.sales_order == filters.get("sales_order"))

	if txt:
		meta = frappe.get_meta("Pick List")
		search_fields = meta.get_search_fields()

		txt = f"%{txt}%"
		txt_condition = PICK_LIST[search_fields[-1]].like(txt)

		for field in search_fields[:-1]:
			txt_condition |= PICK_LIST[field].like(txt)

		query = query.where(txt_condition)

	return query.run(as_dict=True)


def get_delivered_bundle_component_qty(pick_list, sales_order_items):
	"""Return the delivered qty and the lower-cased delivered serial nos by bundle location key."""
	delivered_qty, delivered_serial_nos = defaultdict(float), defaultdict(set)
	for parenttype in ("Delivery Note", "Sales Invoice"):
		for row in get_delivered_packed_items(pick_list, parenttype, sales_order_items):
			key = (row.so_detail, row.item_code, row.warehouse, row.batch_no or "")
			delivered_qty[key] += flt(row.delivered_qty)
			delivered_serial_nos[key].update(number.lower() for number in get_serial_nos(row.serial_no))

	return delivered_qty, delivered_serial_nos


def get_delivered_packed_items(pick_list, parenttype, sales_order_items):
	packed_item = frappe.qb.DocType("Packed Item")
	transaction_item = frappe.qb.DocType(f"{parenttype} Item")
	query = (
		frappe.qb.from_(transaction_item)
		.inner_join(packed_item)
		.on(
			(packed_item.parent == transaction_item.parent)
			& (packed_item.parent_detail_docname == transaction_item.name)
			& (packed_item.parenttype == parenttype)
		)
	)
	conditions = (
		(transaction_item.docstatus == 1)
		& (transaction_item.against_pick_list == pick_list)
		& transaction_item.so_detail.isin(sales_order_items)
	)

	if parenttype == "Sales Invoice":
		transaction = frappe.qb.DocType(parenttype)
		query = query.inner_join(transaction).on(transaction.name == transaction_item.parent)
		conditions &= transaction.update_stock == 1

	return (
		query.select(
			transaction_item.so_detail,
			packed_item.item_code,
			packed_item.warehouse,
			packed_item.batch_no,
			packed_item.serial_no,
			Sum(packed_item.qty).as_("delivered_qty"),
		)
		.where(conditions)
		.groupby(
			transaction_item.so_detail,
			packed_item.item_code,
			packed_item.warehouse,
			packed_item.batch_no,
			packed_item.serial_no,
		)
	).run(as_dict=True)

from erpnext.stock.doctype.serial_no.serial_no import get_serial_nos
from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import get_reserved_serial_nos_for_sre
