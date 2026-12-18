"""Regression checks for upgrade financial integration; no site or database required."""
import ast
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import frappe
from frappe.utils import flt
from erpnext.accounts import utils
from erpnext.accounts.doctype.payment_entry.payment_entry import get_reference_as_per_payment_terms


class Row(frappe._dict):
	def precision(self, *args):
		return 2


def purchase_method(name):
	path = Path(__file__).parent / 'doctype/purchase_invoice/purchase_invoice.py'
	tree = ast.parse(path.read_text())
	method = next(n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef) and n.name == name)
	namespace = {'flt': flt, '_': lambda value: value}
	exec(compile(ast.Module(body=[method], type_ignores=[]), str(path), 'exec'), namespace)
	return namespace[name]


class TestUpgradeFinancial(unittest.TestCase):
	def setUp(self):
		patcher = patch.object(frappe, "get_system_settings", return_value="Banker's Rounding")
		patcher.start()
		self.addCleanup(patcher.stop)

	def test_transit_uses_source_storage_location(self):
		item = Row(name='ROW', from_warehouse='TRANSIT', rejected_warehouse='REJECT', from_storage_location='BIN')
		doc = Row(is_internal_transfer=lambda: True)
		self.assertEqual(purchase_method('get_transit_stock_value')(doc, item, {('ROW', 'TRANSIT', 'BIN'): -140}), 140)

	def test_stock_adjustment_uses_standard_cost_variance_policy(self):
		item = Row(name='ROW', warehouse='WH', storage_location='BIN', valuation_rate=10,
			qty=1, base_net_amount=10, landed_cost_voucher_amount=0)
		doc = Row(is_return=False, update_stock=True, conversion_rate=1, get_transit_stock_value=lambda *a: None,
			get_stock_variance_account=Mock(return_value='PPV'),
			get_gl_dict=lambda values, *a, **kw: values)
		method = purchase_method('make_stock_adjustment_entry')
		method.__globals__['get_stock_qty'] = lambda item, qty: qty
		entries=[]
		method(doc, entries, item, {('ROW', 'WH', 'BIN'): 8}, 'USD')
		doc.get_stock_variance_account.assert_called_once_with(item)
		self.assertEqual(entries[0]['account'], 'PPV')
		self.assertEqual(entries[0]['debit'], 2)

	def test_term_allocations_are_bounded_and_include_credits(self):
		for amount, terms, expected in [(1.01, [.51, .51], [.51, .50]), (-1.01, [-.51, -.51], [-.51, -.50])]:
			with self.subTest(amount=amount):
				doc=Row(currency='USD', company_currency='USD', conversion_rate=1)
				rows=[Row(outstanding=value,payment_term=str(i)) for i,value in enumerate(terms)]
				refs=get_reference_as_per_payment_terms(rows,'Purchase Invoice','INV',doc,amount,amount,'USD')
				self.assertEqual([r['allocated_amount'] for r in refs],expected)

	def test_unlink_reverses_original_allocation_then_cleans_ledger(self):
		row=Row(name='REF',parent='PE',allocated_amount=80)
		zero_row=Row(name='REF',allocated_amount=0)
		payment=Mock(references=[zero_row],docstatus=1,book_advance_payments_in_separate_party_account=False)
		seen=[]
		payment.make_advance_gl_entries.side_effect=lambda ref,**kw: seen.append(ref.allocated_amount)
		builder=MagicMock(); query=builder.from_.return_value
		query.select.return_value=query; query.where.return_value=query; query.run.return_value=[row]
		with patch.object(utils,'qb',builder), patch.object(utils,'now',return_value='2026-12-17'), \
			patch.object(frappe,'get_doc',return_value=payment), patch.object(frappe,'session',Row(user='test')), \
			patch.object(frappe,'msgprint'), patch.object(utils,'repost_advance_payment_ledger') as repost, \
			patch('erpnext.accounts.doctype.payment_request.payment_request.update_payment_requests_as_per_pe_references'):
			utils.remove_ref_doc_link_from_pe('Purchase Invoice','INV','PE')
		self.assertEqual(seen,[80])
		self.assertEqual(zero_row.allocated_amount,0)
		repost.assert_called_once_with(payment)
