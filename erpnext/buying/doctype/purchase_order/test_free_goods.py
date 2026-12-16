# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import sqlite3
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.query_builder.builder import MariaDB

from erpnext.buying.doctype.purchase_order import free_goods as goods


class TestSubmittedOrderFreeGoods(TestCase):
	def setUp(self):
		self.db = sqlite3.connect(":memory:")
		self.addCleanup(self.db.close)
		self.db.executescript(
			"""
			CREATE TABLE "tabPurchase Receipt Item" (name, purchase_order, docstatus);
			CREATE TABLE "tabAdvance Payment Ledger Entry"
				(name, against_voucher_type, against_voucher_no, delinked, amount);
			CREATE TABLE "tabPurchase Invoice" (name, docstatus, update_stock, paid_amount,
				total_advance, status, grand_total);
			CREATE TABLE "tabPurchase Invoice Item" (parent, purchase_order);
			CREATE TABLE "tabPayment Ledger Entry" (name, against_voucher_type, against_voucher_no,
				voucher_type, delinked, amount_in_account_currency);
			CREATE TABLE "tabPayment Entry" (name, docstatus);
			CREATE TABLE "tabPayment Entry Reference" (name, parent, allocated_amount, reference_doctype,
				reference_name, advance_voucher_type, advance_voucher_no);
		"""
		)

		def run(query):
			return self.db.execute(str(query).removesuffix(" FOR UPDATE")).fetchall()

		for mock in (
			patch.object(frappe, "qb", MariaDB),
			patch.object(MariaDB._BuilderClasss, "run", run, create=True),
			patch.object(goods, "_", lambda message: message),
			patch.object(frappe, "throw", side_effect=lambda msg, exc=ValueError: self.reject(msg, exc)),
		):
			mock.start()
			self.addCleanup(mock.stop)

		self.old = frappe._dict(
			name="PO",
			docstatus=1,
			items=[
				frappe._dict(name="A", idx=1, rate=20, amount=100, is_free_item=0),
				frappe._dict(name="B", idx=2, rate=0, amount=0, is_free_item=1, allocate_free_goods_cost=1),
			],
			has_permission=lambda right: True,
			meta=frappe._dict(get_workflow=lambda: None),
		)
		self.order = frappe._dict(
			items=[frappe._dict(row) for row in self.old.get("items")],
			flags=frappe._dict(),
			get_doc_before_save=lambda: self.old,
		)
		self.bonus = self.order.get("items")[1]
		self.bonus.allocate_free_goods_cost = 0

	@staticmethod
	def reject(message, exc):
		raise exc(message)

	def test_no_payment_or_receipt_reclassifies_only_zero_price_rows(self):
		self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
		goods.validate_free_goods_update(self.order)
		self.assertTrue(self.order.flags.free_goods_changed)
		self.bonus.is_free_item = 0
		goods.validate_free_goods_update(self.order)
		self.assertTrue(self.order.flags.free_goods_changed)
		self.old.get("items")[1].is_free_item = 0
		self.bonus.is_free_item = 1
		goods.validate_free_goods_update(self.order)
		self.assertTrue(self.order.flags.free_goods_changed)
		self.order.get("items")[0].update(is_free_item=1, rate=0, amount=0)
		with self.assertRaisesRegex(ValueError, "zero-price"):
			goods.validate_free_goods_update(self.order)

	def test_requires_existing_permissions(self):
		self.old.has_permission = lambda right: right != "submit"
		self.assertEqual(goods.editable_free_goods_rows(self.old), [])
		with self.assertRaises(frappe.PermissionError):
			goods.validate_free_goods_update(self.order)

	def test_submitted_workflow_role_is_checked_on_save_and_load(self):
		self.old.meta.get_workflow = lambda: "Buying"
		self.old.workflow_state = "Approved"
		workflow = frappe._dict(
			workflow_state_field="workflow_state",
			states=[frappe._dict(state="Approved", allow_edit="Purchase Manager")],
		)
		with (
			patch.object(frappe, "session", frappe._dict(user="buyer")),
			patch.object(frappe, "get_cached_doc", return_value=workflow),
			patch.object(frappe, "get_roles", return_value=["Purchase User"]) as roles,
		):
			self.assertEqual(goods.editable_free_goods_rows(self.old), [])
			with self.assertRaises(frappe.PermissionError):
				goods.validate_free_goods_update(self.order)
			roles.return_value = ["Purchase Manager"]
			self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
			goods.validate_free_goods_update(self.order)

	def test_active_partial_receipt_locks_entire_order_but_not_other_updates(self):
		self.db.executescript(
			"""
			INSERT INTO "tabPurchase Receipt Item" VALUES ('1','PO',0),('2','PO',2),('3','OTHER',1);
		"""
		)
		self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
		self.db.execute('INSERT INTO "tabPurchase Receipt Item" VALUES (?,?,?)', ("4", "PO", 1))
		self.assert_locked()
		self.bonus.allocate_free_goods_cost = 1
		goods.validate_free_goods_update(self.order)
		self.assertFalse(self.order.flags.free_goods_changed)

	def test_paid_counter_is_checked_on_the_persisted_order(self):
		self.old.advance_paid = 1
		self.order.advance_paid = 0
		self.assert_locked()
		self.old.advance_paid = 0
		self.old.get("items")[0].received_qty = 1
		self.assert_locked()

	def test_drafts_and_cancelled_payments_do_not_lock(self):
		self.db.executescript(
			"""
			INSERT INTO "tabPayment Entry" VALUES ('PE',0),('CANCELLED',2);
			INSERT INTO "tabPayment Entry Reference" VALUES
				('1','PE',1,'Purchase Order','PO',NULL,NULL),
				('2','CANCELLED',100,'Purchase Order','PO',NULL,NULL);
			INSERT INTO "tabAdvance Payment Ledger Entry" VALUES ('1','Purchase Order','PO',1,-100);
		"""
		)
		self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
		self.db.execute('UPDATE "tabPayment Entry" SET docstatus=1 WHERE name=?', ("PE",))
		self.assert_locked()
		self.db.execute(
			'UPDATE "tabPayment Entry Reference" SET reference_name=NULL, advance_voucher_type=reference_doctype, advance_voucher_no=?',
			("PO",),
		)
		self.assert_locked()

	def test_posted_advance_ledger_locks_without_cached_total(self):
		self.db.execute(
			"""INSERT INTO "tabAdvance Payment Ledger Entry" VALUES ('1','Purchase Order','PO',0,-1)"""
		)
		self.assert_locked()

	def test_stock_invoice_and_journal_payment_even_when_overdue(self):
		self.db.executescript(
			"""
			INSERT INTO "tabPurchase Invoice" VALUES ('PI',1,0,0,0,'Overdue',100);
			INSERT INTO "tabPurchase Invoice Item" VALUES ('PI','PO');
		"""
		)
		self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
		self.db.execute(
			"""INSERT INTO "tabPayment Ledger Entry" VALUES ('1','Purchase Invoice','PI','Journal Entry',0,-5)"""
		)
		self.assert_locked()
		self.db.execute('UPDATE "tabPayment Ledger Entry" SET delinked=1')
		self.assertEqual(goods.editable_free_goods_rows(self.old), ["B"])
		self.db.execute('UPDATE "tabPurchase Invoice" SET update_stock=1')
		self.assert_locked()

	def assert_locked(self):
		self.assertEqual(goods.editable_free_goods_rows(self.old), [])
		with self.assertRaisesRegex(ValueError, "locked"):
			goods.validate_free_goods_update(self.order)
