"""Native financial report filters and snapshot compatibility without a site."""

import sqlite3
import unittest
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB
from frappe.query_builder.functions import Sum

from erpnext.accounts.report import dimension_filters
from erpnext.accounts.report.balance_sheet import balance_sheet
from erpnext.accounts.report.cash_flow import cash_flow
from erpnext.accounts.report.consolidated_financial_statement import consolidated_financial_statement
from erpnext.accounts.report.dimension_wise_accounts_balance_report import (
	dimension_wise_accounts_balance_report,
)
from erpnext.accounts.report.financial_ratios import financial_ratios
from erpnext.accounts.report.financial_statements import use_account_closing_balance
from erpnext.accounts.report.general_and_payment_ledger_comparison import (
	general_and_payment_ledger_comparison,
)
from erpnext.accounts.report.profit_and_loss_statement import profit_and_loss_statement
from erpnext.accounts.report.trial_balance import trial_balance
from erpnext.accounts.report.voucher_wise_balance import voucher_wise_balance


class TestNativeFinancialDimensions(unittest.TestCase):
	def test_dimension_wise_accounts_balance_skips_historical_balance_sheet_dimensions(self):
		report = dimension_wise_accounts_balance_report
		accounts = [
			frappe._dict(name="Bank", root_type="Asset", report_type="Balance Sheet"),
			frappe._dict(name="Sales", root_type="Income", report_type="Profit and Loss"),
		]
		filters = frappe._dict(company="Company", dimension="Cost Center")
		with (
			patch.object(report, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(report.erpnext, "get_company_currency", return_value="THB"),
			patch.object(frappe, "db", new=Mock(sql=Mock(return_value=accounts))),
			patch.object(report, "set_gl_entries_by_account") as load_postings,
			patch.object(report, "prepare_data", return_value=[]),
		):
			report.get_data(filters, ["Operations"])
		load_postings.assert_called_once_with(["Operations"], filters, ["Sales"], {})

	def test_ledger_comparison_uses_same_full_balance_filters_for_both_ledgers(self):
		report = general_and_payment_ledger_comparison
		filters = frappe._dict(company="Company", department=["Operations"], voucher_no="Invoice")
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(dimension_filters, "get_posting_dimension_fields", return_value=("department",)),
			patch.object(report, "General_Payment_Ledger_Comparison") as comparison,
		):
			comparison.return_value.run.return_value = ([], [])
			report.execute(filters)
		comparison.assert_called_once_with({"company": "Company", "voucher_no": "Invoice"})

	def test_voucher_dimension_selects_the_whole_voucher_for_balance_checks(self):
		with (
			patch.object(frappe, "qb", MariaDB),
			patch.object(frappe, "get_cached_value", return_value=False),
			sqlite3.connect(":memory:") as conn,
		):
			conn.execute(
				'CREATE TABLE "tabGL Entry" '
				"(name, company, voucher_type, voucher_no, is_cancelled, debit, credit, department)"
			)
			conn.executemany(
				'INSERT INTO "tabGL Entry" VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
				[
					("L1", "A", "Journal Entry", "Balanced", 0, 25, 0, "Operations"),
					("L2", "A", "Journal Entry", "Balanced", 0, 0, 25, "Finance"),
					("L3", "A", "Journal Entry", "Different", 0, 10, 0, "Finance"),
				],
			)
			gl = frappe.qb.DocType("GL Entry")
			query = (
				frappe.qb.from_(gl)
				.select(gl.voucher_no, Sum(gl.debit), Sum(gl.credit))
				.where(gl.is_cancelled == 0)
				.groupby(gl.company, gl.voucher_type, gl.voucher_no)
			)
			filters = frappe._dict(company="A", department=["Operations"])
			filtered_query = voucher_wise_balance.apply_filters(query, filters, gl)
			self.assertEqual(conn.execute(filtered_query.get_sql()).fetchall(), [("Balanced", 25, 25)])

	def test_use_raw_opening_ledger_for_filtered_dimensions_that_legacy_balances_may_not_have(self):
		with (
			patch.object(frappe, "get_single_value", return_value=False),
			patch.object(frappe, "get_cached_value", return_value=False),
		):
			self.assertTrue(use_account_closing_balance({"cost_center": ["Main"]}))
			self.assertFalse(use_account_closing_balance({"department": ["Operations"]}))
			self.assertFalse(use_account_closing_balance({"group_by_dimension": "Sales Person"}))

	def test_financial_ratio_opening_and_closing_use_the_same_dimension_filters(self):
		with (
			patch.object(frappe, "get_cached_value", return_value=False),
			patch.object(financial_ratios, "get_balance_on", side_effect=[10, 20]) as get_balance,
		):
			periods = [{"from_date": "2026-01-01", "to_date": "2026-01-31", "key": "jan"}]
			filters = frappe._dict(company="Company", sales_person=["A"])
			self.assertEqual(
				financial_ratios.avg_ratio_balance("Receivable", periods, None, filters), {"jan": 15}
			)
			self.assertEqual(
				[call.kwargs["report_dimension_filters"] for call in get_balance.call_args_list],
				[{"sales_person": ["A"]}, {"sales_person": ["A"]}],
			)

	def test_statements_with_native_dimension_grouping_use_live_query(self):
		for statement in (balance_sheet, profit_and_loss_statement):
			with (
				self.subTest(statement=statement.__name__),
				patch("frappe.database.duckdb.database.get_latest_sync", return_value=Mock()),
				patch.object(statement, "execute") as execute,
			):
				filters = frappe._dict(group_by_dimension="Sales Person")
				self.assertIs(statement.execute_snapshot_report(filters), execute.return_value)
				execute.assert_called_once_with(filters)

	def test_statements_and_trial_balance_fall_back_for_legacy_snapshot(self):
		conn = Mock()
		conn.execute.return_value.fetchall.return_value = [("name",), ("cost_center",)]
		for report in (balance_sheet, profit_and_loss_statement, trial_balance):
			with (
				self.subTest(report=report.__name__),
				patch("frappe.database.duckdb.database.get_latest_sync", return_value=conn),
				patch.object(frappe, "get_cached_value", return_value=False),
				patch.object(report, "execute") as execute,
			):
				filters = frappe._dict(department=["Operations"])
				self.assertIs(report.execute_snapshot_report(filters), execute.return_value)
				execute.assert_called_once_with(filters)

	def test_balance_sheet_templates_use_full_company_balances(self):
		filters = frappe._dict(
			company="Company",
			report_template="Standard Balance Sheet",
			finance_book="Main",
			department=["Operations"],
			custom_region=["North"],
			group_by_dimension="Department",
		)
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(
				dimension_filters,
				"get_posting_dimension_fields",
				return_value=("department", "custom_region"),
			),
			patch.object(balance_sheet, "FinancialReportEngine") as engine,
		):
			balance_sheet.execute(filters)
		engine.return_value.execute.assert_called_once_with(
			{"company": "Company", "report_template": "Standard Balance Sheet", "finance_book": "Main"}
		)
		self.assertEqual(filters.department, ["Operations"])

	def test_balance_sheet_snapshot_ignores_legacy_dimension_filters(self):
		filters = frappe._dict(
			company="Company",
			presentation_currency="THB",
			finance_book="Main",
			project=["Installation"],
			group_by_dimension="Project",
		)
		periods = [frappe._dict(year_start_date="2026-01-01", key="jan")]
		connection = Mock()
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(balance_sheet, "_", side_effect=lambda label: label),
			patch.object(dimension_filters, "get_posting_dimension_fields", return_value=("project",)),
			patch("frappe.database.duckdb.database.get_latest_sync", return_value=connection),
			patch.object(balance_sheet, "build_period_list", return_value=periods),
			patch.object(balance_sheet, "get_columns"),
			patch.object(balance_sheet, "check_opening_balance", return_value=(None, None)),
			patch.object(balance_sheet, "_get_data_duckdb", return_value=[]) as read_balances,
		):
			balance_sheet.execute_snapshot_report(filters)

		self.assertEqual(
			[call.args[2] for call in read_balances.call_args_list], ["Asset", "Liability", "Equity"]
		)
		for call in read_balances.call_args_list:
			self.assertEqual(call.args[1].finance_book, "Main")
			self.assertNotIn("project", call.args[1])
			self.assertNotIn("group_by_dimension", call.args[1])

	def test_trial_balance_live_and_snapshot_keep_full_company_balances(self):
		filters = frappe._dict(company="Company", cost_center=["North"], finance_book="Main")
		connection = Mock()
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(dimension_filters, "get_posting_dimension_fields", return_value=("cost_center",)),
			patch("frappe.database.duckdb.database.get_latest_sync", return_value=connection),
			patch.object(trial_balance, "validate_filters"),
			patch.object(trial_balance, "get_columns"),
			patch.object(trial_balance, "get_data") as read_live_balances,
			patch.object(trial_balance, "get_data_duckdb") as read_snapshot_balances,
		):
			trial_balance.execute(filters)
			trial_balance.execute_snapshot_report(filters)

		expected = {"company": "Company", "finance_book": "Main"}
		read_live_balances.assert_called_once_with(expected)
		read_snapshot_balances.assert_called_once_with(expected, connection)

	def test_cash_flow_templates_use_full_company_balances(self):
		filters = frappe._dict(company="Company", report_template="Cash Flow", project=["Installation"])
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(dimension_filters, "get_posting_dimension_fields", return_value=("project",)),
			patch.object(cash_flow, "FinancialReportEngine") as engine,
		):
			cash_flow.execute(filters)

		engine.return_value.execute.assert_called_once_with(
			{"company": "Company", "report_template": "Cash Flow"}
		)

	def test_consolidated_financial_statements_keep_dimensions_only_in_profit_and_loss(self):
		statement = consolidated_financial_statement
		filters = frappe._dict(company="Group Company", finance_book="Main", sales_person=["A"])
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(dimension_filters, "get_posting_dimension_fields", return_value=("sales_person",)),
			patch.object(statement, "get_fiscal_year_data"),
			patch.object(statement, "get_companies", return_value=([], [])),
			patch.object(statement, "get_company_columns", return_value=[]),
			patch.object(statement, "get_columns"),
			patch.object(
				statement, "get_balance_sheet_data", return_value=([], None, None, [])
			) as read_balance_sheet,
			patch.object(
				statement, "get_profit_loss_data", return_value=([], None, None, [])
			) as read_profit_and_loss,
			patch.object(statement, "get_cash_flow_data", return_value=([], [])) as read_cash_flow,
		):
			for mode in ("Balance Sheet", "Profit and Loss Statement", "Cash Flow"):
				statement.execute(frappe._dict(filters, report=mode))

		self.assertNotIn("sales_person", read_balance_sheet.call_args.args[-1])
		self.assertEqual(read_profit_and_loss.call_args.args[-1].sales_person, ["A"])
		self.assertNotIn("sales_person", read_cash_flow.call_args.args[-1])

	def test_snapshot_balance_filters_bind_native_values(self):
		with (
			patch.object(frappe, "db", Mock()),
			patch.object(frappe, "get_cached_value", return_value=False),
			patch.object(trial_balance, "get_accounting_dimensions", return_value=[]),
		):
			frappe.db.count.return_value = 0
			filters = frappe._dict(department=["Operations"], territory=["North", "West"], sales_person=["A"])
			conditions, values = trial_balance._extra_gl_conditions(filters)
			self.assertEqual(conditions, ["department IN (?)", "territory IN (?, ?)", "sales_person IN (?)"])
			self.assertEqual(values, ["Operations", "North", "West", "A"])
