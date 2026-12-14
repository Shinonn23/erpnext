"""Department policy tests requiring no Frappe site or database."""

import unittest
from unittest.mock import MagicMock, patch

import frappe

from erpnext.assets import asset_departments as policy
from erpnext.assets.doctype.asset import depreciation


class TestAssetDepartmentsOffline(unittest.TestCase):
	def setUp(self):
		self.asset = frappe._dict(
			name="A-1",
			company="C",
			department="Latest",
			initial_department="Initial",
			department_from_date="2026-01-01",
			custodian="EMP",
			calculate_depreciation=1,
			docstatus=1,
		)

	def movement(self, date, source, target):
		return frappe._dict(transaction_date=date, source_department=source, target_department=target)

	def test_date_effective_and_explicit_clear(self):
		moves = [
			self.movement("2026-02-01 15:00:00", "Initial", "Second"),
			self.movement("2026-03-01", "Second", ""),
		]
		with patch.object(policy, "get_department_movements", return_value=moves):
			self.assertIsNone(policy.get_asset_department(self.asset, "2025-12-31"))
			self.assertEqual(policy.get_asset_department(self.asset, "2026-01-31"), "Initial")
			self.assertEqual(policy.get_asset_department(self.asset, "2026-02-01"), "Second")
			self.assertIsNone(policy.get_asset_department(self.asset, "2026-03-01"))

	def test_legacy_uses_earliest_source_including_empty(self):
		self.asset.department_from_date = None
		with patch.object(
			policy, "get_department_movements", return_value=[self.movement("2026-02-01", "Old", "New")]
		):
			self.assertEqual(policy.get_asset_department(self.asset, "2026-01-01"), "Old")
		with patch.object(
			policy, "get_department_movements", return_value=[self.movement("2026-02-01", "", "New")]
		):
			self.assertIsNone(policy.get_asset_department(self.asset, "2026-01-01"))
		with patch.object(policy, "get_department_movements", return_value=[]):
			self.assertEqual(policy.get_asset_department(self.asset, "2026-01-01"), "Latest")

	def test_movement_query_excludes_cancelled_and_orders_native_ties(self):
		with patch.object(policy.frappe, "db", MagicMock()) as db:
			policy.get_department_movements(self.asset)
			query, params = db.sql.call_args.args
			self.assertIn("am.docstatus=1", query)
			self.assertIn("am.purpose='Reassignment'", query)
			self.assertIn("am.transaction_date, am.modified, am.name, ami.idx", query)
			self.assertEqual(params, ("A-1", "C"))

	def test_invalid_department_variants(self):
		with patch.object(policy.frappe, "db", MagicMock()) as db:
			for result in (
				None,
				frappe._dict(company="Other"),
				frappe._dict(company="C", is_group=1),
				frappe._dict(company="C", disabled=1),
			):
				db.get_value.return_value = result
				self.assertTrue(policy.department_error("D", "C"))
			db.get_value.return_value = frappe._dict(company="C", disabled=0, is_group=0)
			self.assertIsNone(policy.department_error("D", "C"))
			self.assertTrue(policy.department_error(None, "C"))

	def test_hr_difference_warns_without_changing_assignment(self):
		with (
			patch.object(policy, "get_asset_department", return_value="Assigned"),
			patch.object(policy, "depreciation_treatment_error", return_value=None),
			patch.object(policy, "department_error", return_value=None),
			patch.object(policy.frappe, "db", MagicMock()) as db,
		):
			db.get_value.return_value = "HR"
			review = policy.get_department_review(self.asset, "2026-02-01")
			self.assertEqual(review["department"], "Assigned")
			self.assertEqual(review["status"], "Department Changed")

	def test_pending_accounting_and_missing_department_have_distinct_holds(self):
		context = dict(
			movements=[],
			employee_department="New",
			department_errors={None: "Missing", "Initial": None},
			treatment_error="Review accounting",
		)
		review = policy.get_department_review(self.asset, "2026-01-01", context)
		self.assertEqual((review["status"], review["reason"]), ("Pending Review", "Review accounting"))
		self.assertNotIn(review["status"], policy.POSTABLE_STATUSES)
		context["treatment_error"] = None
		review = policy.get_department_review(self.asset, "2025-12-31", context)
		self.assertEqual((review["status"], review["reason"]), ("Missing Department", "Missing"))
		self.assertNotIn(review["status"], policy.POSTABLE_STATUSES)

	def test_treatment_guard_includes_native_legacy_conversions(self):
		module = "erpnext.assets.doctype.stock_to_asset_conversion.stock_to_asset_conversion.is_expensed_conversion_asset"
		with patch(module, return_value=True):
			self.assertTrue(policy.depreciation_treatment_error(self.asset))
		with patch(module, return_value=False):
			for treatment in ("Expensed", "Pending Review"):
				self.asset.register_treatment = treatment
				self.assertTrue(policy.depreciation_treatment_error(self.asset))
			for treatment in ("", "Capitalized"):
				self.asset.register_treatment = treatment
				self.assertIsNone(policy.depreciation_treatment_error(self.asset))

	def test_disabled_cancellation_and_reversal_hooks_do_nothing(self):
		with (
			patch.object(policy, "policy_enabled", return_value=False),
			patch.object(policy.frappe, "db", MagicMock()) as db,
		):
			policy.validate_depreciation_journal(frappe._dict(voucher_type="Depreciation Entry"))
			db.sql.assert_not_called()
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			patch.object(policy.frappe, "db", MagicMock()) as db,
		):
			for values in (dict(docstatus=2), dict(_action="cancel"), dict(reversal_of="JE-1")):
				policy.validate_depreciation_journal(
					frappe._dict(voucher_type="Depreciation Entry", **values)
				)
			db.sql.assert_not_called()

	def test_expense_only_stamp_and_asset_lock(self):
		rows = [
			frappe._dict(reference_type="Asset", reference_name="A-1", account="Expense", department="Old"),
			frappe._dict(
				reference_type="Asset", reference_name="A-1", account="Accumulated", department="BS"
			),
		]
		doc = frappe._dict(
			name="JE",
			docstatus=0,
			company="C",
			voucher_type="Depreciation Entry",
			posting_date="2026-02-01",
			accounts=rows,
		)
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			# A previous reverse entry in this request cannot exempt a new charge.
			patch.object(policy.frappe, "flags", frappe._dict(is_reverse_depr_entry=True)),
			patch.object(policy.frappe, "db", MagicMock()) as db,
			patch.object(policy.frappe, "get_doc", return_value=self.asset),
			patch.object(
				policy, "get_department_review", return_value=dict(status="Ready", department="Assigned")
			),
			patch.object(policy, "existing_depreciation_journal", return_value=None),
			patch.object(
				policy.frappe,
				"get_cached_value",
				side_effect=lambda dt, account, field: "Expense" if account == "Expense" else "Asset",
			),
		):
			policy.validate_depreciation_journal(doc)
			self.assertIn("for update", db.sql.call_args.args[0])
			self.assertEqual(rows[0].department, "Assigned")
			self.assertEqual(rows[1].department, "BS")

	def test_policy_dispatch_leaves_native_path_opt_in(self):
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			patch.object(
				depreciation, "_make_department_depreciation_entries", return_value="policy"
			) as posting,
		):
			self.assertEqual(depreciation._make_depreciation_entry("ADS", "2026-01-01", 0, 3), "policy")
			posting.assert_called_once_with("ADS", "2026-01-01", 0, 3, None)

	def test_transfer_rejects_backdating_before_baseline(self):
		doc = frappe._dict(
			docstatus=0,
			purpose="Reassignment",
			transaction_date="2025-12-31",
			company="C",
			assets=[frappe._dict(asset="A", change_department=1, target_department="D")],
		)
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			patch.object(policy.frappe, "db", MagicMock()) as db,
			patch.object(policy.frappe, "throw", side_effect=ValueError("baseline")),
		):
			db.get_value.return_value = "2026-01-01"
			with self.assertRaisesRegex(ValueError, "baseline"):
				policy.validate_department_transfer(doc)

	def test_transfer_allows_explicit_department_clear(self):
		doc = frappe._dict(
			docstatus=0,
			purpose="Reassignment",
			transaction_date="2026-02-01",
			company="C",
			assets=[frappe._dict(asset="A", change_department=1, target_department=None)],
		)
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			patch.object(policy.frappe, "db", MagicMock()) as db,
			patch.object(policy, "department_error") as validate,
		):
			db.get_value.return_value = "2026-01-01"
			policy.validate_department_transfer(doc)
			validate.assert_not_called()


