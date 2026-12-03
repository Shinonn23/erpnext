"""Offline tests for reconciling P&L grouped by dimension."""

import sqlite3
import unittest
from contextlib import closing
from datetime import date
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB
from pypika.queries import QueryBuilder

from erpnext.accounts.report import financial_statements
from erpnext.accounts.report.profit_and_loss_statement import profit_and_loss_statement


class TestGroupedDimensions(unittest.TestCase):
	def setUp(self):
		database = self.enterContext(closing(sqlite3.connect(":memory:")))
		database.execute("CREATE TABLE `tabDepartment` (name, is_group, company, lft, rgt)")
		database.executemany(
			"INSERT INTO `tabDepartment` VALUES (?, ?, ?, ?, ?)",
			[
				("Operations", 1, "Company", 1, 10),
				("Lab", 0, "Company", 2, 3),
				("Restricted group", 1, "Company", 4, 7),
				("Restricted leaf", 0, "Company", 5, 6),
				("Other company", 1, "Other", 11, 12),
			],
		)

		def run_query(query, *, pluck=False):
			rows = database.execute(query.get_sql()).fetchall()
			return [row[0] for row in rows] if pluck else rows

		self.enterContext(patch.object(QueryBuilder, "run", run_query, create=True))
		self.enterContext(patch.object(frappe, "qb", MariaDB))
		self.enterContext(patch.object(frappe, "get_cached_value", return_value=True))
		self.enterContext(patch.object(frappe, "get_system_settings", return_value=None))
		self.enterContext(
			patch.object(
				frappe,
				"get_meta",
				return_value=Mock(is_tree=True, has_field=lambda name: name in {"company", "is_group"}),
			)
		)
		self.enterContext(
			patch("frappe.desk.reportview.build_match_conditions", return_value="name NOT LIKE 'Restricted%'")
		)
		self.enterContext(
			patch.object(financial_statements, "get_period_list", return_value=[period(1, 31), period(2, 28)])
		)
		self.enterContext(patch.object(financial_statements, "_", str))
		self.enterContext(patch.object(profit_and_loss_statement, "_", str))
		self.filters = frappe._dict(company="Company", presentation_currency="THB", periodicity="Monthly")

	def test_grouped_income_expense_and_profit_match_the_regular_statement(self):
		entries = {
			"Income": [
				entry("Income", 100, "Lab", 1),
				entry("Income", 30, "Operations", 1),
				entry("Income", 20, None, 2),
			],
			"Expense": [entry("Expense", 40, "Lab", 1), entry("Expense", 10, "", 2)],
		}

		def get_accounts(_company, root_type):
			return [frappe._dict(name=root_type, account_name=root_type, root_type=root_type, lft=1, rgt=2)]

		def load_entries(
			_company, _from_date, _to_date, _filters, entries_by_account, *_args, root_type, **_kwargs
		):
			entries_by_account[root_type] = entries[root_type]

		with (
			patch.object(frappe, "db", Mock(sql=Mock(return_value=[frappe._dict(lft=1, rgt=2)]))),
			patch.object(financial_statements, "get_accounts", get_accounts),
			patch.object(financial_statements, "set_gl_entries_by_account", load_entries),
			patch.object(financial_statements, "get_zero_cutoff", return_value=0.01),
		):
			for accumulated in (False, True):
				with self.subTest(accumulated=accumulated):
					filters = frappe._dict(self.filters, accumulated_values=accumulated)
					plain_summary = profit_and_loss_statement.execute(filters)[4]
					columns, rows, _, _, grouped_summary, _ = profit_and_loss_statement.execute(
						frappe._dict(filters, group_by_dimension="Department")
					)

					self.assertEqual([item["value"] for item in grouped_summary], [150, 50, 100])
					self.assertEqual(grouped_summary, plain_summary)
					unassigned_columns = [
						column for column in columns if column["label"].startswith("Unassigned Dimension")
					]
					self.assertEqual(len(unassigned_columns), 2)
					self.assertTrue(unassigned_columns[0]["is_first_in_dimension"])
					self.assertNotIn("is_first_in_dimension", unassigned_columns[1])
					profit = rows[-1]
					self.assertEqual(profit[unassigned_columns[0]["fieldname"]], 30)
					self.assertEqual(profit[unassigned_columns[1]["fieldname"]], 40 if accumulated else 10)

	def test_unassigned_does_not_include_values_hidden_by_access_or_selection(self):
		filters = frappe._dict(self.filters, group_by_dimension="Department", department=["Operations"])
		periods = financial_statements.build_period_list(filters, include_unassigned_dimension=True)
		entry_values = [
			("Operations", 30),
			("Restricted group", 100),
			("Restricted leaf", 200),
			("Other company", 400),
		]
		entries = [entry("Income", amount, department, 1) for department, amount in entry_values]
		accounts = {"Income": {"account": "Income"}}
		financial_statements.calculate_values(accounts, {"Income": entries}, periods, False, False)
		self.assertEqual(accounts["Income"], {"account": "Income", "unassigned_dimension_1": -30})

		filters.department = ["Lab"]
		periods = financial_statements.build_period_list(filters, include_unassigned_dimension=True)
		self.assertEqual(periods[-1].unassigned_dimension_values, frozenset({""}))
		self.assertFalse(
			any(period.dimension_value is None for period in financial_statements.build_period_list(filters))
		)


class TestProfitAndLossSnapshot(unittest.TestCase):
	def test_grouping_and_templates_use_live_report_without_a_snapshot(self):
		for filters in (
			frappe._dict(group_by_dimension="Department"),
			frappe._dict(report_template="Profit and Loss Template"),
		):
			with (
				self.subTest(filters=filters),
				patch("frappe.database.duckdb.database.get_latest_sync", return_value=None) as get_sync,
				patch.object(profit_and_loss_statement, "execute") as execute,
			):
				self.assertIs(
					profit_and_loss_statement.execute_snapshot_report(filters), execute.return_value
				)
				execute.assert_called_once_with(filters)
				get_sync.assert_not_called()


def period(month, last_day):
	return frappe._dict(
		key=str(month),
		label=f"Month {month}",
		from_date=date(2026, month, 1),
		to_date=date(2026, month, last_day),
		year_start_date=date(2026, 1, 1),
		year_end_date=date(2026, 12, 31),
	)


def entry(account, amount, department, month):
	return frappe._dict(
		account=account,
		debit=amount if account == "Expense" else 0,
		credit=amount if account == "Income" else 0,
		department=department,
		posting_date=date(2026, month, 3),
	)
