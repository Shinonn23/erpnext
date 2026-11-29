"""Opt-in boundary for Thai runtime behavior supplied by an installed policy app."""

import frappe


def is_enabled(company):
	"""A company uses Thai behavior only when an installed app explicitly enables it."""
	if not company:
		return False
	return any(
		frappe.get_attr(handler)(company)
		for handler in frappe.get_hooks("thailand_company_policies")
	)
