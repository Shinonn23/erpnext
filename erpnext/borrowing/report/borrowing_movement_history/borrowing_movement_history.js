frappe.query_reports["Borrowing Movement History"] = {
	filters: [
		{ fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company" },
		{ fieldname: "loan_type", label: __("Borrowing Type"), fieldtype: "Select", options: "\nStock\nAsset" },
		{ fieldname: "from_date", label: __("From Date"), fieldtype: "Date" },
		{ fieldname: "to_date", label: __("To Date"), fieldtype: "Date" },
		{ fieldname: "requested_by", label: __("Requested By"), fieldtype: "Link", options: "Employee" },
		{ fieldname: "item_code", label: __("Item"), fieldtype: "Link", options: "Item" },
		{ fieldname: "warehouse", label: __("Warehouse"), fieldtype: "Link", options: "Warehouse" },
		{
			fieldname: "action",
			label: __("Action"),
			fieldtype: "Select",
			options: "\nIssue\nReturn\nBatch Substitution\nSerial Substitution\nPending Investigation\nBatch Swap\nSerial Swap\nAdjustment",
		},
		{ fieldname: "shelf_life_exception_only", label: __("Shelf-Life Exceptions Only"), fieldtype: "Check" },
	],
};
