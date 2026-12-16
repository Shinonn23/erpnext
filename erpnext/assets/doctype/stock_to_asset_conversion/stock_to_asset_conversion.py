import frappe
from frappe import _
from frappe.utils import cint, flt, get_datetime, getdate, nowtime

import erpnext
from erpnext.assets.doctype.asset_category.asset_category import get_asset_category_account
from erpnext.assets.doctype.location.location import validate_asset_location
from erpnext.controllers.stock_controller import StockController, get_item_wise_inventory_account_map
from erpnext.stock.doctype.inventory_dimension.inventory_dimension import (
	get_document_wise_inventory_dimensions,
)
from erpnext.stock.serial_batch_bundle import SerialNoValuation
from erpnext.stock.utils import _get_incoming_rate, get_stock_balance

_GENERATED_ASSET_TOKEN = object()


def get_native_conversion_source(asset):
	if asset.flags.get("stock_conversion_token") is _GENERATED_ASSET_TOKEN:
		return asset.flags.get("stock_conversion_source")


def is_expensed_conversion_asset(asset):
	conversion_name = asset.get("stock_to_asset_conversion")
	if not conversion_name:
		return False
	conversion = frappe.get_doc("Stock to Asset Conversion", conversion_name)
	if conversion.docstatus == 2 or conversion.company != asset.company:
		return False
	trusted_save = get_native_conversion_source(asset) == conversion_name
	return any(
		row.accounting_treatment == "Expense Immediately"
		and row.source_item_row == asset.get("stock_to_asset_conversion_item")
		and row.source_unit_index == asset.get("stock_to_asset_conversion_unit")
		and row.asset_item_code == asset.item_code
		and (row.asset == asset.name or trusted_save)
		for row in conversion.assets
	)


