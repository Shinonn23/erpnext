frappe.listview_settings["Customer"] = {
	onload(listview) {
		// Thailand: "New from Tax ID" opens the Revenue Department preview (public/js/thailand/party_tax_id.js)
		if (erpnext.thailand && erpnext.thailand.add_list_button) erpnext.thailand.add_list_button(listview);
	},
	add_fields: [
		"customer_name",
		"territory",
		"customer_group",
		"customer_type",
		"image",
		"on_hold",
		"release_date",
	],
	get_indicator: function (doc) {
		const is_hold_active = !doc.release_date || doc.release_date > frappe.datetime.get_today();
		if (!cint(doc.disabled) && cint(doc.on_hold) && is_hold_active) {
			return [__("On Hold", null, "Customer"), "red", "on_hold,=,1"];
		}
	},
};
