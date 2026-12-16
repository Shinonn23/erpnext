import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";

const source = readFileSync(
  new URL("../../stock/report/stock_balance/stock_balance.js", import.meta.url),
  "utf8"
);

function setup() {
  const settings = {};
  const saves = [];
  const alerts = [];
  const routes = [];
  let user = "warehouse@example.com";
  const frappe = {
    query_reports: {},
    defaults: { get_default: () => "Company" },
    datetime: { get_today: () => "2026-12-16", add_months: () => "2026-11-16" },
    get_user_settings: () => (settings[user] ||= {}),
    model: {
      user_settings: {
        save: (doctype, key, value) => {
          saves.push([user, doctype, key, value]);
          settings[user][key] = value;
          return Promise.resolve();
        },
      },
    },
    set_route: (...args) => routes.push(args),
    show_alert: (message) => alerts.push(message),
  };
  vm.runInNewContext(source, {
    frappe,
    __: (value) => value,
    erpnext: {
      utils: { warehouse_type_options: [], add_inventory_dimensions() {} },
    },
  });
  const reportSettings = frappe.query_reports["Stock Balance"];
  const display = reportSettings.filters.find(
    (df) => df.fieldname === "display_uom"
  );
  function open(route = {}) {
    const values = Object.fromEntries(
      reportSettings.filters.map((df) => [df.fieldname, df.default])
    );
    Object.assign(
      values,
      { include_uom: "Box", show_alt_uom_balance: 1 },
      route
    );
    const hidden = {};
    const buttons = {};
    const report = {
      _no_refresh: true,
      refreshes: 0,
      get_filter_value: (key) => values[key],
      get_filter: (key) => ({ set_input: (value) => (values[key] = value) }),
      toggle_filter_display: (key, flag) => (hidden[key] = flag),
      refresh(changed) {
        assert.equal(changed, true);
        this.refreshes++;
      },
      get_values: () => ({ ...values }),
      page: {
        add_inner_button: (label, handler) => (buttons[label] = handler),
      },
    };
    // QueryReport applies route filters under _no_refresh before onload.
    if ("display_uom" in route) display.on_change(report);
    reportSettings.onload(report);
    report._no_refresh = false;
    return {
      report,
      values,
      hidden,
      buttons,
      change(value) {
        values.display_uom = value;
        return display.on_change(report);
      },
    };
  }
  return {
    settings,
    saves,
    alerts,
    reportSettings,
    userSettings: frappe.model.user_settings,
    routes,
    display,
    open,
    login: (name) => (user = name),
  };
}

test("native select defaults safely and reads current account settings on every SPA open", () => {
  const env = setup();
  assert.equal(env.display.fieldtype, "Select");
  assert.equal(env.display.label, "Display UOM");
  assert.equal(env.display.options, "Stock UOM\nPurchase UOM");
  assert.equal(env.open().values.display_uom, "Stock UOM");
  env.settings["warehouse@example.com"].stock_balance_display_uom = "invalid";
  assert.equal(env.open().values.display_uom, "Stock UOM");
  env.open().change("Purchase UOM");
  assert.equal(env.open().values.display_uom, "Purchase UOM");
  env.login("lab@example.com");
  assert.equal(env.open().values.display_uom, "Stock UOM");
  env.login("warehouse@example.com");
  assert.equal(env.open().values.display_uom, "Purchase UOM");
});

test("explicit changes save native preference, refresh and preserve alternate controls", () => {
  const env = setup();
  const view = env.open();
  assert.equal(view.hidden.include_uom, false);
  view.change("Purchase UOM");
  assert.deepEqual(env.saves[0], [
    "warehouse@example.com",
    "Stock Ledger Entry",
    "stock_balance_display_uom",
    "Purchase UOM",
  ]);
  assert.equal(view.hidden.include_uom, true);
  assert.equal(view.hidden.show_alt_uom_balance, true);
  assert.equal(view.report.refreshes, 1);
  const reopened = env.open();
  assert.equal(reopened.hidden.include_uom, true);
  assert.equal(reopened.hidden.show_alt_uom_balance, true);
  view.change("Stock UOM");
  assert.equal(view.hidden.include_uom, false);
  assert.equal(view.hidden.show_alt_uom_balance, false);
  assert.equal(view.values.include_uom, "Box");
  assert.equal(view.values.show_alt_uom_balance, 1);
  assert.equal(view.report.refreshes, 2);
});

test("route and setup changes do not save preferences or trigger extra refresh", () => {
  const env = setup();
  env.open().change("Purchase UOM");
  const view = env.open({ display_uom: "Stock UOM" });
  assert.equal(view.values.display_uom, "Stock UOM");
  assert.equal(view.hidden.include_uom, false);
  assert.equal(view.report.refreshes, 0);
  assert.equal(env.saves.length, 1);
  assert.equal(env.open().values.display_uom, "Purchase UOM");
  view.report._no_refresh = true;
  view.change("Purchase UOM");
  assert.equal(env.saves.length, 1);
  assert.equal(view.report.refreshes, 0);
});

test("Stock Ledger route drops report-specific display mode and retains other filters", () => {
  const env = setup();
  const view = env.open({ display_uom: "Purchase UOM", warehouse: ["Main"] });
  view.buttons["View Stock Ledger"]();
  const [page, name, filters] = env.routes[0];
  assert.equal(page, "query-report");
  assert.equal(name, "Stock Ledger");
  assert.equal("display_uom" in filters, false);
  assert.deepEqual(filters.warehouse, ["Main"]);
  assert.equal(filters.include_uom, "Box");
  assert.equal(view.values.display_uom, "Purchase UOM");
});

test("rapid choices persist in order even when the first save is delayed", async () => {
  const env = setup();
  const view = env.open();
  const save = env.userSettings.save;
  let release;
  const first = new Promise((resolve) => (release = resolve));
  env.userSettings.save = (...args) => first.then(() => save(...args));
  view.change("Purchase UOM");
  const last = view.change("Stock UOM");
  assert.equal(view.report.refreshes, 2);
  release();
  await last;
  assert.deepEqual(
    env.saves.map((args) => args.at(-1)),
    ["Purchase UOM", "Stock UOM"]
  );
  assert.equal(env.open().values.display_uom, "Stock UOM");
});

test("failed preferences do not block display or future saves", async () => {
  const env = setup();
  const view = env.open();
  const save = env.userSettings.save;
  env.userSettings.save = () => Promise.reject(new Error("offline"));
  await view.change("Purchase UOM");
  assert.equal(env.alerts.length, 1);
  assert.equal(view.report.refreshes, 1);
  env.userSettings.save = save;
  await view.change("Stock UOM");
  assert.equal(env.saves.length, 1);
});

test("prepared results reflect their original units without replacing the user default", () => {
  const env = setup();
  env.open().change("Purchase UOM");
  const view = env.open();
  view.report.prepared_report_name = "archive";
  view.report.prepared_report_document = { filters: "{}" };
  env.reportSettings.after_refresh(view.report);
  assert.equal(view.values.display_uom, "Stock UOM");
  assert.equal(view.hidden.include_uom, false);
  view.report.prepared_report_document.filters = JSON.stringify({
    display_uom: "Purchase UOM",
  });
  env.reportSettings.after_refresh(view.report);
  assert.equal(view.values.display_uom, "Purchase UOM");
  assert.equal(view.hidden.include_uom, true);
  assert.equal(env.saves.length, 1);
  assert.equal(view.report.refreshes, 0);
});
