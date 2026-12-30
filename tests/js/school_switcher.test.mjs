// School switcher and "Add a school": runs the real app/static/wizard.js in Node.
// Run from the repo root:  node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/wizard.js", import.meta.url), "utf8");
const EVIL = `<img src=x onerror="alert(1)">`;
const ok = (body) => ({ ok: true, status: 200, json: async () => body });

function load(fetchImpl, search = "") {
    const els = {}, opened = [], alerts = [];
    const element = (id) => ({ id, value: "", innerHTML: "", textContent: "", disabled: false, hidden: false, checked: false,
        className: "", style: {}, classList: { add() {}, remove() {}, contains: () => false } });
    const sandbox = {
        console: { log() {}, error() {}, warn() {} },
        document: { addEventListener() {}, querySelector: () => null, querySelectorAll: () => [],
                    getElementById: (id) => (els[id] = els[id] || element(id)) },
        window: { location: { search, assign: (u) => opened.push(u) } },
        fetch: fetchImpl || (async () => { throw new Error("no network in this test"); }),
        alert: (m) => alerts.push(m), confirm: () => true, setTimeout: () => 0, clearTimeout() {},
    };
    vm.createContext(sandbox);
    vm.runInContext(source, sandbox);
    return { w: sandbox, els, opened, alerts, run: (code) => vm.runInContext(code, sandbox) };
}

// The sidebar and progress bar refresh in the background after a save.
const sidebar = (url) => ok(url.endsWith("/subsections") ? [] : { completed: 0, total_required: 0, percentage: 0, incomplete_criteria: [], dead_citations: 0, narratives_checked: 0, items: [] });

const APPS = [{ id: 7, portfolio_id: 2, institution_name: "Beta", is_owner: true },
              { id: 5, portfolio_id: 1, institution_name: EVIL, is_owner: false }];

test("?app= picks the application, and an id that is not the user's falls back to the newest", async () => {
    for (const [search, want] of [["?app=5", 5], ["?app=999", 7], ["", 7], ["?app=5x", 7]]) {
        const t = load(async (url) => url === "/api/applications" ? ok(APPS) : ({ ok: false, status: 500, json: async () => ({}) }), search);
        await t.w.initializeApplication();
        assert.equal(t.run("applicationId"), want, search);
    }
});

test("the switcher escapes names, marks shared applications and offers Add a school", () => {
    const t = load();
    t.run(`allUserApplications = ${JSON.stringify(APPS)}; applicationId = 7; renderApplicationSwitcher();`);
    const select = t.els["application-select"];
    assert.ok(!select.innerHTML.includes("<img"));
    assert.match(select.innerHTML, /value="7" selected/);
    assert.match(select.innerHTML, /shared with you/);
    assert.equal(select.disabled, false);
    assert.equal(t.els["btn-add-school"].hidden, false);
});

test("switching waits for a save in progress, then loads the other application's page", async () => {
    let finish;
    const t = load((url) => url.includes("/responses/") ? new Promise(r => { finish = () => r(ok({ saved_at: "2026-01-01T00:00:00Z" })); })
                                                        : Promise.resolve(sidebar(url)));
    t.run(`allUserApplications = ${JSON.stringify(APPS)}; applicationId = 7;`);
    t.w.saveResponse("q1");
    const switching = t.w.switchApplication("5");
    await new Promise(r => setImmediate(r));
    assert.deepEqual(t.opened, [], "must not leave before the save finishes");
    finish();
    await switching;
    assert.deepEqual(t.opened, ["/wizard?app=5"]);
});

test("a failed save keeps the user on the page", async () => {
    const t = load(async () => ({ ok: false, status: 500, json: async () => ({ error: "down" }) }));
    t.run(`allUserApplications = ${JSON.stringify(APPS)}; applicationId = 7;`);
    t.w.saveResponse("q1");
    await t.w.switchApplication("5");
    assert.deepEqual(t.opened, []);
    assert.equal(t.alerts.length, 1);
    assert.equal(t.run("applicationId"), 7);
});

test("only the user's own list can be switched to", async () => {
    const t = load();
    t.run(`allUserApplications = ${JSON.stringify(APPS)}; applicationId = 7;`);
    await t.w.switchApplication("999");
    await t.w.switchApplication("7");
    assert.deepEqual(t.opened, []);
});

async function finish(state, fields = {}) {
    const posts = [];
    const t = load(async (url, opts = {}) => {
        if (opts.method === "POST") { posts.push(JSON.parse(opts.body)); return ok({ id: 9 }); }
        if (opts.method === "PUT") { posts.push(["PUT", url]); return ok({}); }
        return ok([]);
    });
    t.run(`applicationId = 7; Object.assign(onboardingState, ${JSON.stringify({ packs: [{ id: "pk", accrediting_body: "ACCSC", application_type: "initial" }], packId: "pk", ...state })});`);
    for (const [id, value] of Object.entries(fields)) t.w.document.getElementById(id).value = value;
    await t.w.finishOnboarding(true);
    return { ...t, posts };
}
const SCHOOLS = [{ id: 2, institution_name: "Beta", has_profile: true, application_count: 1 }];

test("adding a school sends new_school and opens the new application", async () => {
    const t = await finish({ schools: SCHOOLS, schoolId: "new" }, { "ob-name": "Gamma" });
    assert.equal(t.posts[0].new_school, true);
    assert.equal(t.posts[0].portfolio_id, undefined);
    assert.equal(t.posts[0].onboarding.institution_name, "Gamma");
    assert.deepEqual(t.opened, ["/wizard?app=9"]);
});

test("an added school needs a name", async () => {
    const t = await finish({ schools: SCHOOLS, schoolId: "new" });
    assert.deepEqual(t.posts, []);
    assert.match(t.els["create-app-status"].textContent, /institution name/);
});

test("a new application for a saved school keeps its profile", async () => {
    const t = await finish({ schools: SCHOOLS, schoolId: 2 }, { "ob-name": "Should be ignored" });
    assert.equal(t.posts.length, 1, "no profile PUT");
    assert.equal(t.posts[0].portfolio_id, 2);
    assert.ok(!("institution_name" in t.posts[0].onboarding));
    assert.match(t.w.onboardingStep2Html({ schools: SCHOOLS, schoolId: 2 }), /uses the saved profile for <b>Beta<\/b>/);
});

test("school names are escaped in the school choice", () => {
    const html = load().w.schoolOptionsHtml({ schools: [{ id: 1, institution_name: EVIL, application_count: 0 }], schoolId: 1 });
    assert.ok(!html.includes("<img"));
    assert.match(html, /Add a new school/);
});
