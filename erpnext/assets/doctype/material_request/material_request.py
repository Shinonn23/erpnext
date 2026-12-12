import frappe
from frappe import _
from frappe.contacts.doctype.address.address import get_address_display, get_default_address
from frappe.contacts.doctype.contact.contact import get_contact_details
from frappe.utils import cint, flt, getdate

from erpnext.accounts.party import get_party_shipping_address
from erpnext.assets.doctype.location.location import validate_asset_location
from erpnext.borrowing.policy import request_policy, responsible_borrowing_warehouse
from erpnext.stock.doctype.material_request.material_request import MaterialRequest

BORROW_TYPES = ("Borrow", "Customer Borrow")
CUSTOMER_REQUEST_TYPES = ("Customer Demo", *BORROW_TYPES)
ASSET_TRANSFER_TYPE = "Asset Transfer"
MATERIAL_REQUEST_PURPOSES = (
	"Purchase",
	"Material Transfer",
	"Material Issue",
	"Asset Transfer",
	"Customer Demo",
	"Borrow",
	"Customer Borrow",
)
ASSET_STATUSES_NOT_AVAILABLE = (
	"Draft",
	"Cancelled",
	"Scrapped",
	"Sold",
	"Capitalized",
	"In Maintenance",
	"Out of Order",
	"Work In Progress",
)


def held_for_inspection_condition(asset):
	"""SQL that keeps out an Asset held for the inspection of its return (Connect Diagnostics, Siwat, 9 Nov 2026). The
	field ``awaiting_inspection`` is made by that app, so a site without it holds no Asset."""
	if not frappe.get_meta("Asset").has_field("awaiting_inspection"):
		return "1=1"
	return f"ifnull({asset}.awaiting_inspection, 0) = 0"


def active_asset_request_condition(asset):
	from erpnext.borrowing.doctype.borrowing.borrowing_core import asset_allocation_returned_condition

	return f"""exists (select 1 from `tabMaterial Request Item` mri
		join `tabMaterial Request` mr on mr.name = mri.parent
		where mri.asset = {asset} and mr.docstatus = 1
		and ((mr.material_request_type = 'Asset Transfer'
			and coalesce(mr.asset_transfer_status, '') not in ('Fulfilled', 'Cancelled'))
		or (mr.material_request_type in ('Customer Demo', 'Borrow', 'Customer Borrow')
			and coalesce(mr.request_progress_status, '') not in ('Returned', 'Closed', 'Cancelled')
			and not exists (select 1 from `tabBorrowing Item` allocation
				join `tabBorrowing` custody on custody.name = allocation.parent
				where custody.material_request = mr.name and custody.docstatus = 1 and custody.loan_type = 'Asset'
				and allocation.material_request_item = mri.name and allocation.asset = mri.asset
				and {asset_allocation_returned_condition()}
			))
		))"""


def is_demo_asset_row(row):
	"""A Demo row is an Asset row once it names an Asset or asks for a Fixed Asset Item; a Stock Item row is lent
	as Stock."""
	if row.get("asset"):
		return True
	if not row.get("item_code"):
		return row.get("item_type") != "Stock Item"
	return not cint(frappe.get_cached_value("Item", row.item_code, "is_stock_item"))


def is_customer_request(request):
	return request.material_request_type in CUSTOMER_REQUEST_TYPES


def is_asset_transfer_request(request):
	return request.material_request_type == ASSET_TRANSFER_TYPE


def is_address_linked_to_customer(address, customer):
	return bool(
		frappe.db.exists(
			"Dynamic Link",
			{
				"parent": address,
				"parenttype": "Address",
				"link_doctype": "Customer",
				"link_name": customer,
			},
		)
	)


def get_default_customer_address(customer):
	if not customer:
		return None

	addresses = [
		get_party_shipping_address("Customer", customer),
		frappe.db.get_value("Customer", customer, "customer_primary_address"),
		get_default_address("Customer", customer, sort_key="is_primary_address"),
	]
	return next(
		(address for address in addresses if address and is_address_linked_to_customer(address, customer)),
		None,
	)


@frappe.whitelist()
def get_default_request_address(customer):
	frappe.has_permission("Customer", "read", doc=customer, throw=True)
	address = get_default_customer_address(customer)
	if address:
		frappe.has_permission("Address", "read", doc=address, throw=True)
	return address


def get_customer_contact_snapshot(contact_name):
	if not contact_name:
		return frappe._dict()

	contact = get_contact_details(contact_name)
	return frappe._dict(
		full_name=contact.get("contact_display"),
		email=contact.get("contact_email"),
		phone=contact.get("contact_phone"),
		mobile=contact.get("contact_mobile"),
	)


def format_contact_display(contact):
	values = [
		contact.get("full_name"),
		contact.get("email"),
		contact.get("phone") or contact.get("mobile"),
	]
	return "<br>".join(value for value in values if value)


def get_customer_delivery_snapshot(
	customer,
	address=None,
	address_display=None,
	contact_person=None,
	contact_display=None,
	contact_email=None,
):
	address = address or get_default_customer_address(customer)
	if address and not is_address_linked_to_customer(address, customer):
		frappe.throw(_("Customer Address must be linked to Customer {0}").format(customer))
	if address and not address_display:
		address_display = get_address_display(address)

	if contact_person and not contact_display:
		contact = get_customer_contact_snapshot(contact_person)
		contact_display = format_contact_display(contact)
		contact_email = contact.email

	return frappe._dict(
		customer_address=address,
		customer_address_display=address_display,
		customer_contact=contact_person,
		customer_contact_display=contact_display,
		customer_contact_email=contact_email,
	)


# Show pickup ahead of other unfulfilled stages when something is ready to receive.
BORROWING_WAITING_STATES = ("Ready for Pickup", "Pending Pick", "Pending Delivery")


