from unittest import TestCase
from unittest.mock import Mock, patch

import frappe
from frappe.query_builder.builder import MariaDB

from erpnext.accounts.report import dimension_filters
from erpnext.accounts.report.accounts_receivable import accounts_receivable as report
from erpnext.accounts.report.payment_ledger import payment_ledger
from erpnext.accounts.report.payment_period_based_on_invoice_date import payment_period_based_on_invoice_date


class TestPostingDimensionFilters(TestCase):
	def setUp(self):
		self.report = object.__new__(report.ReceivablePayableReport)
		self.report.party_type = ["Customer"]
		self.report.ple = MariaDB.DocType("Payment Ledger Entry")
		self.report.filters = frappe._dict(
			report_date="2026-01-01",
			cost_center="Service",
			department=["Operations"],
			posting_territory=["Posting Region"],
			posting_sales_person=["Posted Owner"],
			territory=["Customer Region"],
			sales_person="Sales Team Member",
		)

	def test_payment_ledger_uses_posting_filters_independently_of_customer_filters(self):
		self.report.qb_selection_filter = []
		with (
			patch.object(frappe, "get_cached_value", return_value=False),
			patch.object(
				report, "get_accounting_dimensions", return_value=[frappe._dict(fieldname="territory")]
			),
		):
			self.report.add_accounting_dimensions_filters()

		predicates = " ".join(str(condition) for condition in self.report.qb_selection_filter)
		self.assertEqual(len(self.report.qb_selection_filter), 4)
		for value in ("Service", "Operations", "Posting Region", "Posted Owner"):
			self.assertIn(value, predicates)
		self.assertNotIn("Customer Region", predicates)
		self.assertNotIn("Sales Team Member", predicates)

	def test_future_payments_use_reference_stamp_with_header_fallback(self):
		db = Mock()
		with (
			patch.object(frappe, "qb", MariaDB),
			patch.object(frappe, "get_cached_value", return_value=False),
			patch.object(frappe.local, "flags", frappe._dict(), create=True),
			patch.object(frappe.local, "db", db, create=True),
		):
			self.report.get_future_payments_from_payment_entry()

		query, params = db.sql.call_args.args
		self.assertIn(
			"THEN `tabPayment Entry Reference`.`territory` ELSE `tabPayment Entry`.`territory`", query
		)
		self.assertIn(
			"THEN `tabPayment Entry Reference`.`sales_person` ELSE `tabPayment Entry`.`sales_person`",
			query,
		)
		self.assertIn("THEN `tabPayment Entry`.`cost_center` ELSE `tabSales Invoice`.`cost_center`", query)
		self.assertIn("`tabPayment Entry`.`department` IN", query)
		self.assertIn("Posting Region", params.values())
		self.assertIn("Posted Owner", params.values())
		self.assertNotIn("Customer Region", params.values())
		self.assertNotIn("Sales Team Member", params.values())

	def test_balance_sheet_policy_preserves_customer_filters_and_full_receivables(self):
		self.report.filters.update(
			company="Company",
			account_type="Receivable",
			party_account="Debtors",
			finance_book="Main",
			project=["Installation"],
			custom_region=["North"],
		)
		with (
			patch.object(report, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(report, "get_currency_precision", return_value=2),
			patch.object(report, "get_party_types_from_account_type", return_value=["Customer"]),
			patch.object(report, "get_advance_payment_doctypes", return_value=[]),
			patch.object(
				report, "get_nested_set_children", return_value=["Customer Region"]
			) as get_territory,
			patch.object(report, "qb", MariaDB),
			patch.object(frappe, "get_cached_value", return_value="THB"),
			patch.object(
				dimension_filters,
				"get_posting_dimension_fields",
				return_value=(
					"cost_center",
					"project",
					"department",
					"territory",
					"sales_person",
					"custom_region",
				),
			),
			patch.object(self.report, "add_user_permission_filters"),
		):
			self.report.set_defaults()
			self.report.prepare_conditions()

		predicates = " ".join(str(condition) for condition in self.report.qb_selection_filter)
		get_territory.assert_called_once_with("Territory", ["Customer Region"])
		self.assertEqual(self.report.filters.sales_person, "Sales Team Member")
		for value in ("Company", "Debtors", "Main", "Customer Region"):
			self.assertIn(value, predicates)
		for value in ("Service", "Installation", "Operations", "Posting Region", "Posted Owner", "North"):
			self.assertNotIn(value, predicates)

		voucher = self.report.build_voucher_dict(frappe._dict(cost_center="Legacy", project="Legacy"))
		self.assertNotIn("cost_center", voucher)
		self.assertNotIn("project", voucher)

	def test_balance_sheet_policy_keeps_all_payment_postings_for_the_selected_party(self):
		ledger_filters = frappe._dict(company="Company", party=["Customer"], department=["Operations"])
		period_filters = frappe._dict(
			company="Company", payment_type="Incoming", party="Customer", department=["Operations"]
		)
		db = Mock()
		with (
			patch.object(payment_ledger, "qb", MariaDB),
			patch.object(payment_period_based_on_invoice_date, "qb", MariaDB),
			patch.object(payment_period_based_on_invoice_date, "_", side_effect=lambda label: label),
			patch.object(payment_ledger, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.object(
				payment_period_based_on_invoice_date,
				"company_uses_profit_and_loss_dimensions",
				return_value=True,
			),
			patch.object(payment_ledger, "check_ledger_voucher_permissions"),
			patch(
				"frappe.core.doctype.user_permission.user_permission.get_user_permissions", return_value={}
			),
			patch("frappe.desk.reportview.build_match_conditions", return_value=""),
			patch.object(frappe.local, "flags", frappe._dict(), create=True),
			patch.object(frappe.local, "db", db, create=True),
		):
			payment_ledger.PaymentLedger(ledger_filters).get_data()
			payment_period_based_on_invoice_date.get_entries(period_filters)

		self.assertEqual(db.sql.call_count, 2)
		for call in db.sql.call_args_list:
			query, params = call.args
			self.assertNotIn("`department`", query)
			self.assertIn("Company", params.values())
			self.assertIn("Customer", params.values())
