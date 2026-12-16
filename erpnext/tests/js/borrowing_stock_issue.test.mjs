import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

async function form(doctype, assigned = true, create = true) {
	const buttons = [],
		calls = [],
		routes = [],
		handlers = {};
	const context = {
		__: (text) => text,
		flt: (value) => Number(value) || 0,
		erpnext: { utils: { BarcodeScanner: class {} }, toggle_serial_batch_fields() {} },
		frappe: {
			ui: {
				form: {
					on(name, events) {
						handlers[name] = events;
					},
				},
			},
			model: {
				can_read: () => false,
				can_create: (target) => create && target === "Stock Entry",
				with_doctype: async () => {},
				sync: (doc) => [doc],
			},
			db: {
				get_value: async () => ({
					message: { uses_responsible_borrowing_warehouse: assigned },
				}),
			},
			async call(options) {
				calls.push(options);
				return {
					message: { doctype: "Stock Entry", name: "new-stock-entry-1", __islocal: 1 },
				};
			},
			set_route: (...args) => routes.push(args),
		},
	};
	const path =
		doctype === "Borrowing"
			? "borrowing/doctype/borrowing/borrowing.js"
			: "stock/doctype/pick_list/pick_list.js";
	vm.runInNewContext(
		fs.readFileSync(new URL(`../../${path}`, import.meta.url), "utf8"),
		context
	);
	const frm = {
		doc: {
			doctype,
			name: doctype === "Borrowing" ? "BOR-1" : "PICK-1",
			borrowing: "BOR-1",
			docstatus: 1,
			status: doctype === "Borrowing" ? "Pending Delivery" : "Open",
			loan_type: "Stock",
			borrower_type: "Employee",
			pick_list: "PICK-1",
			material_request: "MR-1",
			purpose: "Delivery",
			items: [],
		},
		fields_dict: {},
		dashboard: { clear_headline() {}, add_indicator() {} },
		perm: [{}],
		set_intro() {},
		trigger() {},
		get_docfield() {},
		add_custom_button(label, callback, group, target) {
			buttons.push({ label, callback, group, target });
		},
	};
	await handlers[doctype].refresh(frm);
	await new Promise((resolve) => setImmediate(resolve));
	return { buttons, calls, routes };
}

for (const doctype of ["Borrowing", "Pick List"]) {
	test(`${doctype} offers one unsaved native Stock Entry action for an assigned warehouse`, async () => {
		const f = await form(doctype);
		const actions = f.buttons.filter((button) => button.label === "Stock Entry");
		assert.equal(actions.length, 1);
		assert.equal(actions[0].group, "Create");
		assert.equal(actions[0].target, "Stock Entry");
		assert.equal(f.calls.length, 0);
		await actions[0].callback();
		assert.equal(f.calls.length, 1);
		assert.equal(f.calls[0].method, "erpnext.borrowing.stock_issue.make_stock_entry");
		assert.equal(f.calls[0].args.borrowing, "BOR-1");
		assert.deepEqual(f.routes[0], ["Form", "Stock Entry", "new-stock-entry-1"]);
		assert.ok(!f.buttons.some((button) => button.label === "Prepare Stock Entry"));
	});

	test(`${doctype} hides the issue action without assignment or create permission`, async () => {
		for (const [assigned, create] of [
			[false, true],
			[true, false],
		]) {
			const f = await form(doctype, assigned, create);
			assert.ok(!f.buttons.some((button) => button.label === "Stock Entry"));
			assert.equal(f.calls.length, 0);
		}
	});
}
