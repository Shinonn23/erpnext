from unittest import TestCase
from unittest.mock import Mock, patch

import frappe

from erpnext.borrowing import policy


class TestBorrowingPolicy(TestCase):
	def test_site_actor_denial_does_not_fall_back_to_document_write(self):
		doc = frappe._dict(doctype="Material Request")
		provider = Mock(return_value=False)
		with (
			patch.object(frappe, "get_hooks", return_value=[provider]),
			patch.object(frappe, "has_permission", return_value=True) as has_permission,
		):
			self.assertFalse(policy.actor_allowed("prepare_release", doc, "user@example.test"))
		provider.assert_called_once_with(action="prepare_release", doc=doc, user="user@example.test")
		has_permission.assert_not_called()

	def test_workflow_uses_its_configured_field_and_distinct_rejection_states(self):
		workflow = frappe._dict(
			workflow_state_field="review_stage",
			states=[
				frappe._dict(state=name, doc_status=status)
				for name, status in (("Entered", 0), ("Review", 0), ("Rework", 0), ("Posted", 1))
			],
			transitions=[
				frappe._dict(action=action, next_state=state)
				for action, state in (("Review", "Review"), ("Reject", "Rework"), ("Reject", "Entered"))
			],
		)
		with (
			patch("frappe.model.workflow.get_workflow_name", return_value="Loan workflow"),
			patch.object(frappe, "get_cached_doc", return_value=workflow),
			patch.object(frappe, "get_hooks", return_value=[]),
		):
			self.assertEqual(
				policy.workflow_state_rules("Stock to Asset Conversion", "release_conversion_reservation"),
				("review_stage", {"Rework"}),
			)
			self.assertTrue(policy.may_edit_demo_acquisition(frappe._dict(review_stage="Entered")))
			self.assertTrue(policy.may_edit_demo_acquisition(frappe._dict(review_stage="Rework")))
			self.assertFalse(policy.may_edit_demo_acquisition(frappe._dict(review_stage="Review")))

	def test_no_site_policy_grants_no_administrator_override_or_batch_substitution(self):
		with patch.object(frappe, "get_hooks", return_value=[]):
			self.assertFalse(policy.is_demo_superuser("Administrator"))
			self.assertFalse(policy.allows_alternate_return_batches(frappe._dict(), frappe._dict()))
			self.assertEqual(policy.request_policy(frappe._dict(material_request_type="Borrow")), {})
			self.assertEqual(
				policy.requester_details(frappe._dict(owner="maker@example.test"), "Example"),
				{"requested_by_user": "maker@example.test"},
			)

	def test_explicit_site_batch_denial_is_preserved(self):
		with (
			patch.object(frappe, "get_hooks", return_value=[Mock(return_value=False)]),
		):
			self.assertFalse(policy.allows_alternate_return_batches(frappe._dict(), frappe._dict()))

	def test_site_policy_preserves_borrower_and_report_legacy_mapping(self):
		from importlib.util import find_spec

		if not find_spec("connect_diagnostics_setup"):
			self.skipTest("Connect Setup is not available")
		from connect_diagnostics_setup.workflows import borrowing_policy as connect_policy

		from erpnext.borrowing.report import requester

		request = frappe._dict(material_request_type="Borrow")
		self.assertEqual(connect_policy.request_policy(request)["borrower_type"], "Employee")
		self.assertTrue(connect_policy.allows_alternate_return_batches(None, None))
		with patch.object(frappe, "get_hooks", return_value=[]):
			self.assertNotIn("tabEmployee", requester.requester_select())
		with patch.object(frappe, "get_hooks", return_value=[connect_policy.report_requester_expressions]):
			self.assertIn("tabEmployee", requester.requester_select())

	def test_no_policy_does_not_overwrite_a_recorded_employee_snapshot(self):
		from erpnext.borrowing.doctype.borrowing.borrowing_core import Borrowing

		doc = Mock(material_request="MR-1", company="Example")
		with patch.object(frappe, "get_hooks", return_value=[]):
			Borrowing.set_requester(doc, frappe._dict(owner="maker@example.test"))
		doc.set.assert_called_once_with("requested_by_user", "maker@example.test")

	def test_no_approval_provider_refuses_replacement(self):
		from erpnext.borrowing.doctype.borrowing import borrowing_core as core

		with (
			patch.object(frappe, "get_hooks", return_value=[]),
			patch.object(frappe, "throw", side_effect=frappe.PermissionError),
			self.assertRaises(frappe.PermissionError),
		):
			core.require_borrowing_return_approval(frappe._dict(), frappe._dict(), [("pair",)])

	def test_no_policy_does_not_infer_a_material_request_employee(self):
		from erpnext.assets.doctype.material_request.material_request import CustomerMaterialRequest

		request = Mock()
		with (
			patch.object(frappe, "get_hooks", return_value=[]),
			patch.object(frappe, "db", Mock()) as db,
		):
			CustomerMaterialRequest.set_responsible_employee(request)
		db.get_value.assert_not_called()
