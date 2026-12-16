import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const read = (path) => fs.readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");

test("Material Request review indicators retain workflow filters under both naming schemes", () => {
	const context = {
		frappe: { listview_settings: {}, defaults: { get_default() {} } },
		__: (text) => text,
	};
	vm.runInNewContext(read("stock/doctype/material_request/material_request_list.js"), context);
	const indicator = context.frappe.listview_settings["Material Request"].get_indicator;
	for (const state of [
		"Pending Approval",
		"Pending Department Manager Approval",
		"Awaiting Pricing",
		"Material Request Pending MD Approval",
		"Waiting for Approval",
		"Waiting for Department Manager",
		"Waiting for Pricing",
		"Waiting for Managing Director",
		"Rejected",
		"Returned for Changes",
	]) {
		const result = indicator({ workflow_state: state });
		assert.equal(result[0], state);
		assert.equal(
			result[1],
			["Rejected", "Returned for Changes"].includes(state) ? "red" : "orange"
		);
		assert.equal(result[2], `workflow_state,=,${state}`);
	}
});

test("invoice customer fields remain editable when returned and locked in review or after submission", () => {
	for (const doctype of ["sales_invoice", "pos_invoice"]) {
		const meta = JSON.parse(read(`accounts/doctype/${doctype}/${doctype}.json`));
		const field = meta.fields.find((field) =>
			field.read_only_depends_on?.includes("workflow_state")
		);
		for (const workflow_state of [
			undefined,
			"Draft",
			"Sales Invoice Draft",
			"Rejected",
			"Sales Invoice Rejected",
			"Returned for Changes",
			"Waiting for Approval",
		]) {
			for (const docstatus of [0, 1, 2]) {
				const locked = vm.runInNewContext(field.read_only_depends_on.slice(5), {
					doc: { docstatus, workflow_state },
				});
				assert.equal(
					Boolean(locked),
					docstatus > 0 || workflow_state === "Waiting for Approval"
				);
			}
		}
	}
});

test("manual journal withholding prompt accepts native Draft and keeps review locked", async () => {
	const dialogs = [];
	const popups = {};
	const context = {
		erpnext: { regional: { thailand: { tax_popups: popups } } },
		frappe: {
			provide() {},
			ui: {
				Dialog: function (options) {
					dialogs.push(options);
					this.show = () => {};
				},
			},
		},
		__: (text) => text,
		flt: (value) => Number(value) || 0,
		precision: () => 2,
	};
	vm.runInNewContext(read("public/js/thailand/tax_popups.js"), context);
	popups.get_withholding_choices = async () => [{ name: "Services", account: "WHT" }];
	for (const state of [
		"Draft",
		"Journal Entry Draft",
		"Waiting for Approval",
		"Journal Entry Pending Review",
	]) {
		dialogs.length = 0;
		const result = await popups.ask_journal_withholding_mode({
			doc: {
				workflow_state: state,
				docstatus: 0,
				apply_tds: 1,
				tax_withholding_category: "Services",
				voucher_type: "Journal Entry",
				accounts: [{ account: "WHT" }, { account_type: "Bank" }],
			},
		});
		const editable = ["Draft", "Journal Entry Draft"].includes(state);
		assert.equal(result, editable);
		assert.equal(dialogs.length, editable ? 1 : 0);
	}
});

function salesOrder(values = {}, write = true, readReserved = true) {
	const buttons = [];
	const updates = [];
	const handlers = {};
	const frm = {
		cscript: {},
		doc: { docstatus: 1, status: "To Deliver and Bill", items: [], ...values },
		fields_dict: { items: { grid: { update_docfield_property() {} } } },
		is_new: () => false,
		has_perm: (permission) => permission === "write" && write,
		set_df_property() {},
		page: { set_inner_btn_group_as_primary() {} },
		add_custom_button(label, callback, group) {
			buttons.push({ label, callback, group });
		},
	};
	class SellingController {
		constructor({ frm }) {
			this.frm = frm;
		}
		refresh() {}
	}
	const context = {
		cur_frm: frm,
		extend_cscript() {},
		flt: (value) => Number(value) || 0,
		__: (text) => text,
		erpnext: {
			accounts: { taxes: { setup_tax_filters() {}, setup_tax_validations() {} } },
			sales_common: { setup_selling_controller() {} },
			selling: { SellingController },
			utils: { update_child_items: (options) => updates.push(options) },
			set_unit_price_items_note() {},
		},
		frappe: {
			ui: {
				form: {
					on(doctype, events) {
						handlers[doctype] = events;
					},
				},
			},
			call() {},
			model: {
				can_create: () => false,
				can_read: () => readReserved,
				can_cancel: () => false,
			},
			boot: { sysdefaults: { over_billing_allowance: 0 } },
		},
	};
	vm.runInNewContext(read("selling/doctype/sales_order/sales_order.js"), context);
	const controller = new context.erpnext.selling.SalesOrderController({ frm });
	controller.order_type = () => {};
	controller.refresh(frm.doc);
	handlers["Sales Order"].refresh(frm);
	return { buttons, updates, frm };
}

test("Sales Order registers one Update Items action and forwards reserved stock", () => {
	const fixture = salesOrder({ __onload: { has_reserved_stock: true } });
	const buttons = fixture.buttons.filter((button) => button.label === "Update Items");
	assert.equal(buttons.length, 1);
	buttons[0].callback();
	assert.equal(fixture.updates[0].has_reserved_stock, true);
	assert.equal(fixture.updates[0].frm, fixture.frm);
});

test("Sales Order item updates retain eligibility and subcontract approval", () => {
	for (const values of [
		{ docstatus: 0 },
		{ docstatus: 2 },
		{ status: "Closed" },
		{ status: "Completed" },
		{ per_delivered: 100 },
		{ per_billed: 100 },
		{ is_subcontracted: 1, __onload: { can_update_items: false } },
	]) {
		assert.equal(
			salesOrder(values).buttons.filter((button) => button.label === "Update Items").length,
			0
		);
	}
	assert.equal(
		salesOrder({}, false).buttons.filter((button) => button.label === "Update Items").length,
		0
	);
	assert.equal(
		salesOrder({ is_subcontracted: 1, __onload: { can_update_items: true } }).buttons.filter(
			(button) => button.label === "Update Items"
		).length,
		1
	);
});

test("Sales Order shows Reserved Stock once for multiple reserved rows", () => {
	const values = { items: [{ stock_reserved_qty: 1 }, { stock_reserved_qty: 2 }] };
	assert.equal(
		salesOrder(values).buttons.filter((button) => button.label === "Reserved Stock").length,
		1
	);
	assert.equal(
		salesOrder(values, true, false).buttons.filter(
			(button) => button.label === "Reserved Stock"
		).length,
		0
	);
	assert.equal(
		salesOrder({ ...values, is_subcontracted: 1 }).buttons.filter(
			(button) => button.label === "Reserved Stock"
		).length,
		0
	);
});
