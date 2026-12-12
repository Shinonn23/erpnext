import frappe
import urllib3
from frappe import _
from frappe.model.meta import get_field_precision
from frappe.utils import cint, flt

from erpnext.regional.thailand.custom.advance_vat import (
	ADVANCE_FOR,
	ADVANCE_VAT,
	advance_vat_pairs,
	is_editable_state,
	order_references,
)
from erpnext.regional.thailand.custom.company_branch import (
	get_company_branch_snapshot,
	normalise_company_branch_code,
)

urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

# vouchers that point at the tax invoices made from them (Tax Invoice Record / row Tax Invoice)
TAX_INVOICE_SOURCE_DOCTYPES = (
	"Sales Invoice",
	"Purchase Invoice",
	"Payment Entry",
	"Journal Entry",
	"Expense Claim",
)
# the child tables that carry a Tax Invoice link next to the vouchers' headers
TAX_INVOICE_ROW_DOCTYPES = (
	"Journal Entry Tax Invoice Detail",
	"Purchase Invoice Tax Invoice Detail",
	"Expense Claim Tax Invoice Detail",
)
# child table fieldname of each voucher doctype
TAX_INVOICE_ROW_FIELDS = {
	"Journal Entry": "tax_invoice_details",
	"Purchase Invoice": "splitted_tax_invoices",
	"Expense Claim": "splitted_tax_invoices",
}
LINK_FIELDS = ("tax_invoice_ref_type", "tax_invoice_ref")
SPLIT_ROW_DOCTYPES = {
	"Purchase Invoice": "Purchase Invoice Tax Invoice Detail",
	"Expense Claim": "Expense Claim Tax Invoice Detail",
}


def get_thai_tax_settings(company):
	settings = frappe.get_single("Thai Tax Settings")
	accounts = list(filter(lambda x: x.company == company, settings.company_accounts))
	if not accounts:
		frappe.throw(
			_("Please set up {0} for company {1}").format(
				frappe.utils.get_link_to_form("Thai Tax Settings", "Thai Tax Settings"),
				company,
			)
		)
	return accounts[0]


@frappe.whitelist()
def get_thai_tax_accounts(company):
	"""The company's VAT accounts from Thai Tax Settings, for the form popups ({} when not set up)."""
	settings = frappe.get_cached_doc("Thai Tax Settings")
	row = next((x for x in settings.company_accounts if x.company == company), None)
	if not row:
		return {}
	return {
		field: row.get(field)
		for field in (
			"sales_tax_account",
			"sales_tax_account_undue",
			"purchase_tax_account",
			"purchase_tax_account_undue",
		)
	}


@frappe.whitelist()
def get_withholding_category_choices(company, date=None, direction="Pay"):
	"""Withholding categories set up for the direction (Applies To, and its account for the company), the rate valid
	on the date and the Thai type of income (the PND3/PND53 line), for the "what is withheld" popup."""
	from erpnext.regional.thailand.custom.withholding import get_withholding_choices

	return get_withholding_choices(company, date, direction)


def create_tax_invoice_on_gl_tax(doc, method):
	if doc.flags.from_repost:
		return
	# Check if the voucher is a tax invoice related doctypes
	if doc.voucher_type not in [
		"Sales Invoice",
		"Purchase Invoice",
		"Payment Entry",
		"Expense Claim",
		"Journal Entry",
	]:
		return

	from erpnext.regional.thailand.runtime import is_enabled

	if not is_enabled(doc.company):
		return
	# Resolve settings only for supported vouchers in an enabled company.
	setting = get_thai_tax_settings(doc.company)
	doctype = False
	tax_amount = 0.0

	voucher = frappe.get_doc(doc.voucher_type, doc.voucher_no)

	is_return = False
	if doc.voucher_type in ["Sales Invoice", "Purchase Invoice"]:
		is_return = voucher.is_return  # Case Debit/Credit Note
	if doc.voucher_type == "Journal Entry":
		is_return = voucher.reversal_of and True or False
	if doc.voucher_type == "Payment Entry":
		# money paid back to a customer (or received back from a supplier) reverses VAT: a credit note refunded
		is_return = (voucher.payment_type, voucher.party_type) in (
			("Pay", "Customer"),
			("Receive", "Supplier"),
		)
	sign = is_return and -1 or 1
	# Tax amount, use Dr/Cr to ensure it support every case
	if doc.account in [setting.sales_tax_account, setting.purchase_tax_account]:
		tax_amount = doc.credit - doc.debit
		if (tax_amount > 0 and not is_return) or (tax_amount < 0 and is_return):
			doctype = "Sales Tax Invoice"
		if (tax_amount < 0 and not is_return) or (tax_amount > 0 and is_return):
			doctype = "Purchase Tax Invoice"
		tax_amount = abs(tax_amount) * sign
		if setting.sales_tax_account != setting.purchase_tax_account:
			# the account says which tax invoice, the side its sign: a debit on output VAT (a credit on input VAT)
			# reduces it, as a credit note does, also on a Journal Entry that is not a reversal (owner, 22-10-2026)
			if doc.account == setting.sales_tax_account:
				doctype, tax_amount = "Sales Tax Invoice", doc.credit - doc.debit
			else:
				doctype, tax_amount = "Purchase Tax Invoice", doc.debit - doc.credit
			sign = -1 if tax_amount < 0 else 1
	if doctype:
		if voucher.docstatus == 2:
			tax_amount = 0
		if tax_amount != 0:
			# Base amount, use base amount from origin document
			if voucher.doctype == "Expense Claim":
				if voucher.split_tax_invoice:
					base_amount = sum(x.tax_base_amount for x in voucher.splitted_tax_invoices)
				else:
					base_amount = voucher.base_amount_overwrite or voucher.total_sanctioned_amount
			elif voucher.doctype == "Sales Invoice":
				base_amount = voucher.base_net_total
			elif voucher.doctype == "Purchase Invoice":
				if voucher.split_tax_invoice:
					base_amount = sum(x.tax_base_amount for x in voucher.splitted_tax_invoices)
				else:
					base_amount = voucher.base_net_total
			elif voucher.doctype == "Payment Entry":
				base_amount = voucher.tax_base_amount
			elif voucher.doctype == "Journal Entry":
				# If clear_undue_tax is not checked, return
				if not voucher.create_tax_invoice:
					return
				# For Journal Entry, use Tax Invoice Detail table as voucher
				voucher = frappe.get_doc("Journal Entry Tax Invoice Detail", doc.voucher_detail_no)
				base_amount = voucher.tax_base_amount
			base_amount = abs(base_amount) * sign
			# Validate base amount
			tax_rate = frappe.get_cached_value("Account", doc.account, "tax_rate")
			if abs((base_amount * tax_rate / 100) - tax_amount) > 0.2:
				if voucher.doctype not in ["Sales Invoice", "Purchase Invoice"]:
					frappe.throw(
						_(
							"Tax should be {}% of the base amount<br/>"
							"<b>Note:</b> To correct base amount, fill in Tax Base Amount.".format(tax_rate)
						)
					)
				else:
					# Overwrite base amount for case of separated tax percent in sales/purchase invoice
					base_amount = sum(
						tax.net_amount for tax in voucher.taxes if tax.account_head == doc.account
					)
			if voucher.get("split_tax_invoice", False):
				# Use Split Tax Invoice Table
				tinvs = create_tax_invoice(doc, doctype, base_amount, tax_amount, voucher, True)
				validate_splitted_tax_invoices(voucher, setting.purchase_tax_account)
				for tinv in tinvs:
					tinv = update_voucher_tinv(doctype, voucher, tinv, True)
					tinv.submit()
					link_voucher_to_tax_invoice(doc, voucher, tinv)
			else:
				[tinv] = create_tax_invoice(doc, doctype, base_amount, tax_amount, voucher)
				tinv = update_voucher_tinv(doctype, voucher, tinv)
				tinv.submit()
				link_voucher_to_tax_invoice(doc, voucher, tinv)


