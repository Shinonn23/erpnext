"""Verify full-balance permission handling without a Frappe site."""

import sqlite3
from contextlib import closing
from importlib import import_module
from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.query_builder.builder import MariaDB
from pypika.queries import QueryBuilder

from erpnext.accounts.ledger_permissions import in_ledger_query_permission_context
from erpnext.accounts.report import dimension_filters

trial_balance = import_module(f"{__package__}.trial_balance_(simple)")


class TestTrialBalanceSimple(TestCase):
	def test_ledger_scope_keeps_payroll_amounts_in_permitted_account_totals(self):
		with closing(sqlite3.connect(":memory:")) as database:
			database.row_factory = sqlite3.Row
			database.execute(
				"CREATE TABLE `tabGL Entry` (fiscal_year, company, posting_date, account, debit, credit, "
				"finance_book, is_cancelled, is_payroll)"
			)
			database.executemany(
				"INSERT INTO `tabGL Entry` VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
				[
					("2026", "Company", "2026-12-03", "Expense", 100, 0, None, 0, 0),
					("2026", "Company", "2026-12-03", "Expense", 200, 0, None, 0, 1),
					("2026", "Company", "2026-12-03", "Restricted", 500, 0, None, 0, 0),
				],
			)

			def build_match_conditions(doctype):
				self.assertEqual(doctype, "GL Entry")
				conditions = "account != 'Restricted'"
				if not in_ledger_query_permission_context():
					conditions += " AND is_payroll = 0"
				return conditions

			def run_query(query, *, as_dict=False):
				return [dict(row) for row in database.execute(query.get_sql())]

			with (
				patch.object(frappe, "qb", MariaDB),
				patch.object(trial_balance, "_", str),
				patch.object(
					dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=False
				),
				patch.object(QueryBuilder, "run", run_query, create=True),
				patch("frappe.desk.reportview.build_match_conditions", build_match_conditions),
			):
				_, rows = trial_balance.execute({"company": "Company"})

		self.assertEqual([(row["account"], row["debit"]) for row in rows], [("Expense", 300)])
		self.assertFalse(in_ledger_query_permission_context())
