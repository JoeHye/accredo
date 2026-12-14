// SER Compliance Cockpit logic in app/static/wizard.js: KPIs, status pills, next-incomplete navigation,
// binder exhibit numbering, onboarding/vault/binder markup. Runs the real file in Node.
// Run from the repo root:  node --test tests/js/cockpit.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/wizard.js", import.meta.url), "utf8");

function load() {
    const sandbox = {
        console: { log() {}, error() {}, warn() {} },
        document: { addEventListener() {}, getElementById: () => null, querySelectorAll: () => [] },
        fetch: async () => { throw new Error("no network in this test"); },
        alert() {}, confirm: () => true, setTimeout: () => 0,
    };
    vm.createContext(sandbox);
    vm.runInContext(source, sandbox);
    return sandbox;
}

const EVIL = `<img src=x onerror="alert(1)">`;
const SUBS = [
    { section_code: "I", subsection_code: "A", section_name: "Management", subsection_name: "Mission", criterion_count: 2, answered_count: 2, is_not_applicable: false },
    { section_code: "I", subsection_code: "B", section_name: "Management", subsection_name: "Catalog", criterion_count: 2, answered_count: 1, is_not_applicable: false },
    { section_code: "II", subsection_code: "A", section_name: "Programs", subsection_name: "PAC", criterion_count: 3, answered_count: 1, is_not_applicable: false },
    { section_code: "IX", subsection_code: "A", section_name: "Distance Ed", subsection_name: "Policy", criterion_count: 2, answered_count: 0, is_not_applicable: true },
];
const COMPLETENESS = {
    percentage: 57.1, completed: 4, total_required: 7,
    incomplete_criteria: [
        { criterion_id: "ii-1", section_code: "II", subsection_code: "A", answer_type: "narrative", required: true },
        { criterion_id: "i-b-ex", section_code: "I", subsection_code: "B", answer_type: "exhibit", required: true },
        { criterion_id: "ii-ex", section_code: "II", subsection_code: "A", answer_type: "exhibit", required: true },
        { criterion_id: "ii-opt", section_code: "II", subsection_code: "A", answer_type: "exhibit", required: false },
    ],
};
const CITATIONS = { narratives_checked: 5, dead_citations: 2,
    items: [{ section_code: "I", subsection_code: "A", rescinded: [{ guidance_id: "GEN-22-05" }], anchors: [] }] };

test("KPIs: readiness, required exhibits only, citation flags, days to due", () => {
    const w = load();
    const today = new Date(2026, 11, 14);
    const k = w.computeKpis(COMPLETENESS, CITATIONS, "2027-01-13", today);
    assert.equal(k.readiness, 57.1);
    assert.equal(k.missingExhibits, 2);           // the optional exhibit does not count
    assert.equal(k.citationFlags, 2);
    assert.equal(k.daysToDue, 30);
    assert.equal(k.dueState, "soon");
    assert.equal(w.computeKpis(COMPLETENESS, CITATIONS, "2026-12-10", today).dueState, "overdue");
    assert.equal(w.computeKpis(COMPLETENESS, CITATIONS, "2026-12-10", today).daysToDue, -4);
    assert.equal(w.computeKpis(COMPLETENESS, null, null, today).dueState, "none");
    assert.equal(w.computeKpis(COMPLETENESS, null, null, today).citationFlags, null);
});

test("status pills: N/A, Citation Flagged, Needs Evidence, Ready, In Progress", () => {
    const w = load();
    const label = (s) => w.subsectionStatus(s, COMPLETENESS, CITATIONS).label;
    assert.equal(label(SUBS[3]), "N/A");
    assert.equal(label(SUBS[0]), "Citation Flagged");       // flagged outranks ready
    assert.equal(label(SUBS[1]), "Needs Evidence");
    assert.equal(label(SUBS[2]), "Needs Evidence");
    assert.equal(w.subsectionStatus(SUBS[0], COMPLETENESS, { items: [] }).label, "Ready");
    assert.equal(w.subsectionStatus({ ...SUBS[2] }, { incomplete_criteria: [] }, null).label, "In Progress");
    assert.match(w.statusPillHtml(SUBS[1]), /class="status-pill pill-(evidence|progress)"/);
});

test("Jump to Next Incomplete follows the standard's order and moves forward", () => {
    const w = load();
    const inc = COMPLETENESS.incomplete_criteria;
    assert.equal(w.nextIncomplete(inc, SUBS, null, null).criterion_id, "i-b-ex");
    assert.equal(w.nextIncomplete(inc, SUBS, "I", "B").criterion_id, "ii-1");
    assert.equal(w.nextIncomplete(inc, SUBS, "II", "A").criterion_id, "ii-1");      // last one: stays here
    assert.equal(w.nextIncomplete([inc[1]], SUBS, "II", "A").criterion_id, "i-b-ex"); // wraps around
    assert.equal(w.nextIncomplete([], SUBS, "I", "A"), null);
});

