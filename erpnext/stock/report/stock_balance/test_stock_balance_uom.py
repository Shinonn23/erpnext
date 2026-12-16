"""Offline checks for Stock Balance display units, including the item/template query."""

import sqlite3
import unittest
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB
from pypika.dialects import MySQLQueryBuilder

from erpnext.stock.report.stock_balance import stock_balance
from erpnext.stock.report.stock_balance.stock_balance import StockBalanceReport


class TestStockBalanceUOM(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "db", frappe._dict(get_default=Mock(return_value=3))))
		self.enterContext(patch.object(frappe, "conf", frappe._dict(db_type="mariadb")))
		self.enterContext(patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"))
		self.enterContext(patch.object(frappe, "qb", MariaDB))
		self.enterContext(patch.object(stock_balance, "_", side_effect=str))
		self.enterContext(patch.object(stock_balance, "get_inventory_dimensions", return_value=[]))
		self.enterContext(patch.object(StockBalanceReport, "set_company_currency"))
		self.enterContext(patch.object(StockBalanceReport, "prepare_opening_stock"))
		self.enterContext(patch.object(StockBalanceReport, "prepare_sle_query"))
		self.enterContext(patch.object(StockBalanceReport, "prepare_item_warehouse_map_for_current_period"))
		self.source = []

		def prepared_data(report):
			report.data = self.source.copy()

		self.enterContext(patch.object(StockBalanceReport, "prepare_new_data", prepared_data))

		# Run the generated SELECT against a private in-memory fixture. No site or ledger writes.
		db = self.db = sqlite3.connect(":memory:")
		self.addCleanup(db.close)
		db.row_factory = sqlite3.Row
		db.executescript("""
			CREATE TABLE tabItem (name TEXT, stock_uom TEXT, purchase_uom TEXT, variant_of TEXT);
			CREATE TABLE `tabUOM Conversion Detail`
				(parent TEXT, uom TEXT, conversion_factor REAL, parenttype TEXT DEFAULT 'Item',
				 parentfield TEXT DEFAULT 'uoms');
		""")
		self.queries = []

		def run(query, *, as_dict):
			self.assertTrue(as_dict)
			self.queries.append(str(query))
			return [frappe._dict(row) for row in db.execute(str(query))]

		self.enterContext(patch.object(MySQLQueryBuilder, "run", run))

	def add_item(self, name, purchase_uom="Box", factor=25, variant_of=None):
		self.db.execute("INSERT INTO tabItem VALUES (?, 'Test', ?, ?)", (name, purchase_uom, variant_of))
		if factor is not None:
			self.db.execute(
				"INSERT INTO `tabUOM Conversion Detail` (parent, uom, conversion_factor) VALUES (?, ?, ?)",
				(name, purchase_uom, factor),
			)
		self.source.append(
			frappe._dict(
				item_code=name,
				warehouse="Warehouse",
				storage_location="A",
				stock_uom="Test",
				opening_qty=50,
				in_qty=25,
				out_qty=5,
				bal_qty=70,
				reserved_stock=10,
				val_rate=2,
				opening_val=100,
				in_val=50,
				out_val=10,
				bal_val=140,
				average_age=12,
			)
		)

	def report(self, **overrides):
		filters = frappe._dict(from_date="2026-11-16", to_date="2026-12-16", valuation_field_type="Currency")
		return stock_balance.execute(filters.update(overrides))

	def test_purchase_mode_converts_all_quantities_once_including_reservations(self):
		self.add_item("Kit")
		self.source.append(self.source[0].copy().update(storage_location="B", bal_qty=-5, reserved_stock=0))
		result = self.report(display_uom="Purchase UOM", include_uom="Test", show_alt_uom_balance=1)
		columns, (row, second) = result
		self.assertEqual(len(self.queries), 1)
		self.assertEqual(row.uom, "Box")
		self.assertEqual((row.opening_qty, row.in_qty, row.out_qty, row.bal_qty), (2, 1, 0.2, 2.8))
		self.assertEqual(row.reserved_stock, 0.4)
		self.assertEqual(row.val_rate, 50)
		self.assertEqual((second.storage_location, second.bal_qty, second.reserved_stock), ("B", -0.2, 0))
		for field in ("opening_val", "in_val", "out_val", "bal_val", "average_age"):
			self.assertEqual(row[field], self.source[0][field])
		self.assertEqual(self.source[0].bal_qty, 70)
		self.assertEqual(self.source[0].stock_uom, "Test")
		names = {col["fieldname"] for col in columns}
		self.assertIn("uom", names)
		self.assertTrue(names.isdisjoint({"stock_uom", "alt_uom", "bal_qty_alt", "alt_uom_bal_qty"}))

	def test_stock_mode_keeps_original_output_and_comparison_options(self):
		self.add_item("Kit")
		base = self.report()
		self.assertEqual(self.report(display_uom="Stock UOM"), base)
		self.assertEqual(base[1][0].bal_qty, 70)
		self.assertEqual(base[1][0].stock_uom, "Test")
		self.assertEqual(self.queries, [])
		with patch.object(StockBalanceReport, "get_itemwise_conversion_factor", return_value={"Kit": 25}):
			_, rows = self.report(display_uom="Stock UOM", include_uom="Box")
		self.assertEqual((rows[0].bal_qty, rows[0].bal_qty_alt), (70, 2.8))

	def test_missing_or_invalid_conversion_shows_actual_stock_unit_and_quantity(self):
		for name, unit, factor in (
			("Missing", "Box", None),
			("Unset", None, None),
			("Same", "Test", 99),
			("Zero", "Box", 0),
			("Negative", "Box", -2),
		):
			self.add_item(name, unit, factor)
		self.db.execute("""
			INSERT INTO `tabUOM Conversion Detail` (parent, uom, conversion_factor, parenttype)
			VALUES ('Missing', 'Bag', 20, 'Item'), ('Missing', 'Box', 10, 'Other')
		""")
		_, rows = self.report(display_uom="Purchase UOM")
		self.assertEqual(len(rows), 5)
		for row in rows:
			self.assertEqual((row.uom, row.bal_qty, row.val_rate), ("Test", 70, 2))

	def test_item_factor_overrides_template_and_mixed_units_have_no_grand_total(self):
		self.add_item("First", "Kit", None, "Template")
		self.add_item("Second", "Kit", 10, "Template")
		self.add_item("Third", "Box", 5)
		self.db.execute("""
			INSERT INTO `tabUOM Conversion Detail` (parent, uom, conversion_factor)
			VALUES ('Template', 'Kit', 35), ('Second', 'Bag', 200)
		""")
		result = self.report(display_uom="Purchase UOM")
		self.assertEqual([(r.uom, r.bal_qty) for r in result[1]], [("Kit", 2), ("Kit", 7), ("Box", 14)])
		self.assertTrue(result[5])
		self.assertEqual(len(self.queries), 1)

	def test_large_pack_preserves_small_balance_and_rate_before_conversion(self):
		self.add_item("Large", factor=6000)
		source = self.source[0].update(bal_qty=1, val_rate=0.00025)
		stock_balance.filter_items_with_no_transactions({"Large": source}, 3, preserve_valuation_rate=True)
		columns, (row,) = self.report(display_uom="Purchase UOM")
		precision = next(c["precision"] for c in columns if c["fieldname"] == "bal_qty")
		self.assertGreater(round(row.bal_qty, precision), 0)
		self.assertEqual(row.val_rate, 1.5)

	def test_empty_report_needs_no_conversion_query(self):
		columns, rows = self.report(display_uom="Purchase UOM")
		self.assertIn("uom", {col["fieldname"] for col in columns})
		self.assertEqual(rows, [])
		self.assertEqual(self.queries, [])

	def test_excel_displays_small_quantities_without_reformatting_values(self):
		from frappe.utils.xlsxutils import XLSXMetadata, XLSXStyleBuilder

		metadata = XLSXMetadata(
			column_map={
				0: {"fieldname": "bal_qty", "fieldtype": "Float", "convertible": "qty"},
				1: {"fieldname": "in_val", "fieldtype": "Float"},
			},
			filters={"display_uom": "Stock UOM"},
		)
		self.assertIsNone(stock_balance.get_xlsx_styles(metadata))
		metadata.filters = {"display_uom": "Purchase UOM"}
		with patch.object(XLSXStyleBuilder, "get_number_format", return_value="#,##0.00"):
			styles = stock_balance.get_xlsx_styles(metadata)
		for index, expected in enumerate(("#,##0.00####", "#,##0.00")):
			style = styles["column_styles"][index][-1]
			self.assertEqual(styles["styles"][style]["num_format"], expected)

	def test_related_reports_do_not_apply_display_units_to_stock_calculations(self):
		from erpnext.stock.report import storage_location_utils
		from erpnext.stock.report.product_bundle_balance.product_bundle_balance import get_stock_balance
		from erpnext.stock.report.warehouse_wise_item_balance_age_and_value import (
			warehouse_wise_item_balance_age_and_value as warehouse_report,
		)

		self.add_item("Kit")
		filters = frappe._dict(
			display_uom="Purchase UOM", date="2026-12-16", from_date="2026-11-16", to_date="2026-12-16"
		)
		bundles = get_stock_balance(filters, ["Kit"])
		self.assertEqual(bundles["Kit"]["Warehouse", "A"].qty_after_transaction, 70)

		issue = frappe._dict(
			voucher_no="Issue", item_code="Kit", warehouse="Warehouse", storage_location="A", actual_qty=-2
		)
		with patch.object(storage_location_utils, "get_reconciliation_quantity_deltas", return_value={}):
			storage_location_utils.set_location_ledger_balances([issue], filters)
		self.assertEqual(issue.qty_after_transaction, 68)

		with (
			patch.object(warehouse_report, "FIFOSlots"),
			patch.object(warehouse_report, "get_columns", return_value=[]),
			patch.object(frappe, "get_cached_value", return_value=frappe._dict()),
		):
			_, rows = warehouse_report.get_location_data(filters)
		self.assertEqual(rows[0][-2:], [70, "A"])
		self.assertEqual(filters.display_uom, "Purchase UOM")
		self.assertEqual(self.queries, [])
