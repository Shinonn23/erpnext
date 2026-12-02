from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.borrowing import stock_issue
from erpnext.borrowing.doctype.borrowing import borrowing_core as core


class ItemsDoc(frappe._dict):
	@property
	def items(self):
		return self["items"]

	def is_new(self):
		return False


class TestBorrowingStockIssue(TestCase):
	def setUp(self):
		self.item = frappe._dict(name="BI", item_code="KIT", material_request_item="MRI")
		self.loan = ItemsDoc(
			name="BOR", loan_type="Stock", material_request="MR", items=[self.item],
			pick_list="PICK", customer_loan_warehouse="EMP-LOAN",
			validate_responsible_borrowing_warehouse=Mock(),
		)
		self.pick = frappe._dict(
			docstatus=1, borrowing="BOR",
			locations=[frappe._dict(
				name="PI", borrowing_item="BI", item_code="KIT", warehouse="MAIN",
				storage_location="SHELF", batch_no="LOT", picked_qty=6,
			)],
		)
		self.request = frappe._dict(name="MR", docstatus=1, workflow_state="Submitted")
		self.row = frappe._dict(
			pick_list_item="PI", borrowing_item="BI", item_code="KIT", qty=6, batch_no="LOT",
			s_warehouse="MAIN", storage_location="SHELF", t_warehouse="EMP-LOAN",
			material_request="MR", material_request_item="MRI",
		)

	def validate(self):
		entry = ItemsDoc(pick_list="PICK", items=[self.row])
		with (
			patch.object(frappe, "get_doc", side_effect=lambda dt, name: self.pick if dt == "Pick List" else self.request),
			patch.object(stock_issue, "uses_stock_issue", return_value=True),
			patch.object(core, "validate_loan_stock_entry_unit"),
			patch.object(frappe, "throw", side_effect=lambda message, *args: raise_validation(message)),
		):
			stock_issue.validate_issue(entry, self.loan)

	def test_draft_preserves_approved_request_and_exact_pick(self):
		self.validate()
		for key, value in {"qty": 7, "batch_no": "OTHER", "storage_location": "QA", "t_warehouse": "OTHER-EMP"}.items():
			previous = self.row[key]
			self.row[key] = value
			with self.subTest(key=key), self.assertRaises(frappe.ValidationError):
				self.validate()
			self.row[key] = previous

	def test_an_unapproved_request_cannot_prepare_a_transfer(self):
		self.request.workflow_state = "Rejected"
		with self.assertRaises(frappe.ValidationError):
			self.validate()

	def test_missing_receipt_guard_fails_closed(self):
		entry = frappe._dict(
			doctype="Stock Entry", is_borrowing_transaction=1, purpose="Material Transfer",
			borrowing_source_doctype="Borrowing", borrowing="BOR",
		)
		with (
			patch.object(frappe, "get_doc", return_value=self.loan),
			patch.object(frappe, "get_hooks", return_value=[]),
			patch.object(frappe, "throw", side_effect=frappe.PermissionError),
			self.assertRaises(frappe.PermissionError),
		):
			stock_issue.require_receipt(entry)

	def test_return_uses_the_original_transfer_row_and_its_remaining_quantity(self):
		self.loan.stock_entry = "ISSUE"
		self.item.source_warehouse = "MAIN"
		issue = ItemsDoc(
			name="ISSUE", doctype="Stock Entry", purpose="Material Transfer", docstatus=1,
			borrowing="BOR", borrowing_source_doctype="Borrowing", is_borrowing_transaction=1,
			items=[frappe._dict(name="ISSUE-ROW", borrowing_item="BI", s_warehouse="MAIN",
				item_code="KIT", transfer_qty=6, material_request_item="MRI", stock_uom="Unit")],
		)
		return_note = ItemsDoc(
			doctype="Delivery Note", name="RETURN", docstatus=0, is_return=1,
			borrowing_return_issue="ISSUE",
			items=[frappe._dict(
				borrowing_item="BI", borrowing_issue_detail="ISSUE-ROW", item_code="KIT",
				qty=-1, stock_qty=-3, uom="Box", conversion_factor=3,
				warehouse="MAIN", target_warehouse="EMP-LOAN",
			)],
		)
		query = Mock(return_value=[("ISSUE-ROW", 3)])
		with (
			patch.object(frappe, "get_doc", return_value=issue),
			patch.object(frappe, "db", frappe._dict(sql=query, get_value=Mock(return_value="Box"))),
			patch.object(frappe, "throw", side_effect=lambda message, *args, **kw: raise_validation(message)),
			patch.object(core, "lock_borrowing"),
			patch.object(core, "loan_item_available_to_receive", return_value=6),
			patch.object(core, "conversion_factors", return_value={"BI": 3}),
			patch.object(core, "borrowing_return_row_requires_inspection", return_value=False),
			patch.object(core, "require_quarantine_warehouse"),
			patch.object(core, "validate_tracked_rows"),
		):
			core.validate_borrowing_return_delivery_note(return_note, self.loan, "Borrowing", self.loan.name)
			return_note.items[0].uom = "Unit"
			with self.assertRaisesRegex(frappe.ValidationError, "unit and conversion factor"):
				core.validate_borrowing_return_delivery_note(return_note, self.loan, "Borrowing", self.loan.name)
			return_note.items[0].uom = "Box"
			query.return_value = [("ISSUE-ROW", 4)]
			with self.assertRaisesRegex(frappe.ValidationError, "original Stock Entry row"):
				core.validate_borrowing_return_delivery_note(return_note, self.loan, "Borrowing", self.loan.name)


def raise_validation(message):
	raise frappe.ValidationError(message)
