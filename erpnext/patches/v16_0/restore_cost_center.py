# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

"""Restore the Cost Center columns and tree on sites where they were purged."""

import frappe


def execute():
	sync_missing_columns(get_cost_center_fields())

	for company in frappe.get_all("Company", fields=["name"]):
		ensure_cost_center_tree(company)

	from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import sync_budget_dimensions

	sync_budget_dimensions()
	frappe.clear_cache()


def get_cost_center_fields():
	"""{doctype: [fieldname, ...]} of every Link to Cost Center, standard or custom."""
	fields = {}
	for row in frappe.get_all(
		"DocField",
		filters={"fieldtype": "Link", "options": "Cost Center", "parenttype": "DocType"},
		fields=["parent", "fieldname"],
	):
		fields.setdefault(row.parent, set()).add(row.fieldname)

	for row in frappe.get_all(
		"Custom Field", filters={"fieldtype": "Link", "options": "Cost Center"}, fields=["dt", "fieldname"]
	):
		fields.setdefault(row.dt, set()).add(row.fieldname)

	return fields


def is_table_doctype(doctype):
	meta = frappe.get_meta(doctype)
	return not (meta.issingle or meta.is_virtual)


def sync_missing_columns(fields):
	for doctype, fieldnames in fields.items():
		if not frappe.db.exists("DocType", doctype) or not is_table_doctype(doctype):
			continue

		if not frappe.db.table_exists(doctype, cached=False):
			continue

		columns = set(frappe.db.get_table_columns(doctype))
		if fieldnames - columns:
			frappe.db.updatedb(doctype)


def ensure_cost_center_tree(company):
	"""Restore selectable Cost Centers for a company whose tree was purged."""
	root = frappe.db.get_value(
		"Cost Center",
		{"company": company.name, "is_group": 1, "parent_cost_center": ["is", "not set"]},
		order_by="lft asc",
	)
	if not root:
		root = insert_cost_center(company.name, company.name, is_group=1)

	leaf = {"company": company.name, "is_group": 0, "disabled": 0}
	if not frappe.db.exists("Cost Center", leaf):
		insert_cost_center("Main", company.name, parent_cost_center=root)


def insert_cost_center(cost_center_name, company, is_group=0, parent_cost_center=None):
	doc = frappe.get_doc(
		{
			"doctype": "Cost Center",
			"cost_center_name": cost_center_name,
			"company": company,
			"is_group": is_group,
			"parent_cost_center": parent_cost_center,
		}
	)
	doc.flags.ignore_permissions = True
	doc.flags.ignore_mandatory = not parent_cost_center
	doc.insert()
	return doc.name
