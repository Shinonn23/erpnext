"""Exercise document preparation and original batch APIs without a site."""

from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.manufacturing.doctype.job_card import job_card
from erpnext.manufacturing.doctype.production_plan import production_plan as plans
from erpnext.manufacturing.doctype.work_order import work_order
from erpnext.stock.doctype.stock_entry import stock_entry
from erpnext.stock.doctype.stock_entry_type import stock_entry_type


class ProductionPlanForm(TestCase):
	def setUp(self):
		self.plan = Mock(
			spec=plans.ProductionPlan,
			docstatus=1,
			status="Submitted",
			company="Factory",
			reserve_stock=0,
			sub_assembly_items=[],
			mr_items=[],
		)
		self.plan.name = "PLAN"
		for key in (
			"_material_requests",
			"create_work_order",
			"make_work_order_for_finished_goods",
			"make_work_order_for_subassembly_items",
			"make_subcontracted_purchase_order",
		):
			setattr(self.plan, key, getattr(plans.ProductionPlan, key).__get__(self.plan))
		self.source = self.enterContext(patch.object(frappe, "get_doc", return_value=self.plan))
		self.permission = self.enterContext(patch.object(frappe, "has_permission", return_value=True))
		self.target = Mock()
		self.target.as_dict.return_value = {"name": None, "__islocal": 1}
		self.target.flags = frappe._dict()
		self.new = self.enterContext(patch.object(frappe, "new_doc", return_value=self.target))

	def prepare(self, target):
		self.assertEqual(plans.prepare_documents("PLAN", target), [self.target.as_dict.return_value])
		self.source.assert_called_once_with("Production Plan", "PLAN", check_permission="read")
		self.permission.assert_called_once_with(target, "create", throw=True)
		self.new.assert_called_once_with(target)
		self.target.save.assert_not_called()
		self.target.submit.assert_not_called()
		self.target.insert.assert_not_called()
		self.assertFalse(self.target.flags)

	def test_material_request_never_submits_or_ignores_permissions(self):
		self.plan.mr_items = [
			frappe._dict(
				item_code="A",
				name="ROW",
				quantity=7,
				requested_qty=2,
				material_request_type="Purchase",
				precision=lambda field: 2,
				schedule_date="2026-10-02",
			)
		]
		self.plan.get.return_value = True
		self.enterContext(patch.object(frappe, "get_system_settings", return_value="Banker's Rounding"))
		self.enterContext(patch.object(plans, "_", side_effect=lambda value: value))
		with (
			patch.object(frappe, "get_cached_doc"),
			patch.object(plans, "nowdate", return_value="2026-10-01"),
		):
			self.prepare("Material Request")
			self.target.run_method.assert_called_once_with("set_missing_values")
			row = self.target.append.call_args.args[1]
			self.assertEqual((row["qty"], row["material_request_plan_item"]), (5, "ROW"))
			# Existing batch callers keep the explicit submit behaviour.
			self.target.name = "MR-1"
			with (
				patch.object(plans, "msgprint"),
				patch.object(plans, "get_link_to_form", return_value="MR"),
				patch.object(frappe, "flags", frappe._dict()),
			):
				plans.ProductionPlan.make_material_request(self.plan)
			self.target.save.assert_called_once_with()
			self.target.submit.assert_called_once_with()

	def test_work_order_uses_production_details_without_other_documents(self):
		self.plan.get_production_items.return_value = {
			"ROW": {"production_item": "A", "qty": 2, "company": "Factory", "schedule_date": "2026-10-01"}
		}
		with (
			patch.object(work_order, "get_default_warehouse", return_value={"wip_warehouse": "WIP"}),
			patch.object(plans, "ProductionPlanWorkOrderQuantities"),
		):
			self.prepare("Work Order")
		self.target.set_work_order_operations.assert_called_once_with()
		self.target.set_required_items.assert_called_once_with()
		self.assertEqual(self.target.update.call_args.args[0]["wip_warehouse"], "WIP")
		self.assertEqual(self.target.planned_start_date, "2026-10-01")
		self.target.name = "WO"
		self.assertEqual(self.plan.create_work_order({"qty": 1}), "WO")
		self.target.insert.assert_called_once_with()

	def test_purchase_order_for_subcontracted_remaining_quantity_only(self):
		self.plan.sub_assembly_items = [
			frappe._dict(
				name="SUB",
				supplier="Vendor",
				type_of_manufacturing="Subcontract",
				qty=8,
				received_qty=3,
				production_item="A",
				schedule_date="2026-10-01",
			),
			frappe._dict(name="IGNORE", type_of_manufacturing="In House"),
		]
		self.prepare("Purchase Order")
		self.assertEqual(self.target.supplier, "Vendor")
		self.target.append.assert_called_once()
		row = self.target.append.call_args.args[1]
		self.assertEqual((row["fg_item_qty"], row["production_plan_sub_assembly_item"]), (5, "SUB"))
		self.target.set_service_items_for_finished_goods.assert_called_once_with()
		self.target.set_missing_values.assert_called_once_with()

	def test_unavailable_plans_and_target_permissions(self):
		with (
			patch.object(plans, "_", side_effect=lambda value: value),
			patch.object(frappe, "throw", side_effect=frappe.ValidationError),
		):
			with self.assertRaises(frappe.ValidationError):
				plans.prepare_documents("PLAN", "Journal Entry")
			self.plan.status = "Closed"
			with self.assertRaises(frappe.ValidationError):
				plans.prepare_documents("PLAN", "Work Order")
		self.permission.side_effect = frappe.PermissionError
		with self.assertRaises(frappe.PermissionError):
			plans.prepare_documents("PLAN", "Material Request")
		self.new.assert_not_called()


