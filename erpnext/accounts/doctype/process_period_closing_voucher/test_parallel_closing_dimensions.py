# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# For license information, please see license.txt

from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB

from erpnext.accounts import general_ledger
from erpnext.accounts.doctype.period_closing_voucher import period_closing_voucher
from erpnext.accounts.doctype.process_period_closing_voucher import process_period_closing_voucher as process
from erpnext.accounts.doctype.process_period_closing_voucher.process_period_closing_voucher import (
	process_individual_date,
)


class TestParallelClosingDimensions(TestCase):
	def setUp(self):
		self.db = self.enterContext(patch.object(frappe, "db", Mock()))
		self.db.has_column.side_effect = lambda table, field: field != "unknown_dimension"
		self.enterContext(
			patch.object(
				period_closing_voucher,
				"get_accounting_dimensions",
				return_value=["branch", "unknown_dimension"],
			)
		)
		self.enterContext(patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"))
		self.pcv = object.__new__(period_closing_voucher.PeriodClosingVoucher)
		self.pcv.__dict__.update(
			name="PCV-1",
			doctype="Period Closing Voucher",
			docstatus=1,
			company="CD",
			period_end_date="2026-12-31",
			closing_account_head="Retained Earnings",
			fiscal_year="2026",
			remarks="closing",
		)
		self.pcv.get_accounting_dimension_fields()

	def posting(self, department, territory, sales_person, amount):
		return frappe._dict(
			account="Sales",
			account_currency="THB",
			debit=0,
			credit=amount,
			debit_in_account_currency=0,
			credit_in_account_currency=amount,
			cost_center="Main",
			finance_book="Main Book",
			project="Project A",
			department=department,
			territory=territory,
			sales_person=sales_person,
			branch="Head Office",
		)

	def daily_result(self, date, postings):
		return frappe._dict(
			report_type="Profit and Loss",
			processing_date=date,
			parentfield="normal_balances",
			status="Completed",
			closing_balance=frappe.json.dumps(postings),
		)

	def test_daily_worker_groups_and_persists_the_shared_dimension_fields(self):
		rows = [self.posting("Operations", "East", "Alice", 100)]
		query = Mock()
		query.select.return_value = query.where.return_value = query.groupby.return_value = query
		query.run.return_value = rows
		self.db.get_all.return_value = ["Sales"]
		self.db.get_value.side_effect = ["Running", "PCV-1", "CD"]
		with (
			patch.object(process, "qb", Mock(DocType=MariaDB.DocType, from_=Mock(return_value=query))),
			patch.object(process, "schedule_next_date"),
			patch.object(frappe, "in_test", True),
		):
			process_individual_date("PROCESS-1", "DAY-1", "2026-11-01", "Profit and Loss", "normal_balances")

		self.assertEqual(
			[field.name for field in query.groupby.call_args.args],
			[
				"account",
				"cost_center",
				"finance_book",
				"project",
				"department",
				"territory",
				"sales_person",
				"branch",
			],
		)
		self.assertIn("Period Closing Voucher", query.where.call_args.args[0].get_sql())
		self.db.set_value.assert_any_call(
			"Process Period Closing Voucher Detail", "DAY-1", "closing_balance", frappe.json.dumps(rows)
		)

	def test_summary_refreshes_only_legacy_days_and_preserves_dimensions_in_the_closing_entries(self):
		operations = self.posting("Operations", "East", "Alice", 100)
		services = self.posting("Services", "West", "Beth", 200)
		legacy_total = self.posting(None, None, None, 300)
		for fieldname in ("department", "territory", "sales_person"):
			legacy_total.pop(fieldname)
		current = self.posting("Operations", "East", "Alice", 50)
		blank = self.posting(None, None, None, 10)
		rows = [
			self.daily_result("2026-11-01", [legacy_total]),
			self.daily_result("2026-11-02", [current, blank]),
			self.daily_result("2026-11-03", []),
		]
		self.db.get_value.return_value = "THB"
		with patch.object(
			process, "get_daily_closing_balances", return_value=[operations, services]
		) as refresh:
			balances = process.get_consolidated_balances(self.pcv, rows, "Profit and Loss")
		refresh.assert_called_once_with(
			"CD", "2026-11-01", "Profit and Loss", "normal_balances", self.pcv.accounting_dimension_fields
		)

		self.pcv.get_pcv_gl_entries(balances)
		self.assertEqual(
			{
				(entry.department, entry.territory, entry.sales_person, entry.finance_book): entry.debit
				for entry in self.pcv.pl_accounts_reverse_gle
			},
			{
				("Operations", "East", "Alice", "Main Book"): 150,
				("Services", "West", "Beth", "Main Book"): 200,
				(None, None, None, "Main Book"): 10,
			},
		)
		closing_entries = self.pcv.get_account_closing_balances({})
		reversed_operations = next(
			row
			for row in closing_entries
			if row.account == "Sales" and row.department == "Operations" and row.credit
		)
		self.assertEqual((reversed_operations.sales_person, reversed_operations.credit), ("Alice", 150))

	def test_completed_or_previously_posted_summary_does_not_run_again(self):
		ppcv = frappe._dict(status="Completed", normal_balances=[], z_opening_balances=[])
		self.db.get_value.return_value = self.pcv.name
		with (
			patch.object(frappe, "get_doc", side_effect=[self.pcv, ppcv, self.pcv, ppcv]),
			patch.object(process, "get_consolidated_balances") as calculate,
			patch.object(process, "_", side_effect=lambda message: message),
			patch.object(frappe, "throw", side_effect=frappe.ValidationError) as throw,
		):
			process.summarize_and_post_ledger_entries("PROCESS-1")
			self.db.exists.assert_not_called()
			ppcv.status = "Running"
			self.db.exists.return_value = True
			with self.assertRaises(frappe.ValidationError):
				process.summarize_and_post_ledger_entries("PROCESS-1")
			self.assertIn("Closing entries already exist", throw.call_args.args[0])
		calculate.assert_not_called()

	def test_summary_persists_snapshot_and_completion_in_the_ledger_transaction(self):
		row = self.posting("Operations", "East", "Alice", 100)
		ppcv = frappe._dict(
			status="Running", normal_balances=[self.daily_result("2026-11-01", [row])], z_opening_balances=[]
		)
		self.db.get_value.side_effect = [self.pcv.name, "THB"]
		self.db.exists.return_value = False
		with (
			patch.object(frappe, "get_doc", side_effect=[self.pcv, ppcv]),
			patch.object(general_ledger, "make_gl_entries") as ledger,
			patch.object(process, "make_closing_entries") as closing,
		):
			process.summarize_and_post_ledger_entries("PROCESS-1")

		self.assertEqual(ledger.call_args.args[0][0].department, "Operations")
		self.assertEqual(closing.call_args.args[0][0].sales_person, "Alice")
		status_update = self.db.set_value.call_args.args[2]
		self.assertEqual(status_update["status"], "Completed")
		snapshot = frappe.parse_json(status_update["p_l_closing_balance"])
		self.assertIn("Main Book", next(iter(snapshot)))
		self.assertEqual(next(iter(snapshot.values()))["Sales"]["credit"], 100)
		self.db.commit.assert_not_called()
