# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json
from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.stock.doctype.purchase_receipt import advance_exchange_rate as fx
from erpnext.stock.doctype.purchase_receipt import free_goods_cost as cost


class TestSplitFreeGoodsCost(TestCase):
	def setUp(self):
		self.plan = {
			"PO-1": {
				"grand_total": Decimal(100),
				"net_total": Decimal(100),
				"unit_costs": {"PO-PAID": Decimal(8), "PO-FREE": Decimal(10)},
			}
		}
		for module in (fx, cost):
			self.start_patch(
				module, "flt", side_effect=lambda value, precision=9: round(float(value), precision)
			)

	def start_patch(self, module, name, **options):
		patcher = patch.object(module, name, **options)
		self.addCleanup(patcher.stop)
		return patcher.start()

	def receipt(self, row_name, qty, commercial):
		receipt = frappe._dict(
			_action="submit",
			docstatus=1,
			company="Company",
			company_currency="THB",
			currency="USD",
			posting_date=date(2026, 12, 15),
			name="PR-1",
			conversion_rate=32,
			grand_total=commercial,
			items=[
				frappe._dict(
					purchase_order="PO-1",
					purchase_order_item=row_name,
					qty=qty,
					conversion_factor=1,
					net_amount=commercial,
					base_net_amount=0,
					precision=lambda field: 2,
				)
			],
			flags=frappe._dict(free_goods_cost_plans=self.plan),
			precision=lambda field: 9 if field == "conversion_rate" else 2,
			is_internal_transfer=lambda: False,
			get_company_default=lambda field: field,
			get_gl_dict=lambda entry, item: entry,
		)
		receipt.db_set = lambda field, value, **kwargs: receipt.update({field: value})
		return receipt

	def test_each_separate_receipt_uses_the_full_order_weights_and_payment_rates(self):
		self.start_patch(
			fx,
			"get_order_advances",
			side_effect=lambda *args: [
				fx.Advance("PE-1", date(2026, 12, 1), Decimal(30), Decimal(33)),
				fx.Advance("PE-2", date(2026, 12, 8), Decimal(70), Decimal(35)),
			],
		)
		prior = self.start_patch(fx, "get_prior_stock_receipts", return_value=[])
		spot = self.start_patch(fx, "get_exchange_rate")

		paid = self.receipt("PO-PAID", 10, 100)
		self.assertTrue(fx.set_advance_exchange_rate(paid, self.plan))
		self.assertEqual(paid.conversion_rate, 34.4)
		paid.get("items")[0].base_net_amount = 3440
		cost.apply_order_costs(paid, self.plan)
		self.assertEqual(paid.get("items")[0].free_goods_cost_adjustment, -688)

		free = self.receipt("PO-FREE", 2, 0)
		prior.return_value = [frappe._dict(allocations=paid.advance_exchange_rate_allocations)]
		self.assertTrue(fx.set_advance_exchange_rate(free, self.plan))
		self.assertEqual(free.conversion_rate, 34.4)
		cost.apply_order_costs(free, self.plan)
		self.assertEqual(free.get("items")[0].free_goods_cost_adjustment, 688)
		self.assertEqual(free.get("items")[0].base_net_amount, 0)
		spot.assert_not_called()

	def test_unpaid_split_quantity_uses_the_rate_on_its_receipt_date(self):
		self.start_patch(
			fx,
			"get_order_advances",
			side_effect=lambda *args: [fx.Advance("PE-1", date(2026, 12, 1), Decimal(30), Decimal(33))],
		)
		prior = self.start_patch(fx, "get_prior_stock_receipts", return_value=[])
		spot = self.start_patch(fx, "get_exchange_rate", side_effect=[35, 36])

		paid = self.receipt("PO-PAID", 10, 100)
		self.assertTrue(fx.set_advance_exchange_rate(paid, self.plan))
		self.assertEqual(paid.conversion_rate, 34.25)

		free = self.receipt("PO-FREE", 2, 0)
		free.posting_date = date(2026, 12, 16)
		prior.return_value = [frappe._dict(allocations=paid.advance_exchange_rate_allocations)]
		self.assertTrue(fx.set_advance_exchange_rate(free, self.plan))
		cost.apply_order_costs(free, self.plan)
		self.assertEqual(free.get("items")[0].free_goods_cost_adjustment, 720)
		spot.assert_called_with("USD", "THB", date(2026, 12, 16), "for_buying")

	def test_draft_drops_stale_adjustment_after_order_opt_out(self):
		receipt = self.receipt("PO-FREE", 2, 0)
		cost.apply_order_costs(receipt, self.plan)
		row = receipt.get("items")[0]
		self.assertEqual(row.free_goods_cost_adjustment, 640)
		del self.plan["PO-1"]["unit_costs"]["PO-FREE"]
		cost.apply_order_costs(receipt, self.plan)
		self.assertEqual((row.allocated_unit_cost, row.free_goods_cost_adjustment), (0, 0))

	def test_final_receipt_clears_the_temporary_balance_and_posts_remaining_fx(self):
		free = self.receipt("PO-FREE", 2, 0)
		free.get("items")[0].free_goods_cost_adjustment = 700
		self.start_patch(
			cost, "get_prior_clearing", return_value=[frappe._dict(account="Clearing", debit=660, credit=0)]
		)
		self.start_patch(cost, "validate_clearing_account")
		self.start_patch(cost, "purchase_order_complete", return_value=True)
		self.start_patch(cost.frappe, "get_cached_value", return_value="Clearing")
		cost.prepare_cost_clearing(free)

		entries = []
		cost.append_cost_clearing_entries(free, entries)
		self.assertEqual(
			[(row["account"], row["credit"]) for row in entries],
			[("Clearing", 660), ("exchange_gain_loss_account", 40)],
		)
		self.assertEqual(sum(row["credit"] - row["debit"] for row in entries), 700)
		self.assertEqual(json.loads(free.free_goods_cost_clearing_data)["PO-1"]["settlement"], 40)
