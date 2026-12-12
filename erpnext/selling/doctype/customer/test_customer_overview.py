from unittest import TestCase
from unittest.mock import patch

import frappe
from frappe.utils import getdate

from erpnext.buying.doctype.supplier import supplier_overview
from erpnext.selling.doctype.customer import customer_overview


class TestPartyOverview(TestCase):
	def test_company_restrictions_apply_to_each_endpoint(self):
		for module, party_type in ((customer_overview, "customer"), (supplier_overview, "supplier")):
			balance = "receivables" if party_type == "customer" else "payables"
			with (
				self.subTest(party_type=party_type),
				patch.object(frappe, "has_permission", return_value=True),
				patch.object(
					frappe.permissions,
					"get_user_permissions",
					return_value={"Company": [{"doc": "Allowed Company"}]},
				),
			):
				for endpoint in ("overview", "transactions", balance):
					method = getattr(module, f"get_{party_type}_{endpoint}")
					with self.assertRaises(frappe.PermissionError):
						method("Party", "Other Company")

	def test_party_read_permission_is_required_to_list_companies(self):
		with patch.object(frappe, "has_permission", return_value=False):
			with self.assertRaises(frappe.PermissionError):
				customer_overview.get_customer_companies("Customer")
			with self.assertRaises(frappe.PermissionError):
				supplier_overview.get_supplier_companies("Supplier")

	def test_last_twelve_months_start_at_calendar_month_boundary(self):
		start, end = customer_overview.resolve_period("Last 12 Months", "Company", getdate("2026-09-30"))
		self.assertEqual(start, getdate("2025-10-01"))
		self.assertEqual(end, getdate("2026-09-30"))

	def test_restricted_purchase_invoice_read_hides_billed_quantities(self):
		with (
			patch.object(supplier_overview, "_unrestricted_read", return_value=False),
			patch.object(supplier_overview, "get_invoiced_qty_against_po_items") as get_invoiced,
		):
			self.assertIsNone(supplier_overview.invoiced_quantities(["Purchase Order Line"]))
			get_invoiced.assert_not_called()
