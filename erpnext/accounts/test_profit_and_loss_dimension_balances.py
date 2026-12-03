# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from unittest import TestCase
from unittest.mock import MagicMock, patch

import frappe

from erpnext.accounts import utils
from erpnext.accounts.doctype.account_closing_balance import account_closing_balance
from erpnext.accounts.doctype.accounting_dimension import accounting_dimension
from erpnext.accounts.report.general_ledger import general_ledger


class TestProfitAndLossDimensionBalances(TestCase):
	def setUp(self):
		self.enterContext(
			patch.object(accounting_dimension, "company_uses_profit_and_loss_dimensions", return_value=True)
		)
		self.enterContext(patch.object(accounting_dimension, "get_accounting_dimensions", return_value=[]))
		self.enterContext(patch.object(frappe, "get_cached_value", return_value="Balance Sheet"))

	def test_payment_ledger_rebuild_clears_dimensions_without_changing_amount_or_original_row(self):
		gl_entry = frappe._dict(
			account="Debtors",
			company="Company",
			debit=120,
			credit=20,
			debit_in_account_currency=120,
			credit_in_account_currency=20,
			department="Sales",
			finance_book="Book",
			voucher_type="Sales Invoice",
			voucher_no="Invoice",
		)
		qb = MagicMock()
		qb.from_.return_value.select.return_value.where.return_value.run.return_value = [
			frappe._dict(name="Debtors", account_type="Receivable")
		]
		with patch.object(utils, "qb", qb), patch.object(utils, "get_dimensions", return_value=([], {})):
			entry = utils.get_payment_ledger_entries([gl_entry])[0]
			reversal = utils.get_payment_ledger_entries([gl_entry], cancel=1)[0]
		self.assertEqual(entry.amount, 100)
		self.assertEqual(entry.against_voucher_no, "Invoice")
		self.assertEqual(entry.finance_book, "Book")
		self.assertIsNone(entry.department)
		self.assertEqual(reversal.department, "Sales")
		self.assertEqual(reversal.amount, -entry.amount)
		self.assertEqual(gl_entry.department, "Sales")

	def test_period_close_combines_legacy_balance_sheet_dimensions_in_each_finance_book(self):
		base = frappe._dict(
			company="Company",
			account="Bank",
			account_currency="THB",
			credit=0,
			credit_in_account_currency=0,
			finance_book="Book",
		)
		previous = frappe._dict(base, department="Sales", debit=120, debit_in_account_currency=120)
		current = frappe._dict(base, department="Finance", debit=80, debit_in_account_currency=80)

		with (
			patch.object(account_closing_balance, "get_accounting_dimensions", return_value=[]),
			patch.object(account_closing_balance, "get_previous_closing_entries", return_value=[previous]),
			patch.object(account_closing_balance, "set_amount_in_reporting_currency"),
			patch.object(frappe, "new_doc") as new_doc,
		):
			account_closing_balance.make_closing_entries(
				[current], "Closing Voucher", "Company", "2026-12-31"
			)
		new_doc.assert_called_once_with("Account Closing Balance")
		balance, dimensions = (call.args[0] for call in new_doc.return_value.update.call_args_list[:2])
		self.assertEqual(balance["debit"], 200)
		self.assertEqual(dimensions["department"], "")
		self.assertEqual(dimensions["finance_book"], "Book")

	def test_general_ledger_keeps_full_unfiltered_balance_and_dimensions_only_on_profit_and_loss(self):
		accounts = {
			"Debtors": frappe._dict(report_type="Balance Sheet"),
			"Sales": frappe._dict(report_type="Profit and Loss"),
		}
		balance = frappe._dict(account="Debtors", debit=100, department="Sales")
		income = frappe._dict(account="Sales", credit=100, department="Sales")
		entries = general_ledger.restrict_dimensions_to_profit_and_loss([balance, income], accounts, {})
		self.assertEqual(entries, [{"account": "Debtors", "debit": 100}, income])
		self.assertEqual(income.department, "Sales")

		balance.department = "Sales"
		entries = general_ledger.restrict_dimensions_to_profit_and_loss(
			[balance, income], accounts, {"department": ["Sales"]}
		)
		self.assertEqual(entries, [income])
