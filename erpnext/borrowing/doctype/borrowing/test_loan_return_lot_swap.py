"""A batch the borrower brings back that was not lent is swapped for the lent batch (Siwat, 5 and 9 Nov 2026).

UX WP4 (Siwat, 18 Nov 2026): the swap is typed on the return Delivery Note row itself; submitting the return posts the
value-preserving Repack inside the Borrowed warehouse and cancelling the return cancels it. Nobody makes it by hand.
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import frappe

from erpnext.borrowing.doctype.borrowing import borrowing_core as core
from erpnext.controllers.selling_controller import SellingController
from erpnext.stock.stock_ledger import update_entries_after


def note_row(batch, qty, loan_item="li"):
	return frappe._dict(
		idx=1,
		borrowing_item=loan_item,
		batch_no=batch,
		serial_no=None,
		serial_and_batch_bundle=None,
		qty=-qty,
		stock_qty=-qty,
		conversion_factor=1,
	)


class Note(SimpleNamespace):
	def get(self, key, default=None):
		return getattr(self, key, default)

	def is_new(self):
		return False


def return_note(rows):
	return Note(
		doctype="Delivery Note",
		name="DN-RET-1",
		is_return=1,
		is_borrowing_transaction=1,
		borrowing="L-1",
		company="CD",
		posting_date="2026-11-19",
		posting_time="10:00:00",
		items=rows,
	)


class TestReturnSubstitutions(unittest.TestCase):
	def pairs(self, row, issued, policy=True):
		note = return_note([row])
		note.return_against = "DN-OUT"
		row.name = "RETURN-ROW"
		row.dn_detail = "ISSUE-ROW"
		row.item_code = "ITEM"
		issued.name = "ISSUE-ROW"
		with (
			patch.object(core.frappe, "get_doc", return_value=SimpleNamespace(items=[issued])),
			patch.object(core.frappe, "get_cached_value", side_effect=lambda dt, *args: policy if dt == "Item" else "ITEM"),
			patch.object(core.frappe, "_", side_effect=lambda text: text),
		):
			return core.borrowing_return_approval_pairs(note, frappe._dict())

	def test_different_batch_uses_the_explicit_batch_originally_lent(self):
		row = note_row("NEW", 2)
		row.expected_return_batch = "LENT"
		pair = self.pairs(row, note_row("LENT", 3))
		self.assertEqual(pair, [("RETURN-ROW", "ISSUE-ROW", "li", "ITEM", "LENT", None, "NEW", None, 2)])

	def test_different_serial_binds_the_expected_and_actual_serial(self):
		row, issued = note_row(None, 1), note_row(None, 2)
		row.serial_no = "SN009"
		row.expected_return_serial = "SN002"
		issued.serial_no = "SN001\nSN002"
		self.assertEqual(self.pairs(row, issued)[0][4:], (None, "SN002", None, "SN009", 1))

	def test_an_exact_return_needs_no_approval(self):
		self.assertEqual(self.pairs(note_row("LENT", 2), note_row("LENT", 3), policy=False), [])

	def test_same_item_serial_with_custody_of_another_borrower_is_refused(self):
		loan = frappe._dict(borrower_type="Employee", borrower="EMP-1", company="CD")
		details = frappe._dict(
			item_code="ITEM", company="CD", status="Inactive",
			borrowing_replacement_custody_type="Employee", borrowing_replacement_custodian="EMP-2",
			borrowing_replacement_custody_evidence="CUSTODY-1",
		)
		with (
			patch.object(frappe, "db", MagicMock(get_value=MagicMock(return_value=details))),
			patch.object(frappe, "throw", side_effect=frappe.ValidationError),
		):
			with self.assertRaises(frappe.ValidationError):
				core.validate_replacement_serial("SN009", "ITEM", loan, None)
			details.borrowing_replacement_custodian = "EMP-1"
			core.validate_replacement_serial("SN009", "ITEM", loan, None)


class TestSwapPostedWithTheReturn(unittest.TestCase):
	def test_submitting_the_return_posts_one_repack_per_swap(self):
		loan = frappe._dict(name="L-1", customer_loan_warehouse="BORROWED")
		entry_doc = MagicMock()
		with (
			patch.object(core.frappe, "get_doc", return_value=loan),
			patch.object(core, "lock_borrowing"),
			patch.object(core, "borrowing_return_approval_pairs", return_value=[("RET", "ISSUE", "li", "ITEM", "B-1", None, "NEW", None, 2.0)]),
			patch.object(core, "require_borrowing_return_approval"),
			patch.object(core, "new_stock_entry", return_value=entry_doc) as create,
			patch.object(core, "set_loan_transaction_source") as source,
			patch.object(core, "get_default_storage_location", return_value="LOC"),
			patch.object(core.frappe, "get_cached_value", return_value="Nos"),
		):
			core.post_return_batch_swaps(return_note([note_row("NEW", 2)]))
		create.assert_called_once_with("CD", "Repack")
		source.assert_called_once_with(entry_doc, loan, loan)
		self.assertEqual(entry_doc.delivery_note_no, "DN-RET-1")
		out, into = (call.args[1] for call in entry_doc.append.call_args_list)
		self.assertEqual((out["s_warehouse"], out["batch_no"], out["qty"]), ("BORROWED", "B-1", 2.0))
		self.assertEqual(
			(into["t_warehouse"], into["batch_no"], into["is_finished_item"]), ("BORROWED", "NEW", 1)
		)
		entry_doc.insert.assert_called_once()
		entry_doc.submit.assert_called_once()

	def test_a_sales_return_posts_no_swap(self):
		note = return_note([])
		note.is_borrowing_transaction = 0
		with patch.object(core, "new_stock_entry") as create:
			core.post_return_batch_swaps(note)
		create.assert_not_called()

	def test_cancelling_the_return_cancels_its_swaps(self):
		entry_doc = MagicMock(flags=frappe._dict())
		entry_doc.get.return_value = ()
		with (
			patch.object(core.frappe, "get_all", return_value=["STE-1"]) as get_all,
			patch.object(core.frappe, "get_doc", return_value=entry_doc),
		):
			core.cancel_return_batch_swaps(return_note([]))
		self.assertEqual(get_all.call_args.kwargs["filters"]["delivery_note_no"], "DN-RET-1")
		self.assertTrue(entry_doc.flags.borrowing_cancellation)
		entry_doc.cancel.assert_called_once()


class TestBorrowingReturnValuation(unittest.TestCase):
	def test_receiving_bundle_uses_the_ledger_receiving_location(self):
		note = Note(
			docstatus=1,
			is_return=1,
			is_internal_transfer=lambda: True,
			make_package_for_transfer=MagicMock(return_value="INWARD"),
			get_sl_entries=lambda row, fields: frappe._dict(fields),
		)
		row = frappe._dict(
			serial_and_batch_bundle="OUTWARD",
			warehouse="STORE",
			target_warehouse="LOAN",
			storage_location="STORE / SHELF",
			to_storage_location="LOAN / HOLDING",
			qty=-1,
		)
		with patch.object(frappe, "get_precision", return_value=6):
			sle = SellingController.get_sle_for_source_warehouse(note, row)
		note.make_package_for_transfer.assert_called_once_with(
			"OUTWARD", "STORE", type_of_transaction="Inward",
			storage_location=sle.storage_location, set_storage_location=True,
		)
		self.assertEqual(sle.storage_location, "STORE / SHELF")

	def test_return_receiving_leg_uses_amount_removed_from_loan_warehouse(self):
		ledger = update_entries_after.__new__(update_entries_after)
		sle = frappe._dict(
			voucher_type="Delivery Note",
			voucher_no="DN-RETURN",
			voucher_detail_no="return-row",
			item_code="REAGENT",
			warehouse="STORE",
			actual_qty=2,
			recalculate_rate=1,
		)
		row = frappe._dict(item_code="REAGENT", warehouse="STORE", target_warehouse="LOAN", qty=-2)
		db = MagicMock()
		db.get_value.side_effect = [row, row, -1010]
		with patch.object(frappe, "db", db), patch.object(frappe, "get_cached_value", return_value=1):
			self.assertTrue(ledger.is_inward_transfer_leg(sle))
			self.assertEqual(ledger.get_incoming_outgoing_rate_from_transaction(sle), 505)
		self.assertEqual(db.get_value.call_args.args[0], "Stock Ledger Entry")
		self.assertEqual(db.get_value.call_args.args[1]["actual_qty"], ("<", 0))


if __name__ == "__main__":
	unittest.main()
