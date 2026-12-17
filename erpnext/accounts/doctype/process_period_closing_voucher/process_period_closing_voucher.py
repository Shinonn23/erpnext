# Copyright (c) 2025, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

from datetime import timedelta

import frappe
from frappe import _, qb
from frappe.model.document import Document
from frappe.query_builder.functions import Count, Max, Min, Sum
from frappe.utils import get_datetime
from frappe.utils.scheduler import is_scheduler_inactive

from erpnext.accounts.doctype.account_closing_balance.account_closing_balance import (
	make_closing_entries,
)
from erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher import (
	get_gl_entry_dimension_fields,
)
from erpnext.accounts.doctype.period_closing_voucher.period_closing_voucher import has_balance


class ProcessPeriodClosingVoucher(Document):
	# begin: auto-generated types
	# This code is auto-generated. Do not modify anything in this block.

	from typing import TYPE_CHECKING

	if TYPE_CHECKING:
		from frappe.types import DF

		from erpnext.accounts.doctype.process_period_closing_voucher_detail.process_period_closing_voucher_detail import (
			ProcessPeriodClosingVoucherDetail,
		)

		amended_from: DF.Link | None
		bs_closing_balance: DF.JSON | None
		normal_balances: DF.Table[ProcessPeriodClosingVoucherDetail]
		p_l_closing_balance: DF.JSON | None
		parent_pcv: DF.Link
		status: DF.Literal["Queued", "Running", "Paused", "Completed", "Cancelled"]
		z_opening_balances: DF.Table[ProcessPeriodClosingVoucherDetail]
	# end: auto-generated types

	def on_discard(self):
		self.db_set("status", "Cancelled")

	def validate(self):
		self.validate_parent_pcv()
		if frappe.db.get_value(
			self.doctype,
			{"parent_pcv": self.parent_pcv, "docstatus": ["!=", 2], "name": ["!=", self.name]},
			for_update=True,
		):
			frappe.throw(_("A Process Period Closing Voucher already exists for {0}").format(self.parent_pcv))

		self.status = "Queued"
		self.populate_processing_tables()

	def validate_processing(self, statuses):
		if self.docstatus != 1:
			frappe.throw(_("Process Period Closing Voucher must be submitted before processing"))

		if self.status not in statuses:
			return False

		self.validate_parent_pcv()
		return True

	def validate_parent_pcv(self):
		pcv = frappe.get_doc("Period Closing Voucher", self.parent_pcv)
		if pcv.docstatus != 1:
			frappe.throw(_("Period Closing Voucher {0} must be submitted before processing").format(pcv.name))

		if (
			pcv.gle_processing_status == "Completed"
			or frappe.db.exists(
				"GL Entry", {"voucher_type": pcv.doctype, "voucher_no": pcv.name, "is_cancelled": 0}
			)
			or frappe.db.exists("Account Closing Balance", {"period_closing_voucher": pcv.name})
		):
			frappe.throw(_("Period Closing Voucher {0} has already been processed").format(pcv.name))

	def populate_processing_tables(self):
		self.generate_pcv_dates()
		self.generate_opening_balances_dates()

	def get_dates(self, start, end):
		return [start + timedelta(days=x) for x in range((end - start).days + 1)]

	def generate_pcv_dates(self):
		self.normal_balances = []
		pcv = frappe.get_doc("Period Closing Voucher", self.parent_pcv)

		dates = self.get_dates(get_datetime(pcv.period_start_date), get_datetime(pcv.period_end_date))
		for x in dates:
			self.append(
				"normal_balances",
				{"processing_date": x, "status": "Queued", "report_type": "Profit and Loss"},
			)
			self.append(
				"normal_balances", {"processing_date": x, "status": "Queued", "report_type": "Balance Sheet"}
			)

	def generate_opening_balances_dates(self):
		self.z_opening_balances = []

		pcv = frappe.get_doc("Period Closing Voucher", self.parent_pcv)
		if pcv.is_first_period_closing_voucher():
			gl = qb.DocType("GL Entry")
			min = qb.from_(gl).select(Min(gl.posting_date)).run()[0][0]
			max = qb.from_(gl).select(Max(gl.posting_date)).run()[0][0]

			dates = self.get_dates(get_datetime(min), get_datetime(max))
			for x in dates:
				self.append(
					"z_opening_balances",
					{"processing_date": x, "status": "Queued", "report_type": "Balance Sheet"},
				)

	def on_submit(self):
		start_pcv_processing(self.name)

	def on_cancel(self):
		cancel_pcv_processing(self.name)