class StocktoAssetConversion(StockController):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.assets.doctype.stock_to_asset_conversion_asset.stock_to_asset_conversion_asset import (
			StocktoAssetConversionAsset,
		)
		from erpnext.assets.doctype.stock_to_asset_conversion_item.stock_to_asset_conversion_item import (
			StocktoAssetConversionItem,
		)

		amended_from: DF.Link | None
		asset_location: DF.Link | None
		assets: DF.Table[StocktoAssetConversionAsset]
		company: DF.Link
		borrowing: DF.Link | None
		borrowing_item: DF.Data | None
		demo_customer: DF.Link | None
		department: DF.Link | None
		material_request: DF.Link | None
		naming_series: DF.Literal["ACC-STAC-.YYYY.-"]
		pick_list: DF.Link | None
		posting_date: DF.Date
		posting_time: DF.Time
		status: DF.Literal["Draft", "Submitted", "Cancelled"]
		stock_items: DF.Table[StocktoAssetConversionItem]
		total_value: DF.Currency
	# end: auto-generated types

	def validate(self):
		self.set_department()
		self.validate_company_settings()
		self.sync_pick_list_selections()
		self.sync_material_request_rows()
		from erpnext.stock.doctype.storage_location.storage_location import set_default_storage_locations

		set_default_storage_locations(self)
		self.validate_storage_locations()
		self.set_missing_values()
		self.validate_stock_items()
		self.validate_borrowing_source()
		self.build_asset_preview()
		self.validate_accounting_treatments()
		self.calculate_totals()
		from erpnext.stock.warehouse_policy import validate_document_policy

		validate_document_policy(self)

	def validate_company_settings(self):
		if not self.company:
			frappe.throw(_("Company is required"))
		previous = self.get_doc_before_save()
		if self.pick_list and (not previous or previous.pick_list != self.pick_list):
			frappe.throw(_("Create Stock to Asset Conversions directly without a Pick List."))
		if not self.posting_time:
			self.posting_time = nowtime()
		if self.material_request:
			request = frappe.get_doc("Material Request", self.material_request)
			if request.docstatus != 1:
				frappe.throw(_("Conversion can only be made from a submitted Material Request"))
			if request.company != self.company:
				frappe.throw(_("Request and Conversion must belong to the same Company"))
		if self.pick_list:
			pick_list = frappe.get_cached_doc("Pick List", self.pick_list)
			if pick_list.company != self.company:
				frappe.throw(_("Pick List and Conversion must belong to the same Company"))

	def set_missing_values(self):
		if not self.borrowing and not self.asset_location and self.stock_items:
			for row in self.stock_items:
				self.asset_location = frappe.db.get_value("Warehouse", row.warehouse, "asset_location")
				if self.asset_location:
					break
		for row in self.stock_items:
			row.stock_qty = flt(row.qty)
			if row.item_code:
				item = frappe.get_cached_doc("Item", row.item_code)
				row.stock_uom = item.stock_uom
				# the row names the asset Item; the stock Item's own mapping only fills an empty row
				# (Siwat's UX review, 6 Nov 2026: the stock team no longer edits each Item first)
				row.asset_item_code = row.asset_item_code or item.default_asset_item_for_conversion
				if row.warehouse:
					args = frappe._dict(
						item_code=row.item_code,
						warehouse=row.warehouse,
						posting_date=self.posting_date,
						posting_time=self.posting_time,
						qty=-1 * flt(row.qty),
						company=self.company,
						voucher_type=self.doctype,
						voucher_no=self.name,
						serial_and_batch_bundle=row.serial_and_batch_bundle,
						inventory_dimensions_dict=self.get_inventory_dimensions_for_row(row),
					)
					row.actual_qty = get_stock_balance(
						row.item_code,
						row.warehouse,
						self.posting_date,
						self.posting_time,
						inventory_dimensions_dict=args.inventory_dimensions_dict,
					)
					row.valuation_rate = _get_incoming_rate(args, raise_error_if_no_rate=False)
					row.amount = flt(row.qty) * flt(row.valuation_rate)

	def get_inventory_dimensions_for_row(self, row):
		return {
			dimension.target_fieldname: row.get(dimension.source_fieldname)
			for dimension in get_document_wise_inventory_dimensions(row.doctype)
		}

	def validate_stock_items(self):
		if not self.stock_items:
			frappe.throw(_("At least one Stock Item is required"))
		request_qty = {}
		converted_request_qty = {}
		for row in self.stock_items:
			if not row.warehouse:
				frappe.throw(_("Row {0}: Warehouse is required").format(row.idx))
			item = frappe.get_cached_doc("Item", row.item_code)
			if not item.is_stock_item:
				frappe.throw(_("Row {0}: {1} must be a Stock Item").format(row.idx, row.item_code))
			target_code = row.asset_item_code or item.default_asset_item_for_conversion
			if not target_code:
				frappe.throw(_("Row {0}: Set Asset Item Code on {1}").format(row.idx, row.item_code))
			target = frappe.get_cached_doc("Item", target_code)
			if not target.is_fixed_asset or target.is_stock_item:
				frappe.throw(_("Row {0}: Target Item must be a non-stock Fixed Asset Item").format(row.idx))
			if not target.asset_category:
				frappe.throw(
					_("Row {0}: Set an Asset Category on target Item {1}").format(row.idx, target.name)
				)
			if flt(row.qty) <= 0 or flt(row.qty) % 1:
				frappe.throw(_("Row {0}: Qty must be a positive whole number").format(row.idx))
			warehouse_company = frappe.db.get_value("Warehouse", row.warehouse, "company")
			if warehouse_company != self.company:
				frappe.throw(_("Row {0}: Warehouse must belong to Company {1}").format(row.idx, self.company))
			if flt(row.actual_qty) < flt(row.qty):
				frappe.throw(_("Row {0}: Qty exceeds available stock in {1}").format(row.idx, row.warehouse))
			if row.serial_and_batch_bundle:
				self.validate_bundle(row, item)
			if self.material_request:
				if not row.material_request_item:
					frappe.throw(_("Row {0}: Select a Material Request Item").format(row.idx))
				request = frappe.get_cached_doc("Material Request", self.material_request)
				request_row = frappe.db.get_value(
					"Material Request Item",
					row.material_request_item,
					[
						"parent",
						"item_code",
						"item_type",
						"from_warehouse",
						"stock_qty",
						"qty",
						"fulfilled_qty",
					],
					as_dict=True,
				)
				if (
					not request_row
					or request_row.parent != request.name
					or request_row.item_code != row.item_code
					or request_row.item_type != "Stock Item"
					or request_row.from_warehouse != row.warehouse
				):
					frappe.throw(
						_("Row {0}: Stock Item is not requested on the linked Material Request").format(
							row.idx
						)
					)
				request_qty[row.material_request_item] = (
					flt(request_row.stock_qty or request_row.qty)
					- flt(request_row.fulfilled_qty)
					- self.get_already_converted_qty(row.material_request_item)
				)
				converted_request_qty[row.material_request_item] = converted_request_qty.get(
					row.material_request_item, 0
				) + flt(row.stock_qty)
			elif row.material_request_item:
				frappe.throw(
					_("Row {0}: Material Request Item requires a linked Material Request").format(row.idx)
				)
		for request_item, qty in converted_request_qty.items():
			if qty > request_qty[request_item]:
				frappe.throw(
					_(
						"Converted quantity exceeds the remaining quantity for Material Request Item {0}"
					).format(request_item)
				)

	def get_already_converted_qty(self, request_item):
		return flt(
			frappe.db.sql(
				"""select sum(input.stock_qty) from `tabStock to Asset Conversion Item` input
				join `tabStock to Asset Conversion` conversion on conversion.name = input.parent
				where input.material_request_item = %s and conversion.material_request = %s
				and conversion.docstatus = 1 and conversion.name != %s""",
				(request_item, self.material_request, self.name or ""),
			)[0][0]
		)

	def validate_bundle(self, row, item):
		bundle = frappe.get_doc("Serial and Batch Bundle", row.serial_and_batch_bundle)
		if bundle.item_code != row.item_code or bundle.warehouse != row.warehouse:
			frappe.throw(
				_("Row {0}: Bundle Item and Warehouse must match the conversion row").format(row.idx)
			)
		if (
			bundle.docstatus == 0
			and bundle.voucher_type == self.doctype
			and not bundle.voucher_no
			and not bundle.voucher_detail_no
		):
			bundle.check_permission("write")
			bundle.set_serial_and_batch_values(self, row, qty_field="qty")
			bundle.reload()
		if self.pick_list:
			linked_to_conversion_row = (
				bundle.voucher_type == self.doctype
				and bundle.voucher_no == self.name
				and bundle.voucher_detail_no == row.name
			)
			linked_to_pick_list_row = False
			if bundle.voucher_type == "Pick List" and bundle.voucher_no == self.pick_list:
				pick_list_item = frappe.db.get_value(
					"Pick List Item",
					bundle.voucher_detail_no,
					["parent", "item_code", "warehouse"],
					as_dict=True,
				)
				linked_to_pick_list_row = bool(
					pick_list_item
					and pick_list_item.parent == self.pick_list
					and pick_list_item.item_code == row.item_code
					and pick_list_item.warehouse == row.warehouse
				)
			if not (linked_to_conversion_row or linked_to_pick_list_row):
				frappe.throw(
					_("Row {0}: Pick List Bundle does not match this Conversion row").format(row.idx)
				)
		else:
			if not (
				bundle.voucher_type == self.doctype
				and bundle.voucher_no == self.name
				and bundle.voucher_detail_no == row.name
			):
				frappe.throw(
					_(
						"Row {0}: Without a Pick List, the Serial and Batch Bundle must be created for this Conversion row"
					).format(row.idx)
				)
		if bundle.type_of_transaction != "Outward":
			frappe.throw(_("Row {0}: The Serial and Batch Bundle must be Outward").format(row.idx))
		if abs(flt(bundle.total_qty)) != flt(row.qty):
			frappe.throw(_("Row {0}: Bundle Qty must match conversion Qty").format(row.idx))
		row.bundle_summary = "\n".join(
			" / ".join(value for value in (entry.serial_no, entry.batch_no) if value)
			for entry in bundle.entries
		)

	def sync_pick_list_selections(self):
		if not self.pick_list:
			return

		pick_list = frappe.get_doc("Pick List", self.pick_list)
		if pick_list.docstatus != 1:
			frappe.throw(_("Pick List must be submitted before conversion"))
		if pick_list.company != self.company or pick_list.purpose != "Material Transfer":
			frappe.throw(_("Pick List must be a submitted Material Transfer for this Company"))
		if (
			pick_list.material_request
			and self.material_request
			and pick_list.material_request != self.material_request
		):
			frappe.throw(_("Pick List must be linked to the selected Material Request"))
		if pick_list.material_request and not self.material_request:
			self.material_request = pick_list.material_request
		if self.material_request:
			request = frappe.get_doc("Material Request", self.material_request)
			if request.docstatus != 1 or request.company != self.company:
				frappe.throw(_("Pick List Material Request must be submitted and belong to this Company"))

		locations_by_conversion_row = {}
		for location in pick_list.locations:
			key = location.material_request_item or (location.item_code, location.warehouse)
			locations_by_conversion_row.setdefault(key, []).append(location)
		used_locations = set()

		for row in self.stock_items:
			if row.material_request_item:
				candidates = locations_by_conversion_row.get(row.material_request_item, [])
			else:
				candidates = [
					location
					for location in pick_list.locations
					if location.item_code == row.item_code and location.warehouse == row.warehouse
				]
			locations = [location for location in candidates if location.name not in used_locations]
			if len(locations) != 1:
				frappe.throw(
					_(
						"Row {0}: Pick List must have exactly one matching picked row; split duplicate rows in the same way"
					).format(row.idx)
				)
			location = locations[0]
			if (
				location.item_code != row.item_code
				or location.warehouse != row.warehouse
				or flt(location.picked_qty) != flt(row.qty)
			):
				frappe.throw(
					_("Row {0}: Picked Item and Warehouse must match this Conversion row").format(row.idx)
				)
			used_locations.add(location.name)
			row.material_request_item = location.material_request_item
			row.serial_and_batch_bundle = location.serial_and_batch_bundle
			for dimension in get_document_wise_inventory_dimensions(row.doctype):
				fieldname = dimension.source_fieldname
				if row.meta.has_field(fieldname) and not row.get(fieldname) and location.get(fieldname):
					row.set(fieldname, location.get(fieldname))
			if (
				row.meta.has_field("storage_location")
				and not row.storage_location
				and location.get("storage_location")
			):
				row.storage_location = location.storage_location
		if len(used_locations) != len(pick_list.locations):
			frappe.throw(_("Every selected Pick List row must be included in the Conversion"))

	def sync_material_request_rows(self):
		if not self.material_request:
			return

		request = frappe.get_doc("Material Request", self.material_request)
		rows = frappe.get_all(
			"Material Request Item",
			filters={"parent": request.name, "item_type": "Stock Item"},
			fields=["name", "item_code", "from_warehouse"],
		)
		for row in self.stock_items:
			if row.material_request_item:
				continue
			matches = [
				request_row
				for request_row in rows
				if request_row.item_code == row.item_code and request_row.from_warehouse == row.warehouse
			]
			if len(matches) == 1:
				row.material_request_item = matches[0].name
			elif self.pick_list:
				# Pick List synchronization sets the exact source row when available.
				continue
			else:
				frappe.throw(
					_("Row {0}: Select an unambiguous Material Request Item for this Stock Item").format(
						row.idx
					)
				)

	def build_asset_preview(self):
		accounting_fields = (
			"accounting_treatment",
			"purchase_price_source",
			"purchase_reference_type",
			"purchase_reference",
			"purchase_reference_item",
			"purchase_unit_price",
			"purchase_price_reason",
			"expense_account",
		)
		existing_accounting = {
			(row.source_item_row, row.source_unit_index): {
				field: row.get(field) for field in accounting_fields
			}
			for row in self.assets
		}
		existing_categories = {}
		existing_locations = {}
		existing_assets = {}
		previous = self.get_doc_before_save()
		previous_outputs = (
			{(row.source_item_row, row.source_unit_index): row for row in previous.assets} if previous else {}
		)
		for row in self.assets:
			key = (row.source_item_row, row.source_unit_index)
			if not all(key):
				continue
			category = row.asset_category
			location = row.asset_location
			if row.asset and frappe.db.exists("Asset", row.asset):
				asset = frappe.get_doc("Asset", row.asset)
				if (
					asset.stock_to_asset_conversion != self.name
					or asset.stock_to_asset_conversion_item != row.source_item_row
					or asset.stock_to_asset_conversion_unit != row.source_unit_index
				):
					frappe.throw(_("Asset {0} is not linked to this Conversion unit").format(asset.name))
				existing_assets[key] = asset.name
				previous_row = previous_outputs.get(key)
				if not previous_row or category == previous_row.asset_category:
					category = asset.asset_category or category
				if not previous_row or location == previous_row.asset_location:
					location = asset.location or location
			if category:
				existing_categories[key] = category
			if location:
				existing_locations[key] = location
		self.set("assets", [])
		for row in self.stock_items:
			source_unit_index = 0
			warehouse_location = (
				None if self.borrowing else frappe.db.get_value("Warehouse", row.warehouse, "asset_location")
			)
			entries = []
			if row.serial_and_batch_bundle:
				entries = frappe.get_all(
					"Serial and Batch Entry",
					filters={"parent": row.serial_and_batch_bundle, "is_cancelled": 0},
					fields=["serial_no", "batch_no", "qty", "incoming_rate"],
					order_by="idx asc",
				)
			if not entries:
				entries = [frappe._dict(qty=row.qty, incoming_rate=row.valuation_rate)]
			serials = [entry.serial_no for entry in entries if entry.serial_no]
			rates = self.get_serial_costs(row, serials) if serials else {}
			for entry in entries:
				unit_count = cint(abs(flt(entry.qty)))
				if flt(entry.qty) % 1:
					frappe.throw(_("Asset conversion requires whole unit quantities"))
				for _asset_index in range(unit_count):
					source_unit_index += 1
					asset_value = (
						flt(rates.get(entry.serial_no)) if entry.serial_no else flt(row.valuation_rate)
					)
					asset_location = self.asset_location
					if not self.borrowing:
						asset_location = existing_locations.get(
							(row.name, source_unit_index), warehouse_location or self.asset_location
						)
					category = existing_categories.get(
						(row.name, source_unit_index)
					) or frappe.get_cached_value("Item", row.asset_item_code, "asset_category")
					self.append(
						"assets",
						{
							**existing_accounting.get((row.name, source_unit_index), {}),
							"asset": existing_assets.get((row.name, source_unit_index)),
							"source_item_row": row.name,
							"source_unit_index": source_unit_index,
							"asset_item_code": row.asset_item_code,
							"asset_serial_number": entry.serial_no,
							"source_serial_no": entry.serial_no,
							"source_batch_no": entry.batch_no,
							"asset_value": asset_value,
							"asset_location": asset_location,
							"asset_category": category,
						},
					)

	def get_serial_costs(self, row, serials):
		valuation = SerialNoValuation.__new__(SerialNoValuation)
		valuation.sle = frappe._dict(
			item_code=row.item_code,
			warehouse=row.warehouse,
			voucher_no=self.name,
			posting_datetime=get_datetime(f"{self.posting_date} {self.posting_time}"),
		)
		return valuation.get_serial_no_wise_incoming_rate(serials)

	def calculate_totals(self):
		self.total_value = sum(flt(row.amount) for row in self.stock_items)

	def validate_accounting_treatments(self):
		for output in self.assets:
			if output.accounting_treatment not in (None, "", "Capitalize", "Expense Immediately"):
				frappe.throw(_("Row {0}: Invalid accounting treatment.").format(output.idx))
			if output.accounting_treatment != "Expense Immediately":
				continue
			validators = frappe.get_hooks("stock_to_asset_immediate_expense_validators")
			if not validators:
				frappe.throw(_("Configure an immediate-expense policy before using this accounting treatment."))
			if not erpnext.is_perpetual_inventory_enabled(self.company):
				frappe.throw(_("Immediate Demo expense currently requires perpetual inventory accounting."))
			self.set_purchase_unit_price(output)
			if output.purchase_unit_price < 0:
				frappe.throw(_("The purchase price cannot be negative."))
			for validator in validators:
				frappe.get_attr(validator)(self, output)
			if not output.expense_account:
				frappe.throw(_("Row {0}: Select a Demo Expense Account.").format(output.idx))
			account = frappe.get_cached_doc("Account", output.expense_account)
			if (
				account.company != self.company
				or account.is_group
				or account.disabled
				or account.root_type != "Expense"
			):
				frappe.throw(_("Select an enabled expense ledger account for this company."))

	def set_purchase_unit_price(self, output):
		if output.purchase_price_source == "Manual Evidence":
			if flt(output.purchase_unit_price) <= 0 or not (output.purchase_price_reason or "").strip():
				frappe.throw(_("Enter the purchase price and explain its source."))
			return
		if output.purchase_price_source not in (None, "", "Purchase Document"):
			frappe.throw(_("Select a valid purchase price source."))
		if output.purchase_reference_type not in ("Purchase Receipt", "Purchase Invoice"):
			frappe.throw(_("Select Purchase Receipt or Purchase Invoice as the purchase reference type."))
		if not output.purchase_reference or not output.purchase_reference_item:
			frappe.throw(_("Row {0}: Select a purchase document and its item row.").format(output.idx))
		purchase = frappe.get_doc(output.purchase_reference_type, output.purchase_reference)
		purchase.check_permission("read")
		if (
			purchase.docstatus != 1
			or purchase.is_return
			or purchase.company != self.company
			or getdate(purchase.posting_date) > getdate(self.posting_date)
		):
			frappe.throw(
				_("Select a submitted purchase document for this company dated on or before conversion.")
			)
		if any(
			tax.category in ("Valuation", "Valuation and Total") and flt(tax.base_tax_amount)
			for tax in purchase.get("taxes", [])
		):
			frappe.throw(
				_(
					"This purchase includes valuation charges. Use Manual Evidence to confirm the price including non-recoverable VAT."
				)
			)
		source = next(row for row in self.stock_items if row.name == output.source_item_row)
		purchase_row = next(
			(row for row in purchase.get("items") if row.name == output.purchase_reference_item), None
		)
		if not purchase_row or purchase_row.item_code != source.item_code or flt(purchase_row.stock_qty) <= 0:
			frappe.throw(
				_("Row {0}: Purchase reference item must match the source Stock Item.").format(output.idx)
			)
		self.validate_purchase_provenance(output, purchase_row)
		output.purchase_unit_price = flt(purchase_row.base_net_amount) / flt(purchase_row.stock_qty)

	def validate_purchase_provenance(self, output, purchase_row):
		if not output.source_serial_no and not output.source_batch_no:
			frappe.throw(
				_(
					"Purchase provenance cannot be verified without Serial or Batch details. Accounting evidence is required."
				)
			)
		if purchase_row.get("purchase_receipt") and purchase_row.get("pr_detail"):
			receipt = frappe.get_doc("Purchase Receipt", purchase_row.purchase_receipt)
			receipt.check_permission("read")
			if receipt.docstatus != 1 or receipt.is_return or receipt.company != self.company:
				frappe.throw(_("The invoice must reference a submitted purchase receipt for this company."))
			purchase_row = next(
				(row for row in receipt.get("items") if row.name == purchase_row.pr_detail), None
			)
			if not purchase_row:
				frappe.throw(_("The invoice purchase receipt item reference is invalid."))
		bundle = purchase_row.get("serial_and_batch_bundle")
		if bundle:
			filters = {"parent": bundle, "is_cancelled": 0}
			if output.source_serial_no:
				filters["serial_no"] = output.source_serial_no
			if output.source_batch_no:
				filters["batch_no"] = output.source_batch_no
			matched = frappe.db.exists("Serial and Batch Entry", filters)
		else:
			matched = (
				not output.source_serial_no
				or output.source_serial_no in (purchase_row.get("serial_no") or "").splitlines()
			) and (not output.source_batch_no or output.source_batch_no == purchase_row.get("batch_no"))
		if not matched:
			frappe.throw(_("The purchase item does not contain this conversion unit's Serial or Batch."))

	def before_submit(self):
		if not self.assets:
			frappe.throw(_("At least one Stock Item is required"))
		for row in self.stock_items:
			item = frappe.get_cached_doc("Item", row.item_code)
			if not item.has_serial_no or not item.use_serial_no_wise_valuation:
				frappe.throw(
					_(
						"Row {0}: Conversion requires a serialized Item with serial number wise valuation enabled"
					).format(row.idx)
				)
			serials = (
				frappe.get_all(
					"Serial and Batch Entry",
					filters={"parent": row.serial_and_batch_bundle, "is_cancelled": 0},
					pluck="serial_no",
				)
				if row.serial_and_batch_bundle
				else []
			)
			if not serials or any(not serial for serial in serials):
				frappe.throw(_("Row {0}: Select a Serial Number for every unit").format(row.idx))
			rates = self.get_serial_costs(row, serials)
			if any(serial not in rates for serial in serials):
				frappe.throw(
					_("Row {0}: Serial Number valuation history is missing in the selected Warehouse").format(
						row.idx
					)
				)
		if self.material_request:
			self.lock_material_request_items()
		if self.borrowing:
			from erpnext.borrowing.doctype.borrowing.borrowing_core import lock_borrowing

			lock_borrowing(self.borrowing)
			self.validate_borrowing_source()
		if any(not output.asset for output in self.assets):
			frappe.throw(_("Use Create > Assets to generate the approved Assets before submitting."))
		self.sync_draft_assets()
		if self.material_request:
			self.validate_stock_items()
		if self.pick_list and frappe.db.get_value("Pick List", self.pick_list, "docstatus") != 1:
			frappe.throw(_("Submit the linked Pick List before submitting this conversion"))
		for row in self.stock_items:
			item = frappe.get_cached_doc("Item", row.item_code)
			if (item.has_serial_no or item.has_batch_no) and not row.serial_and_batch_bundle:
				frappe.throw(_("Row {0}: Select Serial / Batch details before conversion").format(row.idx))
			if row.serial_and_batch_bundle:
				self.validate_bundle(row, item)
		for output in self.assets:
			asset = frappe.get_doc("Asset", output.asset)
			if asset.docstatus != 0 or asset.stock_to_asset_conversion != self.name:
				frappe.throw(_("Asset {0} must remain a Draft linked to this Conversion").format(asset.name))
			output.asset_category = asset.asset_category
			output.asset_location = asset.location or output.asset_location
			if output.accounting_treatment != "Expense Immediately":
				output.asset_value = flt(asset.net_purchase_amount)
			if not output.asset_location:
				frappe.throw(_("Select an Asset Location for {0}").format(output.asset_item_code))
			source_row = next((row for row in self.stock_items if row.name == output.source_item_row), None)
			mapped_location = (
				frappe.db.get_value("Warehouse", source_row.warehouse, "asset_location")
				if source_row and not self.borrowing
				else None
			)
			if self.borrowing and output.asset_location != self.asset_location:
				frappe.throw(
					_("Asset Location for {0} must match the physical Location on the conversion.").format(
						output.asset_item_code
					)
				)
			if mapped_location and output.asset_location != mapped_location:
				frappe.throw(
					_("Asset Location for {0} must match Warehouse mapping {1}").format(
						output.asset_item_code, mapped_location
					)
				)
			category = output.asset_category
			if not category:
				frappe.throw(_("Select an Asset Category for {0}.").format(output.asset_item_code))
			if output.accounting_treatment != "Expense Immediately":
				if not frappe.get_cached_doc("Asset Category", category).finance_books:
					frappe.throw(_("Configure the depreciation plan in Asset Category {0}.").format(category))
				get_depreciation_accounts(category, self.company)

	def lock_material_request_items(self):
		request_items = sorted(
			{row.material_request_item for row in self.stock_items if row.material_request_item}
		)
		for request_item in request_items:
			frappe.db.sql(
				"select name from `tabMaterial Request Item` where name = %s for update", request_item
			)

	def on_update(self):
		if self.stock_items:
			self.set_serial_and_batch_bundle(table_name="stock_items")
		if self.docstatus == 0 and any(output.asset for output in self.assets):
			self.sync_draft_assets(create_missing=False)

	def on_submit(self):
		self.update_stock_ledger()
		self.make_gl_entries()
		self.submit_generated_assets()
		self.status = "Submitted"
		self.db_set("status", self.status)
		if self.pick_list:
			frappe.db.set_value("Pick List", self.pick_list, "status", "Completed")
		self.update_borrowing_status()

	def on_cancel(self):
		self.ignore_linked_doctypes = ("GL Entry", "Stock Ledger Entry", "Serial and Batch Bundle", "Asset")
		self.validate_no_active_asset_loan()
		for row in self.assets:
			if row.asset and frappe.db.get_value("Asset", row.asset, "docstatus") == 1:
				self.validate_asset_has_no_follow_up_transactions(row.asset)
				asset_serial = frappe.db.get_value("Asset", row.asset, "source_serial_no")
				asset = frappe.get_doc("Asset", row.asset)
				asset.flags.stock_conversion_token = _GENERATED_ASSET_TOKEN
				asset.flags.stock_conversion_source = self.name
				asset.flags.stock_to_asset_conversion_sync = self.name
				asset.cancel()
				if asset_serial and frappe.db.get_value("Serial No", asset_serial, "asset") == row.asset:
					frappe.db.set_value("Serial No", asset_serial, "asset", None)
		self.update_stock_ledger()
		self.make_gl_entries()
		if self.pick_list and frappe.db.get_value("Pick List", self.pick_list, "docstatus") == 1:
			frappe.get_doc("Pick List", self.pick_list).cancel()
		self.db_set("status", "Cancelled")
		self.update_borrowing_status()

	def validate_borrowing_source(self):
		"""A conversion of a unit an employee holds on a Borrow stock loan (Connect Diagnostics, Siwat 16 Nov 2026): it
		names the loan and the loan row, never a Material Request, takes the unit out of the loan's Loan warehouse and only
		what the borrower still holds and nothing else has reserved."""
		if not self.borrowing:
			if self.borrowing_item:
				frappe.throw(_("A Borrowing Item needs its Borrowing."))
			return
		from erpnext.borrowing.doctype.borrowing.borrowing_core import (
			get_open_issued_serials,
			get_reserved_serials,
			loan_issue_factor,
			loan_item_available_to_adjust,
		)
		from erpnext.borrowing.doctype.borrowing.borrowing_tracking import transaction_row_entries

		if self.material_request:
			frappe.throw(_("A conversion of a Borrowing cannot also name a Material Request."))
		if self.pick_list:
			frappe.throw(_("A conversion of a Borrowing cannot use a Pick List."))
		if self.is_new():
			# The loan may have changed since the mapped form opened.
			from erpnext.borrowing.doctype.borrowing.borrowing_core import lock_borrowing
			from erpnext.borrowing.loan_demo_conversion import load_loan

			lock_borrowing(self.borrowing)
			loan = load_loan(self.borrowing)
		else:
			loan = frappe.get_doc("Borrowing", self.borrowing)
		if loan.docstatus != 1 or loan.loan_type != "Stock" or loan.company != self.company:
			frappe.throw(_("Convert only from a submitted Stock Borrowing of the same Company."))
		loan_item = next((row for row in loan.items if row.name == self.borrowing_item), None)
		if not loan_item:
			frappe.throw(_("Select a row of Borrowing {0}.").format(self.borrowing))
		if len(self.stock_items) != 1:
			frappe.throw(_("A conversion of a Borrowing converts one borrowing row."))
		row = self.stock_items[0]
		if row.item_code != loan_item.item_code:
			frappe.throw(_("Row {0}: Item must be the Item of the borrowing row.").format(row.idx))
		if not loan.customer_loan_warehouse or row.warehouse != loan.customer_loan_warehouse:
			frappe.throw(
				_("Row {0}: Warehouse must be the borrowing's Borrowed warehouse {1}.").format(
					row.idx, loan.customer_loan_warehouse
				)
			)
		# the conversion counts stock units, the loan counts loan units: only a row issued one to one may convert
		if flt(loan_issue_factor(loan_item.name)) != 1:
			frappe.throw(
				_(
					"Row {0}: only a loan row issued in its stock unit (conversion factor 1) can convert."
				).format(row.idx)
			)
		available = loan_item_available_to_adjust(loan.name, loan_item, exclude_conversion=self.name)
		if flt(row.qty) > available:
			frappe.throw(
				_("Row {0}: Qty exceeds what the borrower still holds ({1}).").format(row.idx, available)
			)
		entries = transaction_row_entries(row) if row.serial_and_batch_bundle else ()
		serials = [serial for _batch, serial, _qty in entries if serial]
		if serials:
			open_serials = set(get_open_issued_serials(loan.name, loan_item))
			open_serials -= set(get_reserved_serials(loan.name, loan_item.name, exclude_conversion=self.name))
			if not open_serials.issuperset(serials):
				frappe.throw(
					_("Row {0}: Serial Numbers must be units the borrower still holds.").format(row.idx)
				)

		if not self.get("asset_location"):
			frappe.throw(_("Select the physical Location where the borrower holds the Asset."))
		validate_asset_location(self.asset_location)

	def loan_custodian(self):
		"""The Employee who holds the converted unit: the borrower of the loan."""
		if not self.borrowing:
			return None
		loan = frappe.db.get_value("Borrowing", self.borrowing, ["borrower_type", "borrower"], as_dict=True)
		return loan.borrower if loan and loan.borrower_type == "Employee" else None

	def update_borrowing_status(self):
		if self.borrowing and frappe.db.exists("Borrowing", self.borrowing):
			frappe.get_doc("Borrowing", self.borrowing).update_status()

	def validate_no_active_asset_loan(self):
		if not self.borrowing:
			return
		loan = frappe.db.get_value("Borrowing", {"source_conversion": self.name, "docstatus": 1}, "name")
		if loan:
			frappe.throw(_("Cancel Asset Borrowing {0} before cancelling this conversion.").format(loan))

	def validate_asset_has_no_follow_up_transactions(self, asset):
		checks = (
			(
				"""select 1 from `tabAsset Movement Item` ami join `tabAsset Movement` am on am.name=ami.parent
				where ami.asset=%s and am.docstatus=1
				and not (
					am.purpose='Receipt'
					and am.reference_doctype='Stock to Asset Conversion'
					and am.reference_name=%s
				)
				limit 1""",
				_("Asset {0} has an active Asset Movement; cancel it before cancelling this conversion"),
			),
			(
				"""select 1 from `tabAsset Capitalization Asset Item` acai
				join `tabAsset Capitalization` ac on ac.name=acai.parent
				where acai.asset=%s and ac.docstatus=1 limit 1""",
				_(
					"Asset {0} has been used in Asset Capitalization; cancel it before cancelling this conversion"
				),
			),
			(
				"select 1 from `tabAsset Value Adjustment` where asset=%s and docstatus=1 limit 1",
				_("Asset {0} has an active Value Adjustment; cancel it before cancelling this conversion"),
			),
			(
				"select 1 from `tabAsset Repair` where asset=%s and docstatus=1 limit 1",
				_("Asset {0} has an active Repair; cancel it before cancelling this conversion"),
			),
			(
				"select 1 from `tabAsset Shift Allocation` where asset=%s and docstatus=1 limit 1",
				_("Asset {0} has an active Shift Allocation; cancel it before cancelling this conversion"),
			),
			(
				"""select 1 from `tabSales Invoice Item` item join `tabSales Invoice` invoice on invoice.name=item.parent
				where item.asset=%s and invoice.docstatus=1 limit 1""",
				_(
					"Asset {0} has been used in a submitted Sales Invoice; cancel it before cancelling this conversion"
				),
			),
		)
		checks = (
			*checks,
			(
				"""select 1 from `tabBorrowing Item` item join `tabBorrowing` loan on loan.name=item.parent
				where item.asset=%s and loan.docstatus=1 limit 1""",
				_("Asset {0} is on a submitted Borrowing; cancel it before cancelling this conversion"),
			),
		)
		for index, (query, message) in enumerate(checks):
			values = (asset, self.name) if index == 0 else asset
			if frappe.db.sql(query, values):
				frappe.throw(message.format(asset))

	def update_stock_ledger(self):
		entries = []
		for row in self.stock_items:
			entries.append(
				self.get_sl_entries(
					row,
					{"actual_qty": -1 * flt(row.qty), "serial_and_batch_bundle": row.serial_and_batch_bundle},
				)
			)
		if self.docstatus == 2:
			entries.reverse()
		if entries:
			self.make_sl_entries(entries)

	def make_gl_entries(self):
		from erpnext.accounts.general_ledger import make_gl_entries, make_reverse_gl_entries

		if self.docstatus == 2:
			make_reverse_gl_entries(voucher_type=self.doctype, voucher_no=self.name)
			return
		if self.docstatus != 1:
			return
		entries = self.get_gl_entries()
		if entries:
			make_gl_entries(entries, merge_entries=False)

	def get_gl_entries(self):
		entries = []
		perpetual = erpnext.is_perpetual_inventory_enabled(self.company)
		if not perpetual and any(row.accounting_treatment == "Expense Immediately" for row in self.assets):
			frappe.throw(_("Immediate Demo expense currently requires perpetual inventory accounting."))
		inventory_map = self.get_inventory_account_map()
		if self.use_item_inventory_account:
			inventory_map = get_item_wise_inventory_account_map(self.stock_items, self.company)
		sle_map = self.get_stock_ledger_details()
		stock_value_by_row = {}
		for row in self.stock_items:
			row_entries = sle_map.get(row.name, [])
			sle_value = sum(
				abs(flt(sle.stock_value_difference, self.get_debit_field_precision())) for sle in row_entries
			)
			stock_value = sle_value if row_entries else flt(row.amount, self.get_debit_field_precision())
			stock_value_by_row[row.name] = stock_value

		# Do not hide a valuation mismatch by changing an individual machine's cost.
		for source_row in self.stock_items:
			outputs = [output for output in self.assets if output.source_item_row == source_row.name]
			if outputs:
				assigned_value = sum(
					flt(output.asset_value, self.precision("total_value")) for output in outputs
				)
				if flt(stock_value_by_row[source_row.name] - assigned_value, self.precision("total_value")):
					frappe.throw(
						_(
							"Row {0}: Serial Number costs do not match the stock ledger value. Please check valuation before submitting."
						).format(source_row.idx)
					)

		for row in self.stock_items:
			stock_value = stock_value_by_row[row.name]
			if stock_value:
				inventory = self.get_inventory_account_dict(row, inventory_map)
				credit_account = (
					inventory["account"] if perpetual else self.get_company_default("default_expense_account")
				)
				if not credit_account:
					frappe.throw(
						_("Set an Inventory Account for Warehouse {0}").format(row.warehouse)
						if perpetual
						else _("Set a Default Expense Account in Company {0}").format(self.company)
					)
				entries.append(
					self.get_gl_dict(
						{
							"account": credit_account,
							"credit": stock_value,
							"against": "Stock Conversion",
						},
						inventory.get("account_currency"),
						item=row,
					)
				)
		for output in self.assets:
			value = flt(output.asset_value, self.precision("total_value"))
			account = (
				output.expense_account
				if output.accounting_treatment == "Expense Immediately"
				else (
					get_asset_category_account(
						"fixed_asset_account", asset_category=output.asset_category, company=self.company
					)
				)
			)
			if not account:
				frappe.throw(_("Set a Fixed Asset Account for Item {0}").format(output.asset_item_code))
			entries.append(
				self.get_gl_dict(
					{
						"account": account,
						"debit": value,
						"against": "Stock Conversion",
						"remarks": self.name,
					},
					item=output,
				)
			)
		return entries

	def get_items_and_warehouses(self):
		return [row.item_code for row in self.stock_items], [row.warehouse for row in self.stock_items]

	def sync_draft_assets(self, *, create_missing=True):
		if not self.name:
			return

		desired_keys = {
			(self.name, output.source_item_row, output.source_unit_index)
			for output in self.assets
			if output.source_item_row and output.source_unit_index
		}
		linked_assets = frappe.get_all(
			"Asset",
			filters={"stock_to_asset_conversion": self.name},
			fields=["name", "stock_to_asset_conversion_item", "stock_to_asset_conversion_unit"],
		)
		stale_assets = [
			asset.name
			for asset in linked_assets
			if (
				self.name,
				asset.stock_to_asset_conversion_item,
				asset.stock_to_asset_conversion_unit,
			)
			not in desired_keys
		]
		if stale_assets:
			frappe.throw(
				_(
					"Draft Assets {0} no longer match this Conversion. Delete the obsolete Draft Assets before saving."
				).format(frappe.bold(", ".join(stale_assets)))
			)

		for output in self.assets:
			source_row = next((row for row in self.stock_items if row.name == output.source_item_row), None)
			asset = (
				frappe.get_doc("Asset", output.asset)
				if output.asset and frappe.db.exists("Asset", output.asset)
				else None
			)
			if output.asset and not asset:
				output.asset = None
			if asset and asset.stock_to_asset_conversion != self.name:
				frappe.throw(_("Asset {0} is not linked to this Conversion").format(asset.name))
			if asset and asset.docstatus != 0:
				frappe.throw(_("Asset {0} must be Draft while its Conversion is Draft").format(asset.name))
			if not asset:
				if not create_missing:
					continue
				asset = frappe.new_doc("Asset")
				asset.asset_type = "Existing Asset"
				asset.stock_to_asset_conversion = self.name
				asset.stock_to_asset_conversion_item = output.source_item_row
				asset.stock_to_asset_conversion_unit = output.source_unit_index
				asset.booked_fixed_asset = 1
			asset.item_code = output.asset_item_code
			asset.company = self.company
			asset.location = output.asset_location
			if asset.asset_category != output.asset_category:
				asset.set("finance_books", [])
			asset.asset_category = output.asset_category
			asset.source_warehouse = source_row.warehouse if source_row else None
			asset.asset_serial_number = output.asset_serial_number
			asset.source_serial_no = output.source_serial_no
			asset.source_batch_no = output.source_batch_no
			asset.material_request = self.material_request
			# a unit converted from a Borrow loan stays with its borrower (Siwat, 16 Nov 2026)
			if getattr(self, "borrowing", None):
				asset.custodian = self.loan_custodian()
			expensed = output.accounting_treatment == "Expense Immediately"
			asset.net_purchase_amount = 0 if expensed else output.asset_value
			asset.purchase_date = self.posting_date
			asset.available_for_use_date = self.posting_date
			asset.calculate_depreciation = 0 if expensed else 1
			if expensed:
				asset.set("finance_books", [])
				asset.additional_asset_cost = 0
				asset.opening_accumulated_depreciation = 0
				asset.opening_number_of_booked_depreciations = 0
				asset.is_fully_depreciated = 0
			asset.booked_fixed_asset = 1
			# Process-local mark (not settable from a form or REST): this save is the Conversion's own.
			asset.flags.stock_to_asset_conversion_sync = self.name
			asset.flags.stock_conversion_token = _GENERATED_ASSET_TOKEN
			asset.flags.stock_conversion_source = self.name
			asset.set_missing_values()
			if asset.is_new():
				asset.insert(ignore_permissions=True)
				output.asset = asset.name
				output.db_set("asset", asset.name)
			else:
				asset.save(ignore_permissions=True)

	def submit_generated_assets(self):
		for output in self.assets:
			asset = frappe.get_doc("Asset", output.asset)
			asset.flags.from_stock_to_asset_conversion = True
			asset.flags.stock_to_asset_conversion_sync = self.name
			asset.flags.stock_conversion_token = _GENERATED_ASSET_TOKEN
			asset.flags.stock_conversion_source = self.name
			# The conversion approver decided; the generated Asset is submitted by the system, as it was inserted.
			asset.flags.ignore_permissions = True
			asset.submit()
			if output.source_serial_no:
				frappe.db.set_value("Serial No", output.source_serial_no, "asset", asset.name)
			frappe.db.set_value("Asset", asset.name, "demo_loan_status", "Available")

	@frappe.whitelist(methods=["POST"])
	def create_assets(self):
		"""Generate the approved Asset table atomically and safely on retries."""
		self.check_permission("write")
		frappe.has_permission("Asset", "create", throw=True)
		if self.is_new():
			frappe.throw(_("Save the Conversion before generating Assets."))
		frappe.db.get_value(self.doctype, self.name, "name", for_update=True)
		self.reload()
		self.check_permission("write")
		if self.docstatus != 0:
			frappe.throw(_("Assets can only be generated for a draft approved Conversion."))
		if frappe.db.exists("Workflow", {"document_type": self.doctype, "is_active": 1}):
			from frappe.model.workflow import get_transitions, get_workflow, has_approval_access

			workflow = get_workflow(self.doctype)
			submitted_states = {state.state for state in workflow.states if cint(state.doc_status) == 1}
			transitions = get_transitions(self, workflow)
			eligible = [
				transition
				for transition in transitions
				if transition.next_state in submitted_states
				and has_approval_access(frappe.session.user, self, transition)
			]
			if not eligible:
				frappe.throw(_("Complete the required approvals before generating Assets."))
		self.save()
		self.sync_draft_assets()
		return [output.asset for output in self.assets]

	def on_trash(self):
		if self.docstatus == 1:
			return
		# Only this conversion's native receipts and generated Assets are removed; other links still block deletion.
		for movement in frappe.get_all(
			"Asset Movement",
			filters={"reference_doctype": self.doctype, "reference_name": self.name, "purpose": "Receipt"},
			fields=["name", "docstatus"],
		):
			if movement.docstatus == 1:
				frappe.throw(_("Cancel the generated Asset Receipt before deleting this Conversion."))
			frappe.delete_doc("Asset Movement", movement.name, ignore_permissions=True)
		for output in self.assets:
			if output.asset:
				output.db_set("asset", None)
		for asset in frappe.get_all(
			"Asset", filters={"stock_to_asset_conversion": self.name}, fields=["name", "docstatus"]
		):
			if asset.docstatus == 1:
				frappe.throw(_("Cancel the generated Asset before deleting this Conversion."))
			for schedule in frappe.get_all(
				"Asset Depreciation Schedule", filters={"asset": asset.name}, pluck="name"
			):
				frappe.delete_doc("Asset Depreciation Schedule", schedule, ignore_permissions=True)
			frappe.delete_doc("Asset", asset.name, ignore_permissions=True)


@frappe.whitelist()
def get_conversion_defaults(company, request=None):
	frappe.has_permission("Stock to Asset Conversion", "create", throw=True)
	location = None
	if request:
		doc = frappe.get_doc("Material Request", request)
		for row in doc.items:
			if row.from_warehouse:
				location = frappe.db.get_value("Warehouse", row.from_warehouse, "asset_location")
				if location:
					break
	return {"asset_location": location, "company": company}


def get_depreciation_accounts(asset_category, company):
	from erpnext.assets.doctype.asset.depreciation import get_depreciation_accounts as get_accounts

	accounts = get_accounts(asset_category, company)
	if not all(accounts):
		frappe.throw(
			_(
				"Configure Fixed Asset, Accumulated Depreciation and Depreciation Expense accounts for {0}"
			).format(asset_category)
		)
	return accounts
