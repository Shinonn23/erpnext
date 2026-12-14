"""Date-effective Asset department policy, enabled by the use_asset_register hook."""

import frappe
from frappe import _
from frappe.utils import cint, flt, getdate

POSTABLE_STATUSES = ("Ready", "Department Changed")


def policy_enabled():
	return bool(frappe.get_hooks("use_asset_register"))


def get_department_movements(asset, for_update=False):
	return frappe.db.sql(
		"""select am.transaction_date, ami.source_department, ami.target_department
		from `tabAsset Movement Item` ami join `tabAsset Movement` am on am.name=ami.parent
		where ami.asset=%s and am.company=%s and am.docstatus=1
		and am.purpose='Reassignment' and ifnull(ami.change_department, 0)=1
		order by am.transaction_date, am.modified, am.name, ami.idx"""
		+ (" for update" if for_update else ""),
		(asset.name, asset.company),
		as_dict=True,
	)


def get_asset_department(asset, posting_date, movements=None):
	"""Return the assigned department on the accounting date, including explicit clears.

	A dated baseline applies from department_from_date. Undated legacy Assets use
	the first submitted department movement's source, never an HR assignment.
	"""
	if isinstance(asset, str):
		asset = frappe.get_doc("Asset", asset)
	date = getdate(posting_date)
	movements = get_department_movements(asset) if movements is None else movements
	baseline_date = asset.get("department_from_date")
	if baseline_date:
		department = asset.get("initial_department") if date >= getdate(baseline_date) else None
	else:
		department = movements[0].source_department if movements else asset.get("department")
	for movement in movements:
		if getdate(movement.transaction_date) > date:
			break
		if not baseline_date or getdate(movement.transaction_date) >= getdate(baseline_date):
			department = movement.target_department
	return department or None


def department_error(department, company):
	if not department:
		return _("Set the initial Department and effective date, or submit a Department reassignment.")
	values = frappe.db.get_value("Department", department, ["company", "is_group", "disabled"], as_dict=True)
	if not values:
		return _("Assigned Department no longer exists.")
	if values.company != company:
		return _("Assigned Department belongs to another Company.")
	if cint(values.disabled) or cint(values.is_group):
		return _("Assigned Department must be active and a leaf Department.")


def depreciation_treatment_error(asset):
	from erpnext.assets.doctype.asset.asset import is_expensed_asset

	if is_expensed_asset(asset):
		return _("Expensed Assets cannot be depreciated.")
	if asset.get("register_treatment") == "Pending Review":
		return _("Resolve the Asset accounting treatment before depreciation.")


def get_review_context(asset, for_update=False):
	return dict(
		movements=get_department_movements(asset, for_update=for_update),
		employee_department=frappe.db.get_value(
			"Employee",
			{"name": asset.get("custodian"), "company": asset.company, "status": "Active"},
			"department",
		)
		if asset.get("custodian")
		else None,
		department_errors={},
		treatment_error=depreciation_treatment_error(asset),
	)


def get_department_review(asset, posting_date, context=None):
	context = get_review_context(asset) if context is None else context
	department = get_asset_department(asset, posting_date, context["movements"])
	if department not in context["department_errors"]:
		context["department_errors"][department] = department_error(department, asset.company)
	error = context["treatment_error"] or context["department_errors"][department]
	hr_department = context["employee_department"]
	changed = bool(hr_department and hr_department != department)
	if context["treatment_error"]:
		status = "Pending Review"
	elif error:
		status = "Missing Department"
	else:
		status = "Department Changed" if changed else "Ready"
	return dict(
		department=department,
		employee_department=hr_department,
		status=status,
		reason=error
		or (
			_("Current Employee Department differs. Depreciation uses the Asset assignment.")
			if changed
			else ""
		),
	)


def validate_department_transfer(doc, method=None):
	if not policy_enabled() or doc.docstatus == 2 or doc.get("purpose") != "Reassignment":
		return
	for row in doc.get("assets") or []:
		if not cint(row.get("change_department")):
			continue
		baseline_date = frappe.db.get_value("Asset", row.asset, "department_from_date")
		if baseline_date and getdate(doc.transaction_date) < getdate(baseline_date):
			frappe.throw(_("Reassignment cannot predate the Asset department baseline."))
		if row.get("target_department"):
			error = department_error(row.target_department, doc.company)
			if error:
				frappe.throw(_("Asset {0}: {1}").format(row.asset, error))


