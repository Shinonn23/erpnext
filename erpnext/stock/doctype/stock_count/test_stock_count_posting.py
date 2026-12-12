"""A Stock Count posts its result when it is approved (Connect Diagnostics, 5 Nov 2026; offline)."""

import unittest
from collections import defaultdict
from types import SimpleNamespace
from unittest.mock import Mock, patch

import frappe

from erpnext.stock.doctype.stock_count import stock_count
from erpnext.stock.doctype.stock_count.stock_count import (
	StockCount,
	failure_reason,
	is_count_posting,
	system_posting,
)


def entry(name="SE-1", stock_count="SC-1", doctype="Stock Entry"):
	return frappe._dict(doctype=doctype, name=name, stock_count=stock_count)


class TestSystemPostingIdentity(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "flags", frappe._dict()))

	def test_only_the_entry_being_posted_qualifies(self):
		posting = entry()
		self.assertFalse(is_count_posting(posting))
		with system_posting(posting):
			self.assertTrue(is_count_posting(posting))
			# the ledger policy reloads the voucher: the name identifies it
			self.assertTrue(is_count_posting(entry()))
			# a user's own entry, even one that names the count, never qualifies
			self.assertFalse(is_count_posting(entry(name="SE-2")))
			self.assertFalse(is_count_posting(entry(name=None)))
			self.assertFalse(is_count_posting(entry(doctype="Delivery Note")))
		self.assertFalse(is_count_posting(posting))

	def test_the_count_link_is_required_and_the_flag_is_restored(self):
		posting = entry(stock_count=None)
		with system_posting(posting):
			self.assertFalse(is_count_posting(posting))
		outer = entry(name="SE-3")
		with system_posting(outer):
			with system_posting(entry(name="SE-4")):
				self.assertTrue(is_count_posting(entry(name="SE-4")))
			self.assertTrue(is_count_posting(outer))
		self.assertIsNone(frappe.flags.get("stock_count_posting"))

	def test_failure_reason_returns_the_messages_and_drops_them(self):
		log = ['{"message": "<b>Item X</b> needs 5 more"}', {"message": "in LOST"}]
		with patch.object(frappe.local, "message_log", log, create=True):
			self.assertEqual(failure_reason(Exception("raw"), 0), "Item X needs 5 more in LOST")
			self.assertEqual(log, [])
			self.assertEqual(failure_reason(Exception("raw text"), 0), "raw text")


