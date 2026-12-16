"""Offline checks that custom Desk actions defer persistence to native Save."""

import ast
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import frappe

from erpnext.stock import valuation_adjustment
from erpnext.stock.quarantine import quarantine_inspection as inspection
from erpnext.stock.report.stock_valuation_comparison import stock_valuation_comparison as report


class TestUnsavedInspection(unittest.TestCase):
	def setUp(self):
		self.source = Mock(doctype="Purchase Receipt", name="PR-1")
		self.row = frappe._dict(name="ROW-1", idx=1, item_code="ITEM")
		self.target = Mock()
		self.target.as_dict.return_value = {"doctype": "Quality Inspection", "__islocal": 1}
		self.enterContext(patch.object(frappe, "get_doc", return_value=self.source))
		self.permission = self.enterContext(patch.object(frappe, "has_permission"))
		self.enterContext(patch.object(inspection, "_inspection_document"))
		self.enterContext(patch.object(inspection, "inspectable_rows", return_value=[self.row]))
		self.existing = self.enterContext(patch.object(inspection, "row_inspection", return_value=None))
		self.new = self.enterContext(patch.object(inspection, "new_inspection", return_value=self.target))
		self.enterContext(patch.object(inspection, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.PermissionError))

	def test_choices_are_read_only_and_limited_to_the_assigned_rows(self):
		self.assertEqual(inspection.inspection_row_choices("Purchase Receipt", "PR-1"), [dict(self.row)])
		self.new.assert_not_called()
		self.source.check_permission.assert_called_once_with("read")
		self.permission.assert_called_once_with("Quality Inspection", "create", throw=True)

	def test_mapping_returns_one_unsaved_document_without_inserting(self):
		result = inspection.make_inspection_doc("Purchase Receipt", "PR-1", "ROW-1")
		self.assertEqual(result["__islocal"], 1)
		self.target.insert.assert_not_called()
		self.target.save.assert_not_called()
		self.target.set.assert_called_once_with("__islocal", 1)

	def test_existing_inspection_is_reused_after_read_permission_check(self):
		self.existing.return_value = frappe._dict(name="QI-1")
		with patch.object(frappe, "get_doc", side_effect=[self.source, self.target]):
			inspection.make_inspection_doc("Purchase Receipt", "PR-1", "ROW-1")
		self.target.check_permission.assert_called_once_with("read")
		self.new.assert_not_called()
		self.target.insert.assert_not_called()

	def test_two_prepared_tabs_cannot_save_two_inspections_for_the_same_receipt_row(self):
		first = inspection.make_inspection_doc("Purchase Receipt", "PR-1", "ROW-1")
		second = inspection.make_inspection_doc("Purchase Receipt", "PR-1", "ROW-1")
		self.assertEqual(first, second)
		doc = frappe._dict(
			reference_type="Purchase Receipt",
			reference_name="PR-1",
			child_row_reference="ROW-1",
			inspection_type="Incoming",
			is_new=lambda: True,
		)
		with patch.object(inspection, "is_quarantine_source", return_value=True):
			inspection.prevent_duplicate_quarantine_inspection(doc)
			frappe.get_doc.assert_called_with("Purchase Receipt", "PR-1", for_update=True)
			self.assertTrue(self.existing.call_args.kwargs["lock"])
			self.existing.return_value = frappe._dict(name="QI-1")
			with self.assertRaises(frappe.PermissionError):
				inspection.prevent_duplicate_quarantine_inspection(doc)
			doc.is_new = lambda: False
			inspection.prevent_duplicate_quarantine_inspection(doc)
			doc.is_new = lambda: True
			doc.purchase_unit_qty = 1
			inspection.prevent_duplicate_quarantine_inspection(doc)

	def test_wrong_or_unassigned_row_is_refused(self):
		for row_name in ("OTHER-SOURCE-ROW", "", None):
			with self.subTest(row_name=row_name), self.assertRaises(frappe.PermissionError):
				inspection.make_inspection_doc("Purchase Receipt", "PR-1", row_name)
		self.new.assert_not_called()

	def test_create_and_source_read_denials_are_preserved(self):
		self.permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			inspection.make_inspection_doc("Purchase Receipt", "PR-1", "ROW-1")
		self.permission.side_effect = None
		self.source.check_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			inspection.inspection_row_choices("Purchase Receipt", "PR-1")
		self.new.assert_not_called()


