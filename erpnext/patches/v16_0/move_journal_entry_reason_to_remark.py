"""Move Journal Entry reasons into the editable Remark field."""

import frappe


def execute():
	doctype = "Journal Entry"
	old_field = "journal_entry_reason"
	if frappe.db.has_column(doctype, old_field):
		# Keep the legacy column as a recovery source and preserve existing Remark text.
		frappe.db.sql(
			"""
			UPDATE `tabJournal Entry`
			SET custom_remark = 1,
				remark = CASE
					WHEN COALESCE(remark, '') = ''
						THEN journal_entry_reason
					WHEN BINARY remark = BINARY journal_entry_reason
						OR BINARY LEFT(remark, CHAR_LENGTH(journal_entry_reason) + 2)
							= BINARY CONCAT(journal_entry_reason, CHAR(10), CHAR(10))
						THEN remark
					ELSE CONCAT(journal_entry_reason, CHAR(10), CHAR(10), remark)
				END
			WHERE COALESCE(journal_entry_reason, '') <> ''
			"""
		)

	frappe.db.set_value(
		"Custom Field",
		{"dt": doctype, "insert_after": old_field},
		"insert_after",
		"remark",
		update_modified=False,
	)
	frappe.db.delete("Property Setter", {"doc_type": doctype, "field_name": old_field})
	frappe.db.delete("Custom Field", {"dt": doctype, "fieldname": old_field})
	frappe.clear_cache(doctype=doctype)
