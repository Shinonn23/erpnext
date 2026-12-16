"""Offline mapping and native Save checks for Stock Entry shipments."""

import unittest
from unittest.mock import Mock, patch

import frappe

from erpnext.stock.doctype.shipment import shipment


class Doc(frappe._dict):
	@property
	def items(self):
		return self.get("items", [])

	def append(self, field, values):
		self.setdefault(field, []).append(frappe._dict(values))

	def set(self, field, value):
		self[field] = value

	def is_new(self):
		return self.get("new", True)

	def as_dict(self):
		return dict(self)

	def set_new_name(self):
		self.name = "LEGACY-SHIPMENT"


class TestUnsavedStockEntryShipment(unittest.TestCase):
	def setUp(self):
		self.source = Doc(
			doctype="Stock Entry", name="SE-1", docstatus=0, purpose="Material Transfer", requires_shipment=1,
			company="CD", from_warehouse="MAIN", shipment_destination_warehouse="FINAL", shipment=None,
			items=[frappe._dict(s_warehouse="MAIN", t_warehouse="TRANSIT")],
			check_permission=Mock(), db_set=Mock(), save=Mock(),
		)
		self.target = Doc(
			doctype="Shipment", name="NEW-SHIPMENT", docstatus=0, flags=frappe._dict(),
			shipment_documents=[], check_permission=Mock(), insert=Mock(), save=Mock(), db_set=Mock(),
		)
		self.loan = Doc(name="BOR-1", customer_loan_warehouse="FINAL", material_request="MR-1", borrower="EMP-1")
		self.active = {}
		self.permission = self.enterContext(patch.object(frappe, "has_permission"))
		self.enterContext(patch.object(frappe, "get_doc", side_effect=self.get_doc))
		self.enterContext(patch.object(frappe, "new_doc", return_value=self.target))
		self.db = frappe._dict(get_value=Mock(side_effect=self.get_value), exists=Mock(return_value=True),
			get_values=Mock(side_effect=self.get_all), set_value=Mock(), commit=Mock())
		self.enterContext(patch.object(frappe, "db", self.db))
		self.enterContext(patch.object(frappe, "session", frappe._dict(user="stock@example.com")))
		self.enterContext(patch.object(shipment, "_", side_effect=lambda text: text))
		self.enterContext(patch.object(frappe, "throw", side_effect=self.throw))
		self.enterContext(patch.object(shipment, "get_party_shipping_address", return_value="ADDRESS"))
		self.enterContext(patch.object(shipment, "purpose_of_document", return_value="Stock Transfer"))
		self.enterContext(patch.object(shipment, "borrowing_purpose", return_value="Borrowing"))
		self.party = self.enterContext(patch.object(shipment, "set_borrowing_shipment_party"))
		self.enterContext(patch.object(shipment, "get_transaction_value", return_value=500))

	def throw(self, message, exc=frappe.ValidationError, **kwargs):
		raise exc(message)

	def get_doc(self, doctype, name, **kwargs):
		if doctype == "Stock Entry":
			self.assertEqual(name, self.source.name)
			return self.source
		if doctype == "Borrowing":
			return self.loan
		if doctype == "Shipment":
			return self.active[name]
		raise AssertionError((doctype, name))

	def get_value(self, doctype, name, field, **kwargs):
		if doctype == "Stock Entry":
			return self.source.get(field)
		raise AssertionError((doctype, name, field))

	def get_all(self, doctype, filters=None, **kwargs):
		if doctype == "Shipment Document":
			return [frappe._dict(parent=name) for name, doc in self.active.items()
				if any(row.reference_name == self.source.name for row in doc.shipment_documents)]
		if doctype == "Shipment":
			return [frappe._dict(name=name) for name in filters["name"][1]
				if name in self.active and self.active[name].docstatus < 2]
		raise AssertionError(doctype)

	def map(self):
		return shipment.make_shipment_doc("Stock Entry", self.source.name)

	def validate(self):
		shipment.Shipment.validate_shipment_documents(self.target)

	def test_draft_mapper_opens_unsaved_without_source_or_shipment_writes(self):
		result = self.map()
		self.assertEqual(result["__islocal"], 1)
		self.assertEqual(result["shipment_documents"][0].reference_name, "SE-1")
		self.assertEqual(self.target.name, "NEW-SHIPMENT")
		self.target.insert.assert_not_called()
		self.target.save.assert_not_called()
		self.source.db_set.assert_not_called()
		self.source.save.assert_not_called()
		self.db.set_value.assert_not_called()
		self.db.commit.assert_not_called()
		self.assertTrue(all(call.kwargs["for_update"] for call in self.db.get_values.call_args_list))
		self.source.check_permission.assert_any_call("write")
		self.permission.assert_any_call("Shipment", "create", throw=True)

	def test_native_save_validates_then_links_after_insert_only(self):
		self.map()
		self.validate()
		self.source.db_set.assert_not_called()
		self.target.new = False
		self.active[self.target.name] = self.target
		shipment.Shipment.after_insert(self.target)
		self.source.db_set.assert_called_once_with("shipment", self.target.name)
		self.target.insert.assert_not_called()

	def test_existing_matching_shipment_requires_read_but_no_create_or_source_write(self):
		self.map()
		self.active[self.target.name] = self.target
		self.source.check_permission.reset_mock()
		self.permission.reset_mock()
		self.assertEqual(self.map()["name"], self.target.name)
		self.target.check_permission.assert_called_once_with("read")
		self.source.check_permission.assert_called_once_with("read")
		self.permission.assert_not_called()
		self.source.db_set.assert_not_called()
		self.target.check_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			self.map()

	def test_unrelated_link_or_multiple_active_shipments_cannot_be_reused(self):
		self.source.shipment = self.target.name
		self.target.shipment_documents = [frappe._dict(reference_doctype="Stock Entry", reference_name="OTHER")]
		self.active[self.target.name] = self.target
		with self.assertRaisesRegex(frappe.ValidationError, "does not contain"):
			self.map()
		self.target.shipment_documents[0].reference_name = self.source.name
		self.active["OTHER-SHIPMENT"] = self.target
		with self.assertRaisesRegex(frappe.ValidationError, "More than one"):
			self.map()
		self.target.insert.assert_not_called()

	def test_native_save_refuses_competing_shipment_before_writing_link(self):
		self.map()
		self.active["OTHER-SHIPMENT"] = self.target
		with self.assertRaisesRegex(frappe.ValidationError, "active Shipment"):
			self.validate()
		self.source.db_set.assert_not_called()

	def test_map_and_save_preserve_permissions_and_source_eligibility(self):
		self.map()
		for permission in (self.source.check_permission, self.permission):
			permission.side_effect = frappe.PermissionError
			for action in (self.map, self.validate):
				with self.assertRaises(frappe.PermissionError):
					action()
			permission.side_effect = None
		for field, value in (("requires_shipment", 0), ("purpose", "Material Issue"), ("docstatus", 2)):
			previous = self.source[field]
			self.source[field] = value
			for action in (self.map, self.validate):
				with self.subTest(field=field), self.assertRaises(frappe.ValidationError):
					action()
			self.source[field] = previous
		self.source.db_set.assert_not_called()

	def test_borrowing_direction_is_checked_at_mapping_and_native_save(self):
		self.source.is_borrowing_transaction = 1
		self.source.borrowing = self.loan.name
		self.map()
		self.party.assert_called_once_with(self.target, self.loan, "Delivery", self.source)
		self.source.shipment_destination_warehouse = "OTHER"
		for action in (self.map, self.validate):
			with self.assertRaisesRegex(frappe.ValidationError, "Custody Warehouse"):
				action()
		self.source.db_set.assert_not_called()

	def test_legacy_api_keeps_saved_draft_behavior(self):
		result = shipment.make_shipment_from_document("Stock Entry", self.source.name)
		self.assertEqual(result["name"], "LEGACY-SHIPMENT")
		self.source.db_set.assert_called_once_with("shipment", "LEGACY-SHIPMENT")
		self.target.insert.assert_called_once_with(ignore_permissions=True, ignore_mandatory=True)

	def test_legacy_borrowing_api_keeps_saved_draft_behavior(self):
		self.source.is_borrowing_transaction = 1
		self.source.borrowing = self.loan.name
		shipment.make_shipment_from_document("Stock Entry", self.source.name)
		self.source.db_set.assert_called_once_with("shipment", "LEGACY-SHIPMENT")
		self.target.insert.assert_called_once_with(ignore_permissions=True, ignore_mandatory=True)

	def test_cancel_still_clears_draft_source_link_and_protects_posted_transit(self):
		self.map()
		self.source.shipment = self.target.name
		shipment.Shipment.on_cancel(self.target)
		self.source.db_set.assert_called_once_with("shipment", None)
		self.target.db_set.assert_called_once_with("status", "Cancelled")
		self.source.db_set.reset_mock()
		self.target.db_set.reset_mock()
		self.source.docstatus = 1
		with self.assertRaisesRegex(frappe.ValidationError, "posted in-transit stock"):
			shipment.Shipment.on_cancel(self.target)
		self.source.db_set.assert_not_called()
		self.target.db_set.assert_not_called()

	def test_after_insert_rechecks_source_write_before_linking(self):
		self.map()
		self.validate()
		self.active[self.target.name] = self.target
		self.source.check_permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			shipment.Shipment.after_insert(self.target)
		self.source.db_set.assert_not_called()

	def test_submitted_source_still_maps_without_changing_source_link(self):
		self.source.docstatus = 1
		self.source.purpose = "Material Issue"
		self.source.items = []
		self.assertEqual(self.map()["value_of_goods"], 500)
		self.validate()
		shipment.Shipment.after_insert(self.target)
		self.source.db_set.assert_not_called()
		self.target.insert.assert_not_called()