class TestSurplusIsNotPosted(unittest.TestCase):
	def test_reconciliation_records_shortages_without_receiving_surplus(self):
		rows = [
			frappe._dict(item_code="A", batch_no=None, serial_no=None, system_qty=5, counted_qty=8),
			frappe._dict(item_code="B", batch_no=None, serial_no=None, system_qty=5, counted_qty=3),
			frappe._dict(item_code="S", batch_no=None, serial_no="SN-NEW", system_qty=0, counted_qty=1),
		]
		doc = SimpleNamespace(
			items=rows, company="C", warehouse="WH", name="COUNT", snapshot_datetime="2026-01-01 12:00:00"
		)
		doc.get_row_dimension_values = lambda row: {}
		doc.get_reconciliation_rows = lambda posting: StockCount.get_reconciliation_rows(doc, posting)
		doc.posts_variance = lambda: False
		doc.set_reconciliation_department = lambda reconciliation: None
		reconciliation = Mock()
		reconciliation.meta.has_field.return_value = False
		with (
			patch.object(frappe, "new_doc", return_value=reconciliation),
			patch.object(frappe, "get_meta", return_value=Mock()),
			patch.object(frappe, "get_cached_doc", return_value=frappe._dict(has_serial_no=0)),
		):
			StockCount.make_stock_reconciliation(doc)
		items = [call.args[1] for call in reconciliation.append.call_args_list]
		self.assertEqual([(row["item_code"], row["qty"]) for row in items], [("B", 3)])

	def test_serial_surplus_does_not_replace_a_missing_serial(self):
		rows = [
			frappe._dict(item_code="S", batch_no=None, serial_no="SN-OLD", system_qty=1, counted_qty=0),
			frappe._dict(item_code="S", batch_no=None, serial_no="SN-NEW", system_qty=0, counted_qty=1),
		]
		doc = SimpleNamespace(
			items=rows, company="C", warehouse="WH", name="COUNT", snapshot_datetime="2026-01-01 12:00:00"
		)
		doc.get_row_dimension_values = lambda row: {}
		doc.get_reconciliation_rows = lambda posting: StockCount.get_reconciliation_rows(doc, posting)
		doc.posts_variance = lambda: False
		doc.set_reconciliation_department = lambda reconciliation: None
		reconciliation = Mock()
		reconciliation.meta.has_field.return_value = False
		with (
			patch.object(frappe, "new_doc", return_value=reconciliation),
			patch.object(frappe, "get_meta", return_value=Mock()),
			patch.object(frappe, "get_cached_doc", return_value=frappe._dict(has_serial_no=1)),
		):
			StockCount.make_stock_reconciliation(doc)
		row = reconciliation.append.call_args.args[1]
		self.assertEqual((row["qty"], row["serial_no"]), (0, ""))

	def test_timed_count_applies_only_the_confirmed_shortage_to_the_posting_balance(self):
		doc = SimpleNamespace(
			warehouse="WH",
			use_row_count_times=1,
			items=[frappe._dict(item_code="A", system_qty=90, counted_qty=88)],
			get_row_dimension_values=lambda row: {"storage_location": "L1"},
			get_count_balance=Mock(return_value=95),
		)
		posting = "2026-01-01 12:00:00"
		with (
			patch.object(frappe, "get_cached_doc", return_value=frappe._dict(has_serial_no=0)),
			patch.object(frappe, "get_precision", return_value=2),
		):
			[row] = StockCount.get_reconciliation_rows(doc, posting)
		self.assertEqual((row["qty"], row["storage_location"]), (93, "L1"))
		doc.get_count_balance.assert_called_once_with(doc.items[0], posting)

	def test_movement_evidence_lists_both_vouchers_even_when_net_movement_is_zero(self):
		at = stock_count.get_datetime("2026-01-01 12:00:00")
		row = SimpleNamespace(count_started_at=at, precision=lambda fieldname: 2)
		doc = Mock()
		doc.get_count_movements.return_value = [
			frappe._dict(posting_datetime=at, voucher_type="Stock Entry", voucher_no="MOVE-1", qty=-2),
			frappe._dict(posting_datetime=at, voucher_type="Purchase Receipt", voucher_no="PR-1", qty=2),
		]
		net, details = StockCount.count_movement_evidence(doc, row, at)
		self.assertEqual(net, 0)
		self.assertEqual(
			[
				(entry["voucher_type"], entry["voucher_no"], entry["qty"])
				for entry in frappe.parse_json(details)
			],
			[("Stock Entry", "MOVE-1", -2), ("Purchase Receipt", "PR-1", 2)],
		)

	def test_selected_row_uses_the_same_confirmation_time_for_balance_and_movements(self):
		at = stock_count.get_datetime("2026-01-01 12:00:00")
		first = Mock(name="first", idx=1, count_started_at=at, count_confirmed_at=None)
		first.name = "first"
		first.precision.return_value = 2
		second = frappe._dict(name="second", idx=2, count_confirmed_at=None)
		doc = Mock(
			modified=at, docstatus=0, status="In Progress", items=[first, second], flags=frappe._dict()
		)
		doc.get.side_effect = {"workflow_state": "Stock Count Draft", "use_row_count_times": 1}.get
		doc.get_count_balance.return_value = 90
		doc.count_movement_evidence.return_value = (-10, "Delivery Note DN-1")
		with (
			patch.object(frappe, "get_doc", return_value=doc),
			patch.object(stock_count, "now_datetime", return_value=at),
		):
			self.assertEqual(stock_count.record_count_times("SC-1", at, ["first"], "confirm"), [1])
		self.assertEqual(
			(first.count_confirmed_at, first.system_qty, second.count_confirmed_at), (at, 90, None)
		)
		doc.get_count_balance.assert_called_once_with(first, at)
		doc.count_movement_evidence.assert_called_once_with(first, at)
		doc.save.assert_called_once()


