# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.query_builder.builder import MariaDB

from erpnext.accounts.report import dimension_filters


class TestReportDimensionFilters(TestCase):
	def test_posting_filters_keep_legacy_sales_filters_separate(self):
		filters = {
			"territory": "Customer territory",
			"posting_territory": '["East", "East", "West"]',
			"sales_person": "Commission recipient",
			"posting_sales_person": "Posting salesperson",
		}
		with patch.object(frappe, "get_cached_value", return_value=False):
			selected = dimension_filters.get_dimension_filters(
				filters, aliases=dimension_filters.POSTING_DIMENSION_ALIASES
			)
		self.assertEqual(selected, {"territory": ["East", "West"], "sales_person": ["Posting salesperson"]})

	def test_source_field_subset_and_empty_filters(self):
		with patch.object(frappe, "get_cached_value", return_value=False):
			selected = dimension_filters.get_dimension_filters(
				{"department": [], "cost_center": "", "territory": ["East"], "sales_person": "Alice"},
				fields=dimension_filters.ASSET_DIMENSIONS,
			)
		self.assertEqual(selected, {"territory": ["East"]})

	def test_query_matches_each_selected_dimension(self):
		ledger = MariaDB.DocType("GL Entry")
		query = MariaDB.from_(ledger).select(ledger.name)
		with patch.object(frappe, "get_cached_value", return_value=False):
			filtered = dimension_filters.apply_dimension_filters(
				query, ledger, {"department": "Operations", "territory": ["East", "West"]}
			)
		with patch.object(frappe.local, "flags", {}, create=True):
			sql, params = filtered.walk()
		self.assertIn("`department` IN", sql)
		self.assertIn(" AND `territory` IN", sql)
		self.assertEqual(list(params.values()), ["Operations", "East", "West"])
