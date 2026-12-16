import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const read = (path) => fs.readFileSync(new URL(`../../${path}`, import.meta.url), "utf8");

function inspections(rows, existing = false) {
	const calls = [],
		dialogs = [],
		routes = [];
	const api = {};
	const context = {
		erpnext: { quarantine_inspections: api },
		__: (text) => text,
		frappe: {
			provide() {},
			utils: { escape_html: (text) => text.replaceAll("<", "&lt;") },
			msgprint() {},
			set_route: (...args) => routes.push(args),
			model: { with_doctype: async () => {}, sync: (doc) => [doc] },
			ui: {
				Dialog: function (options) {
					dialogs.push(options);
					this.show = () => {};
					this.hide = () => {};
				},
			},
			async call(options) {
				calls.push(options);
				return {
					message: options.method.endsWith("inspection_row_choices")
						? rows
						: {
								doctype: "Quality Inspection",
								name: existing ? "QI-1" : "new-quality-inspection-1",
								__islocal: existing ? 0 : 1,
						  },
				};
			},
		},
	};
	vm.runInNewContext(read("public/js/quarantine_inspections.js"), context);
	return {
		api,
		calls,
		dialogs,
		routes,
		frm: { doc: { doctype: "Purchase Receipt", name: "PR-1" } },
	};
}

test("single receipt row opens one unsaved inspection without a save request", async () => {
	const f = inspections([{ name: "ROW-1", idx: 1, item_code: "ITEM" }]);
	await f.api.open(f.frm);
	assert.equal(f.calls.length, 2);
	assert.ok(f.calls[1].method.endsWith("make_inspection_doc"));
	assert.equal(f.calls[1].args.child_row_reference, "ROW-1");
	assert.equal(f.routes[0][2], "new-quality-inspection-1");
	assert.equal(f.dialogs.length, 0);
});

test("multiple receipt rows require one choice before opening one inspection", async () => {
	const f = inspections([
		{ name: "ROW-1", idx: 1 },
		{ name: "ROW-2", idx: 2 },
	]);
	await f.api.open(f.frm);
	assert.equal(f.calls.length, 1);
	assert.equal(f.routes.length, 0);
	assert.equal(f.dialogs.length, 1);
	await f.dialogs[0].primary_action({ row_name: "ROW-2" });
	assert.equal(f.calls[1].args.child_row_reference, "ROW-2");
	assert.equal(f.routes.length, 1);
});

test("a selected receipt row reuses its existing inspection", async () => {
	const f = inspections([], true);
	await f.api.open(f.frm, "ROW-1");
	assert.equal(f.calls.length, 1);
	assert.equal(f.routes[0][2], "QI-1");
});

test("no assigned rows produces no inspection", async () => {
	const f = inspections([]);
	await f.api.open(f.frm);
	assert.equal(f.calls.length, 1);
	assert.equal(f.routes.length, 0);
	assert.equal(f.dialogs.length, 0);
});

test("conversion only registers the unsaved Asset Borrowing follow-up", async () => {
	const handlers = {},
		buttons = [],
		calls = [],
		routes = [];
	const namespace = {};
	const context = {
		__: (text) => text,
		frappe: {
			loan_demo_conversion: namespace,
			provide() {},
			ui: {
				form: {
					on(doctype, events) {
						handlers[doctype] = events;
					},
				},
			},
			model: {
				sync(doc) {
					return [doc];
				},
			},
			set_route: (...args) => routes.push(args),
			async call(options) {
				calls.push(options);
				return {
					message: options.method.endsWith("can_make_asset_loan")
						? true
						: { doctype: "Borrowing", name: "new-borrowing-1" },
				};
			},
		},
	};
	vm.runInNewContext(read("public/js/loan_demo_conversion.js"), context);
	assert.equal(handlers.Borrowing, undefined);
	assert.equal(namespace.open, undefined);
	await handlers["Stock to Asset Conversion"].refresh({
		doc: { docstatus: 1, borrowing: "BOR-1", name: "CONV-1" },
		add_custom_button(label, callback) {
			buttons.push({ label, callback });
		},
	});
	assert.equal(buttons.length, 1);
	assert.equal(buttons[0].label, "Asset Borrowing");
	await buttons[0].callback();
	assert.ok(calls[1].method.endsWith("make_asset_loan_doc"));
	assert.equal(routes[0][2], "new-borrowing-1");
});