def link_voucher_to_tax_invoice(gl, voucher, tinv):
	"""Point the source of a submitted tax invoice back at it: the Journal Entry Tax Invoice Detail row
	(named by the GL Entry), the split row of a Purchase Invoice / Expense Claim, else the voucher header
	(a Payment Entry that makes several tax invoices keeps the first; the others show in Connections).
	Written straight to the database: the voucher is submitted and not saved again."""
	link = {"tax_invoice_ref_type": tinv.doctype, "tax_invoice_ref": tinv.name}
	voucher_type = tinv.voucher_type or (gl and gl.voucher_type)
	if voucher_type == "Journal Entry":
		row = gl and gl.voucher_detail_no
		if row:
			frappe.db.set_value("Journal Entry Tax Invoice Detail", row, link, update_modified=False)
	elif tinv.get("splitted_tax_invoice") and voucher_type in SPLIT_ROW_DOCTYPES:
		frappe.db.set_value(
			SPLIT_ROW_DOCTYPES[voucher_type], tinv.splitted_tax_invoice, link, update_modified=False
		)
	elif voucher_type and tinv.voucher_no:
		if not frappe.db.get_value(voucher_type, tinv.voucher_no, "tax_invoice_ref"):
			frappe.db.set_value(voucher_type, tinv.voucher_no, link, update_modified=False)
			# the voucher being submitted (zero tax Sales Invoice) is saved again by the caller: keep the link
			if getattr(voucher, "doctype", None) == voucher_type and voucher.get("name") == tinv.voucher_no:
				voucher.update(link)


def validate_splitted_tax_invoices(voucher, tax_account):
	tax_amount = 0
	for tax in voucher.taxes:
		if tax.account_head == tax_account:
			tax_amount += tax.get("base_tax_amount") or tax.tax_amount
	splitted_tax_amount = 0
	for tax in voucher.splitted_tax_invoices:
		splitted_tax_amount += tax.tax_amount
	# Check if tax amount in 2 tables are equal
	if abs(tax_amount - splitted_tax_amount) > 0.1:
		frappe.throw(
			_(
				"Document Tax amount and Splitted Tax Invoice are not equal<br/>"
				"- Tax amount in Tax Invoice: {0}<br/>"
				"- Tax amount in Splitted Tax Invoice: {1}"
			).format(tax_amount, splitted_tax_amount)
		)


