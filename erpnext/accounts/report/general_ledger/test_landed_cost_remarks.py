from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.accounts.report.general_ledger import landed_cost_remarks


class TestLandedCostRemarks(TestCase):
	def test_report_uses_submitted_readable_sources_for_the_receipt_and_account(self):
		freight, inventory, other, reversal, restricted = [
			frappe._dict(
				voucher_type="Purchase Receipt",
				voucher_no=receipt,
				account=account,
				debit=debit,
				credit=credit,
				is_reversed=is_reversed,
				remarks="Receipt note",
			)
			for receipt, account, debit, credit, is_reversed in (
				("PR-1", "Charges", 0, 30, False),
				("PR-1", "Stock", 100, 0, False),
				("PR-1", "Received Not Billed", 0, 70, False),
				("PR-1", "Charges", 30, 0, True),
				("PR-2", "Charges", 0, 10, False),
			)
		]
		allocations = [
			frappe._dict(receipt_document=receipt, parent=voucher)
			for receipt, voucher in (
				("PR-1", "LCV-2"),
				("PR-1", "LCV-1"),
				("PR-1", "LCV-hidden"),
				("PR-2", "LCV-1"),
			)
		]
		charges = [
			frappe._dict(parent=voucher, description=description, expense_account=account, amount=amount)
			for voucher, description, account, amount in (
				("LCV-1", "Freight & handling", "Charges", 10),
				("LCV-1", "Freight & handling", "Charges", 5),
				("LCV-1", "Other expense", "Different account", 2),
				("LCV-2", "Import duty", "Charges", 15),
				("LCV-2", "Empty charge", "Charges", 0),
			)
		]
		with (
			patch.object(landed_cost_remarks, "_", side_effect=lambda text: text),
			patch.object(landed_cost_remarks, "has_permission", return_value=True),
			patch.object(frappe, "get_all", side_effect=[allocations, ["Stock"]]) as get_all,
			patch.object(frappe, "get_list", side_effect=[["PR-1"], ["LCV-1", "LCV-2"], charges]) as get_list,
			patch.object(frappe, "get_single_value", return_value=0),
		):
			landed_cost_remarks.add_landed_cost_remarks(
				[freight, inventory, other, reversal, restricted], "Company"
			)

		self.assertEqual(
			freight.remarks, "Landed Cost LCV-1 · Freight & handling | LCV-2 · Import duty | Receipt note"
		)
		self.assertEqual(inventory.remarks, "Landed Cost on this receipt: LCV-1, LCV-2 | Receipt note")
		self.assertEqual((other.remarks, reversal.remarks, restricted.remarks), ("Receipt note",) * 3)
		self.assertEqual((freight.debit, freight.credit), (0, 30))
		self.assertEqual(get_all.call_args_list[0].kwargs["filters"]["docstatus"], 1)
		self.assertEqual(get_list.call_args_list[1].kwargs["filters"]["docstatus"], 1)
		self.assertEqual(get_list.call_args_list[2].kwargs["filters"]["parent"], ("in", ["LCV-1", "LCV-2"]))

	def test_read_denied_leaves_report_row_untouched(self):
		row = frappe._dict(voucher_type="Purchase Receipt", voucher_no="PR-1", remarks="Receipt note")
		with (
			patch.object(landed_cost_remarks, "has_permission", side_effect=[True, False]),
			patch.object(frappe, "get_all") as get_all,
		):
			landed_cost_remarks.add_landed_cost_remarks([row], "Company")

		get_all.assert_not_called()
		self.assertEqual(row.remarks, "Receipt note")
