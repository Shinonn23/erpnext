# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and Contributors
# License: GNU General Public License v3. See license.txt

import json
from datetime import date, timedelta
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.stock import minimum_shelf_life, pick_stock

TODAY = date(2026, 12, 2)
MINIMUM = 10
EXPIRY_DATES = {
	"BELOW": TODAY + timedelta(days=MINIMUM - 1),
	"EXACT": TODAY + timedelta(days=MINIMUM),
	"ABOVE": TODAY + timedelta(days=MINIMUM + 1),
	"NO-DATE": None,
	"EXPIRED": TODAY - timedelta(days=1),
	"TODAY": TODAY,
	"DISABLED": None,
}


class TestMinimumShelfLife(TestCase):
	def setUp(self):
		for patcher in (
			patch.object(minimum_shelf_life, "_", side_effect=lambda text: text),
			patch.object(minimum_shelf_life, "getdate", side_effect=lambda value=None: value or TODAY),
			patch.object(minimum_shelf_life, "flt", side_effect=lambda value: float(value or 0)),
			patch.object(
				frappe,
				"get_cached_value",
				side_effect=lambda doctype, name, field, **kwargs: (
					MINIMUM
					if doctype == "Item"
					else frappe._dict(expiry_date=EXPIRY_DATES[name], disabled=int(name == "DISABLED"))
				),
			),
			patch.object(frappe, "throw", side_effect=self.fail_validation),
		):
			patcher.start()
			self.addCleanup(patcher.stop)

	def fail_validation(self, message, exc=frappe.ValidationError, **kwargs):
		raise exc(message)

	def test_borrowing_draft_needs_reason_and_only_manager_can_approve_its_saved_rows(self):
		pick = frappe._dict(
			name="PICK-1",
			modified=TODAY,
			borrowing="BR-1",
			docstatus=0,
			flags=frappe._dict(),
			locations=[
				frappe._dict(
					name="PICK-ROW",
					item_code="KIT",
					warehouse="MAIN",
					storage_location="STORAGE",
					picked_qty=2,
					batch_no="BELOW",
				)
			],
		)
		pick.check_permission = Mock()

		def submit():
			pick.docstatus = 1
			minimum_shelf_life.validate_pick(pick)

		pick.submit = submit
		with (
			patch.object(frappe, "get_roles", return_value=["Stock User"]) as roles,
			patch.object(frappe, "get_doc", return_value=pick),
			patch.object(frappe, "session", frappe._dict(user="manager@example.com")),
			patch.object(minimum_shelf_life, "get_datetime", side_effect=lambda value: value),
			patch.object(minimum_shelf_life, "now_datetime", return_value=TODAY),
		):
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_pick(pick)
			with self.assertRaises(frappe.PermissionError):
				minimum_shelf_life.approve_borrowing_pick(pick.name, TODAY)
			roles.return_value = ["Stock Manager"]
			with self.assertRaisesRegex(frappe.ValidationError, "Enter a reason"):
				minimum_shelf_life.approve_borrowing_pick(pick.name, TODAY)
			pick.shelf_life_override_reason = "Return is due before expiry"
			minimum_shelf_life.validate_pick(pick)
			pick.shelf_life_approved_by = "forged"
			with self.assertRaisesRegex(frappe.ValidationError, "Use Approve Shelf Life"):
				minimum_shelf_life.validate_pick(pick)
			pick.shelf_life_approved_by = None
			pick.docstatus = 1
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_pick(pick)
			pick.docstatus = 0
			with self.assertRaisesRegex(frappe.ValidationError, "Pick List changed"):
				minimum_shelf_life.approve_borrowing_pick(pick.name, TODAY - timedelta(days=1))
			minimum_shelf_life.approve_borrowing_pick(pick.name, TODAY)

		self.assertEqual(pick.shelf_life_approved_by, "manager@example.com")
		self.assertEqual(pick.shelf_life_approved_at, TODAY)
		self.assertEqual(pick.shelf_life_override_reason, "Return is due before expiry")
		self.assertEqual(json.loads(pick.shelf_life_approved_batches)[0]["batch_no"], "BELOW")

	def test_bundle_quantities_keep_the_approved_storage_locations(self):
		row = frappe._dict(storage_location="MAIN", serial_and_batch_bundle="BUNDLE")
		parts = [
			frappe._dict(batch_no="BELOW", storage_location="A", qty=-2),
			frappe._dict(batch_no="BELOW", storage_location="B", qty=-1),
			frappe._dict(batch_no="EXACT", storage_location="B", qty=-4),
		]
		with patch("erpnext.stock.doctype.pick_list.pick_identity.bundle_entries", return_value=parts):
			self.assertEqual(
				minimum_shelf_life.batch_quantities_by_location(row, "BELOW", 3),
				{"A": 2, "B": 1},
			)

	def test_stock_posting_needs_a_submitted_pick_approval_for_the_actual_batch_and_quantity(self):
		entry = frappe._dict(
			voucher_type="Stock Entry",
			voucher_no="SE-1",
			voucher_detail_no="SE-ROW",
			item_code="KIT",
			actual_qty=-2,
			batch_no="BELOW",
			posting_date=TODAY,
			company="CD",
			warehouse="MAIN",
			storage_location="STORAGE",
		)
		voucher = frappe._dict(
			purpose="Material Transfer",
			borrowing_source_doctype="Borrowing",
			borrowing="BR-1",
			pick_list="PICK-1",
		)
		approved = {
			"row": "PICK-ROW",
			"item_code": "KIT",
			"batch_no": "BELOW",
			"warehouse": "MAIN",
			"storage_location": "STORAGE",
			"qty": 2,
			"expiry": str(EXPIRY_DATES["BELOW"]),
			"minimum": MINIMUM,
		}
		pick = frappe._dict(
			docstatus=1,
			company="CD",
			borrowing="BR-1",
			shelf_life_override_reason="Return due before expiry",
			shelf_life_approved_by="manager@example.com",
			shelf_life_approved_at=TODAY,
			shelf_life_approved_batches=json.dumps([approved]),
		)
		link = frappe._dict(pick_list_item="PICK-ROW", against_pick_list="PICK-1")

		def get_value(doctype, *args, **kwargs):
			if doctype == "Stock Entry Detail" and args[1][0] == "t_warehouse":
				return None
			return {
				"Stock Entry": voucher,
				"Stock Entry Detail": link,
				"Delivery Note": voucher,
				"Delivery Note Item": link,
				"Pick List": pick,
			}[doctype]

		with (
			patch.object(frappe, "db", Mock(get_value=get_value)),
			patch.object(frappe, "flags", frappe._dict()),
		):
			minimum_shelf_life.validate_stock_issue(entry)
			pick.docstatus = 0
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_stock_issue(entry)
			pick.docstatus = 1
			entry.actual_qty = -3
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_stock_issue(entry)
			entry.actual_qty = -2
			entry.voucher_type = "Delivery Note"
			minimum_shelf_life.validate_stock_issue(entry)
			entry.batch_no = "EXPIRED"
			with self.assertRaisesRegex(frappe.ValidationError, "has expired"):
				minimum_shelf_life.validate_stock_issue(entry)
			entry.batch_no = "BELOW"
			entry.storage_location = "OTHER"
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_stock_issue(entry)

	def test_pick_applies_minimum_to_the_actual_bundle(self):
		row = frappe._dict(item_code="KIT", picked_qty=1, serial_and_batch_bundle="BUNDLE", batch_no="EXACT")
		pick = frappe._dict(purpose="Delivery", locations=[row])
		with patch.object(minimum_shelf_life, "get_batch_nos", return_value={"BELOW": {}}):
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_pick(pick)

		row.serial_and_batch_bundle = None
		for batch_no in ("EXACT", "ABOVE", "NO-DATE"):
			row.batch_no = batch_no
			minimum_shelf_life.validate_pick(pick)

	def test_delivery_posting_blocks_short_shelf_life_but_preserves_returns_and_transfers(self):
		entry = frappe._dict(
			voucher_type="Delivery Note",
			voucher_no="DN-1",
			item_code="KIT",
			actual_qty=-1,
			batch_no="BELOW",
			posting_date=TODAY,
			company="CD",
		)
		voucher = frappe._dict(is_internal_customer=1, represents_company="CD", borrowing="BR-1")
		local = Mock()
		local.get_value.return_value = voucher
		with patch.object(frappe, "db", local), patch.object(frappe, "flags", frappe._dict()):
			with self.assertRaisesRegex(frappe.ValidationError, "BELOW .* 9 days"):
				minimum_shelf_life.validate_stock_issue(entry)

			entry.is_cancelled = 1
			minimum_shelf_life.validate_stock_issue(entry)
			entry.is_cancelled = 0
			voucher.is_return = 1
			minimum_shelf_life.validate_stock_issue(entry)
			voucher.is_return = 0
			voucher.borrowing = None
			minimum_shelf_life.validate_stock_issue(entry)
			entry.voucher_type = "Stock Entry"
			minimum_shelf_life.validate_stock_issue(entry)

	def test_auto_pick_filters_below_minimum_and_keeps_exact_threshold(self):
		batches = [
			frappe._dict(name=name, expiry_date=expiry, disabled=int(name == "DISABLED"))
			for name, expiry in EXPIRY_DATES.items()
		]
		lines = [{"batch_no": batch.name} for batch in batches]
		with (
			patch.object(frappe, "get_all", return_value=batches),
			patch.object(frappe.utils, "getdate", return_value=TODAY),
		):
			pickable = pick_stock._with_batch_expiry(lines, include_expired=False, minimum_days=MINIMUM)
		self.assertEqual([line["batch_no"] for line in pickable], ["EXACT", "ABOVE", "NO-DATE"])

	def test_pick_rejects_disabled_and_expired_bundle_batches_even_with_no_minimum(self):
		row = frappe._dict(item_code="KIT", picked_qty=1, serial_and_batch_bundle="BUNDLE", batch_no="TODAY")
		pick = frappe._dict(purpose="Delivery", locations=[row])
		with (
			patch.object(minimum_shelf_life, "minimum_days", return_value=0),
			patch.object(minimum_shelf_life, "get_batch_nos") as batch_nos,
		):
			for batch, message in (("DISABLED", "is disabled"), ("EXPIRED", "has expired")):
				batch_nos.return_value = {batch: {}}
				with self.assertRaisesRegex(frappe.ValidationError, message):
					minimum_shelf_life.validate_pick(pick)
			batch_nos.return_value = {"TODAY": {}}
			minimum_shelf_life.validate_pick(pick)

	def test_final_issue_rejects_ineligible_batches_even_with_no_minimum(self):
		entry = frappe._dict(
			voucher_type="Sales Invoice",
			voucher_no="SI-1",
			item_code="KIT",
			actual_qty=-1,
			serial_and_batch_bundle="BUNDLE",
			batch_no="TODAY",
			posting_date=TODAY,
			company="CD",
		)
		with (
			patch.object(frappe, "db", Mock(get_value=Mock(return_value=frappe._dict()))),
			patch.object(frappe, "flags", frappe._dict()),
			patch.object(minimum_shelf_life, "minimum_days", return_value=0),
			patch.object(minimum_shelf_life, "get_batch_nos", return_value={"EXPIRED": {}}) as batch_nos,
		):
			with self.assertRaisesRegex(frappe.ValidationError, "has expired"):
				minimum_shelf_life.validate_stock_issue(entry)
			batch_nos.return_value = {"DISABLED": {}}
			with self.assertRaisesRegex(frappe.ValidationError, "is disabled"):
				minimum_shelf_life.validate_stock_issue(entry)
			batch_nos.return_value = {"TODAY": {}}
			minimum_shelf_life.validate_stock_issue(entry)

	def test_putaway_accepts_eligible_batches_and_allows_quarantine_movement(self):
		from erpnext.stock.doctype.storage_location import storage_location

		entry = frappe._dict(
			voucher_type="Stock Entry",
			voucher_no="SE-1",
			voucher_detail_no="ROW-1",
			item_code="KIT",
			actual_qty=-1,
			warehouse="W",
			posting_date=TODAY,
		)
		target = frappe._dict(t_warehouse="W", to_storage_location="DESTINATION")
		with (
			patch.object(frappe, "db", Mock(get_value=Mock(return_value=target))),
			patch.object(frappe, "flags", frappe._dict()),
			patch.object(storage_location, "receiving_source_locations", return_value=["STAGING"]),
			patch.object(storage_location, "get_location_type", return_value=storage_location.STORAGE) as kind,
		):
			for batch_no, message in (("DISABLED", "is disabled"), ("EXPIRED", "has expired")):
				entry.batch_no = batch_no
				with self.assertRaisesRegex(frappe.ValidationError, message):
					minimum_shelf_life.validate_stock_issue(entry)
			entry.batch_no = "TODAY"
			minimum_shelf_life.validate_stock_issue(entry)
			entry.batch_no = "EXPIRED"
			kind.return_value = storage_location.QUALITY_INSPECTION
			minimum_shelf_life.validate_stock_issue(entry)
