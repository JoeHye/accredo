// Runs the real app/static/wizard.js delete-application helpers in Node (no DOM library needed).
// Run from the repo root:  node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/wizard.js", import.meta.url), "utf8");

function element(id) {
    return { id, value: "", innerHTML: "", textContent: "", disabled: false, hidden: false, className: "",
             style: {}, classList: { add() {}, remove() {}, contains: () => false } };
}

function load(fetchImpl) {
    const els = {};
    const sandbox = {
        console: { log() {}, error() {}, warn() {} },
        document: {
            addEventListener() {},
            getElementById: (id) => (els[id] = els[id] || element(id)),
        },
        fetch: fetchImpl || (async () => { throw new Error("no network in this test"); }),
        alert() {}, confirm: () => true, setTimeout: () => 0,
    };
    vm.createContext(sandbox);
    vm.runInContext(source, sandbox);
    return { w: sandbox, els };
}

const EVIL = `<img src=x onerror="alert(1)">`;

test("the typed ID must match exactly before deleting is allowed", () => {
    const { w } = load();
    assert.equal(w.isDeleteConfirmed("42", 42), true);
    assert.equal(w.isDeleteConfirmed(" 42 ", 42), true);
    assert.equal(w.isDeleteConfirmed("", 42), false);
    assert.equal(w.isDeleteConfirmed("4", 42), false);
    assert.equal(w.isDeleteConfirmed("420", 42), false);
    assert.equal(w.isDeleteConfirmed(null, 42), false);
});

test("the Delete button stays disabled until the typed ID matches", () => {
    const { w, els } = load();
    vm.runInContext("applicationId = 42;", w);
    els["delete-app-submit"] = element("delete-app-submit");
    els["delete-app-submit"].disabled = true;
    els["delete-app-confirm"] = element("delete-app-confirm");
    for (const [typed, enabled] of [["4", false], ["42", true], ["421", false], ["", false]]) {
        els["delete-app-confirm"].value = typed;
        w.onDeleteConfirmInput();
        assert.equal(els["delete-app-submit"].disabled, !enabled, `typed ${JSON.stringify(typed)}`);
    }
});

test("the dialog shows the counts and escapes institution and status text", () => {
    const { w } = load();
    const html = w.deleteDialogHtml({ id: 7, institution_name: EVIL, status: EVIL },
        { responses: 3, answered: 2, exhibits: 5, table_rows: 4, members: 1, assignments: 6 });
    assert.ok(!html.includes("<img"), "user text must be escaped");
    assert.match(html, /Application #7/);
    assert.match(html, /2 answered items \(3 responses saved\)/);
    assert.match(html, /5 uploaded exhibits/);
    assert.match(html, /id="delete-app-submit"[^>]*disabled/);
});

test("a successful delete closes the dialog and re-initializes to the onboarding state", async () => {
    const calls = [];
    const fetchImpl = async (url, opts = {}) => {
        calls.push([url, opts.method || "GET", opts.body]);
        if (url === "/api/applications/42" && opts.method === "DELETE") {
            return { ok: true, status: 200, json: async () => ({ deleted_application_id: 42 }) };
        }
        if (url === "/api/applications") return { ok: true, status: 200, json: async () => [] };
        if (url === "/api/standard-packs") return { ok: true, status: 200, json: async () => [] };
        return { ok: false, status: 500, json: async () => ({}) };
    };
    const { w, els } = load(fetchImpl);
    vm.runInContext("applicationId = 42;", w);
    els["delete-app-confirm"] = element("delete-app-confirm");
    els["delete-app-confirm"].value = "42";
    await w.submitDeleteApplication();
    const del = calls.find(c => c[1] === "DELETE");
    assert.deepEqual(JSON.parse(del[2]), { confirm_application_id: 42 });
    assert.ok(calls.some(c => c[0] === "/api/applications" && c[1] === "GET"), "re-loads the application list");
    assert.equal(vm.runInContext("applicationId", w), null);
    assert.equal(els["btn-delete-application"].hidden, true, "no application left: button hidden");
});

test("a failed delete keeps the dialog open and shows the error", async () => {
    const fetchImpl = async () => ({ ok: false, status: 503,
        json: async () => ({ error: "storage_unavailable", message: "File storage is temporarily unavailable." }) });
    const { w, els } = load(fetchImpl);
    vm.runInContext("applicationId = 42;", w);
    els["delete-app-confirm"] = element("delete-app-confirm");
    els["delete-app-confirm"].value = "42";
    await w.submitDeleteApplication();
    assert.match(els["delete-app-status"].className, /save-error/);
    assert.equal(els["delete-app-submit"].disabled, false, "can retry");
    assert.equal(vm.runInContext("applicationId", w), 42);
});