class CustomerMaterialRequest(MaterialRequest):
	def is_auto_created_by_reorder(self):
		return bool(
			self.get("auto_created_via_reorder") and frappe.flags.get("in_auto_reorder_material_request")
		)

	def _validate_selects(self):
		"""Permit legacy purposes only while trusted ERPNext reorder code creates the request."""
		purpose = self.material_request_type
		if self.is_auto_created_by_reorder() and purpose not in MATERIAL_REQUEST_PURPOSES:
			self.material_request_type = MATERIAL_REQUEST_PURPOSES[0]
			try:
				super()._validate_selects()
			finally:
				self.material_request_type = purpose
			return
		super()._validate_selects()

	def validate_material_request_type(self):
		if (
			self.material_request_type not in MATERIAL_REQUEST_PURPOSES
			and not self.is_auto_created_by_reorder()
		):
			frappe.throw(_("Purpose must be one of: {0}").format(", ".join(MATERIAL_REQUEST_PURPOSES)))
		if self.is_auto_created_by_reorder():
			return super().validate_material_request_type()
		if self.material_request_type == "Customer Demo":
			if not self.customer:
				frappe.throw(_("Customer is required for Customer Demo requests"))
			return
		if self.material_request_type in BORROW_TYPES:
			# the requester names Items only; each row is lent as Stock or as an Asset (decided by the Stock team)
			return
		if is_asset_transfer_request(self):
			return
		super().validate_material_request_type()

	def before_validate(self):
		purpose = self.material_request_type
		self.uses_responsible_borrowing_warehouse = 0
		self.customer_loan_warehouse = None
		if self.is_auto_created_by_reorder():
			self.clear_loan_recipient_details()
			self.customer_location = None
			self.expected_return_date = None
			self.asset_transfer_status = None
			self.request_progress_status = None
			self.request_remarks = None
			self.asset_source_location = None
			self.asset_item_filter = None
			return

		self.reset_amended_workflow_state()
		if self.get("amended_from") and self.docstatus == 0:
			if is_customer_request(self) and self.get("request_progress_status") == "Cancelled":
				self.request_progress_status = "Draft"
			elif is_asset_transfer_request(self) and self.get("asset_transfer_status") == "Cancelled":
				self.asset_transfer_status = "Draft"

		asset_rows = purpose == "Asset Transfer"
		for row in self.items:
			if asset_rows or (purpose in CUSTOMER_REQUEST_TYPES and is_demo_asset_row(row)):
				if row.asset:
					row.item_code = row.item_code or frappe.db.get_value("Asset", row.asset, "item_code")
				row.from_warehouse = None
				row.warehouse = None
				row.from_storage_location = None
				row.storage_location = None
				row.item_type = "Fixed Asset"
			else:
				row.asset = None
				row.asset_name = None
				row.asset_serial_number = None
				row.source_location = None
				row.target_location = None
				row.item_type = "Stock Item"
				if purpose != "Material Transfer":
					row.from_warehouse = None

		if purpose in CUSTOMER_REQUEST_TYPES:
			self.set_responsible_employee()
			policy = request_policy(self)
			self.uses_responsible_borrowing_warehouse = cint(
				policy.get("uses_responsible_borrowing_warehouse")
			)
			stock_rows = [row for row in self.items if row.item_type == "Stock Item"]
			# the requester gives the Required By date once, or none: the rows then fall due on the request date
			for row in self.items:
				row.schedule_date = row.schedule_date or self.schedule_date or self.transaction_date

		if purpose in BORROW_TYPES:
			self.loan_recipient_type = self.loan_recipient_type or policy.get("borrower_type")
			if recipient_field := policy.get("recipient_field"):
				self.loan_recipient = self.get(recipient_field)
			if self.loan_recipient_type == "Customer":
				self.loan_recipient = self.loan_recipient or self.customer
				self.customer = self.loan_recipient
			else:
				self.clear_customer_details()
			if purpose == "Borrow":
				self.borrow_item_type = self.borrow_item_type or ("Stock Item" if stock_rows else "Asset")
				if self.borrow_item_type not in ("Stock Item", "Asset"):
					frappe.throw(_("Choose Stock Item or Asset as the Borrow Item Type."))
				expected = "Stock Item" if self.borrow_item_type == "Stock Item" else "Fixed Asset"
				if any(row.item_type != expected for row in self.items):
					frappe.throw(
						_("Every item must match Borrow Item Type {0}.").format(self.borrow_item_type)
					)
			else:
				self.borrow_item_type = "Stock Item" if stock_rows else "Asset"
		else:
			self.clear_loan_recipient_details()
			if purpose != "Customer Demo":
				self.clear_customer_details()
				self.recipient_address = None
				self.recipient_address_display = None
				self.customer_location = None
				self.expected_return_date = None

		if purpose in CUSTOMER_REQUEST_TYPES and stock_rows:
			if self.uses_responsible_borrowing_warehouse:
				self.customer_loan_warehouse = responsible_borrowing_warehouse(self, required=self.docstatus == 1)
			elif purpose in BORROW_TYPES:
				self.customer_loan_warehouse = frappe.db.get_value(
					"Company", self.company, "customer_loan_warehouse"
				)
				if not self.customer_loan_warehouse:
					frappe.throw(_("Set Borrowing Warehouse on Company {0}").format(self.company))
			if self.uses_responsible_borrowing_warehouse or purpose in BORROW_TYPES:
				for row in stock_rows:
					row.warehouse = self.customer_loan_warehouse

		if purpose != "Asset Transfer":
			self.asset_transfer_status = None
			self.asset_source_location = None
		if purpose not in ("Asset Transfer", "Customer Demo", "Borrow", "Customer Borrow"):
			self.asset_item_filter = None
		if purpose not in CUSTOMER_REQUEST_TYPES:
			self.request_progress_status = None
			self.request_remarks = None

	def reset_amended_workflow_state(self):
		"""Start an amended request at the workflow's initial draft state."""
		if not self.get("amended_from") or self.docstatus != 0:
			return

		workflow_name = frappe.db.get_value(
			"Workflow", {"document_type": self.doctype, "is_active": 1}, "name"
		)
		if not workflow_name:
			return

		workflow = frappe.get_cached_doc("Workflow", workflow_name)
		state_field = workflow.workflow_state_field
		if not state_field or not self.meta.has_field(state_field):
			return

		draft_states = [state.state for state in workflow.states if cint(state.doc_status) == 0]
		initial_state = next(iter(draft_states), None)
		if initial_state and self.get(state_field) not in draft_states:
			self.set(state_field, initial_state)

	def clear_customer_details(self):
		self.customer = None
		self.contact_person = None
		self.customer_contact_display = None
		self.customer_contact_email = None

	def clear_loan_recipient_details(self):
		self.borrow_item_type = None
		self.loan_recipient_type = None
		self.loan_recipient = None
		self.loan_recipient_location = None
		self.loan_recipient_contact = None
		self.loan_recipient_contact_display = None
		self.loan_recipient_contact_email = None

	def validate(self):
		super().validate()
		if self.material_request_type == "Customer Demo":
			validate_asset_location(self.customer_location)
			self.validate_dates()
			# the requester names the Customer; the Address and the Contact are the Customer's defaults when he gives none
			self.set_default_contact()
			self.validate_customer_contact()
			self.set_delivery_snapshots()
			self.validate_demo_items()
			self.update_progress()
		elif self.material_request_type in BORROW_TYPES:
			validate_asset_location(self.loan_recipient_location)
			self.validate_dates()
			self.validate_loan_recipient()
			self.validate_demo_items()
			self.update_progress()
		elif is_asset_transfer_request(self):
			self.validate_asset_items("Asset Transfer")
			self.update_progress()
		elif self.material_request_type == "Material Transfer":
			self.validate_material_transfer_warehouses()
		elif self.material_request_type == "Material Issue":
			self.validate_material_issue_items()

	def validate_loan_recipient(self):
		expected = request_policy(self).get("borrower_type")
		if expected and self.loan_recipient_type != expected:
			frappe.throw(_("This request requires a {0} Borrower").format(expected))
		if self.loan_recipient_type not in ("Employee", "Customer"):
			frappe.throw(_("Select an Employee or a Customer Borrower Type"))
		if not self.loan_recipient or not frappe.db.exists(self.loan_recipient_type, self.loan_recipient):
			frappe.throw(_("Select a valid {0} Borrower").format(self.loan_recipient_type))
		if (
			self.loan_recipient_type == "Employee"
			and frappe.db.get_value("Employee", self.loan_recipient, "company") != self.company
		):
			frappe.throw(_("The borrowing Employee must belong to Company {0}").format(self.company))

		if self.loan_recipient_type == "Customer":
			self.customer = self.loan_recipient
			self.set_default_contact()
			self.validate_customer_contact()
			self.set_delivery_snapshots()
		else:
			self.customer = None
			if self.recipient_address:
				if not frappe.db.exists("Address", self.recipient_address):
					frappe.throw(_("Recipient Address does not exist"))
				self.recipient_address_display = get_address_display(self.recipient_address)
			if self.loan_recipient_contact:
				if not frappe.db.exists("Contact", self.loan_recipient_contact):
					frappe.throw(_("Recipient Contact does not exist"))
				contact = get_customer_contact_snapshot(self.loan_recipient_contact)
				self.loan_recipient_contact_display = format_contact_display(contact)
				self.loan_recipient_contact_email = contact.email

	def validate_asset_items(self, purpose):
		if not self.items:
			frappe.throw(_("Add at least one Asset"))

		if self._action == "submit":
			for asset_name in sorted({row.asset for row in self.items if row.asset}):
				frappe.db.sql("select name from `tabAsset` where name=%s for update", asset_name)

		seen = set()
		for row in self.items:
			if not row.asset:
				frappe.throw(_("Row {0}: Select an Asset").format(row.idx))
			if row.asset in seen:
				frappe.throw(_("Row {0}: Asset {1} is listed more than once").format(row.idx, row.asset))
			seen.add(row.asset)

			asset = frappe.db.get_value(
				"Asset",
				row.asset,
				["item_code", "company", "docstatus", "status", "location", "demo_loan_status", "custodian"],
				as_dict=True,
				for_update=True,
			)
			if not asset or asset.docstatus != 1 or asset.company != self.company:
				frappe.throw(
					_("Row {0}: Asset must be submitted and belong to Company {1}").format(
						row.idx, self.company
					)
				)
			if asset.status in ASSET_STATUSES_NOT_AVAILABLE:
				frappe.throw(_("Row {0}: {1} Asset cannot be selected").format(row.idx, asset.status))
			if not asset.location:
				frappe.throw(_("Row {0}: Asset must have a current Location").format(row.idx))
			if self.get("asset_source_location") and asset.location != self.get("asset_source_location"):
				frappe.throw(
					_("Row {0}: Asset is not at Source Location {1}").format(
						row.idx, self.get("asset_source_location")
					)
				)
			if asset.demo_loan_status == "With Customer":
				frappe.throw(_("Row {0}: Asset is currently with a Customer").format(row.idx))
			if purpose in ("Borrow", "Customer Borrow", "Customer Demo") and asset.custodian:
				frappe.throw(_("Row {0}: Asset is currently assigned to an Employee").format(row.idx))
			if not frappe.db.get_value("Item", asset.item_code, "is_fixed_asset"):
				frappe.throw(_("Row {0}: Asset must reference a Fixed Asset Item").format(row.idx))
			if self.get("asset_item_filter") and asset.item_code != self.get("asset_item_filter"):
				frappe.throw(_("Row {0}: Asset does not match the Fixed Asset Item filter").format(row.idx))
			if self.has_active_asset_request(row.asset):
				frappe.throw(
					_("Row {0}: Asset is already reserved by another active Material Request").format(row.idx)
				)
			row.item_code = asset.item_code
			row.asset_name = frappe.db.get_value("Asset", row.asset, "asset_name")
			row.asset_serial_number = frappe.db.get_value("Asset", row.asset, "asset_serial_number")
			row.source_location = asset.location
			row.qty = 1
			row.item_type = "Fixed Asset"
			item = frappe.get_cached_value("Item", row.item_code, ["stock_uom"], as_dict=True)
			row.uom = item.stock_uom
			row.stock_uom = item.stock_uom
			row.conversion_factor = 1
			row.schedule_date = row.schedule_date or self.schedule_date
			if purpose == "Asset Transfer":
				if not row.target_location:
					frappe.throw(_("Row {0}: Select a Target Location").format(row.idx))
				if row.target_location == asset.location:
					frappe.throw(
						_("Row {0}: Target Location must differ from the Source Location").format(row.idx)
					)
			elif purpose == "Customer Demo":
				row.target_location = row.target_location or self.customer_location
				if not row.target_location:
					frappe.throw(
						_("Row {0}: Customer Location is required for this Demo Asset").format(row.idx)
					)
			else:
				row.target_location = row.target_location or self.loan_recipient_location
				if self.loan_recipient_type != "Employee" and not row.target_location:
					frappe.throw(
						_("Row {0}: Recipient Location is required for this Asset Borrowing").format(row.idx)
					)
				if row.target_location and row.target_location == asset.location:
					frappe.throw(
						_("Row {0}: Recipient Location must differ from the Source Location").format(row.idx)
					)
			validate_asset_location(row.target_location)

	def has_active_asset_request(self, asset_name):
		from erpnext.borrowing.doctype.borrowing.borrowing_core import (
			asset_allocation_is_returned,
			get_asset_custody_allocations,
			lock_asset,
		)

		lock_asset(asset_name)
		requests = frappe.db.sql(
			"""select mr.name, mr.material_request_type, mri.name as request_item
			from `tabMaterial Request Item` mri join `tabMaterial Request` mr on mr.name = mri.parent
			where mri.asset = %s and mr.name != %s and mr.docstatus = 1
			and ((mr.material_request_type = 'Asset Transfer'
				and coalesce(mr.asset_transfer_status, '') not in ('Fulfilled', 'Cancelled'))
			or (mr.material_request_type in ('Customer Demo', 'Borrow', 'Customer Borrow')
				and coalesce(mr.request_progress_status, '') not in ('Returned', 'Closed', 'Cancelled')))
			for update""",
			(asset_name, self.name or ""),
			as_dict=True,
		)
		allocations = get_asset_custody_allocations(asset_name) if requests else []
		for request in requests:
			if request.material_request_type == "Asset Transfer":
				return True
			matched = [
				row
				for row in allocations
				if row.material_request == request.name and row.material_request_item == request.request_item
			]
			if not matched or any(not asset_allocation_is_returned(row) for row in matched):
				return True
		return False

	def set_delivery_snapshots(self):
		if not self.customer:
			return

		if not self.recipient_address:
			self.recipient_address = get_default_customer_address(self.customer)
		if self.recipient_address:
			if not is_address_linked_to_customer(self.recipient_address, self.customer):
				frappe.throw(_("Customer Address must be linked to Customer {0}").format(self.customer))
			self.recipient_address_display = get_address_display(self.recipient_address)
		else:
			self.recipient_address_display = None

		if self.contact_person:
			contact = get_customer_contact_snapshot(self.contact_person)
			self.customer_contact_email = contact.email
			self.customer_contact_display = format_contact_display(contact)
		else:
			self.customer_contact_email = None
			self.customer_contact_display = None

	def set_responsible_employee(self):
		"""Apply the installed site's responsibility policy."""
		for provider in frappe.get_hooks("borrowing_request_responsibility_policies"):
			frappe.call(provider, request=self)

	def set_default_contact(self):
		"""The Customer's primary Contact when the requester names none (it is optional for him)."""
		if self.customer and not self.contact_person:
			contact = frappe.db.get_value("Customer", self.customer, "customer_primary_contact")
			if contact and frappe.db.exists("Contact", contact):
				self.contact_person = contact

	def validate_customer_contact(self, required=False):
		if required and not self.contact_person:
			frappe.throw(_("Customer Contact is required"))
		if self.contact_person and not frappe.db.exists(
			"Dynamic Link",
			{
				"parent": self.contact_person,
				"parenttype": "Contact",
				"link_doctype": "Customer",
				"link_name": self.customer,
			},
		):
			frappe.throw(_("Customer Contact must be linked to Customer {0}").format(self.customer))

	@frappe.whitelist()
	def get_default_delivery_address(self):
		return get_default_customer_address(self.customer)

	def validate_dates(self):
		if not self.expected_return_date:
			frappe.throw(_("Expected Return Date is required for Customer Demo / Borrowing requests"))
		if self.transaction_date and getdate(self.expected_return_date) < getdate(self.transaction_date):
			frappe.throw(_("Expected Return Date cannot be before Request Date"))

	def validate_demo_items(self):
		"""A Demo or Borrow request names the Items wanted; each row is lent as Stock or as an Asset (Connect Diagnostics,
		Siwat, 5 Nov 2026, relayed by the user: the requester picks the Item Code and the Qty, the Stock team decides
		which Assets supply a Fixed Asset Item). Stock Item rows are validated as a Stock Loan's, the rest as Assets."""
		if not self.items:
			frappe.throw(_("Add at least one Item to the request"))
		stock_rows = [row for row in self.items if row.item_type == "Stock Item"]
		asset_rows = [row for row in self.items if row.item_type != "Stock Item"]
		for row in stock_rows:
			item = frappe.get_cached_value(
				"Item", row.item_code, ["is_stock_item", "stock_uom", "disabled"], as_dict=True
			)
			if not item or not item.is_stock_item or item.disabled:
				frappe.throw(_("Row {0}: Select an enabled Stock Item or Fixed Asset Item").format(row.idx))
			if flt(row.qty) <= 0:
				frappe.throw(_("Row {0}: Qty must be greater than zero").format(row.idx))
			row.uom = row.uom or item.stock_uom
			row.stock_uom = item.stock_uom
			row.conversion_factor = row.conversion_factor or 1
			row.schedule_date = row.schedule_date or self.schedule_date
			# a Stock Item row has no Asset Location: the customer's Location stays on the header (UX WP7)
		if asset_rows:
			rows = self.items
			try:
				self.items = asset_rows
				self.validate_asset_items(self.material_request_type)
			finally:
				self.items = rows

	def validate_stock_loan_items(self):
		if not self.items:
			frappe.throw(_("Add at least one Stock Item to borrow"))
		super().validate_items()
		for row in self.items:
			item = frappe.get_cached_value(
				"Item", row.item_code, ["is_stock_item", "stock_uom"], as_dict=True
			)
			if not item or not item.is_stock_item:
				frappe.throw(_("Row {0}: Stock Borrowings support Stock Items only").format(row.idx))
			row.item_type = "Stock Item"
			row.uom = item.stock_uom
			if flt(row.qty) <= 0:
				frappe.throw(_("Row {0}: Qty must be greater than zero").format(row.idx))
			row.warehouse = self.customer_loan_warehouse

	def validate_material_transfer_warehouses(self):
		for row in self.items:
			if not row.warehouse:
				frappe.throw(_("Row {0}: Select a Target Warehouse").format(row.idx))
			for fieldname, label in (("warehouse", "Target"), ("from_warehouse", "Source")):
				warehouse = row.get(fieldname)
				if warehouse and frappe.db.get_value("Warehouse", warehouse, "company") != self.company:
					frappe.throw(
						_("Row {0}: {1} Warehouse must belong to Company {2}").format(
							row.idx, label, self.company
						)
					)

	def validate_material_issue_items(self):
		for row in self.items:
			if not row.warehouse:
				frappe.throw(_("Row {0}: Select a Source Warehouse.").format(row.idx))
			warehouse = frappe.get_cached_value(
				"Warehouse", row.warehouse, ["company", "is_group"], as_dict=True
			)
			if not warehouse or warehouse.company != self.company or warehouse.is_group:
				frappe.throw(
					_("Row {0}: Select a source warehouse in Company {1}.").format(row.idx, self.company)
				)
			if not frappe.get_cached_value("Item", row.item_code, "is_stock_item"):
				frappe.throw(_("Row {0}: Material Issue requires a Stock Item.").format(row.idx))

	def get_default_warehouse(self, item_code):
		warehouse = frappe.db.get_value(
			"Item Default", {"parent": item_code, "company": self.company}, "default_warehouse"
		)
		if not warehouse:
			warehouse = frappe.get_cached_value("Company", self.company, "default_warehouse")
		if warehouse and frappe.db.get_value("Warehouse", warehouse, "company") == self.company:
			return warehouse
		return None

	def set_title(self):
		if self.title:
			return
		if self.material_request_type == "Asset Transfer" or is_customer_request(self):
			items = [row.asset_name or row.item_name or row.asset or row.item_code for row in self.items]
		else:
			return super().set_title()
		self.title = _("{0} Request for {1}").format(_(self.material_request_type), ", ".join(items[:3]))[
			:100
		]

	def before_submit(self):
		super().before_submit()
		if is_customer_request(self):
			self.validate_demo_items()
		elif is_asset_transfer_request(self):
			self.validate_asset_items(self.material_request_type)
		if is_customer_request(self):
			self.request_progress_status = "Pending"
		elif is_asset_transfer_request(self):
			self.asset_transfer_status = "Pending"

	def before_cancel(self):
		super().before_cancel()
		self.cancel_linked_borrowings()
		self.cancel_linked_asset_movements()

	def cancel_linked_borrowings(self):
		if not is_customer_request(self):
			return

		loan_names = frappe.get_all(
			"Borrowing",
			filters={"material_request": self.name, "docstatus": 1},
			pluck="name",
			order_by="modified desc",
		)
		for loan_name in loan_names:
			self.cancel_linked_document("Borrowing", loan_name)

	def cancel_linked_asset_movements(self):
		if not (is_customer_request(self) or is_asset_transfer_request(self)):
			return

		movement_names = frappe.get_all(
			"Asset Movement",
			filters={
				"reference_doctype": self.doctype,
				"reference_name": self.name,
				"docstatus": 1,
			},
			pluck="name",
			order_by="transaction_date desc, modified desc",
		)
		for movement_name in movement_names:
			self.cancel_linked_document("Asset Movement", movement_name)

	def cancel_linked_document(self, doctype, name):
		doc = frappe.get_doc(doctype, name)
		ignore_linked_doctypes = doc.get("ignore_linked_doctypes") or ()
		if isinstance(ignore_linked_doctypes, str):
			ignore_linked_doctypes = (ignore_linked_doctypes,)
		doc.ignore_linked_doctypes = tuple(set(ignore_linked_doctypes) | {self.doctype})
		doc.cancel()

	def on_submit(self):
		super().on_submit()
		if is_customer_request(self) or is_asset_transfer_request(self):
			self.update_progress()

	def on_cancel(self):
		super().on_cancel()
		if is_customer_request(self):
			self.db_set("request_progress_status", "Cancelled")
		elif is_asset_transfer_request(self):
			self.db_set("asset_transfer_status", "Cancelled")
		if self.meta.has_field("workflow_state"):
			self.db_set("workflow_state", "")

	def update_request_status(self):
		status = "Cancelled" if self.docstatus == 2 else "Draft" if self.docstatus == 0 else "Pending"
		if is_customer_request(self):
			if self.request_progress_status not in ("On Hold", "Closed") or status == "Cancelled":
				self.request_progress_status = status
		elif is_asset_transfer_request(self):
			self.asset_transfer_status = status

	def update_status(self, status):
		if is_customer_request(self) or is_asset_transfer_request(self):
			frappe.throw(_("Status actions are not available for this Material Request type"))
		return super().update_status(status)

	def update_progress(self):
		if not is_customer_request(self) and not is_asset_transfer_request(self):
			return
		if self.docstatus != 1:
			self.update_request_status()
			return
		if is_customer_request(self):
			self.update_borrowing_progress()
			return

		is_transfer = is_asset_transfer_request(self)
		child_doctype = "Material Request Item"
		child_field = "request_item"
		rows = self.items
		fulfilled_total = returned_total = requested_total = 0
		for row in rows:
			requested_total += flt(row.qty)
			entries = frappe.db.sql(
				f"""select am.name, am.purpose, count(ami.name) as qty from `tabAsset Movement Item` ami
				join `tabAsset Movement` am on am.name=ami.parent
				where ami.{child_field}=%s and am.docstatus=1
				and am.reference_doctype='Material Request' and am.reference_name=%s
				group by am.name, am.purpose order by am.transaction_date desc, am.modified desc""",
				(row.name, self.name),
				as_dict=True,
			)
			row.fulfilled_qty = sum(flt(entry.qty) for entry in entries if entry.purpose == "Transfer")
			row.returned_qty = (
				sum(flt(entry.qty) for entry in entries if entry.purpose == "Receipt")
				if not is_transfer
				else 0
			)
			row.outstanding_qty = max(flt(row.fulfilled_qty) - flt(row.returned_qty), 0)
			row.asset_movement = entries[0].name if entries else None
			fulfilled_total += flt(row.fulfilled_qty)
			returned_total += flt(row.returned_qty)
			row.status = self.get_row_status(row)
			if row.name and self.docstatus == 1:
				frappe.db.set_value(
					child_doctype,
					row.name,
					{
						"fulfilled_qty": row.fulfilled_qty,
						"returned_qty": row.returned_qty,
						"outstanding_qty": row.outstanding_qty,
						"status": row.status,
						"asset_movement": row.get("asset_movement"),
					},
				)
		if is_customer_request(self) and self.request_progress_status not in ("On Hold", "Closed"):
			if not fulfilled_total:
				self.request_progress_status = "Pending"
			elif fulfilled_total < requested_total:
				self.request_progress_status = "Partially Fulfilled"
			else:
				if returned_total >= fulfilled_total:
					self.request_progress_status = "Returned"
				else:
					self.request_progress_status = "Fulfilled"
		elif is_transfer:
			if fulfilled_total >= requested_total:
				self.asset_transfer_status = "Fulfilled"
			elif fulfilled_total:
				self.asset_transfer_status = "Partially Fulfilled"
			else:
				self.asset_transfer_status = "Pending"

	def update_borrowing_progress(self):
		from erpnext.borrowing.doctype.borrowing.borrowing_core import transaction_is_received

		# an Asset loan of units converted from the stock loan (source_conversion) records custody, not fulfilment
		loan_items = frappe.db.sql(
			"""select cli.name, cli.material_request_item, cli.qty, cli.issued_qty, cli.returned_qty,
				cli.outstanding_qty, l.status, l.delivery_note, l.asset_movement, l.stock_entry, l.name as borrowing
				from `tabBorrowing Item` cli
			join `tabBorrowing` l on l.name = cli.parent
			where l.material_request = %s and l.docstatus = 1
			and coalesce(l.source_conversion, '') = ''
			order by l.creation desc, l.name desc""",
			self.name,
			as_dict=True,
		)
		request_field = "material_request_item"
		child_doctype = "Material Request Item"
		rows = self.items
		by_request_row = {}
		for loan_item in loan_items:
			by_request_row.setdefault(loan_item.get(request_field), []).append(loan_item)

		fulfilled_total = returned_total = requested_total = 0
		for row in rows:
			loan_rows = by_request_row.get(row.name, [])
			issued_rows = [
				item
				for item in loan_rows
				if transaction_is_received(item.delivery_note, item.asset_movement)
				or (
					item.stock_entry
					and frappe.db.get_value("Stock Entry", item.stock_entry, "docstatus") == 1
				)
			]
			row.fulfilled_qty = sum(
				flt(item.issued_qty if item.stock_entry and not item.delivery_note else item.qty)
				for item in issued_rows
			)
			row.returned_qty = sum(flt(item.returned_qty) for item in loan_rows)
			row.outstanding_qty = sum(flt(item.outstanding_qty) for item in issued_rows)
			row.delivery_note = next((item.delivery_note for item in loan_rows if item.delivery_note), None)
			row.stock_entry = next((item.stock_entry for item in loan_rows if item.stock_entry), None)
			row.asset_movement = next(
				(item.asset_movement for item in loan_rows if item.asset_movement), None
			)
			row.borrowing = next((item.borrowing for item in loan_rows), None)
			row.status = self.get_row_status(row)
			if row.status == "Returned" and round(flt(row.fulfilled_qty), 9) < round(flt(row.qty), 9):
				row.status = "Partially Fulfilled"
			elif row.status == "Pending" and any(item.status == "Ready for Pickup" for item in loan_rows):
				row.status = "Ready for Pickup"
			requested_total += flt(row.qty)
			fulfilled_total += flt(row.fulfilled_qty)
			returned_total += flt(row.returned_qty)
			if row.name:
				frappe.db.set_value(
					child_doctype,
					row.name,
					{
						"fulfilled_qty": row.fulfilled_qty,
						"returned_qty": row.returned_qty,
						"outstanding_qty": row.outstanding_qty,
						"status": row.status,
						"delivery_note": row.delivery_note,
						"stock_entry": row.stock_entry,
						"asset_movement": row.asset_movement,
						"borrowing": row.borrowing,
					},
				)

		if self.request_progress_status in ("On Hold", "Closed"):
			return
		loan_states = {item.status for item in loan_items}
		# the request shows the Borrowing's own stage while it is picked or delivered (Siwat, 18 Nov 2026)
		waiting = next((state for state in BORROWING_WAITING_STATES if state in loan_states), None)
		if not fulfilled_total:
			self.request_progress_status = waiting or "Pending"
		elif fulfilled_total < requested_total:
			self.request_progress_status = "Partially Fulfilled"
		else:
			if loan_states and loan_states.issubset({"Returned", "Closed"}):
				self.request_progress_status = "Closed" if "Closed" in loan_states else "Returned"
			elif returned_total or loan_states.intersection({"Partially Returned", "Closed", "Returned"}):
				self.request_progress_status = "Partially Returned"
			else:
				self.request_progress_status = "Fulfilled"

	def get_row_status(self, row):
		if not row.fulfilled_qty:
			return "Pending"
		if row.returned_qty >= row.fulfilled_qty:
			return "Returned"
		if row.returned_qty:
			return "Partially Returned"
		if row.fulfilled_qty < row.qty:
			return "Partially Fulfilled"
		return "Fulfilled"

	@frappe.whitelist()
	def get_post_submit_actions(self):
		self.reload()
		self.check_permission("read")
		actions = frappe._dict(
			asset_movement=False,
			stock_borrowing=False,
			asset_borrowing=False,
		)
		if self.docstatus != 1:
			return actions
		if is_asset_transfer_request(self):
			actions.asset_movement = frappe.has_permission("Asset Movement", "create") and any(
				flt(row.qty) - flt(row.fulfilled_qty) > 0 for row in self.items
			)
			return actions
		if is_customer_request(self) and frappe.has_permission("Borrowing", "create"):
			from erpnext.borrowing.doctype.borrowing.borrowing_core import get_borrowing_actions

			loan_actions = get_borrowing_actions(self)
			actions.stock_borrowing = loan_actions.stock_loan
			actions.asset_borrowing = loan_actions.asset_loan
		return actions

	@frappe.whitelist()
	def make_borrowing(self, loan_type):
		self.reload()
		if self.docstatus != 1 or self.material_request_type not in (
			"Customer Demo",
			"Borrow",
			"Customer Borrow",
		):
			frappe.throw(_("Submit a Customer Demo, Borrow or Customer Borrow Material Request first"))
		from erpnext.borrowing.doctype.borrowing.borrowing_core import make_borrowing_from_request

		return make_borrowing_from_request(self, loan_type)

	@frappe.whitelist()
	def make_asset_movement(self):
		self.reload()
		self.check_permission("read")
		frappe.has_permission("Asset Movement", "create", throw=True)
		if self.docstatus != 1:
			frappe.throw(_("Submit the request before creating an Asset Movement"))
		if is_asset_transfer_request(self):
			return self.make_asset_transfer_movement()
		if self.material_request_type in ("Customer Demo", "Borrow", "Customer Borrow"):
			frappe.throw(_("Create Asset Movements from the Borrowing"))
		frappe.throw(_("Asset Movements can only be created from Asset Transfer requests"))

	def make_asset_transfer_movement(self):
		if self.asset_transfer_status == "Cancelled":
			frappe.throw(_("Cancelled Asset Transfer requests cannot create an Asset Movement"))
		movement = frappe.new_doc("Asset Movement")
		movement.company = self.company
		movement.purpose = "Transfer"
		movement.reference_doctype = "Material Request"
		movement.reference_name = self.name
		transfer_rows = []
		for row in self.items:
			if row.asset and flt(row.fulfilled_qty) < flt(row.qty):
				transfer_rows.append(row)

		asset_names = list({row.asset for row in transfer_rows})
		asset_details = (
			{
				asset.name: asset
				for asset in frappe.get_all(
					"Asset",
					filters={"name": ["in", asset_names]},
					fields=["name", "asset_name", "asset_serial_number", "is_demo_asset", "demo_loan_status"],
				)
			}
			if asset_names
			else {}
		)

		for row in transfer_rows:
			asset = asset_details.get(row.asset) or frappe._dict()
			movement.append(
				"assets",
				{
					"asset": row.asset,
					"asset_name": asset.asset_name,
					"asset_serial_number": asset.asset_serial_number,
					"is_demo_asset": asset.is_demo_asset,
					"demo_loan_status": asset.demo_loan_status,
					"request_item": row.name,
					"asset_item_code": row.item_code,
					"source_location": row.source_location,
					"target_location": row.target_location,
				},
			)
		if not movement.assets:
			frappe.throw(_("There are no unfulfilled Assets on this request"))
		return movement


