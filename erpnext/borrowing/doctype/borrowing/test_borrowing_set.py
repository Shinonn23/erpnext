"""Return a borrowing set with other lots and consumed stock (Siwat, 5 Nov 2026). Offline."""

import unittest
from unittest.mock import MagicMock, patch

import frappe

from erpnext.borrowing.doctype.borrowing import borrowing_set as module


def raise_validation(message, *args, **kwargs):
	raise frappe.ValidationError(message)


class Doc(frappe._dict):
	@property
	def items(self):
		return self["items"]

	@items.setter
	def items(self, value):
		self["items"] = value


def loan(name, loan_type, *rows, **values):
	data = dict(
		update_status=MagicMock(),
		name=name,
		loan_type=loan_type,
		company="CD",
		borrower_type="Customer",
		borrower="CUST-1",
		material_request="MR-1",
		items=[frappe._dict(row) for row in rows],
	)
	data.update(values)
	return Doc(**data)


ASSET = dict(name="A1", item_code="DEVICE", asset="AST-1", source_location="Store", item_name="Device")
REAGENT = dict(name="S1", item_code="REAGENT", item_name="Reagent")


class Patched(unittest.TestCase):
	def setUp(self):
		self.available = {"A1": 1, "S1": 10}
		for patcher in (
			patch.object(module, "_", side_effect=lambda text: text),
			patch.object(frappe, "throw", side_effect=raise_validation),
			patch.object(
				module,
				"loan_item_available_to_receive",
				side_effect=lambda loan_name, row: self.available[row.name],
			),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def set_up(self):
		assets = loan("CL-A", "Asset", ASSET)
		stock = loan("CL-S", "Stock", REAGENT)
		loans = {"CL-A": assets, "CL-S": stock}
		items = {row.name: (doc, row) for doc in loans.values() for row in doc.items}
		return loans, items


class TestExplicitReturn(Patched):
	def test_opening_return_opens_the_return_document_without_saving(self):
		source = MagicMock()
		doc = MagicMock()
		source.make_return.return_value = doc
		with patch.object(frappe, "get_doc", return_value=source) as get_doc:
			self.assertIs(module.make_return("CL-S"), doc)
		get_doc.assert_called_once_with("Borrowing", "CL-S")
		source.make_return.assert_called_once_with(None)
		doc.insert.assert_not_called()
		doc.submit.assert_not_called()

	def test_retired_rpc_cannot_post_returns_or_write_off_stock(self):
		with patch.object(frappe, "get_doc") as get_doc, patch.object(frappe, "new_doc") as new_doc:
			with self.assertRaisesRegex(frappe.ValidationError, "Save and Submit"):
				module.return_loan_set(loan="CL-S", stock=[{"borrowing_item": "S1", "qty": 2}])
		get_doc.assert_not_called()
		new_doc.assert_not_called()


class TestTheSet(Patched):
	def test_the_set_is_the_loans_of_the_same_request(self):
		with (
			patch.object(frappe, "db", MagicMock(get_value=MagicMock(return_value="MR-1"))),
			patch.object(frappe, "get_all", return_value=["CL-A", "CL-S"]) as get_all,
		):
			self.assertEqual(module.loans_of_set("CL-A"), ["CL-A", "CL-S"])
		self.assertEqual(get_all.call_args.kwargs["filters"], {"material_request": "MR-1", "docstatus": 1})


class TestSetStatus(unittest.TestCase):
	def test_one_status_for_the_loans_of_a_request(self):
		status = module.set_status
		self.assertEqual(status(["Pending Pick", "Pending Delivery"]), "Being delivered")
		self.assertEqual(status(["Pending Delivery", "Active"]), "Being delivered")
		self.assertEqual(status(["Active", "Ready for Pickup", "Pending Pick"]), "Ready for Pickup")
		self.assertEqual(status(["Active", "Active"]), "Out")
		self.assertEqual(status(["Active", "Returned"]), "Partly back")
		self.assertEqual(status(["Active", "Partially Returned"]), "Partly back")
		self.assertEqual(status(["Returned", "Closed"]), "Closed")
		self.assertIsNone(status([]))

	def test_the_summary_lists_each_readable_loan(self):
		readable = MagicMock()
		readable.name = "CL-A"
		readable.loan_type = "Asset"
		readable.status = "Active"
		readable.items = [
			frappe._dict(
				item_code="DEVICE",
				item_name="Device",
				asset="AST-1",
				issued_qty=1,
				outstanding_qty=1,
				returned_qty=0,
				adjusted_qty=0,
				sold_qty=0,
			)
		]
		hidden = MagicMock()
		with (
			patch.object(module, "loans_of_request", return_value=["CL-A", "CL-X"]),
			patch.object(frappe, "get_doc", side_effect=[readable, hidden]),
			patch.object(module, "has_permission", side_effect=[True, False]) as can_read,
		):
			summary = module.request_loan_summary("MR-1")
		can_read.assert_called_with(hidden, "read", print_logs=False)
		self.assertEqual(summary["status"], "Out")
		self.assertEqual([loan["name"] for loan in summary["loans"]], ["CL-A"])
		self.assertEqual(summary["loans"][0]["items"][0]["outstanding"], 1)


class TestStockTranches(unittest.TestCase):
	def setUp(self):
		self.request = Doc(
			name="MR-1",
			company="CD",
			docstatus=1,
			material_request_type="Customer Borrow",
			uses_responsible_borrowing_warehouse=1,
			expected_return_date="2026-12-31",
			reload=MagicMock(),
			check_permission=MagicMock(),
			items=[
				frappe._dict(
					name="MR-LINE-1", item_type="Stock Item", item_code="REAGENT",
					item_name="Reagent", qty=10, from_warehouse="Main",
				),
			],
		)

	def test_submission_reserves_only_the_approved_balance_under_request_lock(self):
		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		self.request.items.append(
			frappe._dict(name="MR-LINE-2", item_type="Stock Item", item_code="REAGENT", qty=10)
		)
		loan = Doc(
			name="CL-2", material_request=self.request.name, loan_type="Stock",
			items=[frappe._dict(material_request_item="MR-LINE-1", qty=4)],
			validate_material_request=MagicMock(return_value=self.request),
			validate_items=MagicMock(),
		)
		counted = [frappe._dict(material_request_item="MR-LINE-1", qty=6)]
		with (
			patch.object(core, "lock_material_request") as lock,
			patch.object(frappe, "db", MagicMock()) as database,
			patch.object(frappe, "throw", side_effect=raise_validation),
		):
			def allocated(query, params, **kwargs):
				lock.assert_called_with(self.request.name)
				self.assertIn("borrowing.docstatus = 1", query)
				self.assertIn("for update", query)
				self.assertEqual(params, {"request": self.request.name, "exclude": loan.name})
				return counted

			database.sql.side_effect = allocated
			core.Borrowing.before_submit(loan)
			self.assertEqual(loan.status, "Pending Pick")
			loan.items[0].qty = 5
			with self.assertRaisesRegex(frappe.ValidationError, "Only 4"):
				core.Borrowing.before_submit(loan)

	def test_next_tranche_opens_with_unallocated_quantity(self):
		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		draft = MagicMock()
		database = frappe._dict(
			get_value=MagicMock(return_value=None),
			sql=MagicMock(return_value=[frappe._dict(material_request_item="MR-LINE-1", qty=6)]),
		)
		with (
			patch.object(core, "lock_material_request"),
			patch.object(frappe, "db", database),
			patch.object(frappe, "has_permission"),
			patch.object(frappe, "new_doc", return_value=draft),
		):
			core.make_borrowing_from_request(self.request, "Stock", save=False)
		self.assertEqual(database.get_value.call_args.args[1]["docstatus"], 0)
		self.assertEqual(draft.append.call_args.args[1]["qty"], 4)
		draft.insert.assert_not_called()

	def test_request_counts_posted_tranches_and_links_ready_draft(self):
		from erpnext.assets.doctype.material_request.material_request import CustomerMaterialRequest

		request = self.request
		request.get_row_status = lambda row: CustomerMaterialRequest.get_row_status(request, row)
		first = frappe._dict(
			material_request_item="MR-LINE-1", qty=6, issued_qty=6, stock_entry="SE-1",
			returned_qty=0, outstanding_qty=6, borrowing="CL-1", status="Active",
		)
		second = frappe._dict(
			material_request_item="MR-LINE-1", qty=4, issued_qty=0, stock_entry="SE-2",
			returned_qty=0, outstanding_qty=0, borrowing="CL-2", status="Ready for Pickup",
		)
		statuses = {"SE-1": 1, "SE-2": 0}
		database = frappe._dict(
			sql=MagicMock(return_value=[second]),
			get_value=MagicMock(side_effect=lambda doctype, name, field: statuses[name]),
			set_value=MagicMock(),
		)
		with patch.object(frappe, "db", database):
			CustomerMaterialRequest.update_borrowing_progress(request)
			self.assertEqual(request.request_progress_status, "Ready for Pickup")
			self.assertEqual(request.items[0].fulfilled_qty, 0)
			self.assertEqual(request.items[0].stock_entry, "SE-2")

			database.sql.return_value = [second, first]
			CustomerMaterialRequest.update_borrowing_progress(request)
			self.assertEqual(request.request_progress_status, "Partially Fulfilled")
			self.assertEqual(request.items[0].fulfilled_qty, 6)
			self.assertEqual(request.items[0].stock_entry, "SE-2")

			statuses["SE-2"] = 1
			second.update(issued_qty=4, outstanding_qty=4, status="Active")
			CustomerMaterialRequest.update_borrowing_progress(request)
			self.assertEqual(request.request_progress_status, "Fulfilled")
			self.assertEqual(request.items[0].fulfilled_qty, 10)

			database.sql.return_value = [first]
			CustomerMaterialRequest.update_borrowing_progress(request)
			self.assertEqual(request.request_progress_status, "Partially Fulfilled")
			self.assertEqual(request.items[0].fulfilled_qty, 6)

	def test_mixed_request_assets_wait_for_all_approved_stock_tranches(self):
		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		asset_loan = frappe._dict(loan_type="Asset", material_request=self.request.name)
		issued = {"MR-LINE-1": 6}
		with (
			patch.object(frappe, "get_doc", return_value=self.request),
			patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"),
			patch.object(core, "stock_request_quantities", return_value=issued),
		):
			self.assertTrue(core.Borrowing.waits_for_stock_delivery(asset_loan))
			issued["MR-LINE-1"] += 4
			self.assertFalse(core.Borrowing.waits_for_stock_delivery(asset_loan))


class TestSetDelivery(unittest.TestCase):
	"""An Asset borrowing of a set moves its Assets with the stock borrowing's Delivery Note (Siwat, 5 Nov 2026)."""

	def waits(self, stock_loan, delivery_note_status=None, **values):
		from types import SimpleNamespace

		from erpnext.borrowing.doctype.borrowing.borrowing_core import Borrowing

		loan = frappe._dict(
			loan_type="Asset", asset_movement=None, material_request="MR-1", name="CL-A", **values
		)

		def get_value(doctype, *args, **kwargs):
			return stock_loan if doctype == "Borrowing" else delivery_note_status

		with (
			patch.object(frappe, "db", MagicMock(get_value=MagicMock(side_effect=get_value))),
			patch.object(frappe, "get_doc", return_value=frappe._dict()),
		):
			return Borrowing.waits_for_stock_delivery(loan)

	def test_an_asset_only_request_moves_at_once(self):
		self.assertFalse(self.waits(None))

	def test_a_set_waits_until_the_delivery_note_is_submitted(self):
		from types import SimpleNamespace

		self.assertTrue(self.waits(SimpleNamespace(name="CL-S", delivery_note="DN-1"), 0))
		self.assertTrue(self.waits(SimpleNamespace(name="CL-S", delivery_note=None)))
		self.assertFalse(self.waits(SimpleNamespace(name="CL-S", delivery_note="DN-1"), 1))

	def test_a_moved_asset_loan_never_waits(self):
		from types import SimpleNamespace

		from erpnext.borrowing.doctype.borrowing.borrowing_core import Borrowing

		loan = SimpleNamespace(loan_type="Asset", asset_movement="AM-1")
		self.assertFalse(Borrowing.waits_for_stock_delivery(loan))
		self.assertFalse(
			Borrowing.waits_for_stock_delivery(SimpleNamespace(loan_type="Stock", asset_movement=None))
		)

	def test_the_asset_loan_requires_its_own_explicit_movement(self):
		from types import SimpleNamespace

		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		calls = []
		held = SimpleNamespace(
			loan_type="Asset",
			asset_movement=None,
			release_assets=lambda: calls.append("moved"),
			update_status=lambda: None,
		)
		done = SimpleNamespace(
			loan_type="Asset",
			asset_movement="AM-1",
			release_assets=lambda: calls.append("again"),
			update_status=lambda: None,
		)
		with patch.object(core, "delivery_loans", return_value=[held, done]):
			core.release_held_assets(SimpleNamespace(loan_type="Stock", material_request="MR-1"))
		self.assertEqual(calls, [])

	def test_an_asset_loan_releases_nothing(self):
		from types import SimpleNamespace

		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		with patch.object(core.frappe, "get_all") as get_all:
			core.release_held_assets(SimpleNamespace(loan_type="Asset", material_request="MR-1"))
		get_all.assert_not_called()
