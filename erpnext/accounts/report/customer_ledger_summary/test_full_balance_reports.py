"""Full-balance report paths with the Connect dimensions policy, without a site."""

from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB

from erpnext.accounts.report import dimension_filters
from erpnext.accounts.report.bank_clearance_summary import bank_clearance_summary
from erpnext.accounts.report.cheques_and_deposits_incorrectly_cleared import (
	cheques_and_deposits_incorrectly_cleared,
)
from erpnext.accounts.report.customer_ledger_summary import customer_ledger_summary
from erpnext.accounts.report.supplier_ledger_summary import supplier_ledger_summary
from erpnext.accounts.report.trial_balance_for_party import trial_balance_for_party


class TestFullBalanceReports(TestCase):
	def setUp(self):
		self.db = Mock(sql=Mock(return_value=[]))
		self.enterContext(patch.object(frappe.local, "db", self.db, create=True))
		self.enterContext(patch.object(frappe.local, "flags", frappe._dict(), create=True))
		self.enterContext(patch.object(frappe, "qb", MariaDB))
		self.enterContext(
			patch.object(
				dimension_filters,
				"get_posting_dimension_fields",
				return_value=(
					"cost_center",
					"department",
					"project",
					"territory",
					"sales_person",
					"custom_dimension",
				),
			)
		)

	def test_party_summaries_keep_full_postings_and_customer_operational_filters(self):
		module = customer_ledger_summary
		filters = frappe._dict(
			company="Company",
			from_date="2026-01-01",
			to_date="2026-01-31",
			finance_book="Finance Book",
			cost_center=["Service"],
			department=["Operations"],
			project=["Project A"],
			custom_dimension=["Custom Value"],
			posting_territory=["Posting Territory"],
			posting_sales_person=["Posting Sales Person"],
			territory="Customer Territory",
			sales_person="Sales Team Member",
		)

		def get_party_details(report):
			report.parties = ["Party"]
			if report.filters.party_type == "Customer":
				self.assertEqual(report.filters.territory, ["Customer Territory"])
				self.assertEqual(report.filters.sales_person, ["Sales Team Member"])
			else:
				self.assertNotIn("territory", report.filters)
				self.assertNotIn("sales_person", report.filters)

		with (
			patch.object(module, "qb", MariaDB),
			patch.object(module, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(module, "get_children", side_effect=lambda doctype, name: [name]),
			patch.object(
				module, "get_accounting_dimensions", return_value=[frappe._dict(fieldname="custom_dimension")]
			),
			patch.multiple(
				module.PartyLedgerSummaryReport,
				get_party_details=get_party_details,
				get_return_invoices=Mock(),
				get_party_adjustment_amounts=Mock(),
				get_columns=Mock(),
				get_data=Mock(),
			),
		):
			module.execute(filters)
			supplier_ledger_summary.execute(filters)

		self.assertEqual(self.db.sql.call_count, 2)
		for call in self.db.sql.call_args_list:
			query, values = call.args
			self.assertIn("Finance Book", values.values())
			for field in (
				"cost_center",
				"department",
				"project",
				"territory",
				"sales_person",
				"custom_dimension",
			):
				self.assertNotIn(f"`{field}`", query)

	def test_party_trial_balance_keeps_opening_movement_and_closing(self):
		module = trial_balance_for_party
		filters = frappe._dict(
			company="Company",
			party_type="Customer",
			from_date="2026-01-01",
			to_date="2026-01-31",
			department=["Operations"],
		)
		self.db.sql.side_effect = [
			[frappe._dict(voucher_type="Sales Invoice", voucher_no="SI-1")],
			[frappe._dict(party="Party", opening_debit=120, opening_credit=0)],
			[frappe._dict(party="Party", debit=20, credit=40)],
		]
		with (
			patch.object(dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(module, "_", side_effect=lambda label: label),
			patch.object(module, "validate_filters"),
			patch.object(module, "is_party_name_visible", return_value=False),
			patch.object(module, "get_currency_precision", return_value=2),
			patch.object(frappe, "get_all", return_value=[frappe._dict(name="Party")]),
			patch.object(frappe, "get_cached_value", return_value="THB"),
			patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"),
		):
			_, rows = module.execute(filters)

		self.assertEqual(
			(rows[0]["opening_debit"], rows[0]["debit"], rows[0]["credit"], rows[0]["closing_debit"]),
			(120, 20, 40, 100),
		)
		self.assertEqual(self.db.sql.call_count, 3)
		for call in self.db.sql.call_args_list:
			self.assertNotIn("`department`", call.args[0])

	def test_bank_reports_use_the_selected_accounts_policy_and_keep_legacy_behavior_without_it(self):
		filters = frappe._dict(
			account="Bank Account",
			company="Unrelated Company",
			from_date="2026-01-01",
			to_date="2026-01-31",
			report_date="2026-01-31",
			department=["Operations"],
		)

		def get_cached_value(doctype, *args, **kwargs):
			return "Account Company" if doctype == "Account" else False

		for module, number_of_queries in (
			(bank_clearance_summary, 3),
			(cheques_and_deposits_incorrectly_cleared, 2),
		):
			for policy in (True, False):
				with (
					self.subTest(report=module.__name__, policy=policy),
					patch.object(module, "_", side_effect=lambda label: label),
					patch.object(
						module, "company_uses_profit_and_loss_dimensions", return_value=policy
					) as company_policy,
					patch.object(frappe, "get_cached_value", side_effect=get_cached_value),
					patch.object(cheques_and_deposits_incorrectly_cleared, "qb", MariaDB),
					patch.object(
						bank_clearance_summary,
						"get_entries",
						bank_clearance_summary.get_entries_for_bank_clearance_summary,
					),
				):
					self.db.sql.reset_mock()
					module.execute(filters)

					company_policy.assert_called_once_with("Account Company")
					self.assertEqual(self.db.sql.call_count, number_of_queries)
					for call in self.db.sql.call_args_list:
						query, values = call.args
						self.assertIn("Bank Account", values.values())
						self.assertEqual("`department`" in query, not policy)
