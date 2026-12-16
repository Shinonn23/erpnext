"""The Desk versions of batch creators cannot write drafts before the form opens."""

import json
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.borrowing import loan_inspection
from erpnext.manufacturing.doctype.work_order import work_order
from erpnext.selling.doctype.sales_order import sales_order as sales
from erpnext.stock.doctype.material_request import material_request as materials
from erpnext.stock.doctype.quality_inspection import quality_inspection


class TestDeskMappers(TestCase):
	def setUp(self):
		self.permission = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.enterContext(patch.object(frappe, "session", frappe._dict(user="inspector")))
		self.target = Mock()
		self.target.name = "SAVED"
		self.target.insert.return_value = self.target
		self.target.as_dict.return_value = {"doctype": "Target", "name": None}
		self.target.items = []
		self.get_doc = self.enterContext(patch.object(frappe, "get_doc", return_value=self.target))

	def assert_unsaved(self, target):
		self.assertEqual(target, [self.target.as_dict.return_value])
		self.target.insert.assert_not_called()
		self.target.save.assert_not_called()

	def test_multiple_suppliers_can_be_prepared_without_writing_any_order(self):
		lines = [
			dict(material_request_item=f"ROW-{i}", item_code="item", qty=i, pending_qty=4, supplier=f"S-{i}")
			for i in (1, 2)
		]
		self.enterContext(patch.object(materials, "get_item_default_suppliers", return_value=lines))
		self.enterContext(patch.object(materials, "get_link_to_form", return_value="Item"))
		make = self.enterContext(patch.object(materials, "make_purchase_order", return_value=self.target))
		result = materials.make_purchase_orders_by_supplier("MR", lines, save=0)
		self.assertEqual(len(result), 2)
		self.assert_unsaved(result[:1])
		self.assertEqual(make.call_args_list[1].kwargs["args"]["requested_qty"], {"ROW-2": 2.0})
		self.assertEqual(materials.make_purchase_orders_by_supplier("MR", lines[:1]), ["SAVED"])
		self.target.insert.assert_called_once_with()

	def test_sales_order_purchase_order_preserves_legacy_api(self):
		self.enterContext(patch.object(sales, "get_mapped_doc", return_value=self.target))
		self.enterContext(patch.object(sales, "set_delivery_date"))
		item = {"item_code": "A", "supplier": "Maker"}
		self.target.supplier = "Maker"
		self.assertEqual(sales.make_purchase_order("SO", [item], save="0"), [self.target])
		self.target.insert.assert_not_called()
		sales.make_purchase_order("SO", [item])
		self.target.insert.assert_called_once_with()

	def test_manufacturing_request_maps_the_approved_company_and_quantity(self):
		source = Mock(company="Approved", docstatus=1, status="Submitted")
		source.name = "MR"
		source.items = [frappe._dict(item_code="A", stock_qty=8, ordered_qty=3, name="LINE")]
		self.get_doc.return_value = source
		self.enterContext(patch.object(frappe, "new_doc", return_value=self.target))
		self.enterContext(patch.object(frappe, "db", Mock(exists=Mock(return_value=True))))
		self.enterContext(patch.object(frappe, "get_cached_value", return_value="Work in Progress"))
		self.enterContext(
			patch.object(materials, "get_item_details", return_value=frappe._dict(bom_no="BOM"))
		)
		self.assert_unsaved(materials.raise_work_orders("MR", "Wrong", save=0))
		source.check_permission.assert_called_once_with("read")
		self.permission.assert_called_once_with("Work Order", "create", throw=True)
		self.assertEqual(self.target.update.call_args.args[0]["qty"], 5)
		self.assertEqual(self.target.update.call_args.args[0]["company"], "Approved")
		self.target.get_items_and_operations_from_bom.assert_called_once_with()

	def test_work_order_prepares_parts_but_only_the_legacy_call_writes(self):
		items = json.dumps(
			{
				"items": [
					dict(
						item_code="A",
						pending_qty=2,
						bom="BOM",
						sales_order_item="LINE",
						warehouse="Stock",
						description="Item",
					)
				]
			}
		)

		# Use the production BOM expansion method and a document with Desk defaults.
		def prepare(**values):
			doc = frappe._dict(values, use_multi_level_bom=1, naming_series="WO-", __islocal=1)
			doc.get_items_and_operations_from_bom = lambda: (
				work_order.WorkOrder.get_items_and_operations_from_bom(doc)
			)
			doc.set_required_items = lambda: work_order.WorkOrder.set_required_items(doc)
			doc.append = lambda key, row: doc[key].append(frappe._dict(row))
			doc.set_available_qty = lambda: None
			doc.set_work_order_operations = lambda: None
			doc.as_dict = lambda: {key: value for key, value in doc.items() if not callable(value)}
			return doc

		parts = {"RAW": frappe._dict(idx=1, item_code="RAW", qty=4, source_warehouse="WH", rate=3)}
		self.enterContext(patch.object(frappe, "new_doc", side_effect=prepare))
		self.enterContext(patch.object(work_order, "check_if_scrap_warehouse_mandatory"))
		expand = self.enterContext(patch.object(work_order, "get_bom_items_as_dict", return_value=parts))
		(order,) = sales.make_work_orders(items, "SO", "C", save=0)
		expand.assert_called_once_with("BOM", "C", qty=2, fetch_exploded=1)
		self.assertEqual(order["required_items"][0].item_code, "RAW")
		self.assertEqual(order["naming_series"], "WO-")
		self.target.insert.assert_not_called()
		self.assertEqual(sales.make_work_orders(items, "SO", "C"), ["SAVED"])
		self.target.insert.assert_called_once_with()
		self.target.save.assert_called_once_with()

	def test_inspection_override_forwards_desk_mode_and_requires_create(self):
		rows = [{"item_code": "A", "qty": 2, "sample_size": 1}]
		args = ("C", "Purchase Receipt", "PR-1", rows, "Incoming")

		def prepare(**values):
			doc = frappe._dict(values, report_date="2026-01-01", naming_series="QI-", __islocal=1)
			doc.get_item_specification_details = lambda: (
				quality_inspection.QualityInspection.get_item_specification_details(doc)
			)
			doc.set = doc.__setitem__

			def append(key, row):
				child = frappe._dict(row)
				doc[key].append(child)
				return child

			doc.append = append
			doc.as_dict = lambda: {key: value for key, value in doc.items() if not callable(value)}
			return doc

		self.enterContext(patch.object(frappe, "new_doc", side_effect=prepare))
		self.enterContext(patch.object(frappe, "db", Mock(get_value=Mock(return_value="TEMPLATE"))))
		self.enterContext(patch.object(frappe, "get_value", return_value="Size"))
		self.enterContext(
			patch.object(
				quality_inspection,
				"get_template_details",
				return_value=[frappe._dict(specification="Length")],
			)
		)
		(doc,) = loan_inspection.make_quality_inspections(*args, save=0)
		self.assertEqual(doc["report_date"], "2026-01-01")
		self.assertEqual(doc["naming_series"], "QI-")
		self.assertEqual(doc["quality_inspection_template"], "TEMPLATE")
		self.assertEqual(doc["readings"][0].specification, "Length")
		self.target.save.assert_not_called()
		self.permission.assert_any_call("Purchase Receipt", "read", "PR-1", throw=True)
		self.permission.assert_any_call("Quality Inspection", "create", throw=True)
		self.assertEqual(loan_inspection.make_quality_inspections(*args), ["SAVED"])
		self.target.save.assert_called_once_with()

	def test_cannot_prepare_without_permission(self):
		self.permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			sales.make_purchase_order("SO", [{}], save=0)
		with self.assertRaises(frappe.PermissionError):
			sales.make_work_orders("{}", "SO", "C", save=0)
		with self.assertRaises(frappe.PermissionError):
			materials.make_purchase_orders_by_supplier("MR", [{}], save=0)
		with self.assertRaises(frappe.PermissionError):
			loan_inspection.make_quality_inspections("C", "Purchase Receipt", "PR", [], "Incoming", save=0)
		self.get_doc.assert_not_called()