class TestScheduledDepartmentPostingOffline(unittest.TestCase):
	def test_retry_skips_posted_gap_and_missing_but_posts_valid_row(self):
		rows = [
			frappe._dict(name="r1", schedule_date="2026-01-01", journal_entry="JE-old"),
			frappe._dict(name="r2", schedule_date="2026-02-01", journal_entry=None),
			frappe._dict(name="r3", schedule_date="2026-03-01", journal_entry=None),
			frappe._dict(name="r4", schedule_date="2026-12-31", journal_entry=None),
		]
		schedule = MagicMock(name="ADS")
		schedule.docstatus, schedule.status, schedule.finance_book, schedule.asset = 1, "Active", None, "A"
		schedule.depreciation_schedule, schedule.flags = rows, frappe._dict()
		asset = frappe._dict(
			name="A",
			company="C",
			asset_category="Cat",
			docstatus=1,
			calculate_depreciation=1,
			set_status=MagicMock(),
			db_set=MagicMock(),
		)
		posted = []

		def post(*args, department):
			self.assertEqual(department, "Assigned")
			posted.append(args[3].name)
			args[3].journal_entry = "JE-new"

		with (
			patch.object(depreciation.frappe, "db", MagicMock()) as db,
			patch.object(depreciation.frappe, "has_permission"),
			patch.object(depreciation.frappe, "msgprint"),
			patch.object(depreciation.frappe, "clear_document_cache"),
			patch.object(
				depreciation.frappe,
				"get_doc",
				side_effect=lambda dt, name, **kwargs: (
					schedule if dt == "Asset Depreciation Schedule" else asset
				),
			),
			patch.object(depreciation, "get_credit_debit_accounts_for_asset", return_value=("Cr", "Dr")),
			patch.object(
				depreciation, "get_depreciation_cost_center_and_series", return_value=("CC", "Series")
			),
			patch.object(depreciation, "get_checks_for_pl_and_bs_accounts", return_value=[]),
			patch.object(policy, "existing_depreciation_journal", return_value=None),
			patch.object(
				policy,
				"get_department_review",
				side_effect=lambda a, date, context=None: dict(
					status="Missing Department" if date == "2026-02-01" else "Ready", department="Assigned"
				),
			),
			patch.object(depreciation, "_make_journal_entry_for_depreciation", side_effect=post),
		):
			db.get_value.return_value = "A"
			result = depreciation._make_department_depreciation_entries("ADS", "2026-12-01", 0, 4, [])
			self.assertEqual(posted, ["r3"])
			self.assertIs(result, schedule)
			asset.db_set.assert_called_once_with("depr_entry_posting_status", "Failed")
			self.assertEqual(schedule.flags.depreciation_review[0]["schedule_row"], "r2")
			self.assertIn("tabAsset`", db.sql.call_args_list[0].args[0])
			self.assertIn("tabAsset Depreciation Schedule`", db.sql.call_args_list[1].args[0])

	def test_disposal_refuses_unposted_due_depreciation(self):
		asset = frappe._dict(name="A", finance_books=[frappe._dict(finance_book=None)])
		schedule = frappe._dict(
			depreciation_schedule=[frappe._dict(schedule_date="2026-02-01", journal_entry=None)]
		)
		with (
			patch.object(policy, "policy_enabled", return_value=True),
			patch.object(
				depreciation, "get_asset_depr_schedule_name", return_value=[frappe._dict(name="ADS")]
			),
			patch.object(depreciation, "_make_depreciation_entry", return_value=schedule),
			patch.object(depreciation.frappe, "throw", side_effect=ValueError("resolve depreciation")),
		):
			with self.assertRaisesRegex(ValueError, "resolve depreciation"):
				depreciation.make_depreciation_entry_on_disposal(asset, "2026-03-01")