test("binder numbers exhibits per section in standard order", () => {
    const w = load();
    const ex = [
        { id: 3, filename: "pac.pdf", section_code: "II", subsection_code: "A", item_number: "3" },
        { id: 1, filename: "catalog.pdf", section_code: "I", subsection_code: "B", item_number: "1" },
        { id: 2, filename: "org.png", section_code: "I", subsection_code: "B", item_number: "2" },
        { id: 4, filename: "mission.pdf", section_code: "I", subsection_code: "A", item_number: "1" },
    ];
    const out = w.exhibitIndex(ex, SUBS).map(e => `${e.exhibit_no}:${e.filename}`);
    assert.deepEqual(out, ["Exhibit I-1:mission.pdf", "Exhibit I-2:catalog.pdf", "Exhibit I-3:org.png", "Exhibit II-1:pac.pdf"]);
});

test("binder preview renders cover, TOC and cross-reference, escaped", () => {
    const w = load();
    const html = w.binderHtml({
        app: { id: 7 }, dueDate: "2027-01-13", subsections: SUBS, completeness: COMPLETENESS,
        grounding: { profile: { institution_name: EVIL, accreditation_type: "Initial", campus_locations: [{ city: "Mobile", state: "AL" }],
                                key_leadership: { alo: { name: "Dana Whitfield" } } } },
        exhibits: w.exhibitIndex([{ id: 1, filename: EVIL, section_code: "I", subsection_code: "B", item_number: "1", uploaded_at: "2026-12-01T10:00:00" }], SUBS),
    });
    assert.match(html, /id="binder-cover"/);
    assert.match(html, /ACCSC Initial Self-Evaluation Report/);
    assert.match(html, /Accreditation Liaison Officer: Dana Whitfield/);
    assert.match(html, /id="binder-toc"/);
    assert.match(html, /Exhibit I-1/);
    assert.match(html, /2026-12-01/);
    assert.ok(!html.includes("<img"));
});

test("onboarding: step 1 offers Initial and Renewal with a due date; step 2 asks for the profile", () => {
    const w = load();
    const step1 = w.onboardingStep1Html({ packs: [
        { id: "accsc-initial", accrediting_body: "ACCSC", application_type: "initial" },
        { id: "accsc-renewal", accrediting_body: "ACCSC", application_type: "renewal" }], packId: "accsc-renewal", dueDate: "2027-03-01" });
    assert.match(step1, /ACCSC Initial Accreditation/);
    assert.match(step1, /ACCSC Renewal Accreditation/);
    assert.match(step1, /value="accsc-renewal" checked/);
    assert.match(step1, /id="onboard-due" value="2027-03-01"/);
    assert.match(w.onboardingStep1Html({ packs: [] }), /No accreditation standard is loaded/);
    const step2 = w.onboardingStep2Html();
    for (const id of ["ob-name", "ob-year", "ob-city", "ob-state", "ob-agency", "ob-alo", "ob-director", "ob-mission", "gp-programs", "ob-dist-ed", "ob-esl", "ob-grad"]) {
        assert.ok(step2.includes(`id="${id}"`), id);
    }
});

test("vault: grounding card, dropzone and exhibit cards with preview/delete, escaped", () => {
    const w = load();
    const g = w.groundingCardHtml({ profile: { institution_name: EVIL, campus_locations: [{ city: "Mobile", state: "AL" }],
        programs: [{ name: "HVAC", clock_hours: 900 }], key_leadership: { alo: { name: "Dana" } } } });
    assert.match(g, /HVAC \(900 clock hrs\)/);
    assert.match(g, /ALO: Dana/);
    assert.ok(!g.includes("<img"));
    assert.match(w.groundingCardHtml({ profile: {} }), /No profile yet/);
    const v = w.vaultExhibitsHtml([{ id: "ex1", item_number: "4", question_text: "Upload" }],
                                  { ex1: [{ id: 9, filename: EVIL, file_size_bytes: 2048 }] });
    assert.match(v, /id="vault-dropzone"/);
    assert.match(v, /previewExhibit\('ex1', 9\)/);
    assert.match(v, /vaultDelete\('ex1', 9\)/);
    assert.ok(!v.includes("<img"));
    assert.match(w.vaultExhibitsHtml([], {}), /no exhibit questions/);
});

test("guardrail banner is crimson for notice rescissions and amber for earlier ones", () => {
    const w = load();
    const crimson = w.draftNotesHtml({ citation_warnings: [{ guidance_id: "GEN-22-05", title: "t", previously_rescinded_by: null, rely_instead_on: [] }] });
    assert.match(crimson, /guardrail guardrail-crimson/);
    assert.match(crimson, /Citation Guardrail/);
    const amber = w.draftNotesHtml({ citation_warnings: [{ guidance_id: "OCTAE-PM-24-3", title: "t", previously_rescinded_by: "OCTAE PM 25-4", rely_instead_on: [] }] });
    assert.match(amber, /guardrail guardrail-amber/);
});

test("word count", () => {
    const w = load();
    assert.equal(w.wordCount(""), 0);
    assert.equal(w.wordCount("  one two\nthree  "), 3);
    assert.equal(w.wordCount(null), 0);
});
