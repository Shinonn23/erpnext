from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from erpnext.assets.doctype.asset.asset import Asset
from erpnext.assets.doctype.asset_movement import asset_movement
from erpnext.assets.doctype.location import location


class TestAssetLocationValidation(TestCase):
	def setUp(self):
		def throw(message, **kwargs):
			raise ValueError(message)

		frappe = Mock()
		frappe.bold.side_effect = str
		frappe.throw.side_effect = throw
		self.enterContext(patch.object(location, "frappe", frappe))
		self.enterContext(patch.object(location, "_", str))
		self.frappe = frappe

	def test_group_location_is_rejected_when_saving_asset(self):
		self.frappe.db.get_value.return_value = 1
		with self.assertRaisesRegex(ValueError, "Province is a group"):
			Asset.validate(SimpleNamespace(location="Province"))

	def test_specific_location_and_optional_blank_are_allowed(self):
		self.frappe.db.get_value.return_value = 0
		location.validate_asset_location("Office")
		location.validate_asset_location(None)
		self.frappe.db.get_value.assert_called_once_with("Location", "Office", "is_group", for_update=False)

	def test_movement_validates_the_destination_not_the_source(self):
		row = SimpleNamespace(source_location="Province", target_location="Office")
		movement = SimpleNamespace(
			assets=[row],
			clear_hidden_fields=Mock(),
			validate_material_request=Mock(),
			validate_asset=Mock(),
			validate_movement=Mock(),
			validate_transaction_date=Mock(),
		)
		self.frappe.db.get_value.return_value = 0
		asset_movement.AssetMovement.validate(movement)
		self.frappe.db.get_value.assert_called_once_with("Location", "Office", "is_group", for_update=False)
		movement.validate_movement.assert_called_once_with(row)

	def test_movement_cannot_write_a_group_location_back_to_the_asset(self):
		self.frappe.get_doc.return_value = SimpleNamespace(custodian="Employee", location="Office")
		self.frappe.db.get_value.return_value = 1
		with (
			patch.object(asset_movement, "frappe", self.frappe),
			self.assertRaisesRegex(ValueError, "Province is a group"),
		):
			asset_movement.AssetMovement.update_asset_location_and_custodian(
				None, "EQUP-000001", "Province", "Previous Employee"
			)
		self.frappe.db.set_value.assert_not_called()

	def test_location_with_active_assets_cannot_become_a_group(self):
		self.frappe.db.get_value.return_value = "EQUP-000001"
		record = SimpleNamespace(is_group=1, name="Office", get_doc_before_save=lambda: SimpleNamespace(is_group=0))
		with self.assertRaisesRegex(ValueError, "Move the assets at Location Office"):
			location.Location.validate(record)

	def test_previous_location_must_stay_specific_for_movement_cancellation(self):
		self.frappe.db.get_value.side_effect = [None, "Movement Item"]
		record = SimpleNamespace(is_group=1, name="Office", get_doc_before_save=lambda: SimpleNamespace(is_group=0))
		with self.assertRaisesRegex(ValueError, "Office is used by a submitted Asset Movement"):
			location.Location.validate(record)