def get_available_assets(item_code, company, demo_only=False, location=None, exclude_custodian=True):
	"""Find available assets; demo_only is retained for existing callers and no longer restricts eligibility."""
	filters = [
		"a.company=%s",
		"a.docstatus=1",
		"a.status not in ('Draft','Cancelled','Sold','Scrapped','Capitalized','In Maintenance','Out of Order','Work In Progress')",
	]
	values = [company]
	if item_code:
		filters.append("a.item_code=%s")
		values.append(item_code)
	if location:
		filters.append("a.location=%s")
		values.append(location)
	if exclude_custodian:
		filters.append("ifnull(a.custodian, '') = ''")
	return frappe.db.sql(
		f"""select a.name, a.asset_name, a.item_code, a.location from `tabAsset` a
		where {" and ".join(filters)}
		and exists (select 1 from `tabItem` item where item.name=a.item_code and item.is_fixed_asset=1)
		and ifnull(a.demo_loan_status, 'Available') = 'Available'
		and {held_for_inspection_condition("a")}
		and not {active_asset_request_condition("a.name")}
		order by name""",
		values,
		as_dict=True,
	)


@frappe.whitelist()
def get_asset_request_details(
	asset_name: str,
	company: str,
	material_request_type: str,
	item_code: str | None = None,
	acquisition_method: str | None = None,
):
	"""Physical picker metadata for a selectable Asset; never expose its accounting record."""
	if material_request_type not in ("Asset Transfer", "Customer Demo", "Borrow", "Customer Borrow"):
		frappe.throw(_("Select an Asset Transfer, Demo or Asset Borrowing request."))
	if acquisition_method not in (None, "", "Ready Asset", "Wait Return"):
		frappe.throw(_("Select an Asset acquisition method."))
	if acquisition_method == "Wait Return" and material_request_type != "Customer Demo":
		frappe.throw(_("Waiting for return is available only for Customer Demo."))
	frappe.has_permission("Company", "select", doc=company, throw=True)
	frappe.has_permission("Asset", "select", doc=asset_name, throw=True)
	asset = frappe.db.get_value(
		"Asset",
		asset_name,
		[
			"name",
			"asset_name",
			"asset_serial_number",
			"item_code",
			"company",
			"location",
			"docstatus",
			"status",
			"is_demo_asset",
			"demo_loan_status",
			"custodian",
		],
		as_dict=True,
	)
	if (
		not asset
		or asset.company != company
		or asset.docstatus != 1
		or (item_code and item_code != asset.item_code)
	):
		frappe.throw(_("Select a submitted Asset matching the requested company and model."))
	waiting = material_request_type == "Customer Demo" and acquisition_method == "Wait Return"
	unavailable = {"Draft", "Cancelled", "Sold", "Scrapped", "Capitalized", "Work In Progress"}
	if not waiting:
		unavailable.update({"In Maintenance", "Out of Order"})
	if asset.status in unavailable or not asset.location:
		frappe.throw(_("This Asset is not available for the selected acquisition method."))
	from erpnext.borrowing.doctype.borrowing.borrowing_core import asset_awaiting_inspection

	if not waiting and material_request_type != "Asset Transfer" and asset_awaiting_inspection(asset.name):
		frappe.throw(_("Asset {0} is waiting for the inspection of its return.").format(asset.name))
	if not waiting and (
		asset.demo_loan_status == "With Customer"
		or (material_request_type != "Asset Transfer" and asset.custodian)
	):
		frappe.throw(_("This Asset is still assigned to another borrower."))
	frappe.has_permission("Item", "select", doc=asset.item_code, throw=True)
	item = frappe.db.get_value(
		"Item", asset.item_code, ["is_fixed_asset", "disabled", "stock_uom"], as_dict=True
	)
	if not item or not item.is_fixed_asset or item.disabled:
		frappe.throw(_("Select an enabled Fixed Asset Item."))
	return {
		"name": asset.name,
		"asset_name": asset.asset_name,
		"asset_serial_number": asset.asset_serial_number,
		"item_code": asset.item_code,
		"company": asset.company,
		"location": asset.location,
		"stock_uom": item.stock_uom,
	}


