// Copyright (c) 2020, Frappe Technologies Pvt. Ltd. and contributors
// For license information, please see license.txt

frappe.ui.form.on("Shipment", {
	address_query: function (frm, link_doctype, link_name, is_your_company_address) {
		return {
			query: "erpnext.accounts.custom.address.address_query",
			filters: {
				link_doctype: link_doctype,
				link_name: link_name,
				is_your_company_address: is_your_company_address,
			},
		};
	},
	contact_query: function (frm, link_doctype, link_name) {
		return {
			query: "frappe.contacts.doctype.contact.contact.contact_query",
			filters: {
				link_doctype: link_doctype,
				link_name: link_name,
			},
		};
	},
	onload: function (frm) {
		frm.set_query("delivery_address_name", () => {
			let delivery_to = `delivery_${frappe.model.scrub(frm.doc.delivery_to_type)}`;
			return frm.events.address_query(
				frm,
				frm.doc.delivery_to_type,
				frm.doc[delivery_to],
				frm.doc.delivery_to_type === "Company" ? 1 : 0
			);
		});
		frm.set_query("pickup_address_name", () => {
			let pickup_from = `pickup_${frappe.model.scrub(frm.doc.pickup_from_type)}`;
			return frm.events.address_query(
				frm,
				frm.doc.pickup_from_type,
				frm.doc[pickup_from],
				frm.doc.pickup_from_type === "Company" ? 1 : 0
			);
		});
		frm.set_query("delivery_contact_name", () => {
			let delivery_to = `delivery_${frappe.model.scrub(frm.doc.delivery_to_type)}`;
			return frm.events.contact_query(frm, frm.doc.delivery_to_type, frm.doc[delivery_to]);
		});
		frm.set_query("pickup_contact_name", () => {
			let pickup_from = `pickup_${frappe.model.scrub(frm.doc.pickup_from_type)}`;
			return frm.events.contact_query(frm, frm.doc.pickup_from_type, frm.doc[pickup_from]);
		});
		frm.set_query("reference_doctype", "shipment_documents", function () {
			// the documents the server accepts (shipment.SHIPPABLE_TRANSACTION_DOCTYPES)
			return {
				filters: {
					name: ["in", ["Delivery Note", "Purchase Receipt", "Stock Entry"]],
				},
			};
		});
		frm.set_query("reference_name", "shipment_documents", function (doc, cdt, cdn) {
			const row = locals[cdt][cdn];
			return { filters: { docstatus: 1 } };
		});
	},
	refresh: function (frm) {
		$("div[data-fieldname=pickup_address] > div > .clearfix").hide();
		$("div[data-fieldname=pickup_contact] > div > .clearfix").hide();
		$("div[data-fieldname=delivery_address] > div > .clearfix").hide();
		$("div[data-fieldname=delivery_contact] > div > .clearfix").hide();
		if (frm.doc.material_request) {
			const fields =
				frm.doc.material_request_direction === "Pickup"
					? ["pickup_from_type", "pickup_customer", "pickup_address_name", "pickup_contact_name"]
					: ["delivery_to_type", "delivery_customer", "delivery_address_name", "delivery_contact_name"];
			fields.forEach((fieldname) => frm.set_df_property(fieldname, "read_only", 1));
		}
		if (frm.doc.docstatus === 1 && frm.doc.tracking_status === "In Progress") {
			frm.add_custom_button(__("Confirm Receipt"), () => {
				frm.set_value("tracking_status", "Delivered");
				if (!frm.doc.received_on) {
					frm.set_value("received_on", frappe.datetime.now_datetime());
				}
			});
		}
	},
	tracking_status: function (frm) {
		if (frm.doc.tracking_status === "Delivered" && !frm.doc.received_on) {
			frm.set_value("received_on", frappe.datetime.now_datetime());
		}
	},
	before_save: function (frm) {
		let delivery_to = `delivery_${frappe.model.scrub(frm.doc.delivery_to_type)}`;
		frm.set_value("delivery_to", frm.doc[delivery_to]);
		let pickup_from = `pickup_${frappe.model.scrub(frm.doc.pickup_from_type)}`;
		frm.set_value("pickup", frm.doc[pickup_from]);
	},
	set_pickup_company_address: function (frm) {
		const company = frm.doc.pickup_company;
		frappe.call({
			method: "erpnext.accounts.custom.address.address_query",
			type: "QUERY",
			args: {
				doctype: "Address",
				txt: "",
				searchfield: "name",
				start: 0,
				page_len: 1,
				filters: {
					address_title: company,
					link_doctype: "Company",
					link_name: company,
					is_your_company_address: 1,
				},
			},
			callback(r) {
				if (frm.doc.pickup_company === company) {
					frm.set_value("pickup_address_name", r.message?.[0]?.[0] || "");
				}
			},
		});
	},
	set_delivery_company_address: function (frm) {
		const company = frm.doc.delivery_company;
		frappe.call({
			method: "erpnext.accounts.custom.address.address_query",
			type: "QUERY",
			args: {
				doctype: "Address",
				txt: "",
				searchfield: "name",
				start: 0,
				page_len: 1,
				filters: {
					address_title: company,
					link_doctype: "Company",
					link_name: company,
					is_your_company_address: 1,
				},
			},
			callback(r) {
				if (frm.doc.delivery_company === company) {
					frm.set_value("delivery_address_name", r.message?.[0]?.[0] || "");
				}
			},
		});
	},
	pickup_from_type: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Pickup") return;
		if (frm.doc.pickup_from_type == "Company") {
			frm.set_value("pickup_company", frappe.defaults.get_default("company"));
			frm.set_value("pickup_customer", "");
			frm.set_value("pickup_supplier", "");
		} else {
			frm.trigger("clear_pickup_fields");
		}
		if (frm.doc.pickup_from_type == "Customer") {
			frm.set_value("pickup_company", "");
			frm.set_value("pickup_supplier", "");
		}
		if (frm.doc.pickup_from_type == "Supplier") {
			frm.set_value("pickup_customer", "");
			frm.set_value("pickup_company", "");
		}
	},
	delivery_to_type: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Delivery") return;
		if (frm.doc.delivery_to_type == "Company") {
			frm.set_value("delivery_company", frappe.defaults.get_default("company"));
			frm.set_value("delivery_customer", "");
			frm.set_value("delivery_supplier", "");
		} else {
			frm.trigger("clear_delivery_fields");
		}
		if (frm.doc.delivery_to_type == "Customer") {
			frm.set_value("delivery_company", "");
			frm.set_value("delivery_supplier", "");
		}
		if (frm.doc.delivery_to_type == "Supplier") {
			frm.set_value("delivery_customer", "");
			frm.set_value("delivery_company", "");
		}
	},
	delivery_address_name: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Delivery") return;
		if (frm.doc.delivery_to_type == "Company") {
			erpnext.utils.get_address_display(frm, "delivery_address_name", "delivery_address", true);
		} else {
			erpnext.utils.get_address_display(frm, "delivery_address_name", "delivery_address", false);
		}
	},
	pickup_address_name: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Pickup") return;
		if (frm.doc.pickup_from_type == "Company") {
			erpnext.utils.get_address_display(frm, "pickup_address_name", "pickup_address", true);
		} else {
			erpnext.utils.get_address_display(frm, "pickup_address_name", "pickup_address", false);
		}
	},
	get_contact_display: function (frm, contact_name, contact_type) {
		frappe.call({
			method: "frappe.contacts.doctype.contact.contact.get_contact_details",
			type: "GET",
			args: { contact: contact_name },
			callback: function (r) {
				if (r.message) {
					if (!(r.message.contact_email || r.message.contact_phone || r.message.contact_mobile)) {
						if (contact_type == "Delivery") {
							frm.set_value("delivery_contact_name", "");
							frm.set_value("delivery_contact", "");
						} else {
							frm.set_value("pickup_contact_name", "");
							frm.set_value("pickup_contact", "");
						}
						frappe.throw(
							__("Email or Phone/Mobile of the Contact are mandatory to continue.") +
								"</br>" +
								__("Please set Email/Phone for the contact") +
								` <a href="${frappe.utils.get_form_link(
									"Contact",
									contact_name
								)}">${frappe.utils.escape_html(contact_name)}</a>`
						);
					}
					let contact_display = r.message.contact_display;
					if (r.message.contact_email) {
						contact_display += "<br>" + r.message.contact_email;
					}
					if (r.message.contact_phone) {
						contact_display += "<br>" + r.message.contact_phone;
					}
					if (r.message.contact_mobile && !r.message.contact_phone) {
						contact_display += "<br>" + r.message.contact_mobile;
					}
					if (contact_type == "Delivery") {
						frm.set_value("delivery_contact", contact_display);
						if (r.message.contact_email) {
							frm.set_value("delivery_contact_email", r.message.contact_email);
						}
					} else {
						frm.set_value("pickup_contact", contact_display);
						if (r.message.contact_email) {
							frm.set_value("pickup_contact_email", r.message.contact_email);
						}
					}
				}
			},
		});
	},
	delivery_contact_name: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Delivery") return;
		if (frm.doc.delivery_contact_name) {
			frm.events.get_contact_display(frm, frm.doc.delivery_contact_name, "Delivery");
		}
	},
	pickup_contact_name: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Pickup") return;
		if (frm.doc.pickup_contact_name) {
			frm.events.get_contact_display(frm, frm.doc.pickup_contact_name, "Pickup");
		}
	},
	pickup_contact_person: function (frm) {
		if (frm.doc.pickup_contact_person) {
			frappe.call({
				method: "erpnext.stock.doctype.shipment.shipment.get_company_contact",
				type: "GET",
				args: { user: frm.doc.pickup_contact_person },
				callback: function ({ message }) {
					const r = message;
					let contact_display = `${r.first_name} ${r.last_name}`;
					if (r.email) {
						contact_display += `<br>${r.email}`;
						frm.set_value("pickup_contact_email", r.email);
					}
					if (r.phone) {
						contact_display += `<br>${r.phone}`;
					}
					if (r.mobile_no && !r.phone) {
						contact_display += `<br>${r.mobile_no}`;
					}
					frm.set_value("pickup_contact", contact_display);
				},
			});
		} else {
			if (frm.doc.pickup_from_type === "Company") {
				frappe.call({
					method: "erpnext.stock.doctype.shipment.shipment.get_company_contact",
					type: "GET",
					args: { user: frappe.session.user },
					callback: function ({ message }) {
						const r = message;
						let contact_display = `${r.first_name} ${r.last_name}`;
						if (r.email) {
							contact_display += `<br>${r.email}`;
							frm.set_value("pickup_contact_email", r.email);
						}
						if (r.phone) {
							contact_display += `<br>${r.phone}`;
						}
						if (r.mobile_no && !r.phone) {
							contact_display += `<br>${r.mobile_no}`;
						}
						frm.set_value("pickup_contact", contact_display);
					},
				});
			}
		}
	},
	set_company_contact: function (frm, delivery_type) {
		frappe.call({
			type: "GET",
			method: "erpnext.stock.doctype.shipment.shipment.get_company_contact",
			args: { user: frappe.session.user },
			callback: ({ message: r }) => {
				if (!(r.full_name && r.email && (r.phone || r.mobile_no))) {
					if (delivery_type == "Delivery") {
						frm.set_value("delivery_company", "");
						frm.set_value("delivery_contact", "");
					} else {
						frm.set_value("pickup_company", "");
						frm.set_value("pickup_contact", "");
					}
					frappe.throw(
						__("Full Name, Email or Phone/Mobile of the user are mandatory to continue.") +
							"</br>" +
							__("Please first set Full Name, Email and Phone for the user") +
							` <a href="/app/user/${frappe.session.user}">${frappe.session.user}</a>`
					);
				}
				let contact_display = r.full_name;
				if (r.email) {
					contact_display += "<br>" + r.email;
				}
				if (r.phone) {
					contact_display += "<br>" + r.phone;
				}
				if (r.mobile_no && !r.phone) {
					contact_display += "<br>" + r.mobile_no;
				}
				if (delivery_type == "Delivery") {
					frm.set_value("delivery_contact", contact_display);
					if (r.email) {
						frm.set_value("delivery_contact_email", r.email);
					}
				} else {
					frm.set_value("pickup_contact", contact_display);
					if (r.email) {
						frm.set_value("pickup_contact_email", r.email);
					}
				}
			},
		});
		frm.set_value("pickup_contact_person", frappe.session.user);
	},
	pickup_company: function (frm) {
		if (frm.doc.pickup_from_type == "Company" && frm.doc.pickup_company) {
			frm.trigger("set_pickup_company_address");
			frm.events.set_company_contact(frm, "Pickup");
		}
	},
	delivery_company: function (frm) {
		if (frm.doc.delivery_to_type == "Company" && frm.doc.delivery_company) {
			frm.trigger("set_delivery_company_address");
			frm.events.set_company_contact(frm, "Delivery");
		}
	},
	delivery_customer: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Delivery") return;
		frm.trigger("clear_delivery_fields");
		if (frm.doc.delivery_customer) {
			frm.events.set_address_name(frm, "Customer", frm.doc.delivery_customer, "Delivery");
			frm.events.set_contact_name(frm, "Customer", frm.doc.delivery_customer, "Delivery");
		}
	},
	delivery_supplier: function (frm) {
		frm.trigger("clear_delivery_fields");
		if (frm.doc.delivery_supplier) {
			frm.events.set_address_name(frm, "Supplier", frm.doc.delivery_supplier, "Delivery");
			frm.events.set_contact_name(frm, "Supplier", frm.doc.delivery_supplier, "Delivery");
		}
	},
	pickup_customer: function (frm) {
		if (frm.doc.material_request && frm.doc.material_request_direction === "Pickup") return;
		if (frm.doc.pickup_customer) {
			frm.events.set_address_name(frm, "Customer", frm.doc.pickup_customer, "Pickup");
			frm.events.set_contact_name(frm, "Customer", frm.doc.pickup_customer, "Pickup");
		}
	},
	pickup_supplier: function (frm) {
		if (frm.doc.pickup_supplier) {
			frm.events.set_address_name(frm, "Supplier", frm.doc.pickup_supplier, "Pickup");
			frm.events.set_contact_name(frm, "Supplier", frm.doc.pickup_supplier, "Pickup");
		}
	},
	set_address_name: function (frm, ref_doctype, ref_docname, delivery_type) {
		frappe.call({
			method: "erpnext.stock.doctype.shipment.shipment.get_address_name",
			type: "GET",
			args: {
				ref_doctype: ref_doctype,
				docname: ref_docname,
			},
			callback: function (r) {
				if (r.message) {
					if (delivery_type == "Delivery") {
						frm.set_value("delivery_address_name", r.message);
					} else {
						frm.set_value("pickup_address_name", r.message);
					}
				}
			},
		});
	},
	set_contact_name: function (frm, ref_doctype, ref_docname, delivery_type) {
		frappe.call({
			method: "erpnext.stock.doctype.shipment.shipment.get_contact_name",
			type: "GET",
			args: {
				ref_doctype: ref_doctype,
				docname: ref_docname,
			},
			callback: function (r) {
				if (r.message) {
					if (delivery_type == "Delivery") {
						frm.set_value("delivery_contact_name", r.message);
					} else {
						frm.set_value("pickup_contact_name", r.message);
					}
				}
			},
		});
	},
	add_template: function (frm) {
		if (frm.doc.parcel_template) {
			frappe.model.with_doc("Shipment Parcel Template", frm.doc.parcel_template, () => {
				let parcel_template = frappe.model.get_doc(
					"Shipment Parcel Template",
					frm.doc.parcel_template
				);
				let row = frappe.model.add_child(frm.doc, "Shipment Parcel", "shipment_parcel");
				row.length = parcel_template.length;
				row.width = parcel_template.width;
				row.height = parcel_template.height;
				row.weight = parcel_template.weight;
				frm.refresh_fields("shipment_parcel");
			});
		}
	},
	refresh_documents: function (frm) {
		// the value of the goods, each row's kind and the suggested Shipment Type come from the server, which
		// recomputes them on save (shipment.preview_documents); the browser adds nothing up itself.
		// After submit neither field may change: the server fills the kind of a row added then.
		if (frm.doc.docstatus !== 0) return;
		const rows = (frm.doc.shipment_documents || []).filter(
			(row) => row.reference_doctype && row.reference_name
		);
		frappe.call({
			method: "erpnext.stock.doctype.shipment.shipment.preview_documents",
			args: {
				documents: rows.map((row) => ({
					reference_doctype: row.reference_doctype,
					reference_name: row.reference_name,
				})),
			},
			callback: ({ message }) => {
				if (!message) return;
				for (const [doctype, name, kind] of message.kinds || []) {
					for (const row of rows) {
						if (row.reference_doctype === doctype && row.reference_name === name) {
							frappe.model.set_value(row.doctype, row.name, "document_kind", kind || "");
						}
					}
				}
				if (message.value_of_goods) {
					frm.set_value("value_of_goods", message.value_of_goods);
				}
				if (!frm.doc.shipment_purpose && message.purpose) {
					frm.set_value("shipment_purpose", message.purpose);
				}
			},
		});
	},
	clear_pickup_fields: function (frm) {
		let fields = [
			"pickup_address_name",
			"pickup_contact_name",
			"pickup_address",
			"pickup_contact",
			"pickup_contact_email",
			"pickup_contact_person",
		];
		for (let field of fields) {
			frm.set_value(field, "");
		}
	},
	clear_delivery_fields: function (frm) {
		let fields = [
			"delivery_address_name",
			"delivery_contact_name",
			"delivery_address",
			"delivery_contact",
			"delivery_contact_email",
		];
		for (let field of fields) {
			frm.set_value(field, "");
		}
	},
	remove_email_row: function (frm, table, fieldname) {
		$.each(frm.doc[table] || [], function (i, detail) {
			if (detail.email === fieldname) {
				cur_frm.get_field(table).grid.grid_rows[i].remove();
			}
		});
	},
});

frappe.ui.form.on("Shipment Document", {
	reference_name: function (frm) {
		frm.events.refresh_documents(frm);
	},
	shipment_documents_remove: function (frm) {
		frm.events.refresh_documents(frm);
	},
});