class TestDepreciationCharge(unittest.TestCase):
	def setUp(self):
		from erpnext.assets.doctype.asset_depreciation_schedule import asset_depreciation_schedule

		self.asset = frappe._dict(name="A", company="C", asset_category="Equipment", calculate_depreciation=1)
		self.je = frappe._dict(posting_date="2026-02-28", finance_book="Default")
		self.rows = [
			frappe._dict(account="Expense", debit=100, precision=lambda f: 2),
			frappe._dict(account="Accumulated", credit=100),
		]
		self.due = frappe._dict(schedule_date="2026-02-28", depreciation_amount=100)
		self.enterContext(patch.object(frappe, "get_system_settings", return_value="Commercial Rounding"))
		self.enterContext(patch.object(frappe, "throw", side_effect=frappe.ValidationError))
		self.enterContext(
			patch.object(
				depreciation, "get_credit_debit_accounts_for_asset", return_value=("Accumulated", "Expense")
			)
		)
		self.schedule = self.enterContext(
			patch.object(asset_depreciation_schedule, "get_depr_schedule", return_value=[self.due])
		)

	def test_amount_and_posting_date_must_match_one_unposted_schedule_row(self):
		policy._validate_charge(self.asset, self.je, self.rows)
		self.schedule.assert_called_once_with("A", "Active", "Default")
		for changes in (
			{"schedule_date": "2026-02-27"},
			{"depreciation_amount": 105},
			{"journal_entry": "Posted"},
		):
			with (
				self.subTest(change=changes),
				patch.dict(self.due, changes),
				self.assertRaises(frappe.ValidationError),
			):
				policy._validate_charge(self.asset, self.je, self.rows)
		self.schedule.return_value = [self.due, self.due]
		with self.assertRaises(frappe.ValidationError):
			policy._validate_charge(self.asset, self.je, self.rows)

	def test_manual_amount_limited_to_remaining_value(self):
		self.asset.calculate_depreciation = 0
		self.asset.value_after_depreciation = 100
		policy._validate_charge(self.asset, self.je, self.rows)
		self.asset.value_after_depreciation = 99
		with self.assertRaises(frappe.ValidationError):
			policy._validate_charge(self.asset, self.je, self.rows)
		self.schedule.assert_not_called()

	def test_unbalanced_or_unconfigured_accounts_refused(self):
		for changes in ({"credit": 90}, {"account": "Cash"}):
			with (
				self.subTest(change=changes),
				patch.dict(self.rows[1], changes),
				self.assertRaises(frappe.ValidationError),
			):
				policy._validate_charge(self.asset, self.je, self.rows)

	def test_duplicate_checks_cover_pending_and_exclude_reversed_originals(self):
		with patch.object(frappe, "db", MagicMock()) as db:
			db.sql.return_value = [frappe._dict(name="draft", docstatus=0)]
			entry = policy.existing_depreciation_journal("A", "2026-02-28", "Book", "Self", for_update=True)
			self.assertEqual(entry.name, "draft")
			sql, args = db.sql.call_args.args
			self.assertEqual(args, ("A", "2026-02-28", "Book", "Self"))
			for condition in ("je.docstatus<2", "rev.reversal_of=je.name", "rev.docstatus=1", "for update"):
				self.assertIn(condition, sql)


if __name__ == "__main__":
	unittest.main()