class TestUnsavedValuationAdjustment(unittest.TestCase):
	def test_shared_builder_preserves_legacy_save_default_and_can_build_without_saving(self):
		plan = frappe._dict(reason=None, rows=[frappe._dict(qty=1)])
		for save in (True, False):
			with self.subTest(save=save):
				doc = Mock(items=[Mock()])
				with (
					patch.object(frappe, "new_doc", return_value=doc),
					patch.object(valuation_adjustment, "get_adjustment_plans", return_value={"key": plan}),
					patch.object(valuation_adjustment, "make_item_row", return_value={"item_code": "ITEM"}),
				):
					kwargs = {} if save else {"save": False}
					valuation_adjustment.make_adjustment_entry(
						"COMPANY", [], "2026-01-01", "00:00:00", expense_account="ADJUSTMENT", **kwargs
					)
				self.assertEqual(doc.insert.called, save)

	def test_report_unsaved_mode_returns_document_and_reuses_existing_calculation(self):
		doc = Mock(items=[Mock()])
		doc.as_dict.return_value = {"doctype": "Stock Reconciliation", "__islocal": 1}
		with (
			patch.object(frappe, "has_permission") as permission,
			patch.object(report, "get_differences_to_fix", return_value={}),
			patch.object(report, "make_draft_adjustment_entry", return_value=(doc, {})) as builder,
		):
			result = report.make_adjustment_entry("COMPANY", [], "2026-01-01", "00:00:00", save=False)
		self.assertEqual(result["document"]["__islocal"], 1)
		self.assertEqual(builder.call_args.kwargs["save"], 0)
		permission.assert_called_once_with("Stock Reconciliation", "create", throw=True)
		doc.insert.assert_not_called()


class TestDeskHookRegistration(unittest.TestCase):
	def test_native_scripts_are_loaded_once_and_distinct_addons_remain(self):
		root = Path(__file__).resolve().parents[1]
		module = ast.parse((root / "hooks.py").read_text())
		hooks = next(
			ast.literal_eval(node.value)
			for node in module.body
			if isinstance(node, ast.Assign)
			and any(isinstance(target, ast.Name) and target.id == "doctype_js" for target in node.targets)
		)
		self.assertEqual(hooks["Asset Movement"], "public/js/borrowing_inspections.js")
		self.assertNotIn("Borrowing Adjustment", hooks)
		self.assertNotIn("public/js/loan_demo_conversion.js", hooks["Borrowing"])
		self.assertEqual(hooks["Borrowing"].count("public/js/borrowing_stock_conversion.js"), 1)
		self.assertEqual(hooks["Stock to Asset Conversion"], "public/js/loan_demo_conversion.js")
		for source in (
			"borrowing/doctype/borrowing/borrowing.js",
			"stock/doctype/pick_list/pick_list.js",
		):
			self.assertNotIn("erpnext.borrowing.stock_issue.prepare", (root / source).read_text())


class TestMappedConversion(unittest.TestCase):
	def setUp(self):
		from erpnext.borrowing import loan_demo_conversion as conversion
		from erpnext.borrowing.doctype.borrowing import borrowing_core

		self.conversion = conversion
		self.loan = Mock()
		self.loan.name = "BOR-1"
		self.loan.company = "Company"
		self.loan.customer_loan_warehouse = "Borrowed"
		self.loan.items = [frappe._dict(name="LINE-1", item_code="Item")]
		self.fresh = Mock()
		self.args = {"loan_item": "LINE-1", "qty": 1}
		self.enterContext(patch.object(frappe, "flags", frappe._dict(args=self.args)))
		self.right = self.enterContext(patch.object(frappe, "has_permission"))
		self.load = self.enterContext(patch.object(conversion, "load_loan", return_value=self.loan))
		self.new = self.enterContext(patch.object(frappe, "new_doc", return_value=self.fresh))
		self.enterContext(patch.object(frappe, "get_cached_value", return_value="Unit"))
		self.enterContext(patch.object(conversion, "asset_item_of", return_value="Asset Item"))
		self.enterContext(
			patch.object(conversion, "_row_options", return_value={"available": 1, "serial_nos": ["001"]})
		)
		self.enterContext(patch.object(borrowing_core, "loan_issue_factor", return_value=1))
		self.enterContext(patch.object(conversion, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(conversion, "nowtime", return_value="09:05:00"))
		self.enterContext(patch.object(conversion, "nowdate", return_value="2026-01-01"))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))

	def test_mapping_never_inserts_shares_or_reserves_a_serial(self):
		with patch.object(self.conversion, "_make_bundle") as bundle:
			doc = self.conversion.make_conversion_doc("BOR-1")
		self.right.assert_called_once_with("Stock to Asset Conversion", "create", throw=True)
		self.load.assert_called_once_with("BOR-1")
		self.loan.refresh_balances.assert_called_once_with(persist=False)
		self.assertEqual(doc.borrowing, "BOR-1")
		self.assertEqual(doc.borrowing_item, "LINE-1")
		self.assertEqual(doc.append.call_args.args[1]["warehouse"], "Borrowed")
		doc.insert.assert_not_called()
		doc.save.assert_not_called()
		self.loan.add_comment.assert_not_called()
		bundle.assert_not_called()

	def test_cannot_select_another_loan_row_or_exceed_the_remaining_serial_count(self):
		for key, qty in (("OTHER", 1), ("LINE-1", 2)):
			self.args.update(loan_item=key, qty=qty)
			with self.assertRaises(frappe.ValidationError):
				self.conversion.make_conversion_doc("BOR-1")
		self.new.assert_not_called()

	def test_respects_both_create_and_loan_access(self):
		self.right.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			self.conversion.make_conversion_doc("BOR-1")
		self.right.side_effect = None
		self.load.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			self.conversion.make_conversion_doc("BOR-1")
		self.new.assert_not_called()
