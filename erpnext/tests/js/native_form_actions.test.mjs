import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = (file) => readFileSync(new URL("../../" + file, import.meta.url), "utf8");

function desk() {
	const handlers = {},
		buttons = [],
		routes = [],
		calls = [],
		prompts = [],
		local = [];
	const frappe = {
		provide() {},
		utils: { escape_html: (value) => value.replaceAll("<", "&lt;") },
		ui: { form: { on: (name, events) => Object.assign((handlers[name] ??= {}), events) } },
		tour: {},
		model: {
			can_create: () => true,
			with_doctype: async () => {},
			sync: (doc) => {
				local.push(doc);
				doc.name = "new-local";
				return [doc];
			},
		},
		set_route(...path) {
			routes.push(path);
		},
		prompt(fields, submit) {
			prompts.push({ fields, submit });
		},
		msgprint(text) {
			calls.push(text);
		},
		throw(text) {
			throw Error(text);
		},
	};
	const erpnext = {
		utils: {},
		bom: {},
		TransactionController: class {},
		stock_reservation: {},
		integrations: {},
		landed_cost_taxes_and_charges: { setup_triggers() {} },
	};
	const frm = {
		doc: { name: "Source", docstatus: 1, modified: "version-1" },
		is_new: () => false,
		is_dirty: () => false,
		save() {
			throw Error("No draft persistence");
		},
		add_custom_button(label, run, group) {
			buttons.push({ label, run, group });
			return { addClass() {} };
		},
	};
	const context = vm.createContext({
		frappe,
		erpnext,
		cur_frm: frm,
		extend_cscript() {},
		__: (s) => s,
		flt: Number,
		cint: Number,
		$: { extend: Object.assign },
		moment: (date) => ({ format: () => date.toISOString().slice(0, 10) }),
	});
	const run = (file) => vm.runInContext(source(file), context);
	return { frappe, erpnext, frm, handlers, buttons, routes, calls, prompts, local, run };
}

test("choose just one order to review, without syncing or saving other candidates", async () => {
	const d = desk();
	d.run("public/js/open_prepared_document.js");
	d.frappe.call = async ({ args }) => {
		assert.equal(args.save, 0);
		return {
			message: ["A<", "B"].map((supplier) => ({ supplier, doctype: "Purchase Order" })),
		};
	};
	await d.erpnext.utils.open_prepared_document(d.frm, "Purchase Order", "method", {});
	assert.equal(d.local.length, 0);
	assert.equal(d.prompts.length, 1);
	assert.equal(d.prompts[0].fields[0].options[0].label, "1 · A&lt;");
	await d.prompts[0].submit({ choice: "2" });
	assert.equal(d.local.length, 1);
	assert.equal(d.local[0].supplier, "B");
	assert.equal(d.local[0].__islocal, 1);
	assert.equal(d.local[0].__unsaved, 1);
	assert.deepEqual(d.routes, [["Form", "Purchase Order", "new-local"]]);
});

test("open one unsaved target and ignore a response if the source was edited", async () => {
	for (const stale of [false, true]) {
		const d = desk();
		d.run("public/js/open_prepared_document.js");
		d.frappe.call = async ({ args }) => {
			assert.equal(args.save, 0);
			if (stale) d.frm.doc.modified = "version-2";
			return { message: [{ doctype: "Work Order" }] };
		};
		await d.erpnext.utils.open_prepared_document(d.frm, "Work Order", "method", {});
		assert.equal(d.prompts.length, 0);
		assert.equal(d.local.length, stale ? 0 : 1);
	}
});

test("production plan shares unreservation and the voucher report across both tables", () => {
	const d = desk();
	d.run("public/js/stock_reservation.js");
	d.run("manufacturing/doctype/production_plan/production_plan.js");
	d.frm.events = d.handlers["Production Plan"];
	Object.assign(d.frm.doc, {
		doctype: "Production Plan",
		reserve_stock: 1,
		sub_assembly_items: [{ required_qty: 5, stock_reserved_qty: 2, modified: "2026-02-01" }],
		mr_items: [{ required_bom_qty: 10, stock_reserved_qty: 1, modified: "2026-02-03" }],
	});
	d.frm.events.setup_stock_reservation(d.frm);
	assert.deepEqual(
		d.buttons.map((b) => b.label),
		[
			"Reserve for Sub-assembly",
			"Reserve for Raw Materials",
			"Unreserve Stock",
			"Reserved Stock",
		]
	);
	d.buttons[3].run();
	assert.equal(d.frappe.route_options.to_date, "2026-02-03");
	assert.equal(d.frappe.route_options.voucher_no, d.frm.doc.name);
	assert.deepEqual(d.routes, [["query-report", "Reserved Stock"]]);
});

test("one Plaid link and one sync command remain", () => {
	const d = desk();
	d.run("erpnext_integrations/doctype/plaid_settings/plaid_settings.js");
	d.frm.doc.enabled = 1;
	d.handlers["Plaid Settings"].refresh(d.frm);
	assert.deepEqual(
		d.buttons.map((b) => b.label),
		["Link a new bank account", "Sync Now"]
	);
});

test("resetting supplied materials only updates the open form", () => {
	const d = desk();
	d.run("subcontracting/doctype/subcontracting_receipt/subcontracting_receipt.js");
	let dirty = false;
	Object.assign(d.frm, {
		clear_table(field) {
			assert.equal(field, "supplied_items");
		},
		dirty() {
			dirty = true;
		},
		call({ method, callback }) {
			assert.equal(method, "reset_raw_materials");
			callback({});
		},
		refresh_field(field) {
			assert.equal(field, "supplied_items");
		},
	});
	d.frm.doc.set_posting_time = 1;
	d.handlers["Subcontracting Receipt"].reset_raw_materials_table(d.frm);
	assert.ok(dirty);
});

