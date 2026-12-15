# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.stock.doctype.purchase_receipt import advance_exchange_rate as fx


class TestPurchaseReceiptAdvanceExchangeRate(TestCase):
	def setUp(self):
		self.receipt = frappe._dict(
			_action="submit",
			name="PR-2",
			items=[frappe._dict(purchase_order="PO-1", net_amount=100)],
			posting_date=date(2026, 12, 15),
			docstatus=1,
			currency="USD",
			company_currency="THB",
			grand_total=100,
			conversion_rate=32,
			use_transaction_date_exchange_rate=1,
			precision=lambda field: 9,
			is_internal_transfer=lambda: False,
		)
		self.payments = self.start_patch("get_order_advances", return_value=[])
		self.prior = self.start_patch("get_prior_stock_receipts", return_value=[])
		self.spot = self.start_patch("get_exchange_rate", return_value=35)
		self.start_patch("flt", side_effect=lambda value, precision: round(float(value), precision))
		self.start_patch("_", side_effect=lambda message: message)

	def start_patch(self, name, **options):
		patcher = patch.object(fx, name, **options)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def advance(self, payment, day, amount, rate):
		return fx.Advance(payment, date(2026, 12, day), Decimal(amount), Decimal(rate))

	def test_multiple_advances_and_receipt_date_rate_for_balance(self):
		self.payments.return_value = [self.advance("PE-1", 1, 30, 33), self.advance("PE-2", 8, 20, 34)]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 34.2)
		self.assertEqual(self.receipt.use_transaction_date_exchange_rate, 0)
		self.assertEqual(
			json.loads(self.receipt.advance_exchange_rate_allocations),
			{"PO-1": {"PE-1": "30", "PE-2": "20"}},
		)
		self.spot.assert_called_once_with("USD", "THB", self.receipt.posting_date, "for_buying")

	def test_full_advance_on_mapped_draft_does_not_require_spot_rate(self):
		self.receipt.docstatus = 0
		del self.receipt["_action"]
		self.payments.return_value = [self.advance("PE-1", 1, 100, "34.02")]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 34.02)
		self.assertIsNone(self.receipt.advance_exchange_rate_allocations)
		self.spot.assert_not_called()

	def test_submitted_receipt_consumes_only_its_claimed_advance(self):
		self.receipt.grand_total = 50
		self.payments.return_value = [
			self.advance("PE-1", 1, 30, 33),
			self.advance("PE-2", 8, 20, 34),
		]
		self.prior.return_value = [frappe._dict(allocations='{"PO-1": {"PE-1": "30"}}')]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 34.6)
		self.assertEqual(json.loads(self.receipt.advance_exchange_rate_allocations), {"PO-1": {"PE-2": "20"}})

	def test_legacy_receipt_does_not_consume_advance_paid_after_it(self):
		self.receipt.grand_total = 50
		self.payments.return_value = [self.advance("PE-1", 8, 50, 34)]
		self.prior.return_value = [
			frappe._dict(posting_date=date(2026, 12, 7), grand_total=50, order_net_amount=50, net_total=50)
		]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 34)
		self.spot.assert_not_called()

	def test_native_user_rate_is_preserved_without_advances(self):
		self.assertFalse(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 32)
		self.assertEqual(self.receipt.advance_exchange_rate_allocations, "{}")
		self.spot.assert_not_called()

	def test_purchase_return_preserves_original_rate(self):
		self.receipt.is_return = 1
		self.assertFalse(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 32)
		self.payments.assert_not_called()

	def test_orders_with_different_rates_are_not_blended_across_items(self):
		self.receipt["items"].append(frappe._dict(purchase_order="PO-2", net_amount=100))
		self.payments.side_effect = [[self.advance("PE-1", 1, 50, 32)], []]
		with patch.object(frappe, "throw", side_effect=lambda message: self.fail(message)) as throw:
			with self.assertRaisesRegex(AssertionError, "different effective exchange rates"):
				fx.set_advance_exchange_rate(self.receipt)
			throw.assert_called_once()
