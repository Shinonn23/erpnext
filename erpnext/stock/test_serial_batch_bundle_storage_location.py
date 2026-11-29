from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.stock.serial_batch_bundle import SerialBatchBundle


class TestSerialBatchBundleStorageLocation(TestCase):
	def test_auto_bundle_uses_stock_ledger_storage_location_when_set(self):
		for location in ("Warehouse / Shelf", None):
			with self.subTest(location=location):
				processor = object.__new__(SerialBatchBundle)
				processor.item_code = "ITEM"
				processor.warehouse = "Warehouse"
				processor.company = "Company"
				processor.sle = frappe._dict(actual_qty=-1, incoming_rate=0, storage_location=location)
				processor.get_transit_package = Mock(return_value=None)
				processor.validate_item = Mock()
				processor.is_packed_entry = Mock(return_value=True)
				processor.is_rejected_entry = Mock(return_value=False)
				processor.set_serial_and_batch_bundle = Mock()

				with patch("erpnext.stock.serial_batch_bundle.SerialBatchCreation") as create:
					processor.make_serial_batch_no_bundle()

				opts = create.call_args.args[0]
				self.assertEqual(opts.get("storage_location"), location)
				self.assertEqual("storage_location" in opts, location is not None)
