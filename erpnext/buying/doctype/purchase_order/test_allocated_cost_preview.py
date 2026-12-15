# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

from datetime import date
from decimal import Decimal
from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.buying.doctype.purchase_order import free_goods as goods
from erpnext.stock.doctype.purchase_receipt import advance_exchange_rate as fx
from erpnext.stock.doctype.purchase_receipt import free_goods_cost as costs


class TestAllocatedCostPreview(TestCase):
	def setUp(self):
		self.sources = {}
		self.rows = [
			frappe._dict(
				name=name,
				stock_qty=qty,
				net_amount=amount,
				allocated_unit_cost=cost,
				is_free_item=int(not amount),
				allocate_free_goods_cost=1,
				has_permlevel_access_to=lambda field: True,
			)
			for name, qty, amount, cost in [
				("paid", 3000, 60000, 593.804633),
				("free", 300, 0, 593.804633),
				("bonus", 109, 0, 593.804679),
			]
		]
		self.order = frappe._dict(
			name="PO",
			docstatus=1,
			company="C",
			currency="USD",
			company_currency="THB",
			supplier="S",
			grand_total=60000,
			net_total=60000,
			items=self.rows,
			conversion_rate=33.738,
			set_onload=lambda key, value: self.sources.update(value),
			precision=lambda field: 2,
		)
		self.day = date(2026, 12, 1)
		self.legacy = self.enterContext(patch.object(costs, "has_legacy_receipt", return_value=False))
		self.receipts = self.enterContext(patch.object(frappe, "get_all", return_value=[]))
		self.payments = self.enterContext(patch.object(fx, "get_order_advances", return_value=[]))
		self.prior = self.enterContext(patch.object(fx, "get_prior_stock_receipts", return_value=[]))
		self.enterContext(patch.object(goods, "getdate", return_value=self.day))
		self.enterContext(patch.object(goods, "flt", side_effect=lambda x, n: round(float(x), n)))

	def payment(self, name, amount, rate):
		return fx.Advance(name, self.day, Decimal(amount), Decimal(rate))

	def test_paid_order_and_split_receipt_use_actual_rate_without_changing_the_order(self):
		original = frappe._dict(items=[row.copy() for row in self.rows])
		self.order.get_doc_before_save = lambda: original
		self.payments.return_value = [self.payment("cancelled", 0, 0), self.payment("PE", 60000, "34.02")]
		self.receipts.return_value = [
			frappe._dict(
				purchase_order_item="paid",
				stock_qty=650,
				base_net_amount=442260,
				free_goods_cost_adjustment=-53060.82,
			)
		]
		self.prior.return_value = [frappe._dict(allocations='{"PO":{"PE":"11440.30504646515906673017479"}}')]
		goods.preview_allocated_costs(self.order)
		self.assertEqual([round(r.allocated_unit_cost, 2) for r in self.rows], [598.77] * 3)
		self.assertEqual(self.sources, {"paid": "received", "free": "advance", "bonus": "advance"})
		self.assertEqual(self.order.conversion_rate, 33.738)
		self.assertEqual(self.receipts.call_args.kwargs["filters"], {"purchase_order": "PO", "docstatus": 1})
		goods.restore_approved_costs(self.order)
		self.assertEqual(self.rows, original.get("items"))

	def test_multiple_payments_exclude_cancelled_rates_and_used_amounts(self):
		self.payments.return_value = [
			self.payment("x", 0, 0),
			self.payment("a", 30000, 33),
			self.payment("b", 30000, 35),
		]
		goods.preview_allocated_costs(self.order)
		self.assertEqual(
			[round(r.allocated_unit_cost, 2) for r in self.rows], [round(60000 * 34 / 3409, 2)] * 3
		)
		self.assertEqual(set(self.sources.values()), {"advance"})

	def test_part_payment_reports_only_the_remaining_prepaid_portion(self):
		self.receipts.return_value = [
			frappe._dict(
				purchase_order_item="paid", stock_qty=5, base_net_amount=3300, free_goods_cost_adjustment=-300
			)
		]
		self.payments.return_value = [self.payment("a", 100, 33), self.payment("b", 200, 35)]
		self.prior.return_value = [frappe._dict(allocations='{"PO":{"a":"100"}}')]
		goods.preview_allocated_costs(self.order)
		self.assertEqual(self.sources, {"paid": "received", "free": "partial", "bonus": "partial"})
		self.assertEqual(self.rows[0].allocated_unit_cost, 600)
		self.assertEqual(round(self.rows[1].allocated_unit_cost, 2), round(60000 * 35 / 3409, 2))

	def test_signed_returns_and_receipts_are_quantity_weighted(self):
		self.receipts.return_value = [
			frappe._dict(
				purchase_order_item="free", stock_qty=qty, base_net_amount=0, free_goods_cost_adjustment=value
			)
			for qty, value in [(2, 1200), (1, 630), (-1, -600)]
		]
		goods.preview_allocated_costs(self.order)
		self.assertEqual(self.rows[1].allocated_unit_cost, 615)
		self.assertEqual(self.sources["free"], "received")

	def test_cancelled_only_keeps_estimate_and_opted_out_item_is_untouched(self):
		self.payments.return_value = [self.payment("cancelled", 0, 0)]
		self.rows[2].allocated_unit_cost = 0
		self.rows[2].allocate_free_goods_cost = 0
		goods.preview_allocated_costs(self.order)
		self.assertEqual(self.sources, {"paid": "estimate", "free": "estimate"})
		self.assertEqual(self.rows[0].allocated_unit_cost, 593.804633)
		self.assertEqual(self.rows[2].allocated_unit_cost, 0)

	def test_no_preview_or_payment_lookup_without_price_access_or_for_legacy_orders(self):
		self.rows[0].has_permlevel_access_to = lambda field: False
		goods.preview_allocated_costs(self.order)
		self.legacy.assert_not_called()
		self.rows[0].has_permlevel_access_to = lambda field: True
		self.legacy.return_value = True
		goods.preview_allocated_costs(self.order)
		self.receipts.assert_not_called()
		self.payments.assert_not_called()
		self.assertFalse(self.sources)
