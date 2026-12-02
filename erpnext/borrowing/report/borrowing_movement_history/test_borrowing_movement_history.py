from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.borrowing.report.borrowing_movement_history import borrowing_movement_history as report


class TestBorrowingMovementHistory(TestCase):
	def test_every_source_uses_borrowing_scope_and_bound_filter_values(self):
		sql = Mock(return_value=[])
		with (
			patch.object(report, "get_match_cond", return_value=" and (`tabBorrowing`.company = 'CD')"),
			patch.object(frappe, "get_hooks", return_value={}),
			patch.object(frappe, "db", frappe._dict(sql=sql)),
		):
			_, rows = report.execute({"item_code": "ITEM-1", "warehouse": "STORE", "action": "Serial Substitution"})
		self.assertEqual(rows, [])
		self.assertEqual(sql.call_count, 3)
		for args, _ in sql.call_args_list:
			query, values = args
			self.assertIn("loan.company = 'CD'", query)
			self.assertIn("%(item_code)s", query)
			self.assertEqual(values, {"item_code": "ITEM-1", "warehouse": "STORE"})
		self.assertIn("Pending Investigation", sql.call_args.args[0])
		self.assertIn("borrowing_return_approved_by", sql.call_args.args[0])
		self.assertIn("entry.purpose = 'Material Transfer'", sql.call_args_list[1].args[0])

	def test_only_the_approved_movement_rows_surface_exception_evidence(self):
		rows = [
			frappe._dict(
				action="Issue",
				source_document=name,
				pick_list="PICK-1",
				pick_list_item="PICK-ROW",
				batch_no=batch,
				shelf_life_approved_by="warehouse.manager",
				shelf_life_approved_at="2026-12-02",
				shelf_life_override_reason="Due before expiry",
				shelf_life_approved_batches='[{"row": "PICK-ROW", "batch_no": "SHORT"}]',
			)
			for name, batch in (("SE-1", "SHORT"), ("SE-2", "NORMAL"))
		]
		sql = Mock(side_effect=[[], rows, []])
		with (
			patch.object(report, "get_match_cond", return_value=""),
			patch.object(frappe, "get_hooks", return_value={}),
			patch.object(frappe, "db", frappe._dict(sql=sql)),
		):
			_, (approved,) = report.execute({"shelf_life_exception_only": 1})
		self.assertEqual((approved.source_document, approved.pick_list), ("SE-1", "PICK-1"))
		self.assertEqual(approved.shelf_life_override_reason, "Due before expiry")
		self.assertNotIn("shelf_life_approved_batches", approved)
		self.assertIsNone(rows[1].shelf_life_approved_by)