test("valuation report opens an unsaved adjustment using the existing calculation API", () => {
	const buttons = [],
		dialogs = [],
		calls = [],
		routes = [];
	const context = {
		__: (text) => text,
		frappe: {
			query_reports: {},
			defaults: { get_user_default() {} },
			datetime: { get_today: () => "2026-12-15" },
			ui: {
				Dialog: function (options) {
					dialogs.push(options);
					this.show = () => {};
					this.hide = () => {};
				},
			},
			call(options) {
				calls.push(options);
				options.callback({
					message: {
						document: {
							doctype: "Stock Reconciliation",
							name: "new-stock-reconciliation-1",
							__islocal: 1,
						},
						not_adjusted: [],
					},
				});
			},
			model: { sync: (doc) => [doc] },
			set_route: (...args) => routes.push(args),
		},
	};
	vm.runInNewContext(
		read("stock/report/stock_valuation_comparison/stock_valuation_comparison.js"),
		context
	);
	context.frappe.query_reports["Stock Valuation Comparison"].onload({
		page: {
			add_inner_button(label, callback) {
				buttons.push({ label, callback });
			},
		},
		get_filter_value: () => "COMPANY",
		get_checked_items: () => [{ has_difference: true, stock_ledger_entry: "SLE-1" }],
	});
	buttons.find((button) => button.label === "Adjustment Entry").callback();
	dialogs[0].primary_action({ posting_date: "2026-12-15", posting_time: "00:00:00" });
	assert.equal(calls[0].args.save, false);
	assert.equal(routes[0][2], "new-stock-reconciliation-1");
});

test("Borrowing maps one linked conversion through standard Create without writing drafts", async () => {
	const calls = [],
		handlers = {},
		buttons = [],
		mapped = [];
	let can_create = false;
	const frappe = {
		utils: { escape_html: (text) => text.replaceAll("<", "&lt;") },
		ui: {
			form: {
				on(dt, events) {
					handlers[dt] = events;
				},
			},
		},
		model: {
			can_create: () => can_create,
			open_mapped_doc: (opts) => mapped.push(opts),
		},
		async call({ method }) {
			calls.push(method);
			return {
				message: method.endsWith("can_convert")
					? true
					: [{ loan_item: "B-1", item_code: "I-1", available: 1, serial_nos: ["001"] }],
			};
		},
		prompt(fields, done) {
			done({ loan_item: fields[0].default, qty: 1 });
		},
	};
	vm.runInNewContext(read("public/js/borrowing_stock_conversion.js"), { frappe, __: (s) => s });
	const frm = {
		doc: { name: "BOR-1", docstatus: 1, loan_type: "Stock", borrower_type: "Employee" },
		add_custom_button(label, run, group) {
			buttons.push({ label, run, group });
		},
	};
	await handlers.Borrowing.refresh(frm);
	assert.equal(buttons.length, 0);
	can_create = true;
	await handlers.Borrowing.refresh(frm);
	assert.equal(buttons.length, 1);
	assert.equal(buttons[0].group, "Create");
	assert.equal(buttons[0].label, "Stock to Asset Conversion");
	await buttons[0].run();
	assert.equal(mapped[0].args.loan_item, "B-1");
	assert.ok(mapped[0].method.endsWith(".make_conversion_doc"));
	assert.equal(calls.length, 2);
	assert.ok(!calls.some((name) => name.endsWith(".convert")));
});

test("a receipt picker escapes item codes and ignores a row after leaving its source", async () => {
	const f = inspections([
		{ name: "ROW-1", idx: 1, item_code: "<A>" },
		{ name: "ROW-2", idx: 2, item_code: "B" },
	]);
	await f.api.open(f.frm);
	assert.equal(f.dialogs[0].fields[0].options[0].label, "Row 1 · &lt;A>");
	f.frm.doc.name = "PR-2";
	await f.dialogs[0].primary_action({ row_name: "ROW-1" });
	assert.equal(f.calls.length, 1);
	assert.equal(f.routes.length, 0);
});
