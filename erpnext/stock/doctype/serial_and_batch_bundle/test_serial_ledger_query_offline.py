"""Bulk serial filters retain legacy exact-line matches without oversized regexes."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import frappe
from pypika import MySQLQuery, Table
from pypika.dialects import MySQLQueryBuilder

from erpnext.stock.doctype.serial_and_batch_bundle.serial_and_batch_bundle import (
	SerialandBatchBundle,
	get_stock_ledgers_for_serial_nos,
)


class TestSerialLedgerQuery(unittest.TestCase):
	def test_only_stock_entry_release_or_putaway_accept_the_restricted_source(self):
		row = SimpleNamespace(serial_no="HELD")
		entry_row = SimpleNamespace(
			name="ROW", s_warehouse="WH", t_warehouse="WH",
			storage_location="QI HOLD", to_storage_location="STORAGE",
		)
		bundle = frappe._dict(
			has_serial_no=1, type_of_transaction="Outward", entries=[row],
			item_code="ITEM", warehouse="WH", voucher_no="DOC", voucher_detail_no="ROW",
		)
		module = SerialandBatchBundle.__module__
		with (
			patch.object(frappe, "get_doc", return_value=SimpleNamespace(
				items=[entry_row], purpose="Material Transfer",
			)) as get_doc,
			patch(
				"erpnext.stock.doctype.storage_location.storage_location.is_receiving_location",
				return_value=False,
			) as receiving,
			patch(
				"erpnext.stock.doctype.storage_location.storage_location.get_location_type",
				return_value="Storage",
			),
			patch(
				"erpnext.stock.quarantine.quarantine_release.zone_transfer_route",
				return_value="Quarantine Release",
			) as route,
			patch(f"{module}.get_available_serial_nos", return_value=[
				SimpleNamespace(serial_no="HELD", warehouse="WH"),
			]) as available,
		):
			bundle.voucher_type = "Delivery Note"
			SerialandBatchBundle.validate_serial_nos_inventory(bundle)
			self.assertEqual(available.call_args.kwargs["allowed_restricted_locations"], ())
			get_doc.assert_not_called()

			bundle.voucher_type = "Stock Entry"
			SerialandBatchBundle.validate_serial_nos_inventory(bundle)
			self.assertEqual(available.call_args.kwargs["allowed_restricted_locations"], ("QI HOLD",))
			get_doc.assert_called_once_with("Stock Entry", "DOC")

			route.return_value = "Quarantine Intake"
			SerialandBatchBundle.validate_serial_nos_inventory(bundle)
			self.assertEqual(available.call_args.kwargs["allowed_restricted_locations"], ())

			receiving.return_value = True
			entry_row.storage_location = "RECEIVING"
			SerialandBatchBundle.validate_serial_nos_inventory(bundle)
			self.assertEqual(available.call_args.kwargs["allowed_restricted_locations"], ("RECEIVING",))

	def query(self, serial_nos):
		queries = []
		def run(query, **kwargs):
			queries.append(query.get_sql())
			return []

		qb = SimpleNamespace(DocType=Table, from_=MySQLQuery.from_)
		with patch.object(frappe, "qb", qb), patch.object(MySQLQueryBuilder, "run", run, create=True):
			get_stock_ledgers_for_serial_nos(
				frappe._dict(serial_nos=serial_nos, item_code="ITEM", warehouse="WH", voucher_no="PR")
			)
		return queries[0]

	def test_bulk_receipt_bounds_regexes_and_preserves_all_serials(self):
		serials = [str(12937129313 - i) for i in range(3000)]
		sql = self.query(serials)
		self.assertEqual(sql.count(" REGEXP "), 60)
		for serial in serials:
			self.assertIn(serial, sql)
		self.assertIn("`serial_no` IN (", sql)
		self.assertIn("`is_cancelled`=0", sql)
		self.assertIn("`warehouse`='WH'", sql)
		self.assertIn("`voucher_no`<>'PR'", sql)
		self.assertIn("ORDER BY", sql)

	def test_literal_regex_characters_and_line_boundaries_are_preserved(self):
		sql = self.query(["SER.1", "SER+2", "SER(3)"])
		self.assertEqual(sql.count(" REGEXP "), 1)
		self.assertIn(r"\n(SER\.1|SER\+2|SER\(3\))\n", sql)

	def test_unfiltered_query_does_not_add_a_serial_join(self):
		sql = self.query([])
		self.assertNotIn("REGEXP", sql)
		self.assertNotIn("Serial and Batch Entry", sql)