def create_tax_invoice(doc, doctype, base_amount, tax_amount, voucher, split_tax_invoice=False):
	tinv_dict = {}
	# For sales invoice / purchase invoice / payment and journal entry, we can get the party from GL
	gl = frappe.db.get_all(
		"GL Entry",
		filters={
			"voucher_type": doc.voucher_type,
			"voucher_no": doc.voucher_no,
			"party": ["!=", ""],
		},
		fields=["party", "party_type"],
	)
	party = gl and gl[0].get("party")
	if doc.voucher_type == "Journal Entry":
		if doctype == "Sales Tax Invoice":
			party = voucher.customer or party
			if not party:
				frappe.throw(
					_(
						"<b>Customer is required for Sales Tax Invoice!</b><br/>"
						"Please edit accounting entry with Tax account and choose <b>Customer</b> under Overwrite Tax invoice section."
					)
				)
		if doctype == "Purchase Tax Invoice":
			party = voucher.supplier or party
			if not party:
				frappe.throw(
					_(
						"<b>Supplier is required for Purchase Tax Invoice!</b><br/>"
						"Please edit accounting entry with Tax account and choose <b>Supplier</b> under Overwrite Tax invoice section."
					)
				)
		je = frappe.get_doc(doc.voucher_type, doc.voucher_no)
		if je.for_payment:
			tinv_dict.update(
				{
					"against_voucher_type": "Payment Entry",
					"against_voucher": je.for_payment,
				}
			)
	# Case Payment Entry, party must be of type customer/supplier only
	if doc.voucher_type == "Payment Entry" and doc.party_type == "Employee":
		party = voucher.supplier
	# Case expense claim, partner should be supplier, not employee
	if doc.voucher_type == "Expense Claim" and not voucher.split_tax_invoice:
		party = voucher.supplier
	if not party:
		frappe.throw(_("Please fill in Supplier for Purchase Tax Invoice"))
	# Create Tax Invoice, freezing our branch (code, tax id) as it is now
	company_tax_address = voucher_company_tax_address(doc.voucher_type, voucher)
	tinv_dict.update(get_company_branch_snapshot(doc.company, company_tax_address))
	tinv_dict.update(
		{
			"company_tax_address": company_tax_address,
			"doctype": doctype,
			"company": doc.company,
			"gl_entry": doc.name,
			# the Journal Entry row it came from (the row of a split invoice is named below)
			"voucher_detail_no": doc.voucher_detail_no if doc.voucher_type == "Journal Entry" else None,
			"tax_amount": tax_amount,
			"tax_base": base_amount,
			"party": party,
		}
	)
	if not split_tax_invoice:
		tinv = frappe.get_doc(tinv_dict)
		tinv.insert(ignore_permissions=True)
		return [tinv]
	else:
		tinvs = []
		for tax in voucher.splitted_tax_invoices:
			if tax.tax_amount > 0:
				tinv_dict.update(
					{
						"party": tax.supplier,
						"tax_amount": tax.tax_amount,
						"tax_base": tax.tax_base_amount,
						"number": tax.tax_invoice_number,
						"date": tax.tax_invoice_date,
						"report_date": tax.tax_invoice_date,
						"splitted_tax_invoice": tax.name,
						"voucher_detail_no": tax.name,
					}
				)
				tinvs.append(frappe.get_doc(tinv_dict).insert(ignore_permissions=True))
		return tinvs


def voucher_company_tax_address(voucher_type, voucher):
	"""The company branch address a voucher is filed under (None when it has none)."""
	# From Sales Invoice and Purchase Invoice, use voucher address
	if voucher_type == "Sales Invoice":
		return voucher.get("company_address")
	if voucher_type == "Purchase Invoice":
		return voucher.get("billing_address")
	# From Payment Entry, Expense Claim and Journal Entry (its tax invoice detail row)
	return voucher.get("company_tax_address")


def update_voucher_tinv(doctype, voucher, tinv, split_tax_invoice=False):
	# Set company tax address
	tinv.company_tax_address = voucher_company_tax_address(tinv.voucher_type, voucher)
	if not tinv.company_tax_address:
		frappe.throw(_("No Company Billing/Tax Address"))

	# Use data in tax detail table
	if split_tax_invoice:
		return tinv

	# Sales Invoice - use Sales Tax Invoice as Tax Invoice
	# Purchase Invoice - use Bill No as Tax Invoice
	if doctype == "Sales Tax Invoice":
		# a Journal Entry's voucher is its Tax Invoice Detail row, which has no company
		setting = get_thai_tax_settings(voucher.get("company") or tinv.company)
		if (
			setting.create_sales_taxinv_on_zero_tax
			and setting.get("manual_keyin_sales_taxinv_on_zero_tax")
			and tinv.tax_amount == 0
		):
			# Manual mode: behave like Purchase Tax Invoice — use user-provided number and date
			if not (voucher.tax_invoice_number and voucher.tax_invoice_date):
				frappe.throw(_("Please enter Tax Invoice Number / Tax Invoice Date"))
			tinv.number = voucher.tax_invoice_number
			tinv.report_date = tinv.date = voucher.tax_invoice_date
		else:
			# Auto mode (default): derive number and date from generated Tax Invoice
			voucher.tax_invoice_number = tinv.name
			voucher.tax_invoice_date = tinv.date
			tinv.report_date = tinv.date
	if doctype == "Purchase Tax Invoice":
		tinv.months_delayed = cint(voucher.get("months_delayed"))
		if not (voucher.tax_invoice_number and voucher.tax_invoice_date):
			frappe.throw(_("Please enter Tax Invoice Number / Tax Invoice Date"))
		voucher.save()
		tinv.number = voucher.tax_invoice_number
		tinv.report_date = tinv.date = voucher.tax_invoice_date
	voucher.save()
	tinv.save()
	return tinv


