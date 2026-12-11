from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.assets.doctype.asset_movement import asset_movement
from erpnext.borrowing import demo_reservations, loan_release


class TestBorrowedAssetLocation(TestCase):
	def test_release_requires_a_site_for_an_employee_or_customer(self):
		def reject(message):
			raise ValueError(message)

		row = frappe._dict(name="row", idx=1, item_type="Fixed Asset")
		for borrower_type in ("Employee", "Customer"):
			request = SimpleNamespace(
				name="request", docstatus=1, material_request_type="Borrow",
				items=[row], get={"loan_recipient_type": borrower_type}.get,
			)
			with (
				self.subTest(borrower_type=borrower_type),
				patch.object(loan_release, "frappe") as framework,
				patch.object(loan_release, "_", str),
				patch.object(demo_reservations, "_native"),
				self.assertRaisesRegex(ValueError, "Select the physical Location"),
			):
				framework.db.exists.return_value = None
				framework.throw.side_effect = reject
				loan_release._decide(request, [{"row": "row", "assets": ["AST-1"]}])
			framework.db.set_value.assert_not_called()

	def test_cancelling_employee_issue_restores_asset_origin(self):
		origin = SimpleNamespace(asset="AST-1", source_location="Stockroom", from_employee=None)
		move = SimpleNamespace(
			purpose="Issue", _action="cancel", docstatus=2, company="CD", assets=[origin],
			transaction_date="2026-12-02 10:00:00", get={"is_borrowing_transaction": 1}.get,
		)
		with patch.object(asset_movement, "frappe") as framework:
			framework.db.sql.return_value = []
			self.assertEqual(
				asset_movement.AssetMovement.get_latest_location_and_custodian(move, "AST-1"),
				("Stockroom", None),
			)
