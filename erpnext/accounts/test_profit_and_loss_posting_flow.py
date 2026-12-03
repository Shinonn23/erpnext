"""Exercise native accounting submissions and reports in an isolated test transaction."""

from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe import _
from frappe.desk.query_report import run as run_report
from frappe.utils import today
from frappe.utils.nestedset import get_root_of

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import get_posting_dimension_fields
from erpnext.accounts.doctype.payment_entry.payment_entry import get_payment_entry

COMPANY_NAME = "_Test Profit and Loss Posting Flow"


def use_profit_and_loss_dimensions(company):
	return company == COMPANY_NAME


class TestProfitAndLossPostingFlow(TestCase):
	def setUp(self):
		self.addCleanup(frappe.set_user, frappe.session.user)
		frappe.set_user("Administrator")
		frappe.db.savepoint("profit_and_loss_posting_flow")
		self.addCleanup(frappe.db.rollback, save_point="profit_and_loss_posting_flow")
		self.assertFalse(frappe.db.exists("Company", COMPANY_NAME))
		self.enable_posting_policy()

		company = frappe.get_doc(
			doctype="Company",
			company_name=COMPANY_NAME,
			abbr="TPLF",
			country="Canada",
			default_currency="USD",
			create_chart_of_accounts_based_on="Standard Template",
			chart_of_accounts="Standard",
		).insert()
		company.reload()
		self.company = company.name
		self.currency = company.default_currency
		self.posting_date = today()
		self.cash = company.default_cash_account
		self.supplier_payment_account = self.cash
		self.receivable = company.default_receivable_account
		self.payable = company.default_payable_account
		self.income = company.default_income_account
		self.expense = company.default_expense_account
		self.warehouse = company.default_warehouse
		self.input_vat = self.make_tax_account("Input VAT", _("Current Assets"), company.abbr)
		self.output_vat = self.make_tax_account("Output VAT", _("Current Liabilities"), company.abbr)
		self.equity = frappe.db.get_value(
			"Account", {"company": self.company, "root_type": "Equity", "is_group": 0}, "name"
		)
		self.cost_center = company.cost_center
		self.department = frappe.db.get_value("Department", {"company": self.company, "is_group": 0}, "name")
		self.project = self.make_project()
		self.sales_person = (
			frappe.get_doc(
				doctype="Sales Person",
				sales_person_name="_Test PL Posting Sales Person",
				parent_sales_person=get_root_of("Sales Person"),
			)
			.insert()
			.name
		)
		self.territory = (
			frappe.get_doc(
				doctype="Territory",
				territory_name="_Test PL Posting Territory",
				parent_territory=get_root_of("Territory"),
				territory_manager=self.sales_person,
			)
			.insert()
			.name
		)
		self.customer = self.customer_fixture().insert().name
		self.supplier = (
			frappe.get_doc(
				doctype="Supplier",
				supplier_name="_Test PL Posting Supplier",
				supplier_type="Individual",
				supplier_group=frappe.db.get_value("Supplier Group", {"is_group": 0}, "name"),
			)
			.insert()
			.name
		)
		self.item = self.item_fixture().insert().name
		self.dimension_fields = get_posting_dimension_fields()
		self.posting_dimensions = {
			"cost_center": self.cost_center,
			"department": self.department,
			"project": self.project,
			"territory": self.territory,
		}

	def enable_posting_policy(self):
		get_hooks = frappe.get_hooks

		def get_test_hooks(hook=None, *args, **kwargs):
			if hook == "use_profit_and_loss_dimensions":
				return [f"{__name__}.use_profit_and_loss_dimensions"]
			return get_hooks(hook, *args, **kwargs)

		self.enterContext(patch.object(frappe, "get_hooks", get_test_hooks))

	def make_tax_account(self, account_name, parent, company_abbr):
		return (
			frappe.get_doc(
				doctype="Account",
				account_name=account_name,
				company=self.company,
				parent_account=f"{parent} - {company_abbr}",
				account_type="Tax",
			)
			.insert()
			.name
		)

	def make_project(self):
		return (
			frappe.get_doc(
				doctype="Project",
				project_name="_Test PL Posting Project",
				company=self.company,
				cost_center=self.cost_center,
				department=self.department,
				estimated_costing=1000,
			)
			.insert()
			.name
		)

	def customer_fixture(self):
		return frappe.get_doc(
			doctype="Customer",
			customer_name="_Test PL Posting Customer",
			customer_type="Individual",
			customer_group=frappe.db.get_value("Customer Group", {"is_group": 0}, "name"),
			territory=self.territory,
			accounts=[{"company": self.company, "account": self.receivable}],
		)

	def item_fixture(self):
		return frappe.get_doc(
			doctype="Item",
			item_code="_Test PL Posting Service",
			item_group=get_root_of("Item Group"),
			stock_uom="Nos",
			is_stock_item=0,
			is_sales_item=1,
			is_purchase_item=1,
		)

	def test_invoice_payment_and_journal_postings(self):
		invoice_args = {
			"company": self.company,
			"posting_date": self.posting_date,
			"set_posting_time": 1,
			"cost_center": self.cost_center,
			"currency": self.currency,
			"conversion_rate": 1,
			"project": self.project,
			"department": self.department,
		}
		sale = frappe.get_doc(
			doctype="Sales Invoice", **invoice_args, customer=self.customer, debit_to=self.receivable
		)
		purchase = frappe.get_doc(
			doctype="Purchase Invoice", **invoice_args, supplier=self.supplier, credit_to=self.payable
		)
		for invoice, rate in ((sale, 200), (purchase, 100)):
			invoice.append(
				"items",
				{
					"item_code": self.item,
					"qty": 1,
					"rate": rate,
					"warehouse": self.warehouse,
					"income_account": self.income,
					"expense_account": self.expense,
					**self.posting_dimensions,
				},
			)
		purchase.bill_no = "_Test PL Posting Supplier Invoice"
		purchase.bill_date = self.posting_date
		vat = {"charge_type": "On Net Total", "rate": 7, "cost_center": self.cost_center}
		sale.append("taxes", {**vat, "account_head": self.output_vat, "description": "Output VAT"})
		purchase.append(
			"taxes",
			{
				**vat,
				"account_head": self.input_vat,
				"description": "Input VAT",
				"category": "Total",
				"add_deduct_tax": "Add",
			},
		)
		self.submit_doc(sale)
		self.submit_doc(purchase)

		journal = frappe.get_doc(
			doctype="Journal Entry",
			posting_date=self.posting_date,
			company=self.company,
			accounts=[
				{"account": self.expense, "debit_in_account_currency": 15, **self.posting_dimensions},
				{"account": self.equity, "credit_in_account_currency": 15, **self.posting_dimensions},
			],
		)
		self.submit_doc(journal)

		self.assert_gl(sale, {self.receivable: (214, 0), self.income: (0, 200), self.output_vat: (0, 14)})
		self.assertEqual(sale.sales_person, self.sales_person)
		self.assert_gl(purchase, {self.expense: (100, 0), self.payable: (0, 107), self.input_vat: (7, 0)})
		self.assert_gl(journal, {self.expense: (15, 0), self.equity: (0, 15)})
		self.assert_payment_ledger(sale, sale, 214)
		self.assert_payment_ledger(purchase, purchase, 107)
		self.assert_outstanding(sale, "Accounts Receivable", 214)
		self.assert_outstanding(purchase, "Accounts Payable", 107)
		self.assert_profit_and_loss()

		receipt = self.submit_doc(self.payment_fixture(sale, 50))
		payment = self.submit_doc(self.payment_fixture(purchase, 20))
		self.assertEqual((receipt.payment_type, payment.payment_type), ("Receive", "Pay"))
		self.assert_gl(receipt, {self.cash: (50, 0), self.receivable: (0, 50)})
		self.assert_gl(payment, {self.payable: (20, 0), self.supplier_payment_account: (0, 20)})
		self.assert_payment_ledger(receipt, sale, -50)
		self.assert_payment_ledger(payment, purchase, -20)
		self.assert_outstanding(sale, "Accounts Receivable", 164)
		self.assert_outstanding(purchase, "Accounts Payable", 87)
		self.assert_profit_and_loss()
		self.assert_balance_sheet()

	def payment_fixture(self, invoice, amount):
		ledger_account = self.cash if invoice.doctype == "Sales Invoice" else self.supplier_payment_account
		payment = get_payment_entry(
			invoice.doctype, invoice.name, party_amount=amount, bank_account=ledger_account
		)
		payment.update(
			{
				"department": self.department,
				"posting_date": self.posting_date,
				"reference_no": invoice.name,
				"reference_date": self.posting_date,
			}
		)
		return payment

	def submit_doc(self, doc):
		doc.insert().submit()
		self.assertEqual(doc.docstatus, 1)
		return doc

	def assert_gl(self, voucher, expected):
		rows = frappe.get_all(
			"GL Entry",
			filters={"voucher_type": voucher.doctype, "voucher_no": voucher.name, "is_cancelled": 0},
			fields=["account", "debit", "credit", *self.dimension_fields],
		)
		self.assertEqual(len(rows), len(expected))
		self.assertEqual({entry.account: (entry.debit, entry.credit) for entry in rows}, expected)
		self.assertEqual(sum(entry.debit for entry in rows), sum(entry.credit for entry in rows))
		for entry in rows:
			account_type = frappe.get_cached_value("Account", entry.account, "report_type")
			if account_type == "Profit and Loss":
				self.assertEqual(
					{field: entry.get(field) for field in self.posting_dimensions}, self.posting_dimensions
				)
				if voucher.doctype in ("Sales Invoice", "Journal Entry"):
					self.assertEqual(entry.sales_person, self.sales_person)
			else:
				self.assertEqual(account_type, "Balance Sheet")
				self.assertTrue(all(not entry.get(field) for field in self.dimension_fields), entry)

	def assert_payment_ledger(self, voucher, invoice, amount):
		rows = frappe.get_all(
			"Payment Ledger Entry",
			filters={"voucher_type": voucher.doctype, "voucher_no": voucher.name, "delinked": 0},
			fields=["against_voucher_type", "against_voucher_no", "amount", *self.dimension_fields],
		)
		self.assertEqual(len(rows), 1)
		entry = rows[0]
		self.assertEqual(
			(entry.against_voucher_type, entry.against_voucher_no), (invoice.doctype, invoice.name)
		)
		self.assertEqual(entry.amount, amount)
		self.assertTrue(all(not entry.get(field) for field in self.dimension_fields), entry)

	def report(self, report_name, filters):
		return run_report(
			report_name, filters=filters, ignore_prepared_report=True, are_default_filters=False
		)

	def assert_outstanding(self, invoice, report_name, amount):
		self.assertEqual(invoice.reload().outstanding_amount, amount)
		filters = {"company": self.company, "report_date": self.posting_date, "range": "30, 60, 90, 120"}
		for department in ([], ["Unrelated Department"]):
			rows = self.report(report_name, {**filters, "department": department})["result"]
			self.assertEqual(
				[
					row["outstanding"]
					for row in rows
					if isinstance(row, dict) and row.get("voucher_no") == invoice.name
				],
				[amount],
			)

	def statement_filters(self):
		return {
			"company": self.company,
			"filter_based_on": "Date Range",
			"period_start_date": self.posting_date,
			"period_end_date": self.posting_date,
			"periodicity": "Monthly",
		}

	def assert_profit_and_loss(self):
		filters = self.statement_filters()
		plain = self.report("Profit and Loss Statement", filters)
		self.assertEqual([row["value"] for row in plain["report_summary"]], [200, 115, 85])
		expected_profit = {
			"Cost Center": (self.cost_center, 85),
			"Department": (self.department, 85),
			"Territory": (self.territory, 85),
			"Sales Person": (self.sales_person, 185),
		}
		for dimension, (value, amount) in expected_profit.items():
			with self.subTest(dimension=dimension):
				grouped = self.report(
					"Profit and Loss Statement", {**filters, "group_by_dimension": dimension}
				)
				self.assertEqual(grouped["report_summary"], plain["report_summary"])
				columns = {
					column["dimension_value"]: column["fieldname"]
					for column in grouped["columns"]
					if "dimension_value" in column
				}
				profit = next(
					row
					for row in grouped["result"]
					if isinstance(row, dict) and row.get("account") == f"'{_('Profit for the year')}'"
				)
				self.assertEqual(profit[columns[value]], amount)
				if dimension == "Sales Person":
					self.assertEqual(profit[columns[None]], -100)

	def assert_balance_sheet(self):
		filters = self.statement_filters()
		report = self.report("Balance Sheet", filters)
		old_link = self.report(
			"Balance Sheet",
			{**filters, "department": ["Unrelated Department"], "group_by_dimension": "Department"},
		)
		self.assertEqual(report["result"], old_link["result"])
		totals = {
			row["account"]: row["total"]
			for row in report["result"]
			if isinstance(row, dict) and row.get("account")
		}
		self.assertEqual(totals[self.receivable], 164)
		self.assertEqual(totals[self.payable], 87)