@frappe.whitelist()
def get_assets_for_material_request(company, location, item_code=None):
	"""Return available Fixed Assets at the selected Source Location."""
	frappe.has_permission("Asset", "select", throw=True)
	frappe.has_permission("Company", "select", doc=company, throw=True)
	if not location or not frappe.db.exists("Location", location):
		frappe.throw(_("Select a valid Source Location"))
	if item_code and not frappe.db.get_value("Item", item_code, "is_fixed_asset"):
		frappe.throw(_("The Item filter must be a Fixed Asset Item"))
	assets = get_available_assets(item_code, company, location=location, exclude_custodian=False)
	asset_names = [asset.name for asset in assets]
	assets = frappe.get_list(
		"Asset",
		filters={"name": ["in", asset_names or [""]]},
		fields=["name", "asset_name", "asset_serial_number", "item_code", "location"],
		order_by="name asc",
	)
	for asset in assets:
		asset.stock_uom = frappe.get_cached_value("Item", asset.item_code, "stock_uom")
	return assets


@frappe.whitelist()
@frappe.validate_and_sanitize_search_inputs
def asset_query(doctype, txt, searchfield, start, page_len, filters, as_dict=False):
	"""Search available Fixed Asset records for Material Request asset rows."""
	frappe.has_permission("Asset", "select", throw=True)
	filters = frappe._dict(filters or {})
	if (
		not filters.company
		or not frappe.db.exists("Company", filters.company)
		or filters.material_request_type
		not in ("Asset Transfer", "Customer Demo", "Borrow", "Customer Borrow")
	):
		return []
	frappe.has_permission("Company", "select", doc=filters.company, throw=True)

	from erpnext.controllers.queries import get_match_cond

	conditions = [
		"tabAsset.company=%(company)s",
		"tabAsset.docstatus=1",
		"tabAsset.status not in ('Draft', 'Cancelled', 'Sold', 'Scrapped', 'Capitalized', 'In Maintenance', 'Out of Order', 'Work In Progress')",
		"tabItem.is_fixed_asset=1",
		"ifnull(tabAsset.demo_loan_status, 'Available')='Available'",
		held_for_inspection_condition("tabAsset")
		if filters.material_request_type != "Asset Transfer"
		else "1=1",
		f"not {active_asset_request_condition('tabAsset.name')}",
	]
	if filters.material_request_type in BORROW_TYPES:
		conditions.append("ifnull(tabAsset.custodian, '')=''")
	values = {"company": filters.company, "txt": f"%{txt}%", "start": start, "page_len": page_len}
	if filters.item_code:
		conditions.append("tabAsset.item_code=%(item_code)s")
		values["item_code"] = filters.item_code
	if filters.location:
		conditions.append("tabAsset.location=%(location)s")
		values["location"] = filters.location
	conditions.append(
		"(tabAsset.name like %(txt)s or tabAsset.asset_name like %(txt)s or tabAsset.asset_serial_number like %(txt)s)"
	)
	match_condition = get_match_cond("Asset")
	result_fields = (
		"tabAsset.name, tabAsset.asset_serial_number, tabAsset.asset_name, "
		"tabAsset.item_code, tabAsset.location, tabItem.stock_uom"
		if as_dict
		else "tabAsset.name, tabAsset.asset_name, tabAsset.item_code, tabAsset.location"
	)
	return frappe.db.sql(
		f"""select {result_fields}
		from `tabAsset` tabAsset inner join `tabItem` tabItem on tabItem.name=tabAsset.item_code
		where {" and ".join(conditions)} {match_condition}
		order by tabAsset.name limit %(page_len)s offset %(start)s""",
		values,
		as_dict=as_dict,
	)


