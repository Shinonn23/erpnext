import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const source = fs.readFileSync(new URL("../../stock/doctype/stock_entry/stock_entry.js", import.meta.url), "utf8");

function setup({ dirty = false, is_new = false, docstatus = 0, existing = false } = {}) {
	const handlers = {}, calls = [], messages = [], routes = [], dialogs = [];
	let saves = 0;
	const frm = {
		doctype: "Stock Entry", doc: { name: "SE-1", docstatus },
		is_new: () => is_new, is_dirty: () => dirty,
		save() { saves += 1; return Promise.resolve(); },
	};
	const context = {
		__: (text) => text, cur_frm: { cscript: {} }, extend_cscript() {},
		erpnext: { stock: { StockController: class {} }, landed_cost_taxes_and_charges: { setup_triggers() {} } },
		frappe: {
			provide() {}, msgprint: (message) => messages.push(message), show_alert() {},
			ui: {
				form: { on(doctype, events) { handlers[doctype] = events; } },
				Dialog: function (options) { dialogs.push(options); this.show = () => {}; this.hide = () => {}; },
			},
			model: { sync: (doc) => [doc] }, set_route: (...args) => routes.push(args),
			call(options) {
				calls.push(options);
				options.callback({ message: { doctype: "Shipment", name: existing ? "SHIP-1" : "new-shipment-1" } });
			},
			async xcall(method, args) {
				calls.push({ method, args });
				return {
					fg_values: [{ fg_field: "fg_batch_no", value: "FG-LOT" }],
					raw_materials: [{ name: "RAW-1", item_code: "RAW", qty: -1 }],
				};
			},
		},
	};
	vm.runInNewContext(source, context);
	return { context, frm, calls, messages, routes, dialogs, handlers: handlers["Stock Entry"], saves: () => saves };
}

test("Shipment action opens one unsaved or existing document through the read-only Desk mapper", () => {
	for (const existing of [false, true]) {
		const f = setup({ existing });
		f.context.make_shipment_from_stock_asset_transaction(f.frm);
		assert.equal(f.calls.length, 1);
		assert.equal(f.calls[0].method, "erpnext.stock.doctype.shipment.shipment.make_shipment_doc");
		assert.equal(f.calls[0].args.source_name, "SE-1");
		assert.equal(f.routes[0][2], existing ? "SHIP-1" : "new-shipment-1");
		assert.equal(f.saves(), 0);
	}
});

test("Shipment action asks for native Save on a new or dirty source without writing", () => {
	for (const values of [{ dirty: true }, { is_new: true }, { dirty: true, docstatus: 1 }]) {
		const f = setup(values);
		f.context.make_shipment_from_stock_asset_transaction(f.frm);
		assert.deepEqual(f.messages, ["Save your changes before continuing."]);
		assert.equal(f.calls.length, 0);
		assert.equal(f.routes.length, 0);
		assert.equal(f.saves(), 0);
	}
});

test("finished-good mapping asks for native Save on new or dirty sources", async () => {
	for (const values of [{ dirty: true }, { is_new: true }, { dirty: true, docstatus: 1 }]) {
		const f = setup(values);
		await f.handlers.map_raw_materials_to_finished_goods(f.frm);
		assert.deepEqual(f.messages, ["Save your changes before continuing."]);
		assert.equal(f.calls.length, 0);
		assert.equal(f.dialogs.length, 0);
		assert.equal(f.saves(), 0);
	}
});

test("clean draft and submitted finished-good mapping retain their explicit mapping action", async () => {
	for (const docstatus of [0, 1]) {
		const f = setup({ docstatus });
		await f.handlers.map_raw_materials_to_finished_goods(f.frm);
		assert.equal(f.dialogs.length, 1);
		assert.ok(f.calls[0].method.endsWith(".get_fg_mapping"));
		await f.dialogs[0].primary_action({ raw_materials: [{ entry: "RAW-1", fg_value: "FG-LOT" }] });
		assert.ok(f.calls[1].method.endsWith(".set_fg_mapping"));
		assert.equal(f.calls[1].args.mapping["RAW-1"].value, "FG-LOT");
		assert.equal(f.saves(), 0);
	}
});

test("submitted Stock Entry shipment mapping still opens the mapped document", () => {
	const f = setup({ docstatus: 1 });
	f.context.make_shipment_from_stock_asset_transaction(f.frm);
	assert.equal(f.calls.length, 1);
	assert.deepEqual(f.routes[0], ["Form", "Shipment", "new-shipment-1"]);
	assert.equal(f.saves(), 0);
});