def get_company_tax_address(company):
	"""The company's own address, chosen deterministically when it has several (branches): the head office
	(branch code 00000), else the only address. Billing, then primary, only break a tie between several
	head offices (or between addresses when none is a head office). Disabled addresses count only when the
	company has no enabled one. None when there is no address or nothing tells them apart."""

	def company_addresses(enabled_only):
		filters = [
			["is_your_company_address", "=", 1],
			["Dynamic Link", "link_doctype", "=", "Company"],
			["Dynamic Link", "link_name", "=", company],
		]
		if enabled_only:
			filters.append(["disabled", "=", 0])
		return frappe.db.get_all(
			"Address",
			filters=filters,
			fields=["name", "address_type", "branch_code", "is_primary_address"],
			distinct=True,
			order_by="name",
		)

	pool = company_addresses(True) or company_addresses(False)
	head_offices = [a for a in pool if normalise_company_branch_code(a.get("branch_code")) == "00000"]
	pool = head_offices or pool
	for matches in (
		lambda a: a.get("address_type") == "Billing",
		lambda a: a.get("is_primary_address"),
	):
		if len(pool) == 1:
			break
		found = [a for a in pool if matches(a)]
		if found:
			pool = found
	return pool[0]["name"] if len(pool) == 1 else None


# reference doctype -> its company branch address field
BRANCH_ADDRESS_FIELDS = {
	"Sales Invoice": "company_address",
	"Sales Order": "company_address",
	"Purchase Invoice": "billing_address",
	"Purchase Order": "billing_address",
	"Expense Claim": "company_tax_address",
	"Journal Entry": "company_tax_address",
}


def referenced_company_addresses(doc):
	"""The branch addresses of the invoices, orders and claims a Payment Entry refers to (blanks ignored)."""
	addresses = set()
	for ref in doc.get("references") or []:
		field = BRANCH_ADDRESS_FIELDS.get(ref.reference_doctype)
		if not field:
			continue
		address = frappe.db.get_value(ref.reference_doctype, ref.reference_name, field)
		if address:
			addresses.add(address)
	return addresses


def validate_company_address(doc, method):
	"""A Payment Entry belongs to one branch: that of the documents it settles, else the head office.
	Each branch files its own VAT, so a payment spanning several branches is refused."""
	addresses = referenced_company_addresses(doc)
	if len(addresses) > 1:
		frappe.throw(
			_(
				"Receipt covers invoices of different company branches ({0}). "
				"Please make a separate Payment Entry for each branch."
			).format(", ".join(sorted(addresses)))
		)
	if addresses:
		(doc.company_tax_address,) = addresses
	elif not doc.company_tax_address:
		doc.company_tax_address = get_company_tax_address(doc.company)


def copy_supplier_invoice_to_tax_invoice(doc, method=None):
	"""A Purchase Invoice with input VAT takes the Supplier Invoice No / Date as its Tax Invoice Number / Date while
	those are empty, so the clerk types the pair once (the supplier's invoice is normally the tax invoice)."""
	if doc.docstatus != 0 or doc.get("split_tax_invoice") or doc.get("tax_invoice_number"):
		return
	if not doc.get("bill_no") or not doc.get("taxes"):
		return
	tax_account = get_thai_tax_settings(doc.company).purchase_tax_account
	if not tax_account or not any(tax.account_head == tax_account for tax in doc.taxes):
		return
	doc.tax_invoice_number = doc.bill_no
	if not doc.get("tax_invoice_date"):
		doc.tax_invoice_date = doc.get("bill_date") or doc.get("posting_date")


def validate_tax_invoice(doc, method=None):
	"""Purchase Invoice and Expense Claim (before_submit): input VAT needs the supplier's tax invoice number.
	It is a posting requirement, not a draft one: a Draft (e.g. mapped from a Purchase Receipt) may be saved
	without it and the person completes it before submitting. Reads the taxes of the document being submitted."""
	# If taxes contain tax account, tax invoice is required.
	setting = get_thai_tax_settings(doc.company)
	tax_account = setting.purchase_tax_account
	has_vat = False
	for tax in doc.get("taxes") or []:
		if tax.account_head == tax_account:
			has_vat = True
			break
	if not doc.get("split_tax_invoice"):
		if has_vat and not doc.get("tax_invoice_number"):
			frappe.throw(_("This document require Tax Invoice Number"))
		if not has_vat and doc.get("tax_invoice_number"):
			frappe.throw(_("This document has no due VAT, please remove Tax Invoice Number"))
	else:
		if has_vat and not doc.get("splitted_tax_invoices"):
			frappe.throw(_("This document require Tax Invoice Number(s)"))
		if not has_vat and doc.get("splitted_tax_invoices"):
			frappe.throw(_("This document has no due VAT, please remove Tax Invoice Number(s)"))


def validate_sales_tax_invoice_zero_tax(doc, method):
	"""When manual key-in is enabled, require Tax Invoice Number/Date on zero-tax Sales Invoices."""
	setting = get_thai_tax_settings(doc.company)
	if not (setting.create_sales_taxinv_on_zero_tax and setting.get("manual_keyin_sales_taxinv_on_zero_tax")):
		return
	zero_taxes = [t for t in doc.taxes if (t.account_head == setting.sales_tax_account and t.tax_amount == 0)]
	if zero_taxes:
		if not doc.tax_invoice_number:
			frappe.throw(_("This document requires Tax Invoice Number"))
		if not doc.tax_invoice_date:
			frappe.throw(_("This document requires Tax Invoice Date"))


@frappe.whitelist()
def to_clear_undue_tax(dt, dn):
	frappe.get_doc(dt, dn).check_permission("read")
	frappe.has_permission("Journal Entry", "create", throw=True)
	if is_tax_invoice_exists(dt, dn):
		return False
	if not make_clear_vat_journal_entry(dt, dn):
		return False
	return True