def get_assets_due_soon(item_code, company):
	days = frappe.db.get_value("Company", company, "customer_demo_return_lookahead_days") or 0
	return frappe.db.sql(
		"""select a.name, a.asset_name, a.location, am.customer, am.expected_return_date
		from `tabAsset` a join `tabAsset Movement Item` ami on ami.asset = a.name
		join `tabAsset Movement` am on am.name = ami.parent
		join `tabMaterial Request` cdlr on cdlr.name=am.reference_name and am.reference_doctype='Material Request'
		where a.item_code = %s and a.company = %s and am.docstatus = 1 and am.purpose='Transfer' and cdlr.material_request_type='Customer Demo'
		and am.customer is not null and a.demo_loan_status = 'With Customer'
		and am.expected_return_date between CURDATE() and DATE_ADD(CURDATE(), INTERVAL %s DAY)
		and not exists (select 1 from `tabAsset Movement Item` ami2 join `tabAsset Movement` am2 on am2.name = ami2.parent
		where ami2.asset = a.name and am2.docstatus = 1 and (am2.transaction_date > am.transaction_date
		or (am2.transaction_date = am.transaction_date and am2.modified > am.modified)))
		order by am.expected_return_date""",
		(item_code, company, days),
		as_dict=True,
	)


def validate_stock_entry_request(doc, method=None):
	linked_rows = [row for row in doc.get("items", []) if row.get("material_request_item")]
	if not linked_rows:
		return
	request_names = {
		row.material_request
		or frappe.db.get_value("Material Request Item", row.material_request_item, "parent")
		for row in linked_rows
	}
	if len(linked_rows) != len(doc.get("items", [])) or len(request_names) != 1:
		requests = [frappe.get_doc("Material Request", name) for name in request_names if name]
		if not any(is_customer_request(request) for request in requests):
			return
		frappe.throw(_("Customer Demo / Borrowing Stock Entries must link every row to one Material Request"))
	request_name = next(iter(request_names))
	if not request_name:
		return
	request = frappe.get_doc("Material Request", request_name)
	if not is_customer_request(request):
		return
	from erpnext.borrowing.stock_issue import is_issue, validate_issue

	if is_issue(doc):
		validate_issue(doc, frappe.get_doc("Borrowing", doc.borrowing))
		return
	frappe.throw(
		_("Customer Demo and Borrow stock must use the Borrowing Delivery Note workflow, not a Stock Entry")
	)
