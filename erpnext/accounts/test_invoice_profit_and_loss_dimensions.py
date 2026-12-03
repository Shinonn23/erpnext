"""Verify real invoice GL builders and the P&L dimension policy without a site."""

from datetime import date
from unittest import TestCase
from unittest.mock import patch

import frappe

from erpnext.accounts import general_ledger
from erpnext.accounts.doctype.accounting_dimension import accounting_dimension
from erpnext.accounts.doctype.sales_invoice import sales_invoice
from erpnext.controllers import accounts_controller


class TestInvoiceProfitAndLossDimensions(TestCase):
	def test_sales_invoice_retains_dimensions_on_revenue_and_clears_receivable_and_vat(self):
		company = "Test Company"
		values = dict(cost_center="Lab", department="Operations", project="Project", territory="North")
		invoice = InvoiceWithCalculatedAmounts(
			doctype="Sales Invoice",
			name="Invoice",
			company=company,
			company_currency="THB",
			party_account_currency="THB",
			posting_date=date(2026, 12, 3),
			customer="Customer",
			debit_to="Receivable",
			against_income_account="Sales",
			grand_total=214,
			base_grand_total=214,
			conversion_rate=1,
			sales_person="Sales Person",
			items=[
				frappe._dict(
					income_account="Sales", net_amount=200, base_net_amount=200, precision=precision, **values
				)
			],
			taxes=[
				frappe._dict(
					account_head="Output VAT",
					tax_amount_after_discount_amount=14,
					base_tax_amount_after_discount_amount=14,
					cost_center=values["cost_center"],
					precision=precision,
				)
			],
			**values,
		)

		with (
			patch.object(frappe.local, "flags", frappe._dict(company_currency={company: "THB"}), create=True),
			patch.object(frappe, "get_system_settings", return_value=None),
			patch.object(frappe, "get_single_value", return_value=None),
			patch.object(frappe, "get_cached_value", side_effect=company_and_account_values),
			patch.object(accounting_dimension, "get_accounting_dimensions", return_value=[]),
			patch.object(accounting_dimension, "company_uses_profit_and_loss_dimensions", return_value=True),
			patch.multiple(
				accounts_controller,
				company_uses_profit_and_loss_dimensions=lambda _: True,
				get_fiscal_years=lambda *args, **kwargs: [("2026",)],
				get_accounting_dimensions=list,
				get_dimensions=lambda: ([], {}),
				update_gl_dict_with_regional_fields=lambda *_: None,
				update_gl_dict_with_app_based_fields=lambda *_: None,
			),
			patch.object(sales_invoice, "get_account_currency", return_value="THB"),
			patch.object(general_ledger, "get_accounting_dimensions", return_value=[]),
			patch.object(general_ledger, "get_cost_center_allocation_data", return_value=[]),
		):
			rows = []
			sales_invoice.SalesInvoice.make_customer_gl_entry(invoice, rows)
			sales_invoice.SalesInvoice.make_item_gl_entries(invoice, rows)
			sales_invoice.SalesInvoice.make_tax_gl_entries(invoice, rows)
			self.assertTrue(all(row.sales_person == invoice.sales_person for row in rows))
			ledger = {entry.account: entry for entry in general_ledger.process_gl_map(rows, precision=2)}

		self.assertEqual(
			{account: (entry.debit, entry.credit) for account, entry in ledger.items()},
			{"Receivable": (214, 0), "Sales": (0, 200), "Output VAT": (0, 14)},
		)
		expected = {**values, "sales_person": invoice.sales_person}
		self.assertEqual({field: ledger["Sales"].get(field) for field in expected}, expected)
		for account in ("Receivable", "Output VAT"):
			self.assertTrue(all(not ledger[account].get(field) for field in expected), ledger[account])


class InvoiceWithCalculatedAmounts(frappe._dict):
	get_gl_dict = accounts_controller.AccountsController.get_gl_dict
	get_amount_and_base_amount = accounts_controller.AccountsController.get_amount_and_base_amount
	get_tax_amounts = accounts_controller.AccountsController.get_tax_amounts

	def get_voucher_subtype(self):
		return None

	def validate_account_currency(self, _account, _account_currency):
		pass

	def is_internal_transfer(self):
		return False

	def precision(self, field):
		return precision(field)


def precision(_field):
	return 2


def company_and_account_values(doctype, name, field):
	if doctype == "Company":
		return None, "THB"
	if doctype == "Account" and field == "report_type":
		return "Profit and Loss" if name == "Sales" else "Balance Sheet"