def is_tax_invoice_exists(dt, dn):
	doc = frappe.get_doc(dt, dn)
	# a receipt from a customer settles a Sales Invoice: its VAT makes a Sales Tax Invoice
	tax_invoice = "Sales Tax Invoice" if doc.get("party_type") == "Customer" else "Purchase Tax Invoice"
	ptax = frappe.get_all(
		tax_invoice,
		or_filters={"voucher_no": doc.name, "against_voucher": doc.name},
		pluck="name",
	)
	return True if ptax else False


@frappe.whitelist()
def make_clear_vat_journal_entry(dt, dn):
	doc = frappe.get_doc(dt, dn)
	doc.check_permission("read")
	frappe.has_permission("Journal Entry", "create", throw=True)
	tax = get_thai_tax_settings(doc.company)
	je = frappe.new_doc("Journal Entry")
	je.entry_type = "Journal Entry"
	je.create_tax_invoice = 1
	je.supplier = doc.party_type == "Supplier" and doc.party or False
	# an advance settled later against a service Sales Invoice (Payment Reconciliation): its output VAT stayed undue;
	# the customer goes on the output VAT row (the Sales Tax Invoice reads it there)
	sales_side = doc.payment_type == "Receive" and doc.party_type == "Customer"
	je.company_tax_address = doc.company_tax_address
	je.for_payment = doc.name
	je.user_remark = _("Clear Undue Tax on %s" % doc.name)
	# Loop through all paid doc, pick only ones with Undue Tax
	base_total = 0
	tax_total = 0
	clearable = ("Purchase Invoice", "Expense Claim") + (("Sales Invoice",) if sales_side else ())
	references = filter(lambda x: x.reference_doctype in clearable, doc.references)
	for ref in references:
		if not ref.allocated_amount or not ref.total_amount:
			continue
		# Find gl entry of ref doc that has undue amount
		gl_entries = frappe.db.get_all(
			"GL Entry",
			filters={
				"voucher_type": ref.reference_doctype,
				"voucher_no": ref.reference_name,
			},
			fields=["*"],
		)
		deposit_accounts = _deposit_accounts(ref.reference_doctype, ref.reference_name)
		for gl in gl_entries:
			(undue_tax, base_amount, account_undue, account) = get_undue_tax(
				doc, ref, gl, tax, deposit_accounts
			)
			if ref.reference_doctype in clearable:
				undue_tax = -undue_tax
				base_amount = -base_amount
			base_total += base_amount
			if undue_tax:
				je.append(
					"accounts",
					{
						"account": account_undue,
						"credit_in_account_currency": undue_tax > 0 and undue_tax,
						"debit_in_account_currency": undue_tax < 0 and abs(undue_tax),
						"tax_base_amount": abs(base_total) if sales_side else base_total,
					},
				)
				tax_total += undue_tax
	if not tax_total:
		return False
	# To due tax
	je.append(
		"accounts",
		{
			"account": account,
			"credit_in_account_currency": tax_total < 0 and abs(tax_total),
			"debit_in_account_currency": tax_total > 0 and tax_total,
			**({"customer": doc.party, "tax_base_amount": abs(base_total)} if sales_side else {}),
		},
	)
	return je


# the description of the two tax rows that move a paid invoice's undue VAT to due VAT on its Payment Entry
CLEAR_UNDUE_TAX = "Clear Undue Tax"
# the rows this module makes (the advance pair is advance_vat.ADVANCE_VAT); other tax rows are the user's
OWN_TAX_ROWS = (CLEAR_UNDUE_TAX, ADVANCE_VAT)


def _advance_signature(doc):
	"""What the rows depend on: the amounts, the invoices / orders paid and Advance For. A save that leaves it
	alone leaves the rows alone."""
	return (
		flt(doc.get("total_allocated_amount")),
		cint(doc.get("has_purchase_tax_invoice")),
		flt(doc.get("paid_amount")),
		flt(doc.get("unallocated_amount")),
		doc.get(ADVANCE_FOR) or "",
		round(sum(flt(row.get("amount")) for row in doc.get("deductions") or []), 2),
		tuple(
			(row.reference_doctype, row.reference_name, flt(row.allocated_amount))
			for row in doc.get("references") or []
		),
	)