class ManufacturingStockEntryForm(TestCase):
	def test_map_only_for_open_job_and_authorized_creator(self):
		card = Mock(
			docstatus=1,
			track_semi_finished_goods=1,
			is_subcontracted=0,
			skip_material_transfer=1,
			manufactured_qty=1,
			process_loss_qty=1,
		)
		card.get_qty_to_produce.return_value = 5
		card.is_work_order_closed.return_value = False
		with (
			patch.object(frappe, "get_doc", return_value=card) as get,
			patch.object(frappe, "has_permission") as permission,
		):
			entry = job_card.make_manufacture_stock_entry("CARD")
			get.assert_called_once_with("Job Card", "CARD", check_permission="read")
			permission.assert_called_once_with("Stock Entry", "create", throw=True)
			card._manufacture_stock_entry.assert_called_once_with(for_form=True)
			entry.set_missing_values.assert_called_once_with()
			entry.save.assert_not_called()
			entry.submit.assert_not_called()
			card.manufactured_qty = 4
			with (
				patch.object(job_card, "_", side_effect=lambda value: value),
				patch.object(frappe, "throw", side_effect=frappe.ValidationError),
				self.assertRaises(frappe.ValidationError),
			):
				job_card.make_manufacture_stock_entry("CARD")
			permission.side_effect = frappe.PermissionError
			with self.assertRaises(frappe.PermissionError):
				job_card.make_manufacture_stock_entry("CARD")
			self.assertEqual(card._manufacture_stock_entry.call_count, 1)

	def test_legacy_job_card_endpoint_still_saves_or_submits(self):
		for submit in (False, True):
			card = Mock()
			entry = card._manufacture_stock_entry.return_value
			with (
				patch.object(frappe, "msgprint"),
				patch.object(job_card, "_", side_effect=lambda value: value),
				patch.object(job_card, "get_link_to_form", return_value="SE"),
			):
				self.assertIs(
					job_card.JobCard.make_stock_entry_for_semi_fg_item(card, submit),
					entry.as_dict.return_value,
				)
			self.assertEqual(entry.submit.call_count, int(submit))
			self.assertEqual(entry.save.call_count, int(not submit))

	def test_wip_materials_reuse_no_serial_and_keep_all_batch_quantities(self):
		mapper = stock_entry_type.ManufactureEntry(
			{
				"skip_material_transfer": 0,
				"wip_warehouse": "WIP",
				"wip_storage_location": "Shelf",
				"job_card": "JC",
				"bom_no": None,
			}
		)
		mapper.stock_entry = Mock()
		items = {
			key: frappe._dict(item_code=code, job_card_item=key, transferred_qty=qty, consumed_qty=0)
			for key, code, qty in (("1", "A", 2), ("2", "A", 1), ("3", "B", 6))
		}
		pool = {
			("A", "WIP", "Shelf"): frappe._dict(serial_nos=["A1", "A2", "A3"], batches={}),
			("B", "WIP", "Shelf"): frappe._dict(serial_nos=[], batches={"B1": 2, "B2": 3}),
		}
		with (
			patch.object(mapper, "get_production_share", return_value=1),
			patch.object(mapper, "get_items_from_job_card", return_value=items),
			patch.object(mapper, "get_transferred_serial_batches", return_value=pool),
			patch.object(
				frappe, "db", Mock(get_single_value=Mock(return_value="Material Transferred for Manufacture"))
			),
			patch.object(stock_entry_type, "SerialBatchCreation") as bundle,
		):
			mapper.add_raw_materials(for_form=True)
			bundle.assert_not_called()
		rows = list(mapper.stock_entry.add_to_stock_entry_detail.call_args.args[0].values())
		self.assertEqual([r.serial_no for r in rows[:2]], ["A1\nA2", "A3"])
		self.assertEqual(
			[(r.batch_no, r.qty, r.job_card_item) for r in rows[2:]],
			[("B1", 2, "3"), ("B2", 3, "3"), (None, 1, "3")],
		)
		self.assertTrue(all(r.storage_location == "Shelf" for r in rows))

	def test_previous_operation_serials_are_allocated_once_per_location(self):
		mapper = stock_entry_type.ManufactureEntry({"skip_material_transfer": 1, "work_order": "WO"})
		items = {
			key: frappe._dict(
				item_code="A", job_card_item=key, qty=1, from_warehouse="WIP", storage_location="Shelf"
			)
			for key in ("1", "2")
		}
		pool = frappe._dict(serial_nos=["A1", "A2"], batches={})
		with patch.object(
			stock_entry, "get_previous_operation_output_sn_batch", return_value=pool
		) as previous:
			rows = mapper._form_materials(items, {})
			previous.assert_called_once_with("WO", "A", "WIP", "Shelf")
		self.assertEqual([r.serial_no for r in rows.values()], ["A1", "A2"])
