import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(new URL("./stock_count.js", import.meta.url), "utf8");
const code = source.slice(source.indexOf("erpnext.stock_count.count_in_uom ="));
const child_form_start = source.indexOf('frappe.ui.form.on("Stock Count Item",');
const child_form_end = source.indexOf("\n});", child_form_start) + 4;
let dialog, messages = [], row, child_handlers;
const context = {
	erpnext: { stock_count: {} }, __: (s) => s, flt: Number,
	locals: { "Stock Count Item": {} },
	frappe: {
		ui: {
			Dialog: class { constructor(options) { this.options = options; dialog = this; } show() {} hide() {} },
			form: { on: (_doctype, handlers) => { child_handlers = handlers; } },
		},
		model: { set_value: async (_dt, _name, field, value) => {
			Object.assign(row, typeof field === "string" ? { [field]: value } : field);
		} },
		msgprint: (message) => messages.push(message),
	},
};
vm.runInNewContext(code, context);
vm.runInNewContext(source.slice(child_form_start, child_form_end), context);
function open() {
	row = { idx: 1, doctype: "Stock Count Item", name: "ROW", item_code: "LYSE", counted_qty: 0 };
	messages = [];
	context.erpnext.stock_count.count_in_uom({ doc: { items: [row] }, refresh_field() {} });
	dialog.count_units = { row: "1: LYSE —  — ", stock_uom: "Test", whole_stock: true,
		uoms: [{ uom: "Bottle", factor: 720 }, { uom: "Test", factor: 1 }] };
}

test("mixed packages convert to one canonical stock count", async () => {
	open();
	await dialog.options.primary_action({ row: "1: LYSE —  — ", uom: "Bottle", qty: 2 });
	assert.equal(row.counted_qty, 1440);
	await dialog.options.primary_action({ row: "1: LYSE —  — ", uom: "Test", qty: 3, add: 1 });
	assert.equal(row.counted_qty, 1443);
	assert.equal(row.stock_uom, "Test");
});

test("fractional stock units, serial overcounts and stale row conversions are rejected", async () => {
	open();
	await dialog.options.primary_action({ row: "1: LYSE —  — ", uom: "Test", qty: 0.5 });
	assert.equal(row.counted_qty, 0);
	assert.match(messages.pop(), /whole number/);
	row.serial_no = "SERIAL";
	await dialog.options.primary_action({ row: "1: LYSE —  — ", uom: "Test", qty: 2 });
	assert.equal(row.counted_qty, 0);
	assert.match(messages.pop(), /serial number/);
	dialog.count_units.row = "2: OTHER";
	await dialog.options.primary_action({ row: "1: LYSE —  — ", uom: "Test", qty: 1 });
	assert.equal(row.counted_qty, 0);
});

test("apply both units from a single row, replacing the old total only when both entries are valid", async () => {
	open();
	context.locals[row.doctype][row.name] = row;
	const grid = { df: {}, get_row: () => ({ count_units: dialog.count_units }) };
	const frm = { doc: { status: "In Progress" }, fields_dict: { items: { grid } }, refresh_field() {} };
	Object.assign(row, {
		counted_qty: 900,
		count_input_qty: 2,
		count_input_uom: "Bottle",
		count_extra_qty: 3,
	});
	await child_handlers.apply_row_count_uom(frm, row.doctype, row.name);
	assert.equal(row.counted_qty, 900);
	assert.match(messages.pop(), /choose a unit/);

	row.count_extra_uom = "Test";
	await child_handlers.apply_row_count_uom(frm, row.doctype, row.name);
	assert.equal(row.counted_qty, 1443);
	assert.equal(row.stock_uom, "Test");
	assert.equal(row.is_counted, 1);
	assert.equal(row.count_input_uom, "");
	assert.equal(row.count_extra_qty, null);
});