def initialize_parallel_threads(docname: str):
	threads = 4
	timeout = frappe.db.get_single_value("Accounts Settings", "pcv_job_timeout") or 3600
	ppcvd = qb.DocType("Process Period Closing Voucher Detail")

	frappe.db.set_value("Process Period Closing Voucher", docname, "status", "Running")

	if normal_balances := (
		qb.from_(ppcvd)
		.select(ppcvd.name, ppcvd.processing_date, ppcvd.report_type, ppcvd.parentfield)
		.where(ppcvd.parent.eq(docname) & ppcvd.status.eq("Queued"))
		.orderby(ppcvd.parentfield, ppcvd.idx, ppcvd.processing_date)
		.limit(threads)
		.for_update(skip_locked=True)
		.run(as_dict=True)
	):
		if not is_scheduler_inactive():
			for x in normal_balances:
				frappe.db.set_value(
					"Process Period Closing Voucher Detail",
					x.name,
					"status",
					"Running",
				)
				frappe.enqueue(
					method="erpnext.accounts.doctype.process_period_closing_voucher.process_period_closing_voucher.process_individual_date",
					queue="long",
					timeout=timeout,
					is_async=True,
					enqueue_after_commit=True,
					docname=docname,
					row_name=x.name,
					date=x.processing_date,
					report_type=x.report_type,
					parentfield=x.parentfield,
				)
			# keep transaction on PPCV and PPCVD short
			# prevents concurrency errors - REPEATABLE READ
			if not frappe.in_test:
				frappe.db.commit()  # nosemgrep
	else:
		schedule_next_date(docname)


@frappe.whitelist(methods=["POST"])
def start_pcv_processing(docname: str):
	# checked before the status is read: otherwise an unentitled caller learns it from whether this throws.
	frappe.has_permission("Process Period Closing Voucher", "write", doc=docname, throw=True)

	if frappe.get_lazy_doc("Process Period Closing Voucher", docname).validate_processing(
		["Queued", "Running"]
	):
		initialize_parallel_threads(docname)


@frappe.whitelist(methods=["POST"])
def pause_pcv_processing(docname: str):
	frappe.has_permission("Process Period Closing Voucher", ptype="write", doc=docname, throw=True)
	if not frappe.get_lazy_doc("Process Period Closing Voucher", docname).validate_processing(["Running"]):
		return

	ppcv = qb.DocType("Process Period Closing Voucher")
	qb.update(ppcv).set(ppcv.status, "Paused").where(ppcv.name.eq(docname)).run()

	# If a date is stuck in 'Running' state, this will allow it to procced.
	if queued_dates := frappe.db.get_all(
		"Process Period Closing Voucher Detail",
		filters={"parent": docname, "status": ["in", ["Queued", "Running"]]},
		pluck="name",
	):
		ppcvd = qb.DocType("Process Period Closing Voucher Detail")
		qb.update(ppcvd).set(ppcvd.status, "Paused").where(ppcvd.name.isin(queued_dates)).run()


@frappe.whitelist(methods=["POST"])
def cancel_pcv_processing(docname: str):
	frappe.has_permission("Process Period Closing Voucher", ptype="cancel", doc=docname, throw=True)
	if frappe.db.get_value("Process Period Closing Voucher", docname, "docstatus") != 2:
		frappe.throw(_("Cancel the Process Period Closing Voucher document to stop processing"))

	ppcv = qb.DocType("Process Period Closing Voucher")
	qb.update(ppcv).set(ppcv.status, "Cancelled").where(ppcv.name.eq(docname)).run()

	if queued_dates := frappe.db.get_all(
		"Process Period Closing Voucher Detail",
		filters={"parent": docname, "status": ["in", ["Queued", "Running", "Paused"]]},
		pluck="name",
	):
		ppcvd = qb.DocType("Process Period Closing Voucher Detail")
		qb.update(ppcvd).set(ppcvd.status, "Cancelled").where(ppcvd.name.isin(queued_dates)).run()