def existing_depreciation_journal(asset, posting_date, finance_book=None, exclude=None, for_update=False):
	"""Include drafts so workflows/retries cannot create another charge for a date."""
	rows = frappe.db.sql(
		"""select distinct je.name, je.docstatus from `tabJournal Entry` je
		join `tabJournal Entry Account` a on a.parent=je.name
		where a.reference_type='Asset' and a.reference_name=%s
		and je.voucher_type='Depreciation Entry' and je.docstatus<2
		and je.posting_date=%s and ifnull(je.finance_book,'')=%s
		and je.name!=%s and ifnull(je.reversal_of,'')=''
		and not exists (select 1 from `tabJournal Entry` rev where rev.reversal_of=je.name and rev.docstatus=1)"""
		+ (" for update" if for_update else ""),
		(asset, posting_date, finance_book or "", exclude or ""),
		as_dict=True,
	)
	return rows[0] if rows else None


def _validate_charge(asset, doc, rows):
	"""A manual journal must never reduce the Asset twice for one scheduled row."""
	from erpnext.assets.doctype.asset.depreciation import get_credit_debit_accounts_for_asset
	from erpnext.assets.doctype.asset_depreciation_schedule.asset_depreciation_schedule import (
		get_depr_schedule,
	)

	credit_account, debit_account = get_credit_debit_accounts_for_asset(asset.asset_category, asset.company)
	debits = [row for row in rows if row.account == debit_account and flt(row.debit) > 0]
	credits = [row for row in rows if row.account == credit_account and flt(row.credit) > 0]
	if (
		len(rows) != 2
		or len(debits) != 1
		or len(credits) != 1
		or flt(debits[0].debit) != flt(credits[0].credit)
	):
		frappe.throw(_("Use one balanced depreciation charge per Asset on the configured accounts."))
	precision = debits[0].precision("debit")
	amount = flt(debits[0].debit, precision)
	if asset.calculate_depreciation:
		due = [
			row
			for row in get_depr_schedule(asset.name, "Active", doc.finance_book) or []
			if not row.journal_entry and getdate(row.schedule_date) == getdate(doc.posting_date)
		]
		if len(due) != 1 or amount != flt(due[0].depreciation_amount, precision):
			frappe.throw(
				_("Use the exact unposted schedule date and amount for Asset {0}.").format(asset.name)
			)
	elif asset.is_fully_depreciated or amount > flt(asset.value_after_depreciation, precision):
		frappe.throw(_("Depreciation exceeds the remaining value of Asset {0}.").format(asset.name))


def validate_depreciation_journal(doc, method=None):
	if (
		not policy_enabled()
		or doc.get("voucher_type") != "Depreciation Entry"
		or doc.docstatus == 2
		or getattr(doc, "_action", None) == "cancel"
		or doc.get("reversal_of")
	):
		return
	assets = sorted(
		{
			row.reference_name
			for row in doc.get("accounts") or []
			if row.get("reference_type") == "Asset" and row.get("reference_name")
		}
	)
	for name in assets:
		# Same lock as Asset Movement and the scheduler; held until request commit.
		frappe.db.sql("select name from `tabAsset` where name=%s for update", name)
		asset = frappe.get_doc("Asset", name, for_update=True)
		if asset.company != doc.company:
			frappe.throw(_("Asset {0} belongs to another Company.").format(name))
		if asset.docstatus != 1:
			frappe.throw(_("Submit the Asset before depreciation."))
		if asset.get("status") in ("Sold", "Scrapped", "Capitalized", "Cancelled"):
			frappe.throw(_("This Asset is no longer available for depreciation."))
		if doc.docstatus == 1 and getdate(doc.posting_date) > getdate():
			frappe.throw(_("Only due depreciation can be posted."))
		if asset.get("available_for_use_date") and getdate(doc.posting_date) < getdate(
			asset.available_for_use_date
		):
			frappe.throw(_("Depreciation cannot precede the available-for-use date."))
		if not asset.get("register_treatment") and (
			not asset.get("calculate_depreciation")
			or not frappe.db.exists(
				"Asset Depreciation Schedule", {"asset": name, "docstatus": 1, "status": "Active"}
			)
		):
			frappe.throw(_("Review the legacy Asset accounting treatment before manual depreciation."))
		review = get_department_review(asset, doc.posting_date, get_review_context(asset, for_update=True))
		if review["status"] not in POSTABLE_STATUSES:
			frappe.throw(_("Asset {0}: {1}").format(name, review["reason"]))
		if existing_depreciation_journal(
			name, doc.posting_date, doc.get("finance_book"), doc.name, for_update=True
		):
			frappe.throw(
				_(
					"A depreciation Journal Entry already exists for Asset {0} on this date and Finance Book."
				).format(name)
			)
		rows = [
			row
			for row in doc.accounts
			if row.get("reference_type") == "Asset" and row.get("reference_name") == name
		]
		if doc.docstatus == 1:
			_validate_charge(asset, doc, rows)
		for row in rows:
			if frappe.get_cached_value("Account", row.account, "root_type") in ("Expense", "Income"):
				row.department = review["department"]
		if review["status"] == "Department Changed" and not doc.flags.get("from_asset_schedule"):
			frappe.msgprint(_("Asset {0}: {1}").format(name, review["reason"]), indicator="orange")
