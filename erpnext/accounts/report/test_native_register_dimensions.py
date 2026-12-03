from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.accounts.report import dimension_filters
from erpnext.accounts.report.purchase_register import purchase_register
from erpnext.accounts.report.sales_register import sales_register
from erpnext.accounts.report.utils import (
	apply_dimension_register_postings,
	get_dimension_sql_conditions,
	get_register_source_filters,
)
from erpnext.controllers.trends import get_invoice_dimension_conditions


class TestNativeRegisterDimensions(TestCase):
	def test_registers_only_ignore_source_dimensions_in_full_payment_view(self):
		for report, party_field in ((sales_register, "customer"), (purchase_register, "supplier")):
			for include_payments in (False, True):
				with (
					self.subTest(report=report.__name__, include_payments=include_payments),
					patch.object(
						dimension_filters, "company_uses_profit_and_loss_dimensions", return_value=True
					),
					patch.object(
						dimension_filters, "get_posting_dimension_fields", return_value=("department",)
					),
					patch.object(report, "get_invoices", return_value=[]) as invoices,
					patch.object(report, "get_payments", return_value=[]) as payments,
					patch.object(report, "get_columns", return_value=([], [], [], [])),
					patch.object(report, "msgprint"),
					patch.object(report, "_", side_effect=lambda message: message),
				):
					filters = frappe._dict(
						company="Company", department=["Operations"], include_payments=include_payments
					)
					filters[party_field] = "Party"
					report.execute(filters)
					invoice_filters = invoices.call_args.args[0]
					self.assertEqual(invoice_filters.get(party_field), "Party")
					self.assertEqual(
						invoice_filters.get("department"), None if include_payments else ["Operations"]
					)
					if include_payments:
						payments.assert_called_once_with(invoice_filters)
					else:
						payments.assert_not_called()
					self.assertEqual(filters.department, ["Operations"])

	def test_ledger_scope_uses_matching_posting_and_account_once(self):
		rows = [
			{"voucher_type": "Sales Invoice", "voucher_no": "INV-1", "receivable_account": "Other"},
			{"voucher_type": "Sales Invoice", "voucher_no": "INV-1", "receivable_account": "Receivable"},
			{"voucher_type": "Sales Invoice", "voucher_no": "INV-1", "receivable_account": "Receivable"},
		]
		postings = {
			("Sales Invoice", "INV-1", "Receivable"): frappe._dict(debit=80, credit=20),
		}

		self.assertEqual(
			apply_dimension_register_postings(rows, postings, "receivable_account"),
			[
				{
					"voucher_type": "Sales Invoice",
					"voucher_no": "INV-1",
					"receivable_account": "Receivable",
					"debit": 80.0,
					"credit": 20.0,
				}
			],
		)

	def test_register_candidate_scope_keeps_non_dimension_filters(self):
		filters = frappe._dict(company="Company", warehouse="Stores", department=["Operations"])

		candidates = get_register_source_filters(filters, {"department": ["Operations"]})

		self.assertEqual(candidates, {"company": "Company", "warehouse": "Stores"})
		self.assertEqual(filters.department, ["Operations"])

	@patch("erpnext.accounts.report.utils.get_dimension_filters")
	def test_raw_report_queries_bind_values(self, get_selected_dimensions):
		get_selected_dimensions.return_value = {"department": ["O'Connor"]}
		conditions, params = get_dimension_sql_conditions({}, "p")

		self.assertEqual(conditions, " AND p.`department` IN %(native_dimension_department)s")
		self.assertEqual(params, {"native_dimension_department": ("O'Connor",)})

	@patch("erpnext.controllers.trends.get_dimension_filters")
	def test_invoice_trends_use_the_invoice_line_and_header(self, get_selected_dimensions):
		get_selected_dimensions.return_value = {"department": ["Operations"], "sales_person": ["Sales 1"]}
		conditions, params = get_invoice_dimension_conditions({}, "Sales Invoice")

		self.assertEqual(conditions, " AND t2.`department` IN %s AND t1.`sales_person` IN %s")
		self.assertEqual(params, (("Operations",), ("Sales 1",)))