@frappe.whitelist(methods=["POST"])
def resume_pcv_processing(docname: str):
	frappe.has_permission("Process Period Closing Voucher", ptype="write", doc=docname, throw=True)
	if not frappe.get_lazy_doc("Process Period Closing Voucher", docname).validate_processing(
		["Paused", "Running"]
	):
		return

	ppcv = qb.DocType("Process Period Closing Voucher")
	qb.update(ppcv).set(ppcv.status, "Running").where(ppcv.name.eq(docname)).run()

	if paused_dates := frappe.db.get_all(
		"Process Period Closing Voucher Detail",
		filters={"parent": docname, "status": "Paused"},
		pluck="name",
	):
		ppcvd = qb.DocType("Process Period Closing Voucher Detail")
		qb.update(ppcvd).set(ppcvd.status, "Queued").where(ppcvd.name.isin(paused_dates)).run()
		start_pcv_processing(docname)
	else:
		# If a parent doc is stuck in 'Running' state, will allow it to proceed.
		schedule_next_date(docname)


@frappe.whitelist(methods=["POST"])
def schedule_next_date(docname: str):
	# marks a row Running and enqueues a long job, so it needs the same write check as the sibling controls
	frappe.has_permission("Process Period Closing Voucher", ptype="write", doc=docname, throw=True)
	if not frappe.get_lazy_doc("Process Period Closing Voucher", docname).validate_processing(["Running"]):
		return

	timeout = frappe.db.get_single_value("Accounts Settings", "pcv_job_timeout") or 3600
	ppcvd = qb.DocType("Process Period Closing Voucher Detail")

	if to_process := (
		qb.from_(ppcvd)
		.select(ppcvd.name, ppcvd.processing_date, ppcvd.report_type, ppcvd.parentfield)
		.where(ppcvd.parent.eq(docname) & ppcvd.status.eq("Queued"))
		.orderby(ppcvd.parentfield, ppcvd.idx, ppcvd.processing_date)
		.limit(1)
		.for_update(skip_locked=True)
		.run(as_dict=True)
	):
		if not is_scheduler_inactive():
			frappe.db.set_value(
				"Process Period Closing Voucher Detail",
				to_process[0].name,
				"status",
				"Running",
			)
			# keep transaction on PPCV and PPCVD short
			# prevents concurrency errors - REPEATABLE READ
			if not frappe.in_test:
				frappe.db.commit()  # nosemgrep

			frappe.enqueue(
				method="erpnext.accounts.doctype.process_period_closing_voucher.process_period_closing_voucher.process_individual_date",
				queue="long",
				timeout=timeout,
				is_async=True,
				enqueue_after_commit=True,
				docname=docname,
				row_name=to_process[0].name,
				date=to_process[0].processing_date,
				report_type=to_process[0].report_type,
				parentfield=to_process[0].parentfield,
			)
	else:
		ppcvd = qb.DocType("Process Period Closing Voucher Detail")
		total_no_of_dates = (
			qb.from_(ppcvd).select(Count(ppcvd.star)).where(ppcvd.parent.eq(docname)).run()[0][0]
		)
		completed = (
			qb.from_(ppcvd)
			.select(Count(ppcvd.star))
			.where(ppcvd.parent.eq(docname) & ppcvd.status.eq("Completed"))
			.run()[0][0]
		)
		# Ensure both normal and opening balances are processed for all dates
		if total_no_of_dates == completed:
			from erpnext.accounts.doctype.process_payment_reconciliation.process_payment_reconciliation import (
				is_job_running,
			)

			job_name = f"summarize_{docname}"
			if not is_job_running(job_name):
				frappe.enqueue(
					method="erpnext.accounts.doctype.process_period_closing_voucher.process_period_closing_voucher.summarize_and_post_ledger_entries",
					queue="long",
					timeout=timeout,
					is_async=True,
					job_name=job_name,
					enqueue_after_commit=True,
					docname=docname,
				)


def make_dict_json_compliant(dimension_wise_balance) -> dict:
	"""
	convert tuple -> str
	JSON doesn't support dictionary with tuple keys
	"""
	converted_dict = {}
	for k, v in dimension_wise_balance.items():
		str_key = [str(x) for x in k]
		str_key = ",".join(str_key)
		converted_dict[str_key] = v

	return converted_dict


def get_consolidated_balances(pcv, daily_balances, report_type):
	balances = frappe._dict()
	dimensions = pcv.accounting_dimension_fields
	required_fields = set(dimensions) | {
		"account",
		"account_currency",
		"debit",
		"credit",
		"debit_in_account_currency",
		"credit_in_account_currency",
	}
	for daily in daily_balances:
		if daily.report_type != report_type:
			continue
		rows = frappe.parse_json(daily.closing_balance)
		# Older workers grouped away standard dimensions. Read the original entries for that day.
		if not isinstance(rows, list) or any(
			not isinstance(row, dict) or required_fields - row.keys() for row in rows
		):
			rows = get_daily_closing_balances(
				pcv.company, daily.processing_date, report_type, daily.parentfield, dimensions
			)
		for row in rows:
			pcv.set_account_balance_dict(frappe._dict(row), balances)
	return balances