def clear_invoice_undue_tax(doc, method):
	if frappe.flags.get("in_clear_invoice_undue_tax"):
		return
	# a submitted entry keeps its rows; a draft in review is locked by its workflow
	if doc.docstatus in (1, 2):
		return
	if not is_editable_state(doc):
		return
	old_doc = doc.get_doc_before_save()
	if old_doc and _advance_signature(old_doc) == _advance_signature(doc):
		return
	references = [
		ref
		for ref in doc.references
		if ref.reference_doctype in ("Sales Invoice", "Purchase Invoice", "Expense Claim")
	]
	invoice_part = bool(references) and not any(
		ref.reference_doctype in ("Purchase Invoice", "Expense Claim") and not doc.has_purchase_tax_invoice
		for ref in references
	)
	has_pairs = False
	order_refs = order_references(doc)
	if invoice_part or order_refs or doc.get(ADVANCE_FOR):
		tax = get_thai_tax_settings(doc.company)
		advance_pairs = advance_vat_pairs(doc, tax)
		has_pairs = bool(advance_pairs)
	own_rows = [row for row in doc.get("taxes") or [] if row.description in OWN_TAX_ROWS]
	if not (invoice_part or has_pairs or own_rows or (order_refs and doc.has_purchase_tax_invoice)):
		return

	# the user's own tax rows stay; only the rows this makes are rebuilt
	if own_rows:
		kept = [row for row in doc.taxes if row.description not in OWN_TAX_ROWS]
		for idx, row in enumerate(kept, 1):
			row.idx = idx
		doc.taxes = kept
	base_total = 0
	tax_total = 0
	account = None
	for ref in references if invoice_part else []:
		if not ref.allocated_amount or not ref.total_amount:
			continue
		# Find gl entry of ref doc that has undue amount
		gl_entries = frappe.db.get_all(
			"GL Entry",
			filters={
				"voucher_type": ref.reference_doctype,
				"voucher_no": ref.reference_name,
			},
			fields=["*"],
		)
		deposit_accounts = _deposit_accounts(ref.reference_doctype, ref.reference_name)
		for gl in gl_entries:
			(undue_tax, base_amount, account_undue, account) = get_undue_tax(
				doc, ref, gl, tax, deposit_accounts
			)
			# The pair must debit the undue account by what the invoice credited it (a credit note: credit it by
			# what it debited). ERPNext posts an "Add" row as a credit on a Receive and as a debit on a Pay
			# (add_tax_gl_entries), so a Pay takes the opposite signs, whatever it pays: a supplier's invoice or
			# a customer's credit note refunded.
			if doc.payment_type == "Pay":
				undue_tax = -undue_tax
				base_amount = -base_amount
			base_total += base_amount
			if undue_tax:
				doc.append(
					"taxes",
					{
						# 'add_deduct_tax': undue_tax > 0 and 'Deduct' or 'Add',
						"add_deduct_tax": "Add",
						"description": CLEAR_UNDUE_TAX,
						"charge_type": "Actual",
						"account_head": account_undue,
						"tax_amount": -undue_tax,
					},
				)
				tax_total += undue_tax
	# The VAT of an advance paid before its invoice (advance_vat.py): the same pair, its base joins the invoice base
	# so that the payment makes one tax invoice
	description = CLEAR_UNDUE_TAX if tax_total else ADVANCE_VAT
	for account_undue, account_due, advance_tax, advance_base in advance_pairs if has_pairs else []:
		doc.append(
			"taxes",
			{
				"add_deduct_tax": "Add",
				"description": ADVANCE_VAT,
				"charge_type": "Actual",
				"account_head": account_undue,
				"tax_amount": -advance_tax,
			},
		)
		account = account_due
		tax_total += advance_tax
		base_total += advance_base
	if not tax_total:
		if doc.has_purchase_tax_invoice and (invoice_part or order_refs):
			frappe.throw(_("No undue tax amount to clear. Please uncheck 'Has Purchase Tax Invoice'"))
		if not own_rows:
			return
		doc.tax_base_amount = 0
	else:
		# To due tax
		doc.append(
			"taxes",
			{
				# 'add_deduct_tax': tax_total > 0 and 'Add' or 'Deduct',
				"add_deduct_tax": "Add",
				"description": description,
				"charge_type": "Actual",
				"account_head": account,
				"tax_amount": tax_total,
			},
		)
		doc.tax_base_amount = base_total
	doc.calculate_taxes()
	frappe.flags.in_clear_invoice_undue_tax = True
	try:
		doc.save()
	finally:
		frappe.flags.in_clear_invoice_undue_tax = False


def _deposit_accounts(doctype, name):
	"""The accounts the Deposit Item rows of an invoice post to. A deposit invoice credits its base to the deposit
	account (a balance sheet account) and the invoice after it deducts the deposit there, so the base of the VAT a
	payment clears counts them with the income (else a deposit invoice clears 350 of VAT on a base of 0 and its payment
	cannot be submitted, and the last invoice's base is its gross before the deduction)."""
	if doctype not in ("Sales Invoice", "Purchase Invoice"):
		return set()
	field = "income_account" if doctype == "Sales Invoice" else "expense_account"
	rows = frappe.db.get_all(
		f"{doctype} Item", filters={"parent": name, "parenttype": doctype}, fields=["item_code", field]
	)
	items = sorted({row.get("item_code") for row in rows if row.get("item_code")})
	if not items:
		return set()
	deposit_items = set(
		frappe.db.get_all("Item", filters={"name": ["in", items], "is_deposit_item": 1}, pluck="name")
	)
	return {row.get(field) for row in rows if row.get("item_code") in deposit_items and row.get(field)}


def get_undue_tax(doc, ref, gl, tax, deposit_accounts=()):
	# Prepration
	undue_tax = 0
	base_amount = 0
	tax_account_undue = tax.sales_tax_account_undue
	tax_account = tax.sales_tax_account
	if ref.reference_doctype in ("Purchase Invoice", "Expense Claim"):
		tax_account_undue = tax.purchase_tax_account_undue
		tax_account = tax.purchase_tax_account
	credit = gl["credit"]
	debit = gl["debit"]
	alloc_percent = ref.allocated_amount / ref.total_amount
	# Find Base
	report_type = frappe.get_cached_value("Account", gl["account"], "report_type")
	if report_type == "Profit and Loss" or gl["account"] in deposit_accounts:
		base_amount = alloc_percent * (credit - debit)
	# Find Tax
	if gl["account"] == tax_account_undue:
		undue_tax = alloc_percent * (credit - debit)
		# kittiu: For now, as residual from bs_reconcile is not stable, do not use.
		# undue_remain = get_uncleared_tax_amount(gl, doc.payment_type)
		# if not undue_remain:
		# 	undue_tax = 0
		# else:
		# 	undue_tax = undue_tax if undue_tax < undue_remain else undue_remain
		# --
	return (undue_tax, base_amount, tax_account_undue, tax_account)


