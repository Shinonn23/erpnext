"""Offline checks for native workflow names at stock editing boundaries."""

import unittest
from unittest.mock import Mock, patch

import frappe

from erpnext.stock import count_variance
from erpnext.stock.doctype.stock_count import stock_count


class TestCountTimingWorkflowNames(unittest.TestCase):
	def test_native_and_legacy_draft_allow_counting_but_review_and_submitted_do_not(self):
		at = stock_count.get_datetime("2026-01-01 12:00:00")
		for state, docstatus, permitted in (
			("Draft", 0, True),
			("Stock Count Draft", 0, True),
			("Waiting for Stock Manager", 0, False),
			("Waiting for Managing Director", 0, False),
			("Stock Count Pending Stock Approval", 0, False),
			("Draft", 1, False),
		):
			with self.subTest(state=state, docstatus=docstatus):
				row = Mock(idx=1)
				row.name = "row-1"
				row.precision.return_value = 2
				doc = Mock(
					modified=at, docstatus=docstatus, status="In Progress", items=[row], flags=frappe._dict()
				)
				doc.get.side_effect = {"workflow_state": state, "use_row_count_times": 1}.get
				doc.get_count_balance.return_value = 90
				with (
					patch.object(frappe, "get_doc", return_value=doc),
					patch.object(frappe, "throw", side_effect=frappe.ValidationError),
					patch.object(stock_count, "_", side_effect=lambda text: text),
					patch.object(stock_count, "now_datetime", return_value=at),
				):
					if permitted:
						self.assertEqual(stock_count.record_count_times("SC-1", at, [row.name], "start"), [])
						doc.save.assert_called_once()
						self.assertEqual(row.count_started_at, at)
					else:
						with self.assertRaises(frappe.ValidationError):
							stock_count.record_count_times("SC-1", at, [row.name], "start")
						doc.save.assert_not_called()


class TestCountVarianceWorkflowNames(unittest.TestCase):
	def test_returned_documents_remain_editable_and_review_stays_locked_without_policy_hooks(self):
		for state, permitted in (
			("Draft", True),
			("Stock Reconciliation Draft", True),
			("Stock Reconciliation Rejected", True),
			("Returned for Changes", True),
			("Waiting for Stock Manager", False),
		):
			with (
				self.subTest(state=state),
				patch.object(frappe, "get_hooks", return_value=[]),
				patch.object(count_variance, "_undo_earlier_terms") as undo,
			):
				count_variance.apply_count_variance(
					frappe._dict(docstatus=0, workflow_state=state, purpose="Opening Stock")
				)
				self.assertEqual(undo.called, permitted)