class TestPostEntry(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "flags", frappe._dict()))
		self.enterContext(patch.object(stock_count, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(frappe.local, "message_log", [], create=True))

	def test_the_entry_is_inserted_and_submitted_while_it_is_the_posting_document(self):
		seen = []
		stock_entry = Mock()
		stock_entry.insert.side_effect = lambda **kw: seen.append(
			("insert", frappe.flags.stock_count_posting)
		)
		stock_entry.submit.side_effect = lambda: seen.append(("submit", frappe.flags.stock_count_posting))
		self.assertIs(StockCount.post_entry(Mock(), stock_entry, "the transfer"), stock_entry)
		self.assertEqual(seen, [("insert", stock_entry), ("submit", stock_entry)])
		self.assertTrue(stock_entry.flags.ignore_permissions)
		self.assertIsNone(frappe.flags.get("stock_count_posting"))

	def test_a_failure_says_what_could_not_be_posted(self):
		stock_entry = Mock()
		stock_entry.submit.side_effect = frappe.ValidationError("negative stock")
		with (
			patch.object(stock_count.frappe, "throw", side_effect=frappe.ValidationError) as throw,
			self.assertRaises(frappe.ValidationError),
		):
			StockCount.post_entry(Mock(), stock_entry, "the transfer to the Lost Warehouse")
		message = throw.call_args.args[0]
		self.assertIn("cannot be approved yet", message)
		self.assertIn("the transfer to the Lost Warehouse", message)
		self.assertIn("negative stock", message)


class TestRecountRows(unittest.TestCase):
	def test_a_recount_carries_the_surplus_the_system_does_not_hold(self):
		doc = Mock()
		doc.recount_of = "SC-1"
		doc.items = [frappe._dict(item_code="A", batch_no=None, serial_no=None)]
		doc.row_key = lambda row: (row.item_code, row.batch_no or "", row.serial_no or "", ())
		doc.split_surplus_of = lambda name: {
			("A", "", "", ()): 2,
			("B", "L1", "", (("storage_location", "S9"),)): 4,
		}
		added = []
		doc.append = lambda table, values: added.append(values)
		with patch.object(stock_count.frappe, "get_cached_value", return_value=None):
			self.assertEqual(StockCount.add_first_count_surplus_rows(doc), {"B"})
		self.assertEqual(len(added), 1)
		self.assertEqual(added[0]["item_code"], "B")
		self.assertEqual(added[0]["system_qty"], 0)
		self.assertEqual(added[0]["counted_qty"], 0)
		self.assertEqual(added[0]["storage_location"], "S9")

	def test_a_first_count_carries_nothing(self):
		doc = Mock()
		doc.recount_of = None
		self.assertEqual(StockCount.add_first_count_surplus_rows(doc), set())


class TestDeadSurplusCodeIsGone(unittest.TestCase):
	def test_no_found_receipt_recount_or_surplus_posting_is_left(self):
		"""The count posts only its shortage (11 Nov 2026); the FOUND receipt and the recount maker were deleted (WP10)."""
		for name in (
			"handle_surplus",
			"make_recount",
			"make_found_receipt",
			"make_found_transfer",
			"take_back_from_lost",
			"lost_balance",
			"validate_found_warehouse",
		):
			self.assertFalse(hasattr(StockCount, name), name)
		for name in (
			"get_found_warehouse",
			"found_valuation_rate",
			"confirmed_surplus",
			"FOUND_WAREHOUSE_TYPE",
		):
			self.assertFalse(hasattr(stock_count, name), name)


class TestResolveStorageLocation(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(stock_count.frappe, "has_permission"))
		self.enterContext(patch.object(stock_count, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(stock_count.frappe, "throw", side_effect=frappe.ValidationError))

	def test_name_then_code(self):
		with patch.object(stock_count.frappe, "db", Mock(get_value=Mock(return_value="WH / C1"))):
			self.assertEqual(stock_count.resolve_storage_location("WH", " WH / C1 "), "WH / C1")
		with (
			patch.object(stock_count.frappe, "db", Mock(get_value=Mock(return_value=None))),
			patch.object(stock_count.frappe, "get_all", return_value=["WH / C1"]),
		):
			self.assertEqual(stock_count.resolve_storage_location("WH", "C1"), "WH / C1")

	def test_unknown_or_ambiguous_label_is_refused(self):
		for matches in ([], ["WH / C1", "WH / C1 "]):
			with (
				patch.object(stock_count.frappe, "db", Mock(get_value=Mock(return_value=None))),
				patch.object(stock_count.frappe, "get_all", return_value=matches),
				self.assertRaises(frappe.ValidationError),
			):
				stock_count.resolve_storage_location("WH", "C1")