# kittiu: For now, as residual from bs_reconcile is not stable, do not use.
# def get_uncleared_tax_amount(gl, payment_type):
# 	# If module bs_reconcile is installed, uncleared_tax = residual amount
# 	# else uncleared_tax is the debit - credit amount
# 	uncleared_tax = gl.debit - gl.credit
# 	if gl.get("is_reconcile"):
# 		uncleared_tax = gl.get("residual")
# 	if payment_type == "Receive":
# 		uncleared_tax = -uncleared_tax
# 	return uncleared_tax
# --


def is_tax_reset(doc, tax_accounts):
	# For new doc, or has tax changes, do the reset
	if doc.docstatus != 0:
		return False
	old_doc = doc.get_doc_before_save()
	if old_doc:
		old_tax_lines = list(filter(lambda l: l.account in tax_accounts, old_doc.accounts))
		new_tax_lines = list(filter(lambda l: l.account in tax_accounts, doc.accounts))
		if len(old_tax_lines) != len(new_tax_lines):
			return True
		else:
			for tax_line in list(zip(old_tax_lines, new_tax_lines)):
				old_line = tax_line[0]
				new_line = tax_line[1]
				if (
					old_line.tax_base_amount != new_line.tax_base_amount
					or old_line.debit != new_line.debit
					or old_line.credit != new_line.credit
					or old_line.supplier != new_line.supplier
					or old_line.customer != new_line.customer
					or old_line.tax_invoice_number != new_line.tax_invoice_number
					or str(old_line.tax_invoice_date) != str(new_line.tax_invoice_date)
					or cint(getattr(old_line, "months_delayed", 0)) != cint(getattr(new_line, "months_delayed", 0))
				):
					return True
	else:
		return True
	return False


def sync_journal_entry_tax_base(doc, tax_accounts, precision):
	old_doc = doc.get_doc_before_save()
	if not old_doc or old_doc.docstatus != 0:
		return

	old_details = {row.name: row for row in old_doc.tax_invoice_details}
	details = {row.name: row for row in doc.tax_invoice_details}
	old_accounts = {row.name: row for row in old_doc.accounts}
	for line in doc.accounts:
		old_line = old_accounts.get(line.name)
		if (
			line.account not in tax_accounts
			or not old_line
			or old_line.account != line.account
			or old_line.reference_detail_no != line.reference_detail_no
		):
			continue
		detail = details.get(line.reference_detail_no)
		old_detail = old_details.get(line.reference_detail_no)
		if not detail or not old_detail:
			continue
		base = flt(detail.tax_base_amount, precision)
		if base == flt(old_detail.tax_base_amount, precision):
			continue

		# Keep the posting row's override so future regeneration retains the entered base.
		line.db_set("tax_base_amount", base, update_modified=False)
		if not base:
			# Clearing the override restores the base derived from the posted VAT.
			tax_rate = flt(frappe.get_cached_value("Account", line.account, "tax_rate"))
			tax_amount = abs(line.debit - line.credit)
			detail.db_set(
				"tax_base_amount",
				flt(tax_amount * 100 / tax_rate, precision) if tax_rate > 0 else 0,
				update_modified=False,
			)


def prepare_journal_entry_tax_invoice_detail(doc, method):
	setting = get_thai_tax_settings(doc.company)
	tax_accounts = [setting.sales_tax_account, setting.purchase_tax_account]
	precision = get_field_precision(
		frappe.get_meta("Journal Entry Tax Invoice Detail").get_field("tax_base_amount")
	)
	# Reset Tax Invoice Table
	reset_tax = is_tax_reset(doc, tax_accounts)
	sync_journal_entry_tax_base(doc, tax_accounts, precision)
	if reset_tax:
		for d in doc.tax_invoice_details:
			d.delete()
		tinv_idx = 1
		for tax_line in filter(lambda l: l.account in tax_accounts, doc.accounts):
			tax_rate = frappe.get_cached_value("Account", tax_line.account, "tax_rate")
			tax_amount = abs(tax_line.debit - tax_line.credit)
			tax_base_amount = tax_line.tax_base_amount or (tax_rate > 0 and tax_amount * 100 / tax_rate or 0)
			# the entry's company address, not "the only company address" (each company has its own)
			company_tax_address = doc.company_tax_address or get_company_tax_address(doc.company) or ""
			party_name = ""
			if tax_line.customer:
				party_name = frappe.get_doc("Customer", tax_line.customer).customer_name
			if tax_line.supplier:
				party_name = frappe.get_doc("Supplier", tax_line.supplier).supplier_name
			tinv_detail = frappe.get_doc(
				{
					"doctype": "Journal Entry Tax Invoice Detail",
					"parenttype": "Journal Entry",
					"parentfield": "tax_invoice_details",
					"parent": doc.name,
					"idx": tinv_idx,
					"company_tax_address": company_tax_address,
					"supplier": tax_line.supplier,
					"customer": tax_line.customer,
					"party_name": party_name,
					"tax_invoice_number": tax_line.tax_invoice_number,
					"tax_invoice_date": tax_line.tax_invoice_date,
					"months_delayed": cint(getattr(tax_line, "months_delayed", 0)),
					"tax_base_amount": flt(tax_base_amount, precision),
					"tax_amount": flt(tax_amount, precision),
				}
			)
			tax_line.reference_detail_no = tinv_detail.insert().name
			tax_line.save()
			tinv_idx += 1
		doc.reload()


