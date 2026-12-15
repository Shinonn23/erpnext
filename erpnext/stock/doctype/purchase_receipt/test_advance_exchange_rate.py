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

	def test_cancelled_advance_uses_the_receipt_date_rate(self):
		self.payments.return_value = [self.advance("PE-1", 1, 0, 0)]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 35)
		self.assertEqual(self.receipt.advance_exchange_rate_allocations, "{}")
		self.spot.assert_called_once_with("USD", "THB", self.receipt.posting_date, "for_buying")

	def test_no_order_preserves_native_rate(self):
		self.receipt.get("items")[0].purchase_order = None
		self.assertFalse(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 32)
		self.spot.assert_not_called()

	def test_missing_quote_for_unpaid_amount_requires_accounts(self):
		self.payments.return_value = [self.advance("PE-1", 1, 99, "34.02")]
		self.spot.return_value = 0
		with patch.object(frappe, "throw", side_effect=lambda message: self.fail(message)):
			with self.assertRaisesRegex(AssertionError, "Ask Accounts"):
				fx.set_advance_exchange_rate(self.receipt)

	def test_last_prepaid_fraction_does_not_request_a_spot_quote(self):
		self.payments.return_value = [self.advance("PE-1", 1, 100, "34.02")]
		self.prior.return_value = [frappe._dict(allocations='{"PO-1": {"PE-1": "0.00000000000000001"}}')]
		self.assertTrue(fx.set_advance_exchange_rate(self.receipt))
		self.assertEqual(self.receipt.conversion_rate, 34.02)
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


class TestReceiptPriceWarning(TestCase):
	def test_warehouse_warning_and_stop_hide_commercial_rates(self):
		from erpnext.utilities import transaction_base

		item = frappe._dict(
			idx=1,
			purchase_order="PO-1",
			purchase_order_item="PO-ROW",
			rate=145.11,
			precision=lambda field: 2,
			has_permlevel_access_to=lambda field: False,
		)
		receipt = frappe._dict(
			doctype="Purchase Receipt",
			items=[item],
			get_reference_details=lambda *args: {"PO-ROW": 172.22},
		)
		with (
			patch.object(transaction_base, "_", lambda text: text),
			patch.object(transaction_base, "flt", round),
			patch.object(frappe, "get_cached_value", return_value=("Warn", "Purchase Manager")) as settings,
			patch.object(frappe, "get_roles", return_value=["Stock User"]),
			patch.object(frappe, "msgprint") as warning,
			patch.object(frappe, "throw") as stop,
			patch.object(transaction_base, "fmt_rate") as format_rate,
		):
			for action in ("Warn", "Stop"):
				settings.return_value = (action, "Purchase Manager")
				transaction_base.TransactionBase.validate_rate_with_reference_doc(
					receipt, [("Purchase Order", "purchase_order", "purchase_order_item")]
				)
			warning.assert_called_once()
			stop.assert_called_once()
			message = warning.call_args.args[0]
			self.assertIn("PO-1", message)
			self.assertEqual(stop.call_args.args[0], [message])
			format_rate.assert_not_called()
