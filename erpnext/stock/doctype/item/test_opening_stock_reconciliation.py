from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.stock.doctype.item import item


class TestOpeningStockReconciliation(TestCase):
	def test_automatic_opening_stock_records_the_reason_before_insert(self):
		with (
			patch.object(frappe, "get_doc") as get_doc,
			patch.object(item, "set_opening_stock_serial_batch_bundle") as set_bundle,
		):
			reconciliation = item.create_opening_stock_reconciliation(
				"ITEM-001", "Company", 2, 30, "Warehouse", "Opening Account"
			)

		fields = get_doc.call_args.args[0]
		self.assertEqual(fields["purpose"], "Opening Stock")
		self.assertEqual(fields["stock_adjustment_reason"], frappe._("Opening stock recorded from the Item."))
		self.assertEqual(fields["items"][0]["qty"], 2)
		reconciliation.insert.assert_called_once_with()
		set_bundle.assert_called_once_with(reconciliation)
		reconciliation.submit.assert_called_once_with()
