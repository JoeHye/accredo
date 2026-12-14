// Stored-XSS guard for the criterion cards in app/static/wizard.js: question text, saved answers,
// item numbers, copy-picker excerpts and sidebar names are rendered as text, never as markup.
// Run from the repo root:  node --test tests/js/criterion_card_escaping.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/wizard.js", import.meta.url), "utf8");

const SCRIPT = `</textarea><script>alert('xss')</script>`;
const IMG = `<img src=x onerror="alert(document.cookie)">`;

function load() {
    const sandbox = {
        console: { log() {}, error() {}, warn() {} },
        document: {
            addEventListener() {}, getElementById: () => null, querySelectorAll: () => [],
            createElement: () => ({ className: "", id: "", innerHTML: "", appendChild() {}, setAttribute() {} }),
        },
        fetch: async () => { throw new Error("no network in this test"); },
        alert() {}, confirm: () => true, setTimeout: () => 0,
    };
    vm.createContext(sandbox);
    vm.runInContext(source, sandbox);
    return sandbox;
}

function decode(html) {
    return html.replace(/&lt;/g, "<").replace(/&gt;/g, ">").replace(/&quot;/g, '"').replace(/&#039;/g, "'").replace(/&amp;/g, "&");
}

function assertNoMarkup(html) {
    assert.ok(!/<script/i.test(html), "a <script> tag reached the markup");
    assert.ok(!/<img/i.test(html), "an <img> tag reached the markup");
    assert.ok(!/onerror=/i.test(html.replace(/&quot;/g, "")) || !/<[^>]*onerror=/i.test(html), "an event handler reached a tag");
    assert.equal((html.match(/<\/textarea>/g) || []).length, (html.match(/<textarea/g) || []).length,
        "the saved answer closed its own textarea");
}

const narrative = (id, text, extra = {}) => ({
    id, item_number: `1${IMG}`, question_text: `Describe ${IMG}`, answer_type: "narrative",
    response: { narrative_text: text }, sub_criteria: [], ...extra,
});

test("a saved answer with HTML stays text inside its textarea", () => {
    const w = load();
    const card = w.createCriterionCard(narrative("I-A-1", SCRIPT), []);
    assertNoMarkup(card.innerHTML);
    const m = card.innerHTML.match(/<textarea id="response-I-A-1"[^>]*>([\s\S]*?)<\/textarea>/);
    assert.ok(m, "textarea rendered");
    assert.equal(decode(m[1]), SCRIPT);   // the browser shows exactly what the user saved
    assert.match(card.innerHTML, /Describe &lt;img src=x onerror=&quot;alert\(document\.cookie\)&quot;&gt;/);
});

test("sub-criteria, copy-picker excerpts and exhibit/table questions are escaped too", () => {
    const w = load();
    const crit = narrative("I-A-2", "plain", {
        sub_criteria: [
            narrative("I-A-2-a", SCRIPT),
            { id: "I-A-2-b", item_number: "b", question_text: IMG, answer_type: "exhibit", response: {} },
            { id: "I-A-2-c", item_number: "c", question_text: IMG, answer_type: "table_rows", table_columns: [], response: {} },
        ],
    });
    const sources = [{ id: "I-B-1", item_number: IMG, question_text: `<b>bold</b>${IMG}` }];
    const card = w.createCriterionCard(crit, sources);
    assertNoMarkup(card.innerHTML);
    assert.ok(!card.innerHTML.includes("<b>bold</b>"));
    assert.match(card.innerHTML, /<option value="I-B-1">Item &lt;img/);
    for (const kind of ["exhibit", "table_rows"]) {
        const top = w.createCriterionCard({ id: "X-1", item_number: "1", question_text: IMG, answer_type: kind,
                                            table_columns: [], response: {}, sub_criteria: [] }, []);
        assertNoMarkup(top.innerHTML);
    }
});

test("an empty or missing answer renders an empty textarea, not 'undefined'", () => {
    const w = load();
    for (const text of [null, undefined, ""]) {
        const card = w.createCriterionCard(narrative("I-A-3", text), []);
        assert.match(card.innerHTML, /<textarea id="response-I-A-3"[^>]*><\/textarea>/);
    }
});
