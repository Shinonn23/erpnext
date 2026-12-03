# Copyright (c) 2026, Frappe Technologies Pvt. Ltd. and contributors
# For license information, please see license.txt

import json

import frappe
from frappe import _

from erpnext.accounts.doctype.accounting_dimension.accounting_dimension import (
	company_uses_profit_and_loss_dimensions,
	get_posting_dimension_fields,
)

DIMENSION_DOCTYPES = {
	"cost_center": "Cost Center",
	"department": "Department",
	"territory": "Territory",
	"sales_person": "Sales Person",
}
NATIVE_DIMENSIONS = tuple(DIMENSION_DOCTYPES)
ADDITIONAL_NATIVE_DIMENSIONS = NATIVE_DIMENSIONS[1:]
ASSET_DIMENSIONS = NATIVE_DIMENSIONS[:-1]
POSTING_DIMENSION_ALIASES = {"territory": "posting_territory", "sales_person": "posting_sales_person"}


def get_full_balance_filters(filters):
	"""Keep an entire accounting report on the same scope when its totals must reconcile."""
	companies = (filters or {}).get("company")
	if isinstance(companies, str):
		companies = (companies,)
	if any(company_uses_profit_and_loss_dimensions(company) for company in companies or ()):
		return without_accounting_dimensions(filters)
	return filters


def without_accounting_dimensions(filters, *, preserve=()):
	"""Keep report filters that apply to undivided account balances."""
	filters = frappe._dict(filters or {})
	dimension_fields = {
		*get_posting_dimension_fields(),
		*POSTING_DIMENSION_ALIASES.values(),
		"group_by_dimension",
	}
	for fieldname in dimension_fields.difference(preserve):
		filters.pop(fieldname, None)
	return filters


def get_dimension_filters(filters, fields=None, aliases=None):
	"""Return the selected native fields and their expanded values for a report query."""
	filters = filters or {}
	aliases = aliases or {}
	selected = {}
	for field in NATIVE_DIMENSIONS if fields is None else fields:
		doctype = DIMENSION_DOCTYPES[field]
		value = filters.get(aliases.get(field, field))
		if values := _filter_values(value, doctype):
			selected[field] = list(_include_descendants(doctype, tuple(values)))
	return selected


def apply_dimension_filters(query, table, filters, fields=None, aliases=None):
	"""Apply filters to the supplied source table before the report aggregates its rows."""
	for field, values in get_dimension_filters(filters, fields, aliases).items():
		query = query.where(table[field].isin(values))
	return query


def _filter_values(value, doctype):
	if not value:
		return []
	if isinstance(value, str) and value.lstrip().startswith("["):
		try:
			value = json.loads(value)
		except ValueError:
			pass  # A document name can also start with a bracket.
	if isinstance(value, str):
		value = [value]
	if not isinstance(value, list | tuple) or any(not isinstance(name, str) for name in value):
		frappe.throw(_("Select one or more values for {0}.").format(_(doctype)))
	return list(dict.fromkeys(name for name in value if name.strip()))


@frappe.request_cache
def _include_descendants(doctype, values):
	if not frappe.get_cached_value("DocType", doctype, "is_tree"):
		return values

	child = frappe.qb.DocType(doctype)
	parent = child.as_("selected_dimension")
	descendants = (
		frappe.qb.from_(child)
		.join(parent)
		.on((child.lft > parent.lft) & (child.rgt < parent.rgt))
		.select(child.name)
		.where(parent.name.isin(values) & (parent.lft > 0))
		.orderby(child.lft)
		.run(pluck=True)
	)
	return tuple(dict.fromkeys([*values, *descendants]))
