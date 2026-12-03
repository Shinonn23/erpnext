# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json
import unittest
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import frappe

from erpnext.accounts import general_ledger, utils
from erpnext.accounts.doctype.account_closing_balance.account_closing_balance import (
	aggregate_with_last_account_closing_balance,
	generate_key,
)
from erpnext.accounts.doctype.gl_entry import gl_entry
from erpnext.accounts.doctype.journal_entry.journal_entry import JournalEntry
from erpnext.accounts.doctype.payment_entry import payment_entry
from erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher import (
	PeriodClosingVoucher,
)
from erpnext.exceptions import MandatoryAccountDimensionError


class TestStandardDimensions(unittest.TestCase):
	def setUp(self):
		self.enterContext(patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"))
		self.hooks = self.enterContext(patch.object(frappe, "get_hooks", return_value=[]))

	def enable_profit_and_loss_dimensions(self):
		self.hooks.return_value = ["accounting.policy"]
		self.enterContext(patch.object(frappe, "get_attr", return_value=lambda company: company == "CD"))

	def test_native_fields_are_optional_and_visible_without_custom_dimensions(self):
		for doctype in (
			"journal_entry_account",
			"gl_entry",
			"payment_ledger_entry",
			"account_closing_balance",
		):
			with self.subTest(doctype=doctype):
				definition = json.loads(
					(Path(__file__).parent / "doctype" / doctype / f"{doctype}.json").read_text()
				)
				fields = {field["fieldname"]: field for field in definition["fields"]}
				for fieldname, target in (("department", "Department"), ("territory", "Territory")):
					self.assertEqual(fields[fieldname]["options"], target)
					self.assertEqual(fields[fieldname]["fieldtype"], "Link")
					self.assertEqual(fields[fieldname]["reqd"], 0)
					self.assertFalse(fields[fieldname].get("hidden"))
				self.assertEqual(fields["sales_person"]["options"], "Sales Person")
				self.assertEqual(fields["sales_person"]["fieldtype"], "Link")
				self.assertEqual(fields["sales_person"]["reqd"], 0)
				self.assertEqual(fields["sales_person"]["read_only"], 1)
				if doctype == "journal_entry_account":
					order = definition["field_order"]
					self.assertLess(
						order.index("accounting_dimensions_section"),
						order.index("standard_dimensions_section"),
					)
					for fieldname in ("project", "department", "territory", "sales_person"):
						self.assertLess(order.index("standard_dimensions_section"), order.index(fieldname))
						self.assertLess(order.index(fieldname), order.index("currency_section"))

	def test_journal_rows_reach_gl_map_with_empty_or_populated_dimensions(self):
		for department, territory in ((None, None), ("Operations", "East")):
			with self.subTest(department=department, territory=territory):
				row = frappe._dict(
					account="Receivable",
					debit=10,
					credit=0,
					debit_in_account_currency=10,
					credit_in_account_currency=0,
					account_currency="USD",
					project="Project",
					department=department,
					territory=territory,
				)
				row.precision = lambda field: 2
				doc = SimpleNamespace(
					company="Company",
					multi_currency=0,
					voucher_type="Journal Entry",
					due_date=None,
					remark=None,
					finance_book=None,
					get=lambda field: [row],
					get_gl_dict=lambda args, item: frappe._dict(args),
				)
				with (
					patch("erpnext.get_company_currency", return_value="USD"),
					patch(
						"erpnext.accounts.doctype.journal_entry.journal_entry.get_advance_payment_doctypes",
						return_value=[],
					),
					patch.object(frappe, "get_cached_value", return_value="Bank"),
				):
					entry = JournalEntry.build_gl_map(doc)[0]
				self.assertEqual((entry.department, entry.territory), (department, territory))
				self.assertEqual(entry.debit, 10)

	def test_gl_merge_keeps_each_standard_dimension_separate(self):
		base = frappe._dict(account="Account", company="Company", debit=10, credit=0)
		entries = [
			frappe._dict(base, department=department, territory=territory, sales_person=sales_person)
			for department, territory, sales_person in (
				(None, None, None),
				(None, None, None),
				("Operations", None, None),
				("Operations", "East", "Alice"),
				("Operations", "East", "Bob"),
				("Operations", "West", "Alice"),
			)
		]
		with (
			patch.object(general_ledger, "get_accounting_dimensions", return_value=[]),
			patch("erpnext.get_company_currency", return_value="USD"),
		):
			merged = general_ledger.merge_similar_entries(entries, precision=2)
		self.assertEqual(len(merged), 5)
		self.assertEqual(merged[0].debit, 20)

	def test_gl_process_clears_balance_sheet_dimensions_before_allocation_and_merge(self):
		self.enable_profit_and_loss_dimensions()
		base = frappe._dict(
			voucher_type="Payment Entry",
			company="CD",
			debit=10,
			credit=0,
			project="Project A",
			territory="East",
			sales_person="Alice",
			branch="HQ",
			finance_book="Book A",
		)
		entries = [
			frappe._dict(base, account=account, cost_center=center, department=center)
			for account in ("Payable", "Expense")
			for center in ("Main", "Branch")
		]
		report_types = {"Payable": "Balance Sheet", "Expense": "Profit and Loss"}

		def check_allocation(rows, precision, from_repost):
			self.assertEqual([row.cost_center for row in rows], [None, None, "Main", "Branch"])
			return rows

		with (
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field: report_types[name]),
			patch.object(
				general_ledger, "get_accounting_dimensions", return_value=["branch", "finance_book"]
			),
			patch(
				"erpnext.accounts.doctype.accounting_dimension.accounting_dimension.get_accounting_dimensions",
				return_value=["branch", "finance_book"],
			),
			patch.object(
				general_ledger, "distribute_gl_based_on_cost_center_allocation", side_effect=check_allocation
			),
			patch("erpnext.get_company_currency", return_value="THB"),
		):
			payable, main, branch = general_ledger.process_gl_map(entries, precision=2)

		self.assertEqual((payable.debit, payable.finance_book), (20, "Book A"))
		for field in ("cost_center", "project", "department", "territory", "sales_person", "branch"):
			self.assertIsNone(payable.get(field))
			self.assertTrue(main.get(field))
			self.assertTrue(branch.get(field))

	def test_balance_sheet_dimension_checks_yield_to_policy_but_profit_and_loss_checks_still_apply(self):
		self.enable_profit_and_loss_dimensions()
		mandatory = frappe._dict(
			company="CD", fieldname="branch", label="Branch", mandatory_for_pl=True, mandatory_for_bs=True
		)
		balance_sheet = frappe._dict(account="Payable", company="CD")
		profit_and_loss = frappe._dict(account="Expense", company="CD")
		report_types = {"Payable": "Balance Sheet", "Expense": "Profit and Loss"}
		account_rules = {
			("branch", entry.account): {"is_mandatory": True} for entry in (balance_sheet, profit_and_loss)
		}

		def raise_validation_error(message, exc=frappe.ValidationError):
			raise exc(message)

		with (
			patch.object(frappe, "get_cached_value", side_effect=lambda dt, name, field: report_types[name]),
			patch.object(gl_entry, "get_checks_for_pl_and_bs_accounts", return_value=[mandatory]),
			patch.object(gl_entry, "_", side_effect=lambda value: value),
			patch.object(general_ledger, "_", side_effect=lambda value: value),
			patch.object(frappe, "throw", side_effect=raise_validation_error),
		):
			gl_entry.GLEntry.validate_dimensions_for_pl_and_bs(balance_sheet)
			general_ledger.validate_allowed_dimensions(balance_sheet, account_rules)
			with self.assertRaises(frappe.ValidationError):
				gl_entry.GLEntry.validate_dimensions_for_pl_and_bs(profit_and_loss)
			with self.assertRaises(MandatoryAccountDimensionError):
				general_ledger.validate_allowed_dimensions(profit_and_loss, account_rules)

	def test_company_that_uses_profit_and_loss_dimensions_skips_automatic_offsetting(self):
		self.enable_profit_and_loss_dimensions()
		with patch.object(
			general_ledger, "get_accounting_dimensions_for_offsetting_entry", return_value=[]
		) as get:
			general_ledger.make_acc_dimensions_offsetting_entry([frappe._dict(company="CD")])
			get.assert_not_called()
			general_ledger.make_acc_dimensions_offsetting_entry([frappe._dict(company="OTHER")])
			get.assert_called_once()

	def test_reversing_advance_preserves_posted_amount_and_dimensions(self):
		request = frappe._dict(
			voucher_type="Payment Entry", voucher_no="PAY-1", account="Receivable", voucher_detail_no="REF-A"
		)
		original = frappe._dict(request, name="GL-1", department="Service", debit=100)
		other = frappe._dict(request, name="GL-2", voucher_detail_no="REF-B", debit=200)
		with patch.object(general_ledger, "_get_original_gl_entries", return_value=[original, other]):
			self.assertEqual(general_ledger._get_posted_entries_for_reversal([request], True), [original])

	def test_deferred_reversal_matches_a_string_date_to_the_posted_date(self):
		request = frappe._dict(
			voucher_type="Sales Invoice",
			voucher_no="INV-1",
			voucher_detail_no="ROW-1",
			against_voucher_type="Process Deferred Accounting",
			against_voucher="DEFER-1",
			posting_date="2026-11-01",
		)
		original = frappe._dict(request, name="GL-1", posting_date=date(2026, 11, 1))
		other = frappe._dict(request, name="GL-2", posting_date=date(2026, 11, 2))
		with patch.object(general_ledger, "_get_original_gl_entries", return_value=[other, original]):
			self.assertEqual(general_ledger._get_posted_entries_for_reversal([request], False), [original])

	def test_reversal_checks_all_posted_periods_and_the_earliest_mutable_reversal_date(self):
		self.enable_profit_and_loss_dimensions()
		payment = frappe._dict(company="CD", voucher_type="Payment Entry", posting_date=date(2026, 11, 15))
		advance = frappe._dict(payment, posting_date=date(2026, 10, 31))
		with (
			patch.object(general_ledger, "validate_accounting_period") as period,
			patch.object(general_ledger, "check_freezing_date") as freeze,
			patch.object(general_ledger, "validate_against_pcv") as closing,
		):
			general_ledger._validate_reversal_dates([payment, advance], None, False, False)
			self.assertEqual(period.call_args_list, [call([payment]), call([advance])])
			freeze.assert_called_once_with(advance.posting_date, "CD", False)
			closing.assert_called_once_with(False, advance.posting_date, "CD")

			period.side_effect = [None, general_ledger.ClosedAccountingPeriod]
			with self.assertRaises(general_ledger.ClosedAccountingPeriod):
				general_ledger._validate_reversal_dates([payment, advance], None, False, False)

	def test_payment_entry_cancellation_reverses_posted_voucher_once(self):
		self.enable_profit_and_loss_dimensions()
		doc = SimpleNamespace(company="CD", doctype="Payment Entry", name="PAY-1", build_gl_map=Mock())
		with (
			patch.object(payment_entry, "make_reverse_gl_entries") as reverse,
			patch.object(payment_entry, "cancel_exchange_gain_loss_journal") as cancel_fx,
		):
			payment_entry.PaymentEntry.make_gl_entries(doc, cancel=1)
		reverse.assert_called_once_with(voucher_type=doc.doctype, voucher_no=doc.name, adv_adj=0)
		cancel_fx.assert_called_once()
		doc.build_gl_map.assert_not_called()

	def test_payment_reference_lookup_does_not_filter_unattributed_ledger_rows(self):
		self.enable_profit_and_loss_dimensions()
		args = frappe._dict(
			company="CD",
			party_type="Customer",
			party="Customer A",
			party_account="Receivable",
			cost_center="Main",
			branch="HQ",
		)
		invoice = frappe._dict(voucher_type="Sales Invoice", voucher_no="INV-1")
		with (
			patch.object(frappe, "has_permission"),
			patch.object(
				frappe,
				"get_cached_value",
				side_effect=lambda dt, name, field: "Balance Sheet" if dt == "Account" else "THB",
			),
			patch.object(frappe, "db", SimpleNamespace(escape=repr)),
			patch.object(payment_entry, "qb", MagicMock()),
			patch.object(payment_entry, "get_account_currency", return_value="THB"),
			patch.object(payment_entry, "get_dimensions") as get_dimensions,
			patch.object(payment_entry, "get_outstanding_invoices", return_value=[invoice]) as outstanding,
			patch.object(payment_entry, "get_negative_outstanding_invoices", return_value=[]) as negative,
			patch.object(
				payment_entry, "split_refdocs_based_on_payment_terms", side_effect=lambda rows, company: rows
			),
			patch.object(payment_entry, "check_ledger_voucher_permissions"),
		):
			self.assertEqual(payment_entry.get_outstanding_reference_documents(args), [invoice])

		get_dimensions.assert_not_called()
		self.assertEqual(outstanding.call_args.kwargs["accounting_dimensions"], [])
		self.assertEqual(negative.call_args.kwargs["condition"], " and company = 'CD'")

	def test_gl_dimensions_reach_payment_ledger_on_submit_and_cancel(self):
		query = MagicMock()
		query.select.return_value = query
		query.where.return_value = query
		query.run.return_value = [frappe._dict(name="Receivable", account_type="Receivable")]
		for department, territory, sales_person in ((None, None, None), ("Operations", "East", "Alice")):
			for cancel in (0, 1):
				with self.subTest(department=department, territory=territory, cancel=cancel):
					gle = frappe._dict(
						company="Company",
						account="Receivable",
						debit=10,
						credit=0,
						debit_in_account_currency=10,
						credit_in_account_currency=0,
						department=department,
						territory=territory,
						sales_person=sales_person,
					)
					with (
						patch.object(utils, "qb", MagicMock()) as qb,
						patch.object(utils, "get_dimensions", return_value=([], {})),
					):
						qb.from_.return_value = query
						entry = utils.get_payment_ledger_entries([gle], cancel=cancel)[0]
					self.assertEqual((entry.department, entry.territory), (department, territory))
					self.assertEqual(entry.sales_person, sales_person)
					self.assertEqual(entry.amount, -10 if cancel else 10)

	def test_closing_balances_keep_standard_dimension_keys_and_values(self):
		entries = [
			frappe._dict(
				account="Account",
				company="Company",
				debit=10,
				credit=0,
				debit_in_account_currency=10,
				credit_in_account_currency=0,
				department=department,
				territory=territory,
				sales_person=sales_person,
			)
			for department, territory, sales_person in (
				(None, None, None),
				("Operations", None, None),
				("Operations", "East", "Alice"),
				("Operations", "East", "Bob"),
			)
		]
		merged = aggregate_with_last_account_closing_balance(entries, [])
		self.assertEqual(len(merged), 4)
		for entry in entries:
			key, dimensions = generate_key(entry, [])
			self.assertEqual(dimensions["department"], entry.department or "")
			self.assertEqual(dimensions["territory"], entry.territory or "")
			self.assertEqual(dimensions["sales_person"], entry.sales_person or "")
			self.assertEqual(merged[key]["dimensions"], dimensions)
		doc = SimpleNamespace()
		with patch(
			"erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher.get_accounting_dimensions",
			return_value=[],
		):
			PeriodClosingVoucher.get_accounting_dimension_fields(doc)
		self.assertIn("department", doc.accounting_dimension_fields)
		self.assertIn("territory", doc.accounting_dimension_fields)
		self.assertIn("sales_person", doc.accounting_dimension_fields)