test("Journal, Budget and BOM Creator have no quick draft insertion or automatic cancellation", () => {
	assert.doesNotMatch(
		source("accounts/doctype/journal_entry/journal_entry.js"),
		/\.quick_entry\(|Quick Journal Entry|frm\.save\(/
	);
	assert.doesNotMatch(
		source("accounts/doctype/budget/budget.js"),
		/revise_budget|Revise Budget/
	);
	assert.doesNotMatch(
		source("manufacturing/doctype/bom_creator/bom_creator.js"),
		/frappe\.db\.insert/
	);
	const d = desk();
	d.run("manufacturing/doctype/bom_creator/bom_creator.js");
	d.frm.is_new = () => true;
	Object.assign(d.frm.doc, { docstatus: 0, design_file: "/private/files/design.csv", company: "CD", item_code: "Part" });
	// Changing an import file on a new design must leave saving to the user.
	d.handlers["BOM Creator"].read_design_file(d.frm);
});

test("BOM Creator validates and fills a local form without inserting or replacing another document", async () => {
	for (const stale of [false, true]) {
		const d = desk();
		let options,
			hidden = false,
			focused = false;
		d.frappe.defaults = { get_user_default() {}, get_global_default() {} };
		d.frappe.db = {
			get_value: async () => {
				if (stale) d.frm.doc = { name: "Another" };
				return { message: { is_stock_item: 1 } };
			},
		};
		d.frappe.ui.Dialog = class {
			constructor(config) {
				options = config;
				this.fields_dict = { item_code: {}, is_phantom: { value: 0 } };
			}
			show() {}
			hide() {
				hidden = true;
			}
		};
		d.frm.is_new = () => true;
		d.frm.fields_dict = {
			item_code: {
				tab: {
					set_active() {
						focused = true;
					},
				},
			},
		};
		d.frm.set_value = async (fields) => Object.assign(d.frm.doc, fields);
		d.run("manufacturing/doctype/bom_creator/bom_creator.js");
		d.handlers["BOM Creator"].make_new_entry(d.frm);
		assert.equal(options.primary_action_label, "Continue");
		await options.primary_action({ name: "Assembly", item_code: "Part", qty: 2 });
		assert.equal(d.frm.doc.__newname, stale ? undefined : "Assembly");
		assert.equal(d.frm.doc.item_code, stale ? undefined : "Part");
		assert.equal(hidden, !stale);
		assert.equal(focused, !stale);
		assert.equal(d.routes.length, 0);
	}
});

test("Production Plan creates only eligible documents with no save or submit choice", async () => {
	const d = desk();
	d.run("manufacturing/doctype/production_plan/production_plan.js");
	d.frm.events = d.handlers["Production Plan"];
	Object.assign(d.frm.doc, {
		po_items: [
			{ doctype: "Production Plan Item", name: "FG", planned_qty: 4, ordered_qty: 0 },
		],
		sub_assembly_items: [{ qty: 2, received_qty: 1, type_of_manufacturing: "Subcontract" }],
		mr_items: [{ quantity: 5, requested_qty: 1 }],
	});
	const opened = [];
	d.erpnext.utils.open_prepared_document = (frm, target, method, args) => {
		assert.equal(
			method,
			"erpnext.manufacturing.doctype.production_plan.production_plan.prepare_documents"
		);
		assert.equal(args.source_name, frm.doc.name);
		assert.equal(target, args.target);
		opened.push(target);
	};
	assert(d.frm.events.add_create_buttons(d.frm));
	for (const button of d.buttons) {
		assert.equal(button.group, "Create");
		await button.run();
	}
	assert.deepEqual(opened, ["Work Order", "Purchase Order", "Material Request"]);
	d.buttons.length = 0;
	d.frappe.model.can_create = (target) => target !== "Purchase Order";
	d.frm.doc.__onload = { pending_work_order_qty: { production_plan_item: { FG: 0 } } };
	d.frm.events.add_create_buttons(d.frm);
	assert.deepEqual(
		d.buttons.map((b) => b.label),
		["Material Request"]
	);
	d.frm.doc.mr_items[0].requested_qty = 5;
	d.buttons.length = 0;
	assert.equal(d.frm.events.add_create_buttons(d.frm), false);
	assert.deepEqual(d.buttons, []);
});

test("Job Card exposes a single standard Stock Entry mapper for remaining output", () => {
	const d = desk();
	d.run("manufacturing/doctype/job_card/job_card.js");
	const open = [];
	d.frappe.model.open_mapped_doc = (options) => open.push(options);
	Object.assign(d.frm.doc, {
		track_semi_finished_goods: 1,
		skip_material_transfer: 1,
		manufactured_qty: 1,
		process_loss_qty: 1,
		for_quantity: 4,
		pending_qty: 0,
	});
	const setup = d.handlers["Job Card"].setup_stock_entry;
	setup(d.frm);
	assert.deepEqual(
		d.buttons.map((b) => [b.group, b.label]),
		[["Create", "Stock Entry"]]
	);
	d.buttons[0].run();
	assert.equal(
		open[0].method,
		"erpnext.manufacturing.doctype.job_card.job_card.make_manufacture_stock_entry"
	);
	d.buttons.length = 0;
	d.frm.doc.manufactured_qty = 3;
	setup(d.frm);
	assert.deepEqual(d.buttons, []);
	d.frm.doc.manufactured_qty = 0;
	d.frappe.model.can_create = () => false;
	setup(d.frm);
	assert.deepEqual(d.buttons, []);
});
