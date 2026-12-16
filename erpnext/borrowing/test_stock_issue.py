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
		self.enterContext(patch.object(stock_issue, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(core, "_", side_effect=lambda text: text))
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


class UnsavedDoc(ItemsDoc):
	def is_new(self):
		return True

	def append(self, field, values):
		self[field].append(frappe._dict(values))

	def set(self, field, value):
		self[field] = value

	def as_dict(self):
		return dict(self)


class TestUnsavedBorrowingStockIssue(TestCase):
	def setUp(self):
		self.item = frappe._dict(name="BI", item_code="KIT", material_request_item="MRI", qty=6)
		self.loan = ItemsDoc(
			doctype="Borrowing", name="BOR", docstatus=1, company="CD", loan_type="Stock",
			material_request="MR", items=[self.item], pick_list="PICK", customer_loan_warehouse="EMP-LOAN",
			check_permission=Mock(), validate_responsible_borrowing_warehouse=Mock(), db_set=Mock(),
			update_status=Mock(), reload=Mock(),
		)
		self.pick = frappe._dict(
			doctype="Pick List", name="PICK", docstatus=1, borrowing="BOR", company="CD", purpose="Delivery",
			material_request="MR", customer="INTERNAL", check_permission=Mock(),
			locations=[frappe._dict(
				name="PI", idx=1, borrowing_item="BI", item_code="KIT", warehouse="MAIN",
				storage_location="SHELF", batch_no="LOT", picked_qty=6, qty=6, stock_qty=6,
				uom="Unit", stock_uom="Unit", conversion_factor=1, material_request="MR", material_request_item="MRI",
			)],
		)
		self.request = frappe._dict(
			name="MR", docstatus=1, workflow_state="Submitted", company="CD", check_permission=Mock()
		)
		self.entry = UnsavedDoc(
			doctype="Stock Entry", name="NEW-ISSUE", company="CD", purpose="Material Transfer",
			items=[], flags=frappe._dict(), insert=Mock(), save=Mock(),
		)
		self.active = None
		self.warehouse = frappe._dict(company="CD", is_group=0, disabled=0)
		self.request_item = frappe._dict(
			parent="MR", item_code="KIT", uom="Unit", stock_uom="Unit", conversion_factor=1
		)
		self.db = frappe._dict(get_value=Mock(side_effect=self.value), exists=Mock(return_value=False),
			set_value=Mock(), sql=Mock(), commit=Mock())
		self.enterContext(patch.object(frappe, "db", self.db))
		self.enterContext(patch.object(frappe, "get_doc", side_effect=self.get_doc))
		self.enterContext(patch.object(frappe, "get_cached_value", return_value="Unit"))
		self.permission = self.enterContext(patch.object(frappe, "has_permission"))
		self.actor = self.enterContext(patch.object(stock_issue, "actor_allowed", return_value=True))
		self.enterContext(patch.object(stock_issue, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(core, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(frappe, "throw", side_effect=self.throw))
		self.enterContext(patch.object(core, "new_stock_entry", return_value=self.entry))
		self.enterContext(patch("erpnext.stock.doctype.storage_location.storage_location.get_default_storage_location",
			return_value="EMP-BIN"))

	def throw(self, message, exc=frappe.ValidationError, **kwargs):
		raise exc(message)

	def get_doc(self, doctype, name, **kwargs):
		return {"Borrowing": self.loan, "Material Request": self.request, "Pick List": self.pick,
			"Stock Entry": self.entry}[doctype]

	def value(self, doctype, name, field=None, **kwargs):
		if doctype == "Material Request":
			return 1
		if doctype == "Material Request Item":
			return self.request_item
		if doctype == "Warehouse":
			return self.warehouse
		if doctype == "Customer":
			return "INTERNAL"
		if doctype == "Borrowing Item":
			return frappe._dict(parent="BOR", item_code="KIT")
		if doctype == "Stock Entry":
			return self.active if isinstance(name, dict) else 0
		if doctype == "Borrowing":
			return self.loan.get(field)
		raise AssertionError((doctype, name, field))

	def mapped(self):
		stock_issue.make_stock_entry("BOR")
		# A browser round trip carries no server flags, irrespective of displayed markers.
		self.entry.flags = frappe._dict()
		return self.entry

	def test_mapper_is_unsaved_and_does_not_link_or_write(self):
		result = stock_issue.make_stock_entry("BOR")
		self.assertEqual(result["__islocal"], 1)
		self.assertEqual(result["is_system_generated"], 0)
		self.assertEqual(result["items"][0]["storage_location"], "SHELF")
		self.entry.insert.assert_not_called()
		self.entry.save.assert_not_called()
		self.loan.db_set.assert_not_called()
		self.db.set_value.assert_not_called()
		self.db.commit.assert_not_called()
		self.assertTrue(all(call.args[0].lower().startswith("select ") for call in self.db.sql.call_args_list))

	def test_legacy_prepare_still_inserts_and_returns_the_document_name(self):
		with patch.object(core, "validate_borrowing_pick_list"):
			self.assertEqual(stock_issue.prepare("BOR"), self.entry.name)
		self.entry.insert.assert_called_once()
		self.loan.reload.assert_called_once()
		self.loan.update_status.assert_called_once()
		self.assertIs(self.entry.flags.borrowing_legacy_prepare, stock_issue._LEGACY_PREPARE)

	def test_native_save_revalidates_and_uses_existing_source_linkage(self):
		entry = self.mapped()
		core.validate_generated_transaction(entry)
		self.loan.db_set.assert_called_once_with("stock_entry", entry.name, update_modified=False)
		self.assertEqual(entry.is_system_generated, 1)
		self.assertIs(entry.flags.custody_operation_token, core._CUSTODY_OPERATION_TOKEN)
		self.permission.assert_any_call("Stock Entry", "create", throw=True)
		self.loan.update_status.assert_not_called()
		stock_issue.update_saved_issue_status(entry, "after_insert")
		self.loan.update_status.assert_called_once()

	def test_status_hook_ignores_forged_flags_and_legacy_prepare(self):
		entry = self.mapped()
		entry.flags.native_borrowing_issue_save = True
		stock_issue.update_saved_issue_status(entry, "after_insert")
		self.loan.update_status.assert_not_called()
		entry.flags.borrowing_legacy_prepare = stock_issue._LEGACY_PREPARE
		core.validate_generated_transaction(entry)
		stock_issue.update_saved_issue_status(entry, "after_insert")
		self.loan.update_status.assert_not_called()

	def test_mapper_reuses_existing_matching_issue_with_read_permission(self):
		entry = self.mapped()
		entry.check_permission = Mock()
		self.active = "EXISTING"
		result = stock_issue.make_stock_entry("BOR")
		self.assertEqual(result["name"], entry.name)
		entry.check_permission.assert_called_once_with("read")
		self.loan.db_set.assert_not_called()
		entry.borrowing_source_name = "OTHER"
		with self.assertRaisesRegex(frappe.ValidationError, "existing Stock Entry"):
			stock_issue.make_stock_entry("BOR")

	def test_unauthorized_user_cannot_map_or_save_even_with_forged_markers(self):
		entry = self.mapped()
		self.actor.return_value = False
		entry.is_system_generated = 1
		entry.flags.borrowing_generated = True
		for action in (lambda: stock_issue.make_stock_entry("BOR"), lambda: core.validate_generated_transaction(entry)):
			with self.assertRaises(frappe.PermissionError):
				action()
		self.loan.db_set.assert_not_called()

	def test_create_and_source_read_denials_prevent_mapping_and_save(self):
		entry = self.mapped()
		for failure in (self.permission, self.loan.check_permission, self.request.check_permission, self.pick.check_permission):
			failure.side_effect = frappe.PermissionError
			with self.subTest(permission=failure), self.assertRaises(frappe.PermissionError):
				core.validate_generated_transaction(entry)
			failure.side_effect = None
		self.loan.db_set.assert_not_called()

	def test_new_save_refuses_duplicate_issue_before_linking(self):
		entry = self.mapped()
		for name in ("OTHER-ISSUE", entry.name):
			self.active = name
			with self.subTest(name=name), self.assertRaisesRegex(frappe.ValidationError, "active Stock Entry"):
				core.validate_generated_transaction(entry)
		self.loan.db_set.assert_not_called()

	def test_save_refuses_changed_pick_request_warehouse_and_quantities(self):
		entry = self.mapped()
		for target, field, value in (
			(entry, "borrowing_source_name", "OTHER"), (entry, "company", "OTHER"),
			(entry, "purpose", "Material Issue"), (entry, "is_borrowing_transaction", 0),
			(entry, "borrowing_source_doctype", "OTHER"),
			(entry, "pick_list", "OTHER"), (self.loan, "pick_list", None),
			(self.pick, "borrowing", "OTHER"), (self.pick, "docstatus", 0),
			(self.request, "workflow_state", "Returned for Changes"), (self.request, "docstatus", 0),
			(self.warehouse, "disabled", 1), (self.pick.locations[0], "picked_qty", 5),
			(self.pick.locations[0], "material_request_item", "OTHER"),
			(entry.items[0], "qty", 5), (entry.items[0], "storage_location", "OTHER"),
			(entry.items[0], "t_warehouse", "OTHER"), (entry.items[0], "batch_no", "OTHER"),
		):
			previous = target.get(field)
			target[field] = value
			with self.subTest(field=field, value=value), self.assertRaises(frappe.ValidationError):
				core.validate_generated_transaction(entry)
			target[field] = previous
		self.loan.db_set.assert_not_called()

	def test_assignment_policy_is_rechecked_on_save(self):
		entry = self.mapped()
		self.loan.validate_responsible_borrowing_warehouse.side_effect = frappe.ValidationError
		with self.assertRaises(frappe.ValidationError):
			core.validate_generated_transaction(entry)
		self.loan.db_set.assert_not_called()