# Zero Tax Invoice for Sales Ivoice
def create_sales_tax_invoice_on_zero_tax(doc, method):
	"""This method is used for Sales Invoice only"""
	if doc.flags.from_repost:
		return
	if doc.doctype != "Sales Invoice":
		return
	setting = get_thai_tax_settings(doc.company)
	if not setting.create_sales_taxinv_on_zero_tax:
		return
	doctype = "Sales Tax Invoice"
	zero_taxes = list(
		filter(
			lambda t: t.account_head == setting.sales_tax_account and t.tax_amount == 0,
			doc.taxes,
		)
	)
	base_amount = sum(tax.base_total for tax in zero_taxes)
	if base_amount:
		tinv = create_sales_tax_invoice_zero_tax(doc, doctype, base_amount, zero_taxes[0].account_head)
		tinv = update_voucher_tinv(doctype, doc, tinv)
		tinv.submit()
		link_voucher_to_tax_invoice(None, doc, tinv)


def create_sales_tax_invoice_zero_tax(doc, doctype, base_amount, account):
	tinv_dict = {
		"date": doc.posting_date,
		"doctype": doctype,
		"company": doc.company,
		"tax_amount": 0,
		"tax_base": base_amount,
		"party": doc.customer,
		"voucher_type": doc.doctype,
		"voucher_no": doc.name,
		"account": account,
		"company_tax_address": voucher_company_tax_address("Sales Invoice", doc),
	}
	tinv_dict.update(get_company_branch_snapshot(doc.company, tinv_dict["company_tax_address"]))
	tinv = frappe.get_doc(tinv_dict)
	tinv.insert(ignore_permissions=True)
	return tinv


def cancel_related_tax_invoice(doc, method):
	doctypes = ["Sales Tax Invoice", "Purchase Tax Invoice"]
	for doctype in doctypes:
		tinv = frappe.get_all(
			doctype,
			filters={
				"voucher_type": doc.doctype,
				"voucher_no": doc.name,
				"docstatus": ("!=", 2),
			},
			pluck="name",
		)
		# every tax invoice of the voucher (a split invoice makes one per supplier)
		for name in tinv:
			frappe.get_doc(doctype, name).cancel()
	# the tax invoices are cancelled: the voucher forgets them (they keep Voucher No / Voucher Detail No as the
	# audit trail). Frappe writes this document again after before_cancel, so the memory is cleared too, else a
	# link to a cancelled record is saved back and an amended copy would carry it.
	clear_link_values(doc)


def has_header_link(doc):
	"""The voucher header has the Tax Invoice link (a Journal Entry has it on its rows only)."""
	meta = getattr(doc, "meta", None)
	return bool(meta and meta.has_field("tax_invoice_ref"))


def link_rows(doc):
	"""The rows of the voucher's tax invoice table (Journal Entry, split Purchase Invoice / Expense Claim)."""
	field = TAX_INVOICE_ROW_FIELDS.get(doc.doctype)
	return (doc.get(field) or []) if field else []


def clear_link_values(doc):
	"""Blank the Tax Invoice link on the document in memory: header and the rows of its tax invoice table."""
	if has_header_link(doc):
		doc.tax_invoice_ref_type = None
		doc.tax_invoice_ref = None
	for row in link_rows(doc):
		row.tax_invoice_ref_type = None
		row.tax_invoice_ref = None


def clear_tax_invoice_links(tinv):
	"""A cancelled tax invoice is dropped from the voucher header and row it was linked from (database only).
	Only its own voucher is touched; a tax invoice with no known voucher is looked for in every table."""
	link = {"tax_invoice_ref_type": tinv.doctype, "tax_invoice_ref": tinv.name}
	blank = {"tax_invoice_ref_type": None, "tax_invoice_ref": None}
	targets = []  # (doctype, filters)
	if tinv.voucher_type and tinv.voucher_no:
		targets.append((tinv.voucher_type, {"name": tinv.voucher_no, **link}))
		if tinv.voucher_detail_no:
			row_doctype = (
				"Journal Entry Tax Invoice Detail"
				if tinv.voucher_type == "Journal Entry"
				else SPLIT_ROW_DOCTYPES.get(tinv.voucher_type)
			)
			if row_doctype:
				targets.append((row_doctype, {"name": tinv.voucher_detail_no, **link}))
	else:
		targets = [(d, dict(link)) for d in (*TAX_INVOICE_SOURCE_DOCTYPES, *TAX_INVOICE_ROW_DOCTYPES)]
	for doctype, filters in targets:
		if frappe.db.has_column(doctype, "tax_invoice_ref"):
			frappe.db.set_value(doctype, filters, blank, update_modified=False)


def reset_draft_tax_invoice_links(doc, method=None):
	"""A draft has no tax invoice yet: links copied with it (Amend, Duplicate) are dropped on save."""
	if doc.docstatus == 0:
		clear_link_values(doc)


def keep_tax_invoice_links(doc, method=None):
	"""Update After Submit: a form that does not carry the link (loaded before the tax invoice was made, or a
	script) must not blank it. The link is restored from the database while that tax invoice is not cancelled."""
	if doc.docstatus != 1:
		return
	keep = {}
	if has_header_link(doc) and not doc.tax_invoice_ref:
		keep[(doc.doctype, doc.name)] = doc
	for row in link_rows(doc):
		if not row.tax_invoice_ref and row.name:
			keep[(row.doctype, row.name)] = row
	for (doctype, name), target in keep.items():
		ref_type, ref = frappe.db.get_value(doctype, name, list(LINK_FIELDS)) or (None, None)
		if ref_type and ref and frappe.db.get_value(ref_type, ref, "docstatus") != 2:
			target.tax_invoice_ref_type, target.tax_invoice_ref = ref_type, ref
