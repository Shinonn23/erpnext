"""Optional site policies for native Borrowing and Demo transactions."""

import frappe
from frappe.utils import cint


def actor_allowed(action, doc, user=None):
	"""Evaluate a Borrowing action after the caller checks its document and transaction prerequisites."""
	user = user or frappe.session.user
	for provider in frappe.get_hooks("borrowing_actor_policies"):
		decision = frappe.call(provider, action=action, doc=doc, user=user)
		if decision is not None:
			return bool(decision)
	return bool(doc and frappe.has_permission(doc.doctype, "write", doc=doc, user=user))


def workflow_state_rules(doctype, purpose):
	"""Return the workflow field and draft states for a specific business operation."""
	from frappe.model.workflow import get_workflow_name

	name = get_workflow_name(doctype)
	workflow = frappe.get_cached_doc("Workflow", name) if name else None
	field = workflow.workflow_state_field if workflow else "workflow_state"
	states = set()
	if workflow:
		draft_states = {row.state for row in workflow.states if cint(row.doc_status) == 0}
		initial_state = workflow.states[0].state if workflow.states else None
		rejected, other = set(), {initial_state}
		for transition in workflow.transitions:
			targets = rejected if (transition.action or "").strip().casefold() == "reject" else other
			targets.add(transition.next_state)
		states = (rejected - other) & draft_states
		if purpose == "edit_demo_acquisition" and initial_state in draft_states:
			states.add(initial_state)
	for provider in frappe.get_hooks("borrowing_workflow_state_policies"):
		states.update(frappe.call(provider, doctype=doctype, purpose=purpose, field=field) or ())
	return field, states


def may_edit_demo_acquisition(doc):
	field, states = workflow_state_rules("Material Request", "edit_demo_acquisition")
	return not doc.get(field) or doc.get(field) in states


def has_administrator_override(user, hook):
	user = user or frappe.session.user
	return any(frappe.call(provider, user=user) for provider in frappe.get_hooks(hook))


def is_demo_superuser(user=None):
	return has_administrator_override(user, "borrowing_demo_superuser")


def extension_approver_roles():
	return set(frappe.get_hooks("borrowing_demo_extension_roles"))


def sync_request_tasks(doc):
	for hook in frappe.get_hooks("borrowing_demo_request_changed"):
		frappe.call(hook, doc=doc)


def asset_item_plan(stock_item, request_type):
	for hook in frappe.get_hooks("borrowing_demo_asset_item_plan"):
		result = frappe.call(hook, stock_item=stock_item, request_type=request_type)
		if result is not None:
			return result


def prepare_asset_item(request, source, asset_item_code, asset_category):
	for hook in frappe.get_hooks("borrowing_demo_prepare_asset_item"):
		result = frappe.call(
			hook,
			request=request,
			source=source,
			asset_item_code=asset_item_code,
			asset_category=asset_category,
		)
		if result is not None:
			return result


def asset_location_defaults():
	locations = {}
	for hook in frappe.get_hooks("borrowing_demo_asset_locations"):
		locations.update(frappe.call(hook) or {})
	return locations


def request_policy(request):
	"""Optional borrower constraints for a request; explicit recipients are the native default."""
	for provider in frappe.get_hooks("borrowing_request_policies"):
		result = frappe.call(provider, request=request)
		if result is not None:
			return frappe._dict(result)
	return frappe._dict()


def responsible_borrowing_warehouse(request, *, required=False):
	"""Resolve custody from the responsible employee, independently of the entered warehouses."""
	employee = request.get("responsible_employee")
	warehouse = None
	if employee and frappe.db.exists(
		"Employee", {"name": employee, "company": request.company, "status": "Active"}
	):
		warehouse = frappe.db.get_value(
			"Warehouse",
			{
				"borrowing_responsible_employee": employee,
				"company": request.company,
				"warehouse_type": "Borrowed",
				"is_group": 0,
				"disabled": 0,
			},
			"name",
			for_update=required,
		)
	if required and not warehouse:
		frappe.throw(
			frappe._("The Responsible Employee needs an enabled Borrowed warehouse in Company {0}.").format(
				request.company
			)
		)
	return warehouse


def requester_details(request, company):
	"""Snapshot the request owner unless a site supplies a responsible employee."""
	for provider in frappe.get_hooks("borrowing_requester_policies"):
		result = frappe.call(provider, request=request, company=company)
		if result is not None:
			return result
	return {"requested_by_user": request.owner}


def allows_alternate_return_batches(loan, delivery_note):
	"""Sites may allow batch substitution; serial identity remains mandatory."""
	for provider in frappe.get_hooks("borrowing_return_batch_policies"):
		decision = frappe.call(provider, loan=loan, delivery_note=delivery_note)
		if decision is not None:
			return bool(decision)
	return False
