// Runs the real app/static/wizard.js modal/notes renderers in Node (no DOM library needed).
// Run from the repo root:  node --test tests/js/
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import vm from "node:vm";

const source = readFileSync(new URL("../../app/static/wizard.js", import.meta.url), "utf8");

function load() {
    const sandbox = {
        console: { log() {}, error() {}, warn() {} },
        document: { addEventListener() {}, getElementById: () => null },
        fetch: async () => { throw new Error("no network in this test"); },
        alert() {}, confirm: () => true, setTimeout: () => 0,
    };
    vm.createContext(sandbox);
    vm.runInContext(source, sandbox);
    return sandbox;
}

const EVIL = `<img src=x onerror="alert(1)">`;

test("draft notes show rescinded citations with their replacement authority, escaped", () => {
    const w = load();
    const html = w.draftNotesHtml({
        citation_warnings: [{ guidance_id: "GEN-22-05", title: EVIL, matched_text: "GEN-22-05",
                              rely_instead_on: ["34 CFR 675.18"] }],
        context: { profile_facts: 0, exhibits: [{ filename: EVIL, text: "excerpt" }],
                   related_answers: { same_subsection: 1, section_i: 2 },
                   cfr: { status: "ok", citations: ["34 CFR § 668.43"] } },
    });
    assert.match(html, /rescinded by 91 FR 79690/);
    assert.match(html, /GEN-22-05/);
    assert.match(html, /Cite instead: 34 CFR 675\.18/);
    assert.match(html, /34 CFR § 668\.43/);
    assert.match(html, /add your Institution Profile/);
    assert.ok(!html.includes("<img"), "user/model text must be escaped");
});

test("draft notes report a failed 34 CFR lookup instead of hiding it", () => {
    const w = load();
    const html = w.draftNotesHtml({ citation_warnings: [], context: { profile_facts: 4, exhibits: [],
        related_answers: {}, cfr: { status: "error", reason: "upstream_error: 503", citations: [] } } });
    assert.match(html, /34 CFR: error — upstream_error: 503/);
    assert.ok(!html.includes("finding\""), "no warning box when nothing was flagged");
});

test("scanner results list findings and the CFR sections to re-anchor to", () => {
    const w = load();
    const html = w.scanResultsHtml({
        notice: { citation: "91 FR 79690" },
        findings: [{ guidance_id: "OCR-00046", title: "Race-conscious aid", matched_text: "OCR-00046",
                     status: "Rescinded", rescission_date: "2026-12-04", notice: "91 FR 79690 (FR Doc. 2026-24677)",
                     rescission_rationale: EVIL, notice_named_authority: ["34 CFR Part 100"],
                     surviving_cfr: [{ citation: "34 CFR § 100.3", heading: "Discrimination prohibited.", score: 0.77 }] }],
        semantic: { status: "ok", ecfr_snapshot_date: "2026-12-08" },
    });
    assert.match(html, /OCR-00046/);
    assert.match(html, /34 CFR § 100\.3/);
    assert.match(html, /eCFR 2026-12-08/);
    assert.ok(!html.includes("<img"));
    const clean = w.scanResultsHtml({ notice: { citation: "91 FR 79690" }, findings: [], semantic: {} });
    assert.match(clean, /No guidance rescinded by 91 FR 79690 was cited/);
});

test("profile form is editable for the owner and read-only for members", () => {
    const w = load();
    const profile = { institution_name: EVIL, founding_year: 2009, programs: [{ name: "HVAC", clock_hours: 900 }],
                      campus_locations: [{ city: "Mobile", state: "AL" }], key_leadership: { alo: { name: "Dana" } } };
    const owner = w.profileFormHtml(profile, true);
    assert.match(owner, /Save profile/);
    assert.match(owner, /\+ Add program/);
    assert.match(owner, /value="900"/);
    assert.match(owner, /value="Dana"/);
    assert.ok(!owner.includes("<img"));
    const member = w.profileFormHtml(profile, false);
    assert.ok(!member.includes("Save profile"));
    assert.match(member, /Only the application owner can edit/);
    assert.match(member, / disabled/);
});