def summarize_and_post_ledger_entries(docname):
	from erpnext.accounts.general_ledger import make_gl_entries

	pcv_name = frappe.db.get_value("Process Period Closing Voucher", docname, "parent_pcv")
	pcv = frappe.get_doc("Period Closing Voucher", pcv_name, for_update=True)
	ppcv = frappe.get_doc("Process Period Closing Voucher", docname, for_update=True)
	daily_balances = ppcv.normal_balances + ppcv.z_opening_balances
	if (
		pcv.docstatus != 1
		or ppcv.status != "Running"
		or any(row.status != "Completed" for row in daily_balances)
	):
		return

	# A legacy worker could commit the journals before marking the process complete.
	if frappe.db.exists(
		"GL Entry", {"voucher_type": pcv.doctype, "voucher_no": pcv.name, "is_cancelled": 0}
	) or frappe.db.exists("Account Closing Balance", {"period_closing_voucher": pcv.name}):
		frappe.throw(
			_("Closing entries already exist for {0}. Review them before you resume processing.").format(
				pcv.name
			)
		)

	pcv.get_accounting_dimension_fields()
	pl_balances = get_consolidated_balances(pcv, ppcv.normal_balances, "Profit and Loss")
	bs_balances = get_consolidated_balances(pcv, daily_balances, "Balance Sheet")

	gl_entries = pcv.get_pcv_gl_entries(pl_balances)
	if gl_entries:
		make_gl_entries(gl_entries, merge_entries=False)

	closing_entries = pcv.get_account_closing_balances(bs_balances)
	make_closing_entries(closing_entries, pcv.name, pcv.company, pcv.period_end_date)

	frappe.db.set_value("Period Closing Voucher", pcv.name, "gle_processing_status", "Completed")
	frappe.db.set_value(
		"Process Period Closing Voucher",
		docname,
		{
			"p_l_closing_balance": frappe.json.dumps(make_dict_json_compliant(pl_balances)),
			"bs_closing_balance": frappe.json.dumps(make_dict_json_compliant(bs_balances)),
			"status": "Completed",
		},
	)


def get_daily_closing_balances(company, date, report_type, parentfield, dimensions):
	accounts = frappe.db.get_all(
		"Account", filters={"company": company, "report_type": report_type}, pluck="name"
	)
	gle = qb.DocType("GL Entry")
	dimension_columns = [gle[field] for field in dimensions]
	return (
		qb.from_(gle)
		.select(
			gle.account,
			*dimension_columns,
			Sum(gle.debit).as_("debit"),
			Sum(gle.credit).as_("credit"),
			Sum(gle.debit_in_account_currency).as_("debit_in_account_currency"),
			Sum(gle.credit_in_account_currency).as_("credit_in_account_currency"),
			gle.account_currency,
		)
		.where(
			(gle.company == company)
			& (gle.is_cancelled == 0)
			& (gle.posting_date == date)
			& (gle.voucher_type != "Period Closing Voucher")
			& gle.account.isin(accounts)
			& (gle.is_opening == ("Yes" if parentfield == "z_opening_balances" else "No"))
		)
		.groupby(gle.account, *dimension_columns)
		.run(as_dict=True)
	)


def process_individual_date(docname: str, row_name, date, report_type, parentfield):
	if not frappe.get_lazy_doc("Process Period Closing Voucher", docname).validate_processing(["Running"]):
		return

	current_date_status = frappe.db.get_value(
		"Process Period Closing Voucher Detail",
		row_name,
		"status",
	)
	if current_date_status != "Running":
		return

	pcv_name = frappe.db.get_value("Process Period Closing Voucher", docname, "parent_pcv")
	company = frappe.db.get_value("Period Closing Voucher", pcv_name, "company")

	dimensions = get_gl_entry_dimension_fields()
	res = get_daily_closing_balances(company, date, report_type, parentfield, dimensions)

	# save results
	frappe.db.set_value(
		"Process Period Closing Voucher Detail",
		row_name,
		"closing_balance",
		frappe.json.dumps(res),
	)

	frappe.db.set_value(
		"Process Period Closing Voucher Detail",
		row_name,
		"status",
		"Completed",
	)
	# commit heavy computation before touching PPCV or PPCVD
	if not frappe.in_test:
		frappe.db.commit()  # nosemgrep

	# chain call
	schedule_next_date(docname)
