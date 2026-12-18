frappe.listview_settings["Material Request"] = {
	add_fields: [
		"material_request_type",
		"workflow_state",
		"status",
		"per_ordered",
		"per_received",
		"transfer_status",
		"request_progress_status",
		"asset_transfer_status",
	],
	get_indicator: function (doc) {
		var precision = frappe.defaults.get_default("float_precision");
		const returned_states = ["Rejected", "Returned for Changes"];
		const waiting_states = [
			"Pending Approval",
			"Pending Department Manager Approval",
			"Awaiting Pricing",
			"Material Request Pending MD Approval",
			"Waiting for Approval",
			"Waiting for Department Manager",
			"Waiting for Pricing",
			"Waiting for Managing Director",
		];
		if ([...waiting_states, ...returned_states].includes(doc.workflow_state)) {
			const color = returned_states.includes(doc.workflow_state) ? "red" : "orange";
			return [__(doc.workflow_state), color, `workflow_state,=,${doc.workflow_state}`];
		}

		if (doc.material_request_type === "Asset Transfer" && doc.asset_transfer_status) {
			return get_request_status_indicator("asset_transfer_status", doc.asset_transfer_status);
		}

		if (["Customer Demo", "Borrow", "Customer Borrow"].includes(doc.material_request_type)) {
			if (doc.request_progress_status) {
				return get_request_status_indicator("request_progress_status", doc.request_progress_status);
			}
		}

		if (doc.status == "Stopped") {
			return [__("Stopped", null, "Material Request"), "red", "status,=,Stopped"];
		} else if (doc.transfer_status && doc.docstatus != 2) {
			if (doc.transfer_status == "Not Started") {
				return [
					__("Not Started", null, "Material Request"),
					"orange",
					"transfer_status,=,Not Started",
				];
			} else if (doc.transfer_status == "In Transit") {
				return [__("In Transit", null, "Material Request"), "yellow", "transfer_status,=,In Transit"];
			} else if (doc.transfer_status == "Completed") {
				if (doc.status == "Transferred") {
					return [
						__("Completed", null, "Material Request"),
						"green",
						"transfer_status,=,Completed",
					];
				} else {
					return [
						__("Partially Received", null, "Material Request"),
						"yellow",
						"per_ordered,<,100",
					];
				}
			}
		} else if (doc.status == "Received") {
			return [__("Received", null, "Material Request"), "green", "status,=,Received"];
		} else if (doc.docstatus == 1 && flt(doc.per_ordered, precision) == 0) {
			return [__("Pending", null, "Material Request"), "orange", "per_ordered,=,0|docstatus,=,1"];
		} else if (
			doc.docstatus == 1 &&
			flt(doc.per_ordered, precision) < 100 &&
			(doc.material_request_type == "Material Transfer" ||
				doc.material_request_type == "Customer Provided")
		) {
			return [__("Partially Received", null, "Material Request"), "yellow", "per_ordered,<,100"];
		} else if (doc.docstatus == 1 && flt(doc.per_ordered, precision) < 100) {
			return [__("Partially Ordered", null, "Material Request"), "yellow", "per_ordered,<,100"];
		} else if (doc.docstatus == 1 && flt(doc.per_ordered, precision) == 100) {
			if (["Partially Ordered", "Partially Received"].includes(doc.status)) {
				return [__(doc.status, null, "Material Request"), "yellow", `status,=,${doc.status}`];
			} else if (["Purchase", "Manufacture", "Subcontracting"].includes(doc.material_request_type)) {
				return [__("Ordered", null, "Material Request"), "green", "per_ordered,=,100"];
			} else if (doc.material_request_type == "Material Transfer") {
				return [__("Transferred", null, "Material Request"), "green", "per_ordered,=,100"];
			} else if (doc.material_request_type == "Material Issue") {
				return [__("Issued", null, "Material Request"), "green", "per_ordered,=,100"];
			} else if (doc.material_request_type == "Customer Provided") {
				return [__("Received", null, "Material Request"), "green", "per_ordered,=,100"];
			}
		}
	},
};

function get_request_status_indicator(fieldname, status) {
	const colors = {
		Draft: "gray",
		Pending: "orange",
		"In Transit": "yellow",
		"Pending Pick": "orange",
		"Pending Delivery": "orange",
		"Ready for Pickup": "blue",
		"Partially Fulfilled": "yellow",
		Fulfilled: "green",
		"Partially Returned": "yellow",
		Returned: "green",
		"On Hold": "red",
		Closed: "gray",
		Cancelled: "gray",
	};
	return [__(status), colors[status] || "gray", `${fieldname},=,${status}`];
}
