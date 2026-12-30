// app/static/wizard.js
let applicationId = null;
let currentSectionCode = null;
let currentSubsectionCode = null;
let allUserApplications = [];
let isCurrentAppEmpty = true;
let currentApplicationDueDate = null;
let currentSubsectionsList = [];
const recentlyClonedCriterionIds = new Set();
let currentApplicationInfo = null;

document.addEventListener("DOMContentLoaded", async () => {
    try {
        const authRes = await fetch("/api/auth/me");
        if (!authRes.ok) {
            window.location.href = "/login";
            return;
        }
        await initializeApplication();
    } catch (err) {
        console.error("Initialization error:", err);
        document.getElementById("main-content").innerHTML = `<p style="color: red;">Error initializing wizard: ${err.message}</p>`;
    }
});

async function initializeApplication() {
    const appsRes = await fetch("/api/applications");
    if (!appsRes.ok) throw new Error("Failed to load user applications");
    const apps = await appsRes.json();
    allUserApplications = apps || [];

    if (!apps || apps.length === 0) {
        renderApplicationSwitcher();
        renderNoApplicationState();
        return;
    }

    // ?app=<id> picks the application; anything not in the user's own list falls back to the newest.
    const requested = requestedApplicationId();
    applicationId = (apps.find(a => a.id === requested) || apps[0]).id;
    renderApplicationSwitcher();
    document.getElementById("app-id-display").textContent = applicationId;

    const currentApp = apps.find(a => a.id === applicationId);
    if (currentApp) {
        currentApplicationDueDate = currentApp.due_date || null;
        currentApplicationInfo = currentApp;
    }
    setToolbarEnabled(true);
    showDeleteButton(Boolean(currentApp && currentApp.is_owner));
    renderDueDateDisplay();

    await loadCompleteness();
    await loadSubsections();
}

// ---------- School / application switcher ----------

function requestedApplicationId() {
    const search = typeof window !== "undefined" && window.location ? window.location.search || "" : "";
    const m = /[?&]app=(\d+)(?:&|$)/.exec(search);
    return m ? Number(m[1]) : null;
}

function applicationLabel(app) {
    return `${app.institution_name || "Unnamed school"} · Application #${app.id}${app.is_owner ? "" : " (shared with you)"}`;
}

function renderApplicationSwitcher() {
    const select = document.getElementById("application-select");
    if (!select) return;
    select.innerHTML = allUserApplications.map(a =>
        `<option value="${Number(a.id)}" ${a.id === applicationId ? "selected" : ""}>${escapeHtml(applicationLabel(a))}</option>`).join("");
    select.hidden = allUserApplications.length === 0;
    select.disabled = allUserApplications.length < 2;
    const add = document.getElementById("btn-add-school");
    if (add) add.hidden = allUserApplications.length === 0;   // the start card already asks for the school
}

// Waits for every save in progress. False if an edit still on screen could not be saved.
async function flushPendingSaves() {
    const unsavedTables = () => Object.keys(tableSaveState).filter(id =>
        (tableSaveState[id].dirty || tableSaveState[id].inFlight) && collectTableRows(id) !== null);
    for (let attempt = 0; attempt < 3 && unsavedTables().length; attempt++) {
        await Promise.all(unsavedTables().map(id => saveTableRows(applicationId, id)));
    }
    await Promise.all(Object.values(narrativeSaves).map(n => n.promise));
    const unsavedNarratives = Object.keys(narrativeSaves).filter(id =>
        narrativeSaves[id].failed && document.getElementById(`response-${id}`));
    return unsavedTables().length === 0 && unsavedNarratives.length === 0;
}

// A page load, not an in-place swap: a draft or save still running for one school must never land in
// another school's report (applications on the same standard share criterion ids).
function openApplication(id) {
    window.location.assign(`/wizard?app=${Number(id)}`);
}

async function switchApplication(id) {
    const target = Number(id);
    if (target === applicationId || !allUserApplications.some(a => a.id === target)) return;
    const select = document.getElementById("application-select");
    if (select) select.disabled = true;
    if (await flushPendingSaves()) {
        openApplication(target);
        return;
    }
    renderApplicationSwitcher();
    alert("Some answers on this page could not be saved, so the application was not switched. Save them and try again.");
}

async function openAddSchool() {
    if (!(await flushPendingSaves())) {
        alert("Some answers on this page could not be saved. Save them before adding a school.");
        return;
    }
    await renderOnboardingCard(true);
}

function cancelAddSchool() {
    onboardingState.adding = false;
    if (currentSectionCode && currentSubsectionCode) {
        selectSubsection(currentSectionCode, currentSubsectionCode);
    } else {
        document.getElementById("main-content").innerHTML = "<p>Select a section from the sidebar to begin.</p>";
    }
}

function renderNoApplicationState() {
    document.getElementById("app-id-display").textContent = "-";
    document.getElementById("subsections-sidebar").innerHTML = "<h3>Application Sections</h3><p style='padding: 10px; font-size: 13px; color: #64748b;'>No sections yet.</p>";
    setToolbarEnabled(false);
    showDeleteButton(false);
    const strip = document.getElementById("kpi-strip");
    if (strip) strip.hidden = true;
    renderOnboardingCard();
}

function toggleDueDateEditor() {
    const displaySpan = document.getElementById("due-date-display");
    const setBtn = document.getElementById("set-due-date-btn");
    const editorDiv = document.getElementById("due-date-editor");
    const input = document.getElementById("due-date-input");

    if (editorDiv.style.display === "none" || !editorDiv.style.display) {
        editorDiv.style.display = "flex";
        if (setBtn) setBtn.style.display = "none";
        if (displaySpan) displaySpan.style.display = "none";
        if (currentApplicationDueDate && input) {
            input.value = currentApplicationDueDate;
        }
    } else {
        editorDiv.style.display = "none";
        if (setBtn) setBtn.style.display = "inline";
        if (displaySpan) displaySpan.style.display = "inline";
    }
}

async function saveDueDate() {
    if (!applicationId) return;
    const input = document.getElementById("due-date-input");
    const statusSpan = document.getElementById("due-date-status");
    if (!input) return;

    const dateVal = input.value ? input.value : null;
    statusSpan.style.color = "#d97706";
    statusSpan.textContent = "Saving...";

    try {
        const response = await fetch(`/api/applications/${applicationId}/due-date`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ due_date: dateVal })
        });

        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || result.message || "Failed to update due date");
        }

        currentApplicationDueDate = result.due_date;
        renderDueDateDisplay();
        toggleDueDateEditor();
        statusSpan.textContent = "";

        const appsRes = await fetch("/api/applications");
        if (appsRes.ok) {
            allUserApplications = await appsRes.json() || [];
        }
    } catch (err) {
        statusSpan.style.color = "#dc2626";
        statusSpan.textContent = err.message;
    }
}

function renderDueDateDisplay() {
    const displaySpan = document.getElementById("due-date-display");
    const setBtn = document.getElementById("set-due-date-btn");
    if (!displaySpan) return;

    if (!currentApplicationDueDate) {
        displaySpan.textContent = "No due date set";
        displaySpan.style.color = "#334155";
        if (setBtn) setBtn.textContent = "Set due date";
        return;
    }

    const today = new Date();
    today.setHours(0, 0, 0, 0);

    const due = new Date(currentApplicationDueDate + "T00:00:00");
    const diffTime = due - today;
    const diffDays = Math.ceil(diffTime / (1000 * 60 * 60 * 24));

    if (diffDays > 14) {
        displaySpan.textContent = `Due in ${diffDays} days (${currentApplicationDueDate})`;
        displaySpan.style.color = "#16a34a";
    } else if (diffDays >= 1 && diffDays <= 14) {
        displaySpan.textContent = `Due in ${diffDays} days (${currentApplicationDueDate})`;
        displaySpan.style.color = "#d97706";
    } else if (diffDays === 0) {
        displaySpan.textContent = `Due today (${currentApplicationDueDate})`;
        displaySpan.style.color = "#dc2626";
    } else {
        const overdueDays = Math.abs(diffDays);
        displaySpan.textContent = `Overdue by ${overdueDays} days (${currentApplicationDueDate})`;
        displaySpan.style.color = "#dc2626";
    }

    if (setBtn) setBtn.textContent = "Edit";
}

async function logout() {
    try {
        const response = await fetch("/api/auth/logout", { method: "POST" });
        if (response.ok) {
            window.location.href = "/login";
        } else {
            alert("Logout failed");
        }
    } catch (err) {
        console.error("Logout error:", err);
        alert("Logout failed");
    }
}

async function loadCompleteness() {
    if (!applicationId) return;
    try {
        const response = await fetch(`/api/applications/${applicationId}/completeness`);
        if (!response.ok) throw new Error("Failed to load completeness");
        const data = await response.json();
        
        isCurrentAppEmpty = (data.completed === 0);
        document.getElementById("completeness-pct").textContent = `${data.percentage}%`;
        document.getElementById("progress-bar").style.width = `${data.percentage}%`;
        document.getElementById("progress-text").textContent = `${data.completed} / ${data.total_required} Completed`;
        cockpitCompleteness = data;
        refreshCockpit();
    } catch (err) {
        console.error("Error loading completeness:", err);
    }
}

async function loadSubsections() {
    if (!applicationId) return;
    try {
        const response = await fetch(`/api/applications/${applicationId}/subsections`);
        if (!response.ok) throw new Error("Failed to load subsections");
        const subsections = await response.json();
        currentSubsectionsList = subsections || [];
        const sidebar = document.getElementById("subsections-sidebar");
        sidebar.innerHTML = "<h3>Application Sections</h3>";
        subsections.forEach(sub => {
            const div = document.createElement("div");
            div.className = `subsection-item ${currentSectionCode === sub.section_code && currentSubsectionCode === sub.subsection_code ? 'active' : ''}`;
            div.onclick = () => selectSubsection(sub.section_code, sub.subsection_code);
            const statusText = sub.is_not_applicable ? "N/A" : `${sub.answered_count} / ${sub.criterion_count} answered`;
            div.innerHTML = `
                <div class="subsection-title">${escapeHtml(sub.subsection_code)}: ${escapeHtml(sub.subsection_name)}</div>
                <div class="subsection-meta">
                    <span>Sec ${escapeHtml(sub.section_code)} ${statusPillHtml(sub)}</span>
                    <span style="font-weight: bold; color: ${sub.is_not_applicable ? '#d97706' : (sub.answered_count === sub.criterion_count ? '#16a34a' : '#475569')}">${statusText}</span>
                </div>
            `;
            sidebar.appendChild(div);
        });
    } catch (err) {
        console.error("Error loading subsections:", err);
    }
}

async function selectSubsection(sectionCode, subsectionCode) {
    if (!applicationId) return;
    currentSectionCode = sectionCode;
    currentSubsectionCode = subsectionCode;
    loadSubsections();
    const panel = document.getElementById("main-content");
    panel.innerHTML = "<p>Loading criteria...</p>";
    try {
        const response = await fetch(`/api/applications/${applicationId}/subsections/${sectionCode}/${subsectionCode}`);
        if (!response.ok) throw new Error("Failed to load subsection criteria");
        const data = await response.json();
        renderSubsectionContent(data);
    } catch (err) {
        panel.innerHTML = `<p style="color: red;">Error loading subsection: ${err.message}</p>`;
    }
}

function renderSubsectionContent(data) {
    const outer = document.getElementById("main-content");
    outer.innerHTML = "";
    currentSubsectionData = data;
    // Split-screen: 65% narrative workspace (all existing element IDs live here) / 35% sticky vault.
    const grid = document.createElement("div");
    grid.className = "workspace-grid";
    const panel = document.createElement("div");
    panel.className = "workspace-main";
    panel.id = "criterion-workspace";
    const vault = document.createElement("aside");
    vault.className = "workspace-vault";
    vault.id = "criterion-vault";
    vault.setAttribute("aria-label", "Criterion Context & Exhibit Vault");
    vault.innerHTML = `<div class="vault-card"><p class="muted" style="margin: 0;">Loading context…</p></div>`;
    grid.appendChild(panel);
    grid.appendChild(vault);
    outer.appendChild(grid);
    renderVault(data);

    // Only the same school's applications: another school's answers must not be copied into this report.
    const schoolId = currentApplicationInfo ? currentApplicationInfo.portfolio_id : null;
    const otherApps = allUserApplications.filter(a => a.id !== applicationId && a.portfolio_id === schoolId);
    if (isCurrentAppEmpty && otherApps.length > 0) {
        const cloneBanner = document.createElement("div");
        cloneBanner.id = "clone-from-banner";
        cloneBanner.style.cssText = "background: #eff6ff; border: 1px solid #bfdbfe; padding: 12px 16px; border-radius: 6px; margin-bottom: 20px; display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px;";
        
        let selectOptions = otherApps.map(a => `<option value="${a.id}">Application #${a.id} (${a.status})</option>`).join("");
        cloneBanner.innerHTML = `
            <div>
                <strong style="color: #1e40af; font-size: 13px;">📋 Clone from previous application:</strong>
                <span style="color: #3b82f6; font-size: 13px; margin-left: 6px;">Pre-fill matching narrative responses from a prior submission.</span>
            </div>
            <div style="display: flex; gap: 8px; align-items: center;">
                <select id="source-app-select" style="padding: 6px 10px; border: 1px solid #93c5fd; border-radius: 4px; font-size: 13px;">
                    ${selectOptions}
                </select>
                <button type="button" id="clone-submit-btn" onclick="executeCloneFrom()" style="padding: 6px 14px; background: #2563eb; color: white; border: none; border-radius: 4px; font-size: 13px; font-weight: bold; cursor: pointer;">Clone Responses</button>
            </div>
        `;
        panel.appendChild(cloneBanner);
    }

    const header = document.createElement("h2");
    header.textContent = `${data.subsection_code}: Subsection Criteria`;
    panel.appendChild(header);

    const naBanner = document.createElement("div");
    naBanner.className = "na-banner";
    naBanner.innerHTML = `
        <input type="checkbox" id="na-checkbox" ${data.is_not_applicable ? 'checked' : ''} onchange="toggleNotApplicable(this)">
        <label for="na-checkbox">Mark this entire subsection as Not Applicable (N/A)</label>
    `;
    panel.appendChild(naBanner);

    if (data.criteria.length === 0) {
        panel.innerHTML += "<p>No criteria found in this subsection.</p>";
        return;
    }

    const copySources = [];
    function collectSources(criterionList) {
        criterionList.forEach(c => {
            if (c.answer_type === "narrative" && c.response && c.response.narrative_text && c.response.narrative_text.trim() !== "") {
                copySources.push(c);
            }
            if (c.sub_criteria && c.sub_criteria.length > 0) {
                collectSources(c.sub_criteria);
            }
        });
    }
    collectSources(data.criteria);

    data.criteria.forEach(crit => {
        panel.appendChild(createCriterionCard(crit, copySources));
    });

    let currentIndex = currentSubsectionsList.findIndex(sub => sub.section_code === currentSectionCode && sub.subsection_code === currentSubsectionCode);
    let prevSub = currentIndex > 0 ? currentSubsectionsList[currentIndex - 1] : null;
    let nextSub = currentIndex >= 0 && currentIndex < currentSubsectionsList.length - 1 ? currentSubsectionsList[currentIndex + 1] : null;

    const navContainer = document.createElement("div");
    navContainer.style.cssText = "display: flex; justify-content: space-between; margin-top: 30px; padding-top: 20px; border-top: 1px solid #e2e8f0;";
    
    const prevBtn = document.createElement("button");
    prevBtn.textContent = "← Previous Subsection";
    prevBtn.style.cssText = `padding: 8px 16px; background: #e2e8f0; color: #334155; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: ${prevSub ? 'pointer' : 'not-allowed'}; opacity: ${prevSub ? '1' : '0.5'};`;
    prevBtn.disabled = !prevSub;
    if (prevSub) {
        prevBtn.onclick = () => selectSubsection(prevSub.section_code, prevSub.subsection_code);
    }

    const nextBtn = document.createElement("button");
    nextBtn.textContent = "Next Subsection →";
    nextBtn.style.cssText = `padding: 8px 16px; background: #3b82f6; color: white; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: ${nextSub ? 'pointer' : 'not-allowed'}; opacity: ${nextSub ? '1' : '0.5'};`;
    nextBtn.disabled = !nextSub;
    if (nextSub) {
        nextBtn.onclick = () => selectSubsection(nextSub.section_code, nextSub.subsection_code);
    }

    navContainer.appendChild(prevBtn);
    navContainer.appendChild(nextBtn);
    panel.appendChild(navContainer);
}

async function executeCloneFrom() {
    const select = document.getElementById("source-app-select");
    const btn = document.getElementById("clone-submit-btn");
    if (!select || !btn) return;

    const sourceAppId = select.value;
    btn.disabled = true;
    btn.textContent = "Cloning...";

    try {
        const response = await fetch(`/api/applications/${applicationId}/clone-from/${sourceAppId}`, {
            method: "POST",
            headers: { "Content-Type": "application/json" }
        });

        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.message || result.error || "Cloning failed");
        }

        if (result.cloned_criteria) {
            result.cloned_criteria.forEach(c => recentlyClonedCriterionIds.add(c.target_criterion_id));
        }

        alert(`Cloned ${result.total_cloned} matching narrative response(s) from Application #${sourceAppId}. Please review all copied answers.`);

        await loadCompleteness();
        await loadSubsections();
        if (currentSectionCode && currentSubsectionCode) {
            selectSubsection(currentSectionCode, currentSubsectionCode);
        }
    } catch (err) {
        alert(`Cloning failed: ${err.message}`);
        btn.disabled = false;
        btn.textContent = "Clone Responses";
    }
}

function createCriterionCard(crit, copySources) {
    const card = document.createElement("div");
    card.className = "criterion-card";
    card.id = `criterion-card-${crit.id}`;
    let subCriteriaHtml = "";

    if (crit.sub_criteria && crit.sub_criteria.length > 0) {
        subCriteriaHtml = `<div class="sub-criteria-container">`;
        crit.sub_criteria.forEach(sc => {
            const isScCloned = recentlyClonedCriterionIds.has(sc.id);
            const scClonedBadgeHtml = isScCloned ? `
                <div style="background: #fef3c7; color: #92400e; padding: 3px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; margin-bottom: 6px; display: inline-block;">
                    📋 Copied from prior application — please review
                </div>
            ` : "";

            if (sc.answer_type === "table_rows") {
                subCriteriaHtml += `
                    <div class="criterion-header">Item ${escapeHtml(sc.item_number)}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${escapeHtml(sc.question_text)}</div>
                    <div id="table-container-${sc.id}">Loading table...</div>
                    <div id="status-${sc.id}" class="save-indicator"></div>
                `;
                setTimeout(() => loadTableRows(applicationId, sc.id, sc.table_columns), 0);
            } else if (sc.answer_type === "exhibit") {
                subCriteriaHtml += `
                    <div class="criterion-header">Item ${escapeHtml(sc.item_number)}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${escapeHtml(sc.question_text)}</div>
                    <div id="exhibit-container-${sc.id}">Loading attachments...</div>
                    <div id="status-${sc.id}" class="save-indicator"></div>
                `;
                setTimeout(() => loadExhibits(applicationId, sc.id), 0);
            } else {
                const draftButtonHtml = sc.answer_type === "narrative" ? `
                    <button type="button" id="draft-btn-${sc.id}" class="btn-draft" onclick="draftAnswer('${sc.id}')">${DRAFT_LABEL}</button>
                    <span id="draft-error-${sc.id}" style="margin-left: 8px; font-size: 12px; color: #dc2626;"></span>
                ` : "";

                let copyPickerHtml = "";
                if (sc.answer_type === "narrative") {
                    const validSources = copySources.filter(s => s.id !== sc.id);
                    if (validSources.length > 0) {
                        let optionsHtml = `<option value="">Copy from...</option>`;
                        validSources.forEach(src => {
                            let excerpt = src.question_text || "";
                            if (excerpt.length > 50) {
                                excerpt = excerpt.substring(0, 47) + "...";
                            }
                            optionsHtml += `<option value="${escapeHtml(src.id)}">Item ${escapeHtml(src.item_number)}: ${escapeHtml(excerpt)}</option>`;
                        });
                        copyPickerHtml = `
                            <div style="margin-top: 6px; display: flex; gap: 8px; align-items: center;">
                                <select id="copy-source-${sc.id}" style="padding: 4px 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 12px;">
                                    ${optionsHtml}
                                </select>
                                <button type="button" onclick="copyAnswer('${sc.id}')" style="padding: 4px 10px; background: #475569; color: white; border: none; border-radius: 4px; font-size: 12px; font-weight: bold; cursor: pointer;">Copy</button>
                            </div>
                        `;
                    }
                }

                subCriteriaHtml += `
                    <div class="criterion-header">Item ${escapeHtml(sc.item_number)}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${escapeHtml(sc.question_text)}</div>
                    <textarea id="response-${sc.id}" onblur="saveResponse('${sc.id}')" oninput="updateWordCount('${sc.id}')">${escapeHtml(sc.response.narrative_text)}</textarea>
                    <div class="word-count" id="wc-${sc.id}">${wordCount(sc.response.narrative_text)} words</div>
                    <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
                        ${draftButtonHtml}
                        ${copyPickerHtml}
                    </div>
                    <div id="status-${sc.id}" class="save-indicator"></div>
                `;
            }
        });
        subCriteriaHtml += `</div>`;
    }

    const isTopCloned = recentlyClonedCriterionIds.has(crit.id);
    const topClonedBadgeHtml = isTopCloned ? `
        <div style="background: #fef3c7; color: #92400e; padding: 3px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; margin-bottom: 6px; display: inline-block;">
            📋 Copied from prior application — please review
        </div>
    ` : "";

    if (crit.answer_type === "table_rows") {
        card.innerHTML = `
            <div class="criterion-header">Criterion ${escapeHtml(crit.item_number)} (${escapeHtml(crit.id)})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${escapeHtml(crit.question_text)}</div>
            <div id="table-container-${crit.id}">Loading table...</div>
            <div id="status-${crit.id}" class="save-indicator"></div>
            ${subCriteriaHtml}
        `;
        setTimeout(() => loadTableRows(applicationId, crit.id, crit.table_columns), 0);
    } else if (crit.answer_type === "exhibit") {
        card.innerHTML = `
            <div class="criterion-header">Criterion ${escapeHtml(crit.item_number)} (${escapeHtml(crit.id)})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${escapeHtml(crit.question_text)}</div>
            <div id="exhibit-container-${crit.id}">Loading attachments...</div>
            <div id="status-${crit.id}" class="save-indicator"></div>
            ${subCriteriaHtml}
        `;
        setTimeout(() => loadExhibits(applicationId, crit.id), 0);
    } else {
        const topDraftButtonHtml = crit.answer_type === "narrative" ? `
            <button type="button" id="draft-btn-${crit.id}" class="btn-draft" onclick="draftAnswer('${crit.id}')">${DRAFT_LABEL}</button>
            <span id="draft-error-${crit.id}" style="margin-left: 8px; font-size: 12px; color: #dc2626;"></span>
        ` : "";

        let topCopyPickerHtml = "";
        if (crit.answer_type === "narrative") {
            const validSources = copySources.filter(s => s.id !== crit.id);
            if (validSources.length > 0) {
                let optionsHtml = `<option value="">Copy from...</option>`;
                validSources.forEach(src => {
                    let excerpt = src.question_text || "";
                    if (excerpt.length > 50) {
                        excerpt = excerpt.substring(0, 47) + "...";
                    }
                    optionsHtml += `<option value="${escapeHtml(src.id)}">Item ${escapeHtml(src.item_number)}: ${escapeHtml(excerpt)}</option>`;
                });
                topCopyPickerHtml = `
                    <div style="margin-top: 6px; display: flex; gap: 8px; align-items: center;">
                        <select id="copy-source-${crit.id}" style="padding: 4px 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 12px;">
                            ${optionsHtml}
                        </select>
                        <button type="button" onclick="copyAnswer('${crit.id}')" style="padding: 4px 10px; background: #475569; color: white; border: none; border-radius: 4px; font-size: 12px; font-weight: bold; cursor: pointer;">Copy</button>
                    </div>
                `;
            }
        }

        card.innerHTML = `
            <div class="criterion-header">Criterion ${escapeHtml(crit.item_number)} (${escapeHtml(crit.id)})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${escapeHtml(crit.question_text)}</div>
            ${subCriteriaChecklistHtml(crit)}
            <textarea id="response-${crit.id}" onblur="saveResponse('${crit.id}')" oninput="updateWordCount('${crit.id}')">${escapeHtml(crit.response.narrative_text)}</textarea>
            <div class="word-count" id="wc-${crit.id}">${wordCount(crit.response.narrative_text)} words</div>
            <div style="display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
                ${topDraftButtonHtml}
                ${topCopyPickerHtml}
            </div>
            <div id="status-${crit.id}" class="save-indicator"></div>
            ${subCriteriaHtml}
        `;
    }
    return card;
}

// Turn a failed API response into a readable message. Handles JSON error bodies
// ({error, code}) and non-JSON bodies (e.g. an HTML error page from a proxy).
async function readApiError(response, fallback) {
    let body = null;
    try {
        body = await response.json();
    } catch (_) {
        body = null;
    }
    const byStatus = {
        401: "Your session has expired. Please log in again.",
        403: "You don't have access to these attachments.",
        404: "This item could not be found.",
        413: "That file is too large. Files must be 25 MB or smaller.",
        503: "The service is temporarily unavailable. Please try again in a minute."
    };
    const message = (body && (body.error || body.message)) || byStatus[response.status] || `${fallback} (HTTP ${response.status})`;
    const err = new Error(message);
    err.status = response.status;
    err.code = body && body.code;
    return err;
}

async function loadExhibits(appId, criterionId) {
    const container = document.getElementById(`exhibit-container-${criterionId}`);
    if (!container) return;

    container.innerHTML = `<div style="font-size: 12px; color: #64748b;">Loading attachments…</div>`;
    let files;
    try {
        const res = await fetch(`/api/applications/${appId}/responses/${criterionId}/exhibit`);
        if (!res.ok) throw await readApiError(res, "Attachments could not be loaded");
        files = await res.json();
        if (!Array.isArray(files)) throw new Error("Unexpected response from the server.");
    } catch (err) {
        // fetch() rejects with a TypeError when the request never reached the server.
        const message = err && err.name === "TypeError" ? "Network error. Check your connection and try again." : err.message;
        console.error(`Loading exhibits failed for ${criterionId}:`, err);
        container.innerHTML = `
            <div role="alert" style="font-size: 12px; color: #b91c1c; display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                <span>Couldn't load attachments: ${escapeHtml(message)}</span>
                <button type="button" onclick="loadExhibits('${appId}', '${criterionId}')" style="padding: 2px 8px; border: 1px solid #b91c1c; background: white; color: #b91c1c; border-radius: 4px; font-size: 12px; cursor: pointer;">Retry</button>
            </div>`;
        return;
    }
    renderExhibitEditor(appId, criterionId, files);
}

function renderExhibitEditor(appId, criterionId, files) {
    const container = document.getElementById(`exhibit-container-${criterionId}`);
    if (!container) return;

    let html = "";
    if (files.length === 0) {
        html += `<div style="font-size: 13px; color: #dc2626; font-weight: bold; margin-bottom: 8px;">[EXHIBIT REQUIRED]</div>`;
    } else {
        html += `<div style="margin-bottom: 10px; display: flex; flex-direction: column; gap: 6px;">`;
        files.forEach(f => {
            html += `
                <div style="display: flex; justify-content: space-between; align-items: center; background: #f1f5f9; padding: 6px 10px; border-radius: 4px; border: 1px solid #cbd5e1; font-size: 13px;">
                    <span>📎 <b>${escapeHtml(f.filename)}</b> (${Math.round(f.file_size_bytes / 1024)} KB)</span>
                    <button type="button" onclick="deleteExhibit('${appId}', '${criterionId}', ${Number(f.id)})" style="background: none; border: none; color: #dc2626; cursor: pointer; font-weight: bold; font-size: 12px;">Delete</button>
                </div>
            `;
        });
        html += `</div>`;
    }

    html += `
        <div style="display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
            <input type="file" id="exhibit-file-${criterionId}" accept=".pdf,.doc,.docx,.jpg,.jpeg,.png" style="font-size: 12px;">
            <button type="button" onclick="uploadExhibit('${appId}', '${criterionId}')" style="padding: 6px 12px; background: #3b82f6; color: white; border: none; border-radius: 4px; font-size: 12px; font-weight: bold; cursor: pointer;">Upload</button>
        </div>
    `;

    container.innerHTML = html;
}

async function uploadExhibit(appId, criterionId) {
    const fileInput = document.getElementById(`exhibit-file-${criterionId}`);
    const statusDiv = document.getElementById(`status-${criterionId}`);
    if (!fileInput || !fileInput.files || fileInput.files.length === 0) {
        alert("Please select a file to upload.");
        return;
    }

    const file = fileInput.files[0];
    const formData = new FormData();
    formData.append("file", file);

    if (statusDiv) {
        statusDiv.className = "save-indicator save-saving";
        statusDiv.textContent = "Uploading exhibit...";
    }

    try {
        const response = await fetch(`/api/applications/${appId}/responses/${criterionId}/exhibit`, {
            method: "POST",
            body: formData
        });

        if (!response.ok) {
            throw await readApiError(response, "Exhibit upload failed");
        }

        if (statusDiv) {
            statusDiv.className = "save-indicator save-success";
            statusDiv.textContent = `Uploaded at ${new Date().toLocaleTimeString()}`;
        }

        await loadExhibits(appId, criterionId);
        await loadCompleteness();
        await loadSubsections();
    } catch (err) {
        if (statusDiv) {
            statusDiv.className = "save-indicator save-error";
            statusDiv.textContent = `Upload failed — ${err.message}`;
        } else {
            alert(`Upload failed: ${err.message}`);
        }
    }
}

async function deleteExhibit(appId, criterionId, evidenceId) {
    const confirmed = confirm("Delete this file?");
    if (!confirmed) return;

    const statusDiv = document.getElementById(`status-${criterionId}`);
    if (statusDiv) {
        statusDiv.className = "save-indicator save-saving";
        statusDiv.textContent = "Deleting exhibit...";
    }

    try {
        const response = await fetch(`/api/applications/${appId}/responses/${criterionId}/exhibit/${evidenceId}`, {
            method: "DELETE"
        });

        if (!response.ok) {
            throw await readApiError(response, "Failed to delete exhibit");
        }

        if (statusDiv) {
            statusDiv.className = "save-indicator save-success";
            statusDiv.textContent = `Deleted at ${new Date().toLocaleTimeString()}`;
        }

        await loadExhibits(appId, criterionId);
        await loadCompleteness();
        await loadSubsections();
    } catch (err) {
        if (statusDiv) {
            statusDiv.className = "save-indicator save-error";
            statusDiv.textContent = `Delete failed — ${err.message}`;
        } else {
            alert(`Delete failed: ${err.message}`);
        }
    }
}

function copyAnswer(targetCriterionId) {
    const select = document.getElementById(`copy-source-${targetCriterionId}`);
    const textarea = document.getElementById(`response-${targetCriterionId}`);
    if (!select || !textarea) return;

    const sourceCriterionId = select.value;
    if (!sourceCriterionId) {
        alert("Please select a source criterion to copy from.");
        return;
    }

    const sourceTextarea = document.getElementById(`response-${sourceCriterionId}`);
    if (!sourceTextarea) {
        alert("Source response text not found.");
        return;
    }

    const sourceText = sourceTextarea.value;
    if (!sourceText.trim()) {
        alert("The selected source criterion has no text to copy.");
        return;
    }

    if (textarea.value.trim() !== "") {
        const confirmed = confirm("The textarea already contains text. Overwrite it with the copied text?");
        if (!confirmed) return;
    }

    textarea.value = sourceText;
}

async function draftAnswer(criterionId) {
    if (!applicationId) return;
    const btn = document.getElementById(`draft-btn-${criterionId}`);
    const textarea = document.getElementById(`response-${criterionId}`);
    const errSpan = document.getElementById(`draft-error-${criterionId}`);
    if (!btn || !textarea) return;

    if (textarea.value.trim() !== "") {
        const confirmed = confirm("The textarea already contains text. Overwrite it with the AI draft?");
        if (!confirmed) return;
    }

    btn.disabled = true;
    btn.textContent = "Drafting...";
    if (errSpan) errSpan.textContent = "";

    try {
        const response = await fetch(`/api/applications/${applicationId}/responses/${criterionId}/draft`, {
            method: "POST",
            headers: { "Content-Type": "application/json" }
        });

        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || result.details || "AI drafting failed");
        }

        textarea.value = result.draft_text || "";
        renderDraftNotes(criterionId, result);
        updateWordCount(criterionId);
        await saveResponse(criterionId);   // keep the draft even if the user never leaves the box
    } catch (err) {
        console.error("Drafting error:", err);
        if (errSpan) {
            errSpan.textContent = err.message;
        } else {
            alert(`Drafting failed: ${err.message}`);
        }
    } finally {
        btn.disabled = false;
        btn.textContent = DRAFT_LABEL;
    }
}

// ---------- Table answers (table_rows) ----------
// Columns are kept per criterion in memory (not embedded in onclick attributes),
// and inputs are matched by column position, so column names with quotes or
// symbols (e.g. "Staff Member's Name", "# of Years Employed") are safe.
const tableColumnsByCriterion = {};
const tableSaveState = {};
const TABLE_AUTOSAVE_DELAY_MS = 1500;

// table_columns may be ["Year", ...], [{key, label, required}, ...], or either as a JSON string.
// Returns [{key, label, required}] or [] if anything is malformed (the editor then says so).
function normalizeTableColumns(raw) {
    let cols = raw;
    if (typeof cols === "string") {
        try { cols = JSON.parse(cols); } catch (e) { return []; }
    }
    if (!Array.isArray(cols)) return [];
    const out = [];
    const seen = new Set();
    for (const col of cols) {
        let key, label, required = false;
        if (typeof col === "string") {
            key = col; label = col;
        } else if (col && typeof col === "object") {
            key = col.key || col.label;
            label = col.label || key;
            required = col.required === true;
        }
        if (typeof key !== "string" || !key.trim() || typeof label !== "string" || seen.has(key)) return [];
        seen.add(key);
        out.push({ key, label, required });
    }
    return out;
}

async function loadTableRows(appId, criterionId, columns) {
    const container = document.getElementById(`table-container-${criterionId}`);
    if (!container) return;

    container.innerHTML = `<div style="font-size: 12px; color: #64748b;">Loading table…</div>`;
    let data;
    try {
        const res = await fetch(`/api/applications/${appId}/responses/${criterionId}/table-rows`);
        if (!res.ok) throw await readApiError(res, "The table could not be loaded");
        data = await res.json();
    } catch (err) {
        const message = err && err.name === "TypeError" ? "Network error. Check your connection and try again." : err.message;
        console.error(`Loading table rows failed for ${criterionId}:`, err);
        container.innerHTML = `
            <div role="alert" style="font-size: 12px; color: #b91c1c; display: flex; gap: 8px; align-items: center; flex-wrap: wrap;">
                <span>Couldn't load table: ${escapeHtml(message)}</span>
                <button type="button" onclick="loadTableRows('${appId}', '${criterionId}')" style="padding: 2px 8px; border: 1px solid #b91c1c; background: white; color: #b91c1c; border-radius: 4px; font-size: 12px; cursor: pointer;">Retry</button>
            </div>`;
        return;
    }
    const pageCols = normalizeTableColumns(columns);
    const cols = pageCols.length ? pageCols : normalizeTableColumns(data.table_columns);
    renderTableEditor(appId, criterionId, cols, Array.isArray(data.rows) ? data.rows : []);
}

function renderTableEditor(appId, criterionId, rawColumns, rows) {
    const container = document.getElementById(`table-container-${criterionId}`);
    if (!container) return;

    const columns = normalizeTableColumns(rawColumns);
    if (columns.length === 0) {
        // Without columns there is nothing to type into; say so instead of showing locked rows.
        container.innerHTML = `<div role="alert" style="font-size: 12px; color: #b91c1c;">This table has no columns configured yet, so it can't be edited. Please contact support.</div>`;
        return;
    }
    tableColumnsByCriterion[criterionId] = columns;

    let html = `
        <div style="overflow-x: auto; margin-bottom: 10px;">
            <table id="table-elem-${criterionId}" style="width: 100%; border-collapse: collapse; font-size: 13px;">
                <thead>
                    <tr style="background: #f1f5f9; border-bottom: 2px solid #cbd5e1;">
    `;
    columns.forEach(col => {
        html += `<th style="padding: 8px; text-align: left; border: 1px solid #cbd5e1; color: #334155;">${escapeHtml(col.label)}${col.required ? ' <span title="Required" style="color: #dc2626;">*</span>' : ""}</th>`;
    });
    html += `<th style="padding: 8px; text-align: center; border: 1px solid #cbd5e1; width: 60px;">Action</th></tr></thead><tbody>`;

    if (rows.length === 0) {
        html += generateTableRowHtml(columns, {});
    } else {
        rows.forEach(r => {
            html += generateTableRowHtml(columns, r.row_data || {});
        });
    }

    html += `</tbody></table></div>`;
    html += `
        <div style="display: flex; gap: 10px; align-items: center;">
            <button type="button" onclick="addTableRow('${criterionId}')" style="padding: 6px 12px; background: #e2e8f0; border: none; border-radius: 4px; cursor: pointer; font-size: 12px; font-weight: bold; color: #334155;">+ Add Row</button>
            <button type="button" onclick="saveTableRows('${appId}', '${criterionId}')" style="padding: 6px 14px; background: #3b82f6; border: none; border-radius: 4px; cursor: pointer; font-size: 12px; font-weight: bold; color: white;">Save Table</button>
        </div>
    `;

    container.innerHTML = html;

    // Autosave: typing schedules a save; leaving a cell saves immediately if anything changed.
    const table = document.getElementById(`table-elem-${criterionId}`);
    if (table) {
        table.addEventListener("input", (e) => {
            if (e.target && e.target.matches && e.target.matches("input[data-col-index]")) {
                scheduleTableSave(appId, criterionId);
            }
        });
        table.addEventListener("focusout", (e) => {
            const state = tableSaveState[criterionId];
            if (state && state.dirty && e.target && e.target.matches && e.target.matches("input[data-col-index]")) {
                saveTableRows(appId, criterionId);
            }
        });
    }
}

function generateTableRowHtml(columns, rowData) {
    let rowHtml = `<tr style="border-bottom: 1px solid #e2e8f0;">`;
    columns.forEach((col, i) => {
        const val = rowData[col.key] !== undefined && rowData[col.key] !== null ? rowData[col.key] : "";
        rowHtml += `<td style="padding: 6px; border: 1px solid #cbd5e1;"><input type="text" data-col-index="${i}" aria-label="${escapeHtml(col.label)}" value="${escapeHtml(val)}" style="width: 100%; padding: 4px; border: 1px solid #cbd5e1; border-radius: 3px; font-size: 12px; box-sizing: border-box;" /></td>`;
    });
    rowHtml += `<td style="padding: 6px; border: 1px solid #cbd5e1; text-align: center;"><button type="button" onclick="removeTableRow(this)" style="background: none; border: none; color: #dc2626; cursor: pointer; font-weight: bold; font-size: 14px;" title="Delete Row" aria-label="Delete row">&times;</button></td>`;
    rowHtml += `</tr>`;
    return rowHtml;
}

function addTableRow(criterionId, legacyColumns) {
    const columns = tableColumnsByCriterion[criterionId] || normalizeTableColumns(legacyColumns);
    const tbody = document.querySelector(`#table-elem-${criterionId} tbody`);
    if (!tbody || columns.length === 0) return;
    tbody.insertAdjacentHTML("beforeend", generateTableRowHtml(columns, {}));
    const newRow = tbody.lastElementChild;
    const firstInput = newRow && newRow.querySelector("input[data-col-index]");
    if (firstInput) firstInput.focus();
}

function removeTableRow(button) {
    const tr = button.closest("tr");
    const table = button.closest("table");
    if (!tr || !table) return;
    const criterionId = table.id.replace(/^table-elem-/, "");
    const appId = typeof applicationId !== "undefined" ? applicationId : null;
    tr.remove();
    if (appId !== null) saveTableRows(appId, criterionId);
}

function collectTableRows(criterionId) {
    const columns = tableColumnsByCriterion[criterionId] || [];
    const tbody = document.querySelector(`#table-elem-${criterionId} tbody`);
    if (!tbody) return null;
    const rows = [];
    tbody.querySelectorAll("tr").forEach(tr => {
        const rowData = {};
        columns.forEach((col, i) => {
            const input = tr.querySelector(`input[data-col-index="${i}"]`);
            rowData[col.key] = input ? input.value : "";
        });
        rows.push(rowData);
    });
    return rows;
}

function scheduleTableSave(appId, criterionId) {
    const state = (tableSaveState[criterionId] ||= {});
    state.dirty = true;
    const statusDiv = document.getElementById(`status-${criterionId}`);
    if (statusDiv && !state.inFlight) {
        statusDiv.className = "save-indicator save-saving";
        statusDiv.textContent = "Unsaved changes…";
    }
    clearTimeout(state.timer);
    state.timer = setTimeout(() => saveTableRows(appId, criterionId), TABLE_AUTOSAVE_DELAY_MS);
}

// Saves are serialized per table: a save requested while one is in flight runs once afterwards.
async function saveTableRows(appId, criterionId) {
    const state = (tableSaveState[criterionId] ||= {});
    clearTimeout(state.timer);
    if (state.inFlight) {
        state.pending = true;
        return state.inFlight;
    }
    const rows = collectTableRows(criterionId);
    if (rows === null) return;
    state.dirty = false;

    const statusDiv = document.getElementById(`status-${criterionId}`);
    const setStatus = (cls, text) => {
        if (statusDiv) {
            statusDiv.className = `save-indicator ${cls}`;
            statusDiv.textContent = text;
        }
    };
    setStatus("save-saving", "Saving…");

    state.inFlight = (async () => {
        try {
            const response = await fetch(`/api/applications/${appId}/responses/${criterionId}/table-rows`, {
                method: "PUT",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ rows })
            });
            if (!response.ok) throw await readApiError(response, "Save failed");
            const result = await response.json();
            const savedAt = new Date(result.saved_at || Date.now()).toLocaleTimeString();
            if (result.is_complete === false) {
                setStatus("save-saving", `Saved at ${savedAt} — not complete yet: fill in at least one row.`);
            } else {
                setStatus("save-success", `Saved at ${savedAt}`);
            }
            loadCompleteness();
            loadSubsections();
        } catch (err) {
            state.dirty = true;  // keep the edits marked unsaved so leaving a cell retries
            const message = err && err.name === "TypeError" ? "network error" : err.message;
            setStatus("save-error", `Save failed — ${message}. Your edits are still on screen; click Save Table to retry.`);
        }
    })();

    try {
        await state.inFlight;
    } finally {
        state.inFlight = null;
        if (state.pending) {
            state.pending = false;
            await saveTableRows(appId, criterionId);
        }
    }
}

function escapeHtml(str) {
    if (!str) return "";
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#039;");
}

const narrativeSaves = {};   // criterion id -> {promise, failed} of its latest save

function saveResponse(criterionId) {
    const entry = { failed: false };
    entry.promise = sendResponse(criterionId).then(ok => { entry.failed = ok === false; });
    narrativeSaves[criterionId] = entry;
    return entry.promise;
}

// Resolves to false when the save failed (the error is shown next to the answer).
async function sendResponse(criterionId) {
    if (!applicationId) return;
    const textarea = document.getElementById(`response-${criterionId}`);
    const statusDiv = document.getElementById(`status-${criterionId}`);
    if (!textarea || !statusDiv) return;
    const narrativeText = textarea.value;
    statusDiv.className = "save-indicator save-saving";
    statusDiv.textContent = "Saving...";
    try {
        const response = await fetch(`/api/applications/${applicationId}/responses/${criterionId}`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ narrative_text: narrativeText })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Save failed");
        statusDiv.className = "save-indicator save-success";
        statusDiv.textContent = `Saved ✓ ${new Date(result.saved_at).toLocaleTimeString()}`;
        loadCompleteness();
        loadSubsections();
    } catch (err) {
        statusDiv.className = "save-indicator save-error";
        statusDiv.textContent = `Save failed — retry (${err.message})`;
        return false;
    }
}

async function toggleNotApplicable(checkbox) {
    if (!applicationId || !currentSectionCode || !currentSubsectionCode) return;
    const isNa = checkbox.checked;
    try {
        const response = await fetch(`/api/applications/${applicationId}/subsections/${currentSectionCode}/${currentSubsectionCode}/not-applicable`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ not_applicable: isNa })
        });
        const result = await response.json();
        if (!response.ok) throw new Error(result.error || "Failed to update subsection N/A status");
        selectSubsection(currentSectionCode, currentSubsectionCode);
        loadCompleteness();
    } catch (err) {
        alert(`Error updating Not Applicable status: ${err.message}`);
        checkbox.checked = !isNa;
    }
}

async function generateReport() {
    if (!applicationId) return;
    const btn = document.getElementById("generate-report-btn");
    const statusDiv = document.getElementById("report-status");
    btn.disabled = true;
    btn.textContent = "Generating...";
    statusDiv.style.color = "#fbbf24";
    statusDiv.textContent = "Generating report PDF...";
    try {
        const response = await fetch(`/api/applications/${applicationId}/report/generate`, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
        });
        const result = await response.json();
        if (!response.ok) {
            throw new Error(result.error || result.details || "Report generation failed");
        }
        btn.disabled = false;
        btn.textContent = "Generate Report";
        statusDiv.style.color = "#4ade80";
        statusDiv.innerHTML = `Ready (${result.completeness_percentage}% complete) — <a href="/api/applications/${applicationId}/report/download" style="color: #60a5fa; text-decoration: underline; font-weight: bold;">Download Report</a>`;
    } catch (err) {
        btn.disabled = false;
        btn.textContent = "Generate Report";
        statusDiv.style.color = "#f87171";
        statusDiv.textContent = `Failed: ${err.message}`;
    }
}

// ---------- Toolbar, modal shell ----------

function setToolbarEnabled(enabled) {
    ["btn-institution-profile", "btn-scan-citations", "btn-scan-full-ser", "btn-team-assignments", "preview-binder-btn"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = !enabled;
    });
}

// ---------- Delete application (owner only): typed confirmation, then a clean start ----------

function showDeleteButton(visible) {
    const b = document.getElementById("btn-delete-application");
    if (!b) return;
    b.hidden = !visible;
    b.disabled = !visible;
}

function isDeleteConfirmed(typed, appId) {
    return String(typed == null ? "" : typed).trim() === String(appId);
}

function deleteDialogHtml(appInfo, counts) {
    const info = appInfo || {};
    const c = counts || {};
    const n = (v) => escapeHtml(String(Number.isFinite(v) ? v : 0));
    const id = escapeHtml(String(info.id));
    const institution = info.institution_name ? ` for ${escapeHtml(info.institution_name)}` : "";
    return `
        <p>This permanently deletes <strong>Application #${id}</strong>${institution} (status: ${escapeHtml(info.status || "draft")}).</p>
        <ul>
            <li>${n(c.answered)} answered items (${n(c.responses)} responses saved)</li>
            <li>${n(c.exhibits)} uploaded exhibits, including the stored files</li>
            <li>${n(c.table_rows)} table rows</li>
            <li>${n(c.members)} team members and ${n(c.assignments)} subsection assignments</li>
        </ul>
        <p>Your institution profile is kept. This cannot be undone.</p>
        <label for="delete-app-confirm">Type <strong>${id}</strong> to confirm:</label>
        <input type="text" id="delete-app-confirm" autocomplete="off" inputmode="numeric" oninput="onDeleteConfirmInput()">
        <div style="margin-top: 12px; display: flex; gap: 8px;">
            <button type="button" class="btn-danger" id="delete-app-submit" onclick="submitDeleteApplication()" disabled>Delete application</button>
            <button type="button" class="btn-light" onclick="closeModal()">Cancel</button>
        </div>
        <div id="delete-app-status" class="save-indicator"></div>`;
}

function onDeleteConfirmInput() {
    const input = document.getElementById("delete-app-confirm");
    const btn = document.getElementById("delete-app-submit");
    if (btn) btn.disabled = !isDeleteConfirmed(input ? input.value : "", applicationId);
}

async function openDeleteApplication() {
    if (!applicationId) return;
    openModal("Delete application", `<p class="save-indicator save-saving">Loading…</p>`);
    try {
        const res = await fetch(`/api/applications/${applicationId}/delete-preview`);
        if (!res.ok) throw await readApiError(res, "Could not load the application");
        const counts = await res.json();
        document.getElementById("modal-body").innerHTML = deleteDialogHtml(currentApplicationInfo || { id: applicationId }, counts);
    } catch (err) {
        document.getElementById("modal-body").innerHTML = `<p class="save-error">${escapeHtml(err.message)}</p>`;
    }
}

async function submitDeleteApplication() {
    const input = document.getElementById("delete-app-confirm");
    const typed = input ? input.value : "";
    if (!isDeleteConfirmed(typed, applicationId)) return;
    const btn = document.getElementById("delete-app-submit");
    if (btn) btn.disabled = true;
    setModalStatus("delete-app-status", "Deleting…");
    try {
        const res = await fetch(`/api/applications/${applicationId}`, {
            method: "DELETE", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ confirm_application_id: applicationId }),
        });
        if (!res.ok) throw await readApiError(res, "The application could not be deleted");
        closeModal();
        applicationId = null;
        currentApplicationInfo = null;
        const main = document.getElementById("main-content");
        if (main) main.innerHTML = "<p>Select a section from the sidebar to begin.</p>";
        await initializeApplication();
    } catch (err) {
        setModalStatus("delete-app-status", err.message, "error");
        if (btn) btn.disabled = false;
    }
}

function openModal(title, html) {
    document.getElementById("modal-title").textContent = title;
    document.getElementById("modal-body").innerHTML = html;
    document.getElementById("modal-backdrop").classList.add("open");
}

function closeModal() {
    document.getElementById("modal-backdrop").classList.remove("open");
    document.getElementById("modal-body").innerHTML = "";
}

document.addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
        const backdrop = document.getElementById("modal-backdrop");
        if (backdrop && backdrop.classList.contains("open")) closeModal();
    }
});

function setModalStatus(id, message, kind) {
    const el = document.getElementById(id);
    if (!el) return;
    el.className = kind === "error" ? "save-indicator save-error" : kind === "ok" ? "save-indicator save-success" : "save-indicator save-saving";
    el.textContent = message;
}

// ---------- Draft-Assist notes: citation warnings and what grounded the draft ----------

function renderDraftNotes(criterionId, result) {
    const textarea = document.getElementById(`response-${criterionId}`);
    if (!textarea) return;
    let box = document.getElementById(`draft-notes-${criterionId}`);
    if (!box) {
        box = document.createElement("div");
        box.id = `draft-notes-${criterionId}`;
        box.className = "citation-warnings";
        textarea.insertAdjacentElement("afterend", box);
    }
    box.innerHTML = draftNotesHtml(result);
}

function draftNotesHtml(result) {
    const warnings = result.citation_warnings || [];
    let html = "";
    if (warnings.length) {
        const crimson = warnings.some(w => !w.previously_rescinded_by);
        html += `<div class="guardrail ${crimson ? "guardrail-crimson" : "guardrail-amber"}" role="alert" id="guardrail-banner"><b>⚠ Citation Guardrail: this draft cites guidance rescinded by 91 FR 79690.</b> Replace these references before submitting:<ul>`;
        warnings.forEach(w => {
            const surviving = (w.rely_instead_on || []).join("; ");
            html += `<li><b>${escapeHtml(w.guidance_id)}</b>: ${escapeHtml(w.title || "")}` +
                (w.matched_text ? ` <span class="muted">(matched “${escapeHtml(w.matched_text)}”)</span>` : "") +
                (surviving ? `<br><span class="muted">Cite instead: ${escapeHtml(surviving)}</span>` : "") + `</li>`;
        });
        html += `</ul></div>`;
    }
    const ctx = result.context;
    if (ctx) {
        const exhibits = (ctx.exhibits || []).map(e => `${escapeHtml(e.filename)} (${escapeHtml(e.text)})`).join(", ") || "none";
        const cfr = ctx.cfr || {};
        const cfrText = cfr.status === "ok" && (cfr.citations || []).length
            ? escapeHtml(cfr.citations.join(", "))
            : `${escapeHtml(cfr.status || "unknown")}${cfr.reason ? " — " + escapeHtml(cfr.reason) : ""}`;
        const related = ctx.related_answers || {};
        html += `<div class="muted" style="margin-top: 4px;">Grounded on: ${ctx.profile_facts || 0} profile fact(s) · ` +
            `${related.same_subsection || 0} related answer(s) here, ${related.section_i || 0} from Section I · ` +
            `exhibits: ${exhibits} · 34 CFR: ${cfrText}` +
            (ctx.profile_facts ? "" : ` · <a href="#" onclick="openInstitutionProfile(); return false;">add your Institution Profile</a> for better drafts`) +
            `</div>`;
    }
    return html;
}

// ---------- Institution Profile ----------

const LEADERSHIP_FIELDS = [
    ["alo", "Accreditation Liaison Officer (ALO)"],
    ["campus_director", "Campus Director"],
    ["academic_dean", "Academic Dean / Director of Education"],
    ["financial_aid", "Financial Aid Director"],
    ["career_services", "Career Services Director"],
];
const DELIVERY_MODES = ["", "Residential", "Blended", "Distance"];

async function openInstitutionProfile() {
    if (!applicationId) return;
    openModal("Institution Profile", `<p class="muted">Loading profile…</p>`);
    try {
        const response = await fetch(`/api/applications/${applicationId}/grounding`);
        if (!response.ok) throw await readApiError(response, "Could not load the profile");
        const data = await response.json();
        document.getElementById("modal-body").innerHTML = profileFormHtml(data.profile, data.can_edit);
    } catch (err) {
        document.getElementById("modal-body").innerHTML = `<p class="save-error">${escapeHtml(err.message)}</p>`;
    }
}

function profileFormHtml(p, canEdit) {
    const ro = canEdit ? "" : "disabled";
    const v = (x) => escapeHtml(x === null || x === undefined ? "" : x);
    let html = `<p class="muted">These facts ground every AI draft. ${canEdit ? "Changes apply to all of your applications." : "Only the application owner can edit this profile."}</p>
        <div class="modal-grid">
            <div class="modal-field"><label for="gp-name">Institution name</label><input id="gp-name" value="${v(p.institution_name)}" maxlength="255" ${ro}></div>
            <div class="modal-field"><label for="gp-year">Founding year</label><input id="gp-year" type="number" min="1800" value="${v(p.founding_year)}" ${ro}></div>
            <div class="modal-field"><label for="gp-agency">State licensing agency</label><input id="gp-agency" value="${v(p.state_licensing_agency)}" maxlength="255" ${ro}></div>
            <div class="modal-field"><label for="gp-type">ACCSC application type</label><select id="gp-type" ${ro}>
                ${["", "Initial", "Renewal"].map(t => `<option value="${t}" ${p.accreditation_type === t || (!p.accreditation_type && !t) ? "selected" : ""}>${t || "—"}</option>`).join("")}
            </select></div>
        </div>
        <div class="modal-field"><label for="gp-mission">Mission statement</label><textarea id="gp-mission" maxlength="5000" ${ro}>${v(p.mission_statement)}</textarea></div>

        <div class="modal-section"><h4>Campus locations</h4>
            <table class="row-table" id="gp-locations"><thead><tr><th>City</th><th>State</th><th></th></tr></thead><tbody>
            ${(p.campus_locations || []).map(c => locationRowHtml(c, ro)).join("")}
            </tbody></table>
            ${canEdit ? `<button type="button" class="btn-light" style="margin-top: 6px;" onclick="addProfileRow('gp-locations', locationRowHtml({}, ''))">+ Add location</button>` : ""}
        </div>

        <div class="modal-section"><h4>Programs</h4>
            <table class="row-table" id="gp-programs"><thead><tr><th>Program name</th><th>Credential</th><th>Clock hrs</th><th>Credit hrs</th><th>Delivery</th><th></th></tr></thead><tbody>
            ${(p.programs || []).map(pr => programRowHtml(pr, ro)).join("")}
            </tbody></table>
            ${canEdit ? `<button type="button" class="btn-light" style="margin-top: 6px;" onclick="addProfileRow('gp-programs', programRowHtml({}, ''))">+ Add program</button>` : ""}
        </div>

        <div class="modal-section"><h4>Key leadership</h4><div class="modal-grid">
            ${LEADERSHIP_FIELDS.map(([key, label]) => {
                const person = (p.key_leadership || {})[key] || {};
                return `<div class="modal-field"><label for="gp-lead-${key}">${escapeHtml(label)}</label>
                    <input id="gp-lead-${key}" placeholder="Name" value="${v(person.name)}" maxlength="255" ${ro}>
                    <input id="gp-lead-${key}-email" placeholder="Email (optional, not sent to AI)" value="${v(person.email)}" maxlength="255" style="margin-top: 4px;" ${ro}></div>`;
            }).join("")}
        </div></div>

        <div class="modal-section modal-field"><label for="gp-notes">Institutional notes (anything else drafts should know)</label>
            <textarea id="gp-notes" maxlength="4000" ${ro}>${v(p.institutional_notes)}</textarea></div>
        <div style="display: flex; gap: 10px; align-items: center; margin-top: 10px;">
            ${canEdit ? `<button type="button" class="btn-primary" onclick="saveInstitutionProfile()">Save profile</button>` : ""}
            <span id="gp-status" class="save-indicator"></span>
        </div>`;
    return html;
}

function locationRowHtml(c, ro) {
    const v = (x) => escapeHtml(x === null || x === undefined ? "" : x);
    return `<tr><td><input data-k="city" value="${v(c.city)}" maxlength="100" ${ro}></td>
        <td><input data-k="state" value="${v(c.state)}" maxlength="50" ${ro}></td>
        <td>${ro ? "" : `<button type="button" class="btn-danger" onclick="this.closest('tr').remove()" aria-label="Remove location">×</button>`}</td></tr>`;
}

function programRowHtml(pr, ro) {
    const v = (x) => escapeHtml(x === null || x === undefined ? "" : x);
    return `<tr><td><input data-k="name" value="${v(pr.name)}" maxlength="255" ${ro}></td>
        <td><input data-k="credential" value="${v(pr.credential)}" maxlength="100" placeholder="Diploma, AOS…" ${ro}></td>
        <td><input data-k="clock_hours" type="number" min="0" value="${v(pr.clock_hours)}" ${ro}></td>
        <td><input data-k="credit_hours" type="number" min="0" step="0.5" value="${v(pr.credit_hours)}" ${ro}></td>
        <td><select data-k="delivery_mode" ${ro}>${DELIVERY_MODES.map(m => `<option value="${m}" ${pr.delivery_mode === m || (!pr.delivery_mode && !m) ? "selected" : ""}>${m || "—"}</option>`).join("")}</select></td>
        <td>${ro ? "" : `<button type="button" class="btn-danger" onclick="this.closest('tr').remove()" aria-label="Remove program">×</button>`}</td></tr>`;
}

function addProfileRow(tableId, rowHtml) {
    document.querySelector(`#${tableId} tbody`).insertAdjacentHTML("beforeend", rowHtml);
}

function readRows(tableId, numeric) {
    const rows = [];
    document.querySelectorAll(`#${tableId} tbody tr`).forEach(tr => {
        const row = {};
        let any = false;
        tr.querySelectorAll("[data-k]").forEach(el => {
            const k = el.getAttribute("data-k");
            let val = el.value.trim();
            if (val !== "") any = true;
            if (numeric.includes(k)) val = val === "" ? null : Number(val);
            else if (val === "") val = null;
            row[k] = val;
        });
        if (any) rows.push(row);
    });
    return rows;
}

function collectProfile() {
    const val = (id) => { const x = document.getElementById(id).value.trim(); return x === "" ? null : x; };
    const year = val("gp-year");
    const leadership = {};
    LEADERSHIP_FIELDS.forEach(([key]) => {
        leadership[key] = { name: val(`gp-lead-${key}`), email: val(`gp-lead-${key}-email`) };
    });
    return {
        institution_name: val("gp-name"),
        founding_year: year === null ? null : Number(year),
        mission_statement: val("gp-mission"),
        state_licensing_agency: val("gp-agency"),
        accreditation_type: val("gp-type"),
        campus_locations: readRows("gp-locations", []),
        programs: readRows("gp-programs", ["clock_hours", "credit_hours"]),
        key_leadership: leadership,
        institutional_notes: val("gp-notes"),
    };
}

async function saveInstitutionProfile() {
    setModalStatus("gp-status", "Saving…");
    try {
        const response = await fetch(`/api/applications/${applicationId}/grounding`, {
            method: "PUT",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ profile: collectProfile() }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) {
            const details = (body.details || []).map(d => `${d.loc.join(".")}: ${d.msg}`).join("; ");
            throw new Error((body.error || `Save failed (HTTP ${response.status})`) + (details ? ` — ${details}` : ""));
        }
        setModalStatus("gp-status", `Saved ✓ ${new Date().toLocaleTimeString()}`, "ok");
        groundingCache = null;
        // Every application of this school shows the new name.
        const schoolId = currentApplicationInfo && currentApplicationInfo.portfolio_id;
        allUserApplications.filter(a => a.portfolio_id === schoolId).forEach(a => { a.institution_name = (body.profile || {}).institution_name || null; });
        renderApplicationSwitcher();
        if (currentSubsectionData) renderVault(currentSubsectionData);
    } catch (err) {
        setModalStatus("gp-status", err.message, "error");
    }
}

// ---------- Citation scanner (91 FR 79690 + 34 CFR) ----------

function openCitationScanner() {
    if (!applicationId) return;
    openModal("Scan Citations", `
        <p class="muted">Paste a policy, catalog excerpt or SER narrative. Accredo flags guidance rescinded by 91 FR 79690 (Dear Colleague Letters, OCTAE memos, OCR guidance) and suggests the 34 CFR sections still in force. Personal data is masked before any lookup; the text itself is not stored.</p>
        <div class="modal-field"><label for="scan-text">Text to scan</label><textarea id="scan-text" style="height: 160px;" maxlength="200000"></textarea></div>
        <div style="display: flex; gap: 10px; align-items: center;">
            <button type="button" class="btn-primary" onclick="runCitationScan()">Scan</button>
            <button type="button" class="btn-light" onclick="scanFullSer()">Scan Full SER instead</button>
            <span id="scan-status" class="save-indicator"></span>
        </div>
        <div id="scan-results" style="margin-top: 12px;"></div>`);
}

async function runCitationScan() {
    const text = document.getElementById("scan-text").value;
    if (!text.trim()) { setModalStatus("scan-status", "Paste some text first.", "error"); return; }
    setModalStatus("scan-status", "Scanning…");
    try {
        const response = await fetch("/api/v1/compliance/scan-citations", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text: text, application_id: applicationId }),
        });
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.error || `Scan failed (HTTP ${response.status})`);
        setModalStatus("scan-status", `${body.flagged_count} rescinded reference(s) found`, body.flagged_count ? "error" : "ok");
        document.getElementById("scan-results").innerHTML = scanResultsHtml(body);
    } catch (err) {
        setModalStatus("scan-status", err.message, "error");
    }
}

function scanResultsHtml(body) {
    if (!body.findings.length) {
        return `<div class="finding-ok">No guidance rescinded by ${escapeHtml(body.notice.citation)} was cited.</div>`;
    }
    let html = "";
    body.findings.forEach(f => {
        html += `<div class="finding"><b>${escapeHtml(f.guidance_id)}</b> — ${escapeHtml(f.title)}<br>
            <span class="muted">Matched “${escapeHtml(f.matched_text)}” · ${escapeHtml(f.status)}${f.rescission_date ? " " + escapeHtml(f.rescission_date) : ""} · ${escapeHtml(f.notice)}</span><br>
            ${escapeHtml(f.rescission_rationale)}`;
        if ((f.notice_named_authority || []).length) {
            html += `<br><b>Authority named by the notice:</b> ${escapeHtml(f.notice_named_authority.join("; "))}`;
        }
        if ((f.surviving_cfr || []).length) {
            html += `<br><b>34 CFR sections to re-anchor to:</b><ul style="margin: 4px 0 0 18px; padding: 0;">` +
                f.surviving_cfr.map(h => `<li>${escapeHtml(h.citation)} ${escapeHtml(h.heading)} <span class="muted">(similarity ${h.score})</span></li>`).join("") + `</ul>`;
        }
        html += `</div>`;
    });
    const sem = body.semantic || {};
    html += `<p class="muted">34 CFR lookup: ${escapeHtml(sem.status || "")}${sem.reason ? " — " + escapeHtml(sem.reason) : ""}${sem.ecfr_snapshot_date ? ` (eCFR ${escapeHtml(sem.ecfr_snapshot_date)})` : ""}. Suggestions are not a legal determination.</p>`;
    return html;
}

async function scanFullSer() {
    if (!applicationId) return;
    openModal("Scan Full SER", `<p class="muted">Checking every saved narrative…</p>`);
    try {
        const response = await fetch(`/api/applications/${applicationId}/citation-check`);
        if (!response.ok) throw await readApiError(response, "The SER scan failed");
        const body = await response.json();
        let html = `<p><b>${body.narratives_checked}</b> narrative(s) checked against ${escapeHtml(body.notice.citation)}: <b>${body.dead_citations}</b> rescinded reference(s).</p>`;
        if (!body.items.length) {
            html += `<div class="finding-ok">No rescinded guidance or 34 CFR anchors found in saved answers.</div>`;
        }
        body.items.forEach(item => {
            const where = `${escapeHtml(item.section_code)}${item.subsection_code ? "." + escapeHtml(item.subsection_code) : ""} item ${escapeHtml(item.item_number || "")}`;
            if (item.rescinded.length) {
                html += `<div class="finding"><b>${where}</b><ul style="margin: 4px 0 0 18px; padding: 0;">` +
                    item.rescinded.map(r => `<li><b>${escapeHtml(r.guidance_id)}</b>: ${escapeHtml(r.title || "")}${(r.rely_instead_on || []).length ? `<br><span class="muted">Cite instead: ${escapeHtml(r.rely_instead_on.join("; "))}</span>` : ""}</li>`).join("") +
                    `</ul></div>`;
            }
            if (item.anchors.length) {
                html += `<div class="finding-ok"><b>${where}</b> cites ${item.anchors.map(a => escapeHtml(a.citation)).join(", ")}</div>`;
            }
        });
        document.getElementById("modal-body").innerHTML = html;
    } catch (err) {
        document.getElementById("modal-body").innerHTML = `<p class="save-error">${escapeHtml(err.message)}</p>`;
    }
}

// ---------- Team & section assignments ----------

async function openTeamAssignments() {
    if (!applicationId) return;
    openModal("Team & Assignments", `<p class="muted">Loading team…</p>`);
    await renderTeamAssignments();
}

async function renderTeamAssignments(statusMessage, statusKind) {
    const body = document.getElementById("modal-body");
    try {
        const [membersRes, assignRes, subsRes, appsRes] = await Promise.all([
            fetch(`/api/applications/${applicationId}/members`),
            fetch(`/api/applications/${applicationId}/assignments`),
            fetch(`/api/applications/${applicationId}/subsections`),
            fetch("/api/applications"),
        ]);
        for (const r of [membersRes, assignRes, subsRes, appsRes]) {
            if (!r.ok) throw await readApiError(r, "Could not load the team");
        }
        const members = await membersRes.json();
        const assignments = await assignRes.json();
        const subsections = await subsRes.json();
        const apps = await appsRes.json();
        const app = apps.find(a => a.id === applicationId) || {};
        const isOwner = !!app.is_owner;
        const byKey = {};
        assignments.forEach(a => { byKey[`${a.section_code}|${a.subsection_code || ""}`] = a; });

        let html = `<div class="modal-section" style="border-top: none; margin-top: 0; padding-top: 0;"><h4>Team members</h4>
            <table class="row-table"><thead><tr><th>Email</th><th>Role</th><th></th></tr></thead><tbody>` +
            members.map(m => `<tr><td>${escapeHtml(m.email || "")}</td><td>${escapeHtml(m.role)}</td>
                <td>${isOwner && m.role !== "owner" ? `<button type="button" class="btn-danger" onclick="removeTeamMember(${Number(m.user_id)})">Remove</button>` : ""}</td></tr>`).join("") +
            `</tbody></table>`;
        if (isOwner) {
            html += `<div style="display: flex; gap: 8px; margin-top: 8px;">
                <input id="team-email" type="email" placeholder="colleague@school.edu" style="flex: 1; padding: 6px 8px; border: 1px solid #cbd5e1; border-radius: 4px;">
                <button type="button" class="btn-primary" onclick="addTeamMember()">Add member</button></div>
                <p class="muted">The person must already have an Accredo account (an invite link from your administrator).</p>`;
        }
        html += `</div><div class="modal-section"><h4>Section assignments</h4>`;
        if (isOwner) {
            html += `<label style="display: block; margin-bottom: 8px;"><input type="checkbox" id="enforce-assignments" ${app.enforce_assignments ? "checked" : ""} onchange="setAssignmentMode(this.checked)">
                Only the assigned person (and the owner) may edit an assigned subsection</label>`;
        } else {
            html += `<p class="muted">Assignment mode: ${app.enforce_assignments ? "enforced" : "advisory"}. Only the owner can change assignments.</p>`;
        }
        html += `<table class="row-table"><thead><tr><th>Subsection</th><th>Assigned to</th><th></th></tr></thead><tbody>`;
        subsections.forEach(s => {
            const key = `${s.section_code}|${s.subsection_code || ""}`;
            const current = byKey[key];
            const label = `${escapeHtml(s.section_code)}${s.subsection_code ? "." + escapeHtml(s.subsection_code) : ""} ${escapeHtml(s.subsection_name || s.section_name || "")}`;
            let cell;
            if (isOwner) {
                cell = `<select data-section="${escapeHtml(s.section_code)}" data-subsection="${escapeHtml(s.subsection_code || "")}" onchange="saveAssignment(this)">
                    <option value="">— Unassigned —</option>` +
                    members.map(m => `<option value="${Number(m.user_id)}" ${current && current.assigned_user_id === m.user_id ? "selected" : ""}>${escapeHtml(m.email || "")}</option>`).join("") +
                    `</select>`;
            } else {
                cell = current ? escapeHtml(current.email) : `<span class="muted">Unassigned</span>`;
            }
            html += `<tr><td>${label}</td><td>${cell}</td><td>${isOwner && current ? `<button type="button" class="btn-danger" onclick="deleteAssignment(${Number(current.id)})">Clear</button>` : ""}</td></tr>`;
        });
        html += `</tbody></table></div><div id="team-status" class="save-indicator" style="margin-top: 8px;"></div>`;
        body.innerHTML = html;
        if (statusMessage) setModalStatus("team-status", statusMessage, statusKind);
    } catch (err) {
        body.innerHTML = `<p class="save-error">${escapeHtml(err.message)}</p>`;
    }
}

async function teamRequest(url, options, okMessage) {
    setModalStatus("team-status", "Saving…");
    try {
        const response = await fetch(url, options);
        const body = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(body.message || body.error || `Request failed (HTTP ${response.status})`);
        await renderTeamAssignments(okMessage, "ok");
        loadSubsections();
    } catch (err) {
        setModalStatus("team-status", err.message, "error");
    }
}

function addTeamMember() {
    const email = document.getElementById("team-email").value.trim();
    if (!email) { setModalStatus("team-status", "Enter an email address.", "error"); return; }
    teamRequest(`/api/applications/${applicationId}/share`,
        { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ email: email }) },
        `Added ${email}`);
}

function removeTeamMember(userId) {
    if (!confirm("Remove this member from the application?")) return;
    teamRequest(`/api/applications/${applicationId}/members/${userId}`, { method: "DELETE" }, "Member removed");
}

function saveAssignment(select) {
    const section = select.getAttribute("data-section");
    const subsection = select.getAttribute("data-subsection") || null;
    if (!select.value) {
        const current = select.closest("tr").querySelector(".btn-danger");
        if (current) current.click();
        return;
    }
    teamRequest(`/api/applications/${applicationId}/assignments`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ section_code: section, subsection_code: subsection, assigned_user_id: Number(select.value) }),
    }, "Assignment saved");
}

function deleteAssignment(assignmentId) {
    teamRequest(`/api/applications/${applicationId}/assignments/${assignmentId}`, { method: "DELETE" }, "Assignment cleared");
}

function setAssignmentMode(enforce) {
    teamRequest(`/api/applications/${applicationId}/assignment-mode`, {
        method: "PUT", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enforce_assignments: enforce }),
    }, enforce ? "Assignments are now enforced" : "Assignments are now advisory");
}

// ======================================================================
// SER Compliance Cockpit: KPI strip, sidebar status pills, split-screen
// workspace with the Criterion Context & Exhibit Vault, 2-step onboarding,
// and the Submission Binder preview. Styles live in /static/wizard.css.
// ======================================================================

const DRAFT_LABEL = "Draft with Grounded Institutional Context";
let cockpitCompleteness = null;     // last GET /completeness body
let cockpitCitations = null;        // last GET /citation-check body
let groundingCache = null;          // last GET /grounding body
let currentSubsectionData = null;   // last GET /subsections/<s>/<ss> body

// ---------- pure helpers (unit-tested in tests/js/cockpit.test.mjs) ----------

function subKey(sectionCode, subsectionCode) {
    return `${sectionCode}|${subsectionCode || ""}`;
}

function daysUntil(isoDate, today) {
    if (!isoDate) return null;
    const [y, m, d] = isoDate.split("-").map(Number);
    const due = Date.UTC(y, m - 1, d);
    const t = today || new Date();
    const now = Date.UTC(t.getFullYear(), t.getMonth(), t.getDate());
    return Math.round((due - now) / 86400000);
}

function computeKpis(completeness, citations, dueDate, today) {
    const incomplete = (completeness && completeness.incomplete_criteria) || [];
    const missingExhibits = incomplete.filter(c => c.answer_type === "exhibit" && c.required !== false).length;
    const days = daysUntil(dueDate, today);
    return {
        readiness: completeness ? completeness.percentage : null,
        completed: completeness ? completeness.completed : 0,
        total: completeness ? completeness.total_required : 0,
        missingExhibits: missingExhibits,
        citationFlags: citations ? citations.dead_citations : null,
        narrativesChecked: citations ? citations.narratives_checked : 0,
        daysToDue: days,
        dueState: days === null ? "none" : days < 0 ? "overdue" : days <= 30 ? "soon" : "ok",
    };
}

function subsectionStatus(sub, completeness, citations) {
    if (sub.is_not_applicable) return { label: "N/A", cls: "pill-na" };
    const key = subKey(sub.section_code, sub.subsection_code);
    const flagged = ((citations && citations.items) || []).some(
        i => subKey(i.section_code, i.subsection_code) === key && (i.rescinded || []).length > 0);
    if (flagged) return { label: "Citation Flagged", cls: "pill-flagged" };
    const needsEvidence = ((completeness && completeness.incomplete_criteria) || []).some(
        c => c.answer_type === "exhibit" && c.required !== false && subKey(c.section_code, c.subsection_code) === key);
    if (needsEvidence) return { label: "Needs Evidence", cls: "pill-evidence" };
    if (sub.criterion_count > 0 && sub.answered_count >= sub.criterion_count) return { label: "Ready", cls: "pill-ready" };
    return { label: "In Progress", cls: "pill-progress" };
}

function nextIncomplete(incomplete, subsections, currentSection, currentSubsection) {
    if (!incomplete || !incomplete.length) return null;
    const order = {};
    (subsections || []).forEach((s, i) => { order[subKey(s.section_code, s.subsection_code)] = i; });
    const rank = (c) => order[subKey(c.section_code, c.subsection_code)] ?? Number.MAX_SAFE_INTEGER;
    const sorted = incomplete.slice().sort((a, b) => rank(a) - rank(b));
    const here = order[subKey(currentSection, currentSubsection)];
    if (here === undefined) return sorted[0];
    // Next one after the subsection on screen (wrapping around), so repeated clicks move forward.
    return sorted.find(c => rank(c) > here) || sorted.find(c => rank(c) === here) || sorted[0];
}

function exhibitIndex(exhibits, subsections) {
    // "Exhibit <Section>-<Index>": numbered within each section, in the standard's subsection order,
    // then by criterion order and upload time (the API returns them in that order within a subsection).
    const order = {};
    (subsections || []).forEach((s, i) => { order[subKey(s.section_code, s.subsection_code)] = i; });
    const rank = (e) => order[subKey(e.section_code, e.subsection_code)] ?? Number.MAX_SAFE_INTEGER;
    const sorted = exhibits.map((e, i) => ({ e, i })).sort((a, b) => rank(a.e) - rank(b.e) || a.i - b.i).map(x => x.e);
    const counters = {};
    return sorted.map(e => {
        counters[e.section_code] = (counters[e.section_code] || 0) + 1;
        return Object.assign({}, e, { exhibit_no: `Exhibit ${e.section_code}-${counters[e.section_code]}` });
    });
}

function wordCount(text) {
    const t = (text || "").trim();
    return t ? t.split(/\s+/).length : 0;
}

// ---------- KPI strip ----------

async function refreshCockpit() {
    if (!applicationId) return;
    try {
        const res = await fetch(`/api/applications/${applicationId}/citation-check`);
        cockpitCitations = res.ok ? await res.json() : null;
    } catch (err) {
        console.error("Citation check for the KPI strip failed:", err);
        cockpitCitations = null;
    }
    renderKpiStrip();
    renderSidebarPills();
    if (currentSubsectionData) renderVault(currentSubsectionData);
}

function renderKpiStrip() {
    const strip = document.getElementById("kpi-strip");
    if (!strip) return;
    const k = computeKpis(cockpitCompleteness, cockpitCitations, currentApplicationDueDate);
    strip.hidden = false;
    const dueText = k.daysToDue === null ? "—" : k.daysToDue < 0 ? `${-k.daysToDue}` : `${k.daysToDue}`;
    const dueSub = k.daysToDue === null ? "No due date set" : k.daysToDue < 0 ? "days overdue" : k.daysToDue === 0 ? "due today" : "days remaining";
    strip.innerHTML = `
        <div class="kpi-card" id="kpi-readiness"><span class="kpi-label">SER Readiness</span>
            <span class="kpi-value">${k.readiness === null ? "—" : escapeHtml(k.readiness) + "%"}</span>
            <span class="kpi-sub">${k.completed} of ${k.total} criteria complete</span></div>
        <div class="kpi-card ${k.missingExhibits ? "kpi-warn" : ""}" id="kpi-exhibits"><span class="kpi-label">Missing Required Exhibits</span>
            <span class="kpi-value">${k.missingExhibits}</span>
            <span class="kpi-sub">${k.missingExhibits ? "exhibit questions with no file" : "all required exhibits uploaded"}</span></div>
        <div class="kpi-card ${k.citationFlags ? "kpi-alert" : ""}" id="kpi-citations"><span class="kpi-label">91 FR 79690 Citation Flags</span>
            <span class="kpi-value">${k.citationFlags === null ? "—" : k.citationFlags}</span>
            <span class="kpi-sub">${k.citationFlags === null ? "citation check unavailable" : `${k.narrativesChecked} narrative(s) checked`}</span></div>
        <div class="kpi-card ${k.dueState === "overdue" ? "kpi-alert" : k.dueState === "soon" ? "kpi-warn" : ""}" id="kpi-due"><span class="kpi-label">Days to Submission Due Date</span>
            <span class="kpi-value">${dueText}</span>
            <span class="kpi-sub">${dueSub}</span>
            <button type="button" class="btn-secondary" id="jump-next-incomplete" onclick="jumpToNextIncomplete()" ${cockpitCompleteness && cockpitCompleteness.incomplete_criteria.length ? "" : "disabled"}>Jump to Next Incomplete</button></div>`;
}

async function jumpToNextIncomplete() {
    const target = nextIncomplete(cockpitCompleteness && cockpitCompleteness.incomplete_criteria,
                                  currentSubsectionsList, currentSectionCode, currentSubsectionCode);
    if (!target) return;
    if (target.section_code !== currentSectionCode || target.subsection_code !== currentSubsectionCode) {
        await selectSubsection(target.section_code, target.subsection_code);
    }
    const el = document.getElementById(`response-${target.criterion_id}`) ||
               document.getElementById(`exhibit-container-${target.criterion_id}`) ||
               document.getElementById(`table-container-${target.criterion_id}`);
    if (el) {
        el.scrollIntoView({ behavior: "smooth", block: "center" });
        if (el.tagName === "TEXTAREA") el.focus({ preventScroll: true });
    }
}

// ---------- sidebar pills ----------

function statusPillHtml(sub) {
    const s = subsectionStatus(sub, cockpitCompleteness, cockpitCitations);
    return `<span class="status-pill ${s.cls}" data-pill-key="${escapeHtml(subKey(sub.section_code, sub.subsection_code))}">${s.label}</span>`;
}

function renderSidebarPills() {
    (currentSubsectionsList || []).forEach(sub => {
        const key = subKey(sub.section_code, sub.subsection_code);
        document.querySelectorAll(`[data-pill-key]`).forEach(el => {
            if (el.getAttribute("data-pill-key") === key) el.outerHTML = statusPillHtml(sub);
        });
    });
}

// ---------- left column helpers ----------

function updateWordCount(criterionId) {
    const ta = document.getElementById(`response-${criterionId}`);
    const out = document.getElementById(`wc-${criterionId}`);
    if (ta && out) {
        const n = wordCount(ta.value);
        out.textContent = `${n} word${n === 1 ? "" : "s"}`;
    }
}

function subCriteriaChecklistHtml(crit) {
    if (!crit.sub_criteria || !crit.sub_criteria.length) return "";
    const open = new Set(((cockpitCompleteness && cockpitCompleteness.incomplete_criteria) || []).map(c => c.criterion_id));
    return `<ul class="subcriteria-checklist" aria-label="Sub-criteria checklist">` + crit.sub_criteria.map(sc => {
        const done = !open.has(sc.id);
        return `<li><span class="${done ? "done" : "todo"}" aria-hidden="true">${done ? "✓" : "○"}</span>
            <span>Item ${escapeHtml(sc.item_number)}: ${escapeHtml((sc.question_text || "").slice(0, 120))}${(sc.question_text || "").length > 120 ? "…" : ""}</span></li>`;
    }).join("") + `</ul>`;
}

// ---------- right column: Criterion Context & Exhibit Vault ----------

function exhibitCriteriaOf(data) {
    const out = [];
    (data.criteria || []).forEach(c => {
        if (c.answer_type === "exhibit") out.push(c);
        (c.sub_criteria || []).forEach(sc => { if (sc.answer_type === "exhibit") out.push(sc); });
    });
    return out;
}

async function loadGrounding(force) {
    if (groundingCache && !force) return groundingCache;
    const res = await fetch(`/api/applications/${applicationId}/grounding`);
    if (!res.ok) throw await readApiError(res, "Could not load the institution profile");
    groundingCache = await res.json();
    return groundingCache;
}

function groundingCardHtml(g) {
    const p = (g && g.profile) || {};
    const leaders = Object.entries(p.key_leadership || {}).filter(([, v]) => v && v.name);
    const roleNames = { alo: "ALO", campus_director: "Campus Director", academic_dean: "Academic Dean",
                        financial_aid: "Financial Aid", career_services: "Career Services" };
    const rows = [
        ["Institution", p.institution_name],
        ["Type", p.accreditation_type],
        ["Campuses", (p.campus_locations || []).map(c => `${c.city}, ${c.state}`).join("; ")],
        ["Programs", (p.programs || []).map(pr => pr.name + (pr.clock_hours ? ` (${pr.clock_hours} clock hrs)` : pr.credit_hours ? ` (${pr.credit_hours} credit hrs)` : "")).join("; ")],
        ["Leadership", leaders.map(([k, v]) => `${roleNames[k] || k}: ${v.name}`).join("; ")],
    ].filter(([, v]) => v);
    return `<div class="vault-card" id="vault-grounding"><h4>Institutional Grounding</h4>` +
        (rows.length ? `<dl>${rows.map(([k, v]) => `<dt>${k}</dt><dd>${escapeHtml(v)}</dd>`).join("")}</dl>`
                     : `<p class="muted" style="margin: 0;">No profile yet. AI drafts will use placeholders.</p>`) +
        `<button type="button" class="link-btn" style="margin-top: 8px;" onclick="openInstitutionProfile()">${rows.length ? "Edit profile" : "Add institution profile"}</button></div>`;
}

function vaultExhibitsHtml(exhibitCrits, filesByCriterion) {
    if (!exhibitCrits.length) {
        return `<div class="vault-card" id="vault-exhibits"><h4>Exhibit Vault</h4><p class="muted" style="margin: 0;">This subsection has no exhibit questions.</p></div>`;
    }
    const options = exhibitCrits.map(c => `<option value="${escapeHtml(c.id)}">Item ${escapeHtml(c.item_number)}: ${escapeHtml((c.question_text || "").slice(0, 60))}</option>`).join("");
    let html = `<div class="vault-card" id="vault-exhibits"><h4>Exhibit Vault</h4>`;
    if (exhibitCrits.length > 1) {
        html += `<label class="muted" for="vault-target">Upload to</label>
            <select id="vault-target" style="width: 100%; margin: 2px 0 8px; padding: 4px; border: 1px solid var(--acc-border); border-radius: 4px; font-size: 12px;">${options}</select>`;
    } else {
        html += `<input type="hidden" id="vault-target" value="${escapeHtml(exhibitCrits[0].id)}">`;
    }
    html += `<div class="dropzone" id="vault-dropzone" tabindex="0" role="button" aria-label="Upload an exhibit"
                onclick="document.getElementById('vault-file').click()"
                onkeydown="if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); document.getElementById('vault-file').click(); }"
                ondragover="event.preventDefault(); this.classList.add('drag-over')"
                ondragleave="this.classList.remove('drag-over')"
                ondrop="event.preventDefault(); this.classList.remove('drag-over'); vaultUpload(event.dataTransfer.files)">
            Drop a PDF, DOCX or image here, or click to choose<br><span class="muted">25 MB max</span></div>
        <input type="file" id="vault-file" accept=".pdf,.doc,.docx,.jpg,.jpeg,.png" style="display: none;" onchange="vaultUpload(this.files)">
        <div id="vault-status" class="save-indicator"></div>`;
    exhibitCrits.forEach(c => {
        (filesByCriterion[c.id] || []).forEach(f => {
            html += `<div class="exhibit-chip"><span><span class="name">${escapeHtml(f.filename)}</span><br>
                <span class="muted">Item ${escapeHtml(c.item_number)} · ${Math.round((f.file_size_bytes || 0) / 1024)} KB</span></span>
                <span class="actions">
                    <button type="button" class="link-btn" onclick="previewExhibit('${escapeHtml(c.id)}', ${Number(f.id)})">Preview</button>
                    <button type="button" class="link-btn danger" onclick="vaultDelete('${escapeHtml(c.id)}', ${Number(f.id)})">Delete</button>
                </span></div>`;
        });
    });
    return html + `</div>`;
}

function regulatoryNotesHtml(data) {
    const key = subKey(data.section_code, data.subsection_code);
    const items = ((cockpitCitations && cockpitCitations.items) || []).filter(i => subKey(i.section_code, i.subsection_code) === key);
    const flagged = items.flatMap(i => i.rescinded || []);
    const anchors = [...new Set(items.flatMap(i => (i.anchors || []).map(a => a.citation)))];
    let html = `<div class="vault-card" id="vault-regulatory"><h4>Regulatory Notes</h4>`;
    if (flagged.length) {
        html += `<div class="guardrail guardrail-crimson"><b>${flagged.length} rescinded citation(s) in this subsection's answers:</b> ` +
            flagged.map(f => escapeHtml(f.guidance_id)).join(", ") + `</div>`;
    }
    html += anchors.length ? `<p style="margin: 6px 0;">34 CFR cited here: ${escapeHtml(anchors.join(", "))}</p>`
                           : `<p class="muted" style="margin: 6px 0;">No 34 CFR sections cited in this subsection yet.</p>`;
    html += `<p class="muted" style="margin: 0 0 6px;">The ACCSC standard pack carries no regulatory notes of its own for this subsection. AI drafts are grounded in the 34 CFR index and avoid guidance rescinded by 91 FR 79690.</p>
        <button type="button" class="link-btn" onclick="openCitationScanner()">Scan a policy excerpt</button></div>`;
    return html;
}

async function renderVault(data) {
    const vault = document.getElementById("criterion-vault");
    if (!vault || !applicationId) return;
    const exhibitCrits = exhibitCriteriaOf(data);
    const filesByCriterion = {};
    let groundingHtml;
    try {
        groundingHtml = groundingCardHtml(await loadGrounding(false));
    } catch (err) {
        groundingHtml = `<div class="vault-card" id="vault-grounding"><h4>Institutional Grounding</h4><p class="save-error">${escapeHtml(err.message)}</p></div>`;
    }
    await Promise.all(exhibitCrits.map(async c => {
        try {
            const res = await fetch(`/api/applications/${applicationId}/responses/${c.id}/exhibit`);
            filesByCriterion[c.id] = res.ok ? await res.json() : [];
        } catch (err) {
            filesByCriterion[c.id] = [];
        }
    }));
    vault.innerHTML = groundingHtml + vaultExhibitsHtml(exhibitCrits, filesByCriterion) + regulatoryNotesHtml(data);
}

async function vaultUpload(files) {
    if (!files || !files.length) return;
    const target = document.getElementById("vault-target");
    const criterionId = target && target.value;
    if (!criterionId) return;
    const formData = new FormData();
    formData.append("file", files[0]);
    setModalStatus("vault-status", `Uploading ${files[0].name}…`);
    try {
        const response = await fetch(`/api/applications/${applicationId}/responses/${criterionId}/exhibit`, {
            method: "POST", body: formData });
        if (!response.ok) throw await readApiError(response, "Exhibit upload failed");
        await loadExhibits(applicationId, criterionId);
        await loadCompleteness();
        await loadSubsections();
        setModalStatus("vault-status", "Uploaded ✓", "ok");
    } catch (err) {
        setModalStatus("vault-status", `Upload failed — ${err.message}`, "error");
    }
}

async function vaultDelete(criterionId, evidenceId) {
    if (!confirm("Delete this exhibit? The file is removed from storage.")) return;
    await deleteExhibit(applicationId, criterionId, evidenceId);
    if (currentSubsectionData) renderVault(currentSubsectionData);
}

function previewExhibit(criterionId, evidenceId) {
    window.open(`/api/applications/${applicationId}/responses/${criterionId}/exhibit/${evidenceId}/file`, "_blank", "noopener");
}

// ---------- 2-step institutional onboarding ----------

// schoolId: "new", or the id of a school the user owns. adding: opened from "Add a school".
let onboardingState = { step: 1, packs: [], packId: null, dueDate: "", schools: [], schoolId: "new", adding: false };

async function renderOnboardingCard(adding) {
    onboardingState.adding = Boolean(adding);
    const panel = document.getElementById("main-content");
    panel.innerHTML = `<div class="onboard-card"><p class="muted">Loading accreditation standards…</p></div>`;
    try {
        const res = await fetch("/api/standard-packs");
        if (!res.ok) throw await readApiError(res, "Could not load the accreditation standards");
        onboardingState.packs = await res.json();
        const schoolsRes = await fetch("/api/schools");
        if (!schoolsRes.ok) throw await readApiError(schoolsRes, "Could not load your schools");
        onboardingState.schools = await schoolsRes.json();
    } catch (err) {
        panel.innerHTML = `<div class="onboard-card"><p class="save-error">${escapeHtml(err.message)}</p></div>`;
        return;
    }
    if (!onboardingState.packId && onboardingState.packs.length) onboardingState.packId = onboardingState.packs[0].id;
    onboardingState.schoolId = !adding && onboardingState.schools.length ? onboardingState.schools[0].id : "new";
    if (adding) onboardingState.dueDate = "";
    onboardingState.step = 1;
    drawOnboarding();
}

function chosenSchool(state) {
    return (state.schools || []).find(x => x.id === state.schoolId) || null;
}

function schoolOptionsHtml(state) {
    if (!(state.schools || []).length) return "";
    const option = (value, title, note) => `<label class="pack-option ${state.schoolId === value ? "selected" : ""}">
        <input type="radio" name="onboard-school" value="${value}" ${state.schoolId === value ? "checked" : ""} onchange="onboardingState.schoolId = ${value === "new" ? "'new'" : value}; drawOnboarding()">
        <span><b>${escapeHtml(title)}</b><br><span class="muted">${escapeHtml(note)}</span></span></label>`;
    const count = (n) => n === 0 ? "No applications yet" : n === 1 ? "1 application" : `${n} applications`;
    return `<p style="margin-top: 0;">Which school is this for?</p>
        <div class="pack-options" id="school-options">${state.schools.map(x =>
            option(Number(x.id), x.institution_name || "Unnamed school", count(Number(x.application_count) || 0))).join("")}
            ${option("new", "Add a new school", "It gets its own profile")}</div>`;
}

function packLabel(p) {
    const type = (p.application_type || "").toLowerCase() === "renewal" ? "Renewal" : (p.application_type || "").toLowerCase() === "initial" ? "Initial" : p.application_type;
    return { type: type, title: `${p.accrediting_body} ${type} Accreditation` };
}

function onboardingStep1Html(state) {
    if (!state.packs.length) {
        return `<p class="save-error">No accreditation standard is loaded yet. An administrator must load a standard pack first.</p>`;
    }
    return `${schoolOptionsHtml(state)}<p style="margin-top: 0;">Which self-evaluation are you preparing?</p>
        <div class="pack-options">${state.packs.map(p => {
            const l = packLabel(p);
            return `<label class="pack-option ${state.packId === p.id ? "selected" : ""}">
                <input type="radio" name="onboard-pack" value="${escapeHtml(p.id)}" ${state.packId === p.id ? "checked" : ""} onchange="onboardingState.packId = this.value; drawOnboarding()">
                <span><b>${escapeHtml(l.title)}</b><br><span class="muted">${l.type === "Renewal" ? "Re-accreditation of an accredited school" : "First-time ACCSC applicant"}</span></span></label>`;
        }).join("")}</div>
        <div class="modal-field" style="max-width: 260px;"><label for="onboard-due">SER submission due date (optional)</label>
            <input type="date" id="onboard-due" value="${escapeHtml(state.dueDate)}" onchange="onboardingState.dueDate = this.value"></div>`;
}

const OFFERINGS_HTML = `<div class="modal-section">
            <label style="display: block; margin-bottom: 4px;"><input type="checkbox" id="ob-dist-ed"> We offer distance education</label>
            <label style="display: block; margin-bottom: 4px;"><input type="checkbox" id="ob-esl"> We offer ESL programs</label>
            <label style="display: block;"><input type="checkbox" id="ob-grad"> We offer graduate degrees</label>
            <p class="muted" style="margin: 6px 0 0;">Unchecked offerings mark their SER subsections Not Applicable (you can change that later).</p></div>`;

function onboardingStep2Html(state = onboardingState) {
    const school = chosenSchool(state);
    if (school && school.has_profile) {
        return `<p style="margin-top: 0;">This report uses the saved profile for <b>${escapeHtml(school.institution_name || "this school")}</b>. You can edit it later under <b>Institution Profile</b>.</p>${OFFERINGS_HTML}`;
    }
    return `<p style="margin-top: 0;">Tell Accredo about your school. These facts ground every AI draft; you can edit them later under <b>Institution Profile</b>.</p>
        <div class="modal-grid">
            <div class="modal-field"><label for="ob-name">Institution name</label><input id="ob-name" maxlength="255"></div>
            <div class="modal-field"><label for="ob-year">Founding year</label><input id="ob-year" type="number" min="1800"></div>
            <div class="modal-field"><label for="ob-city">Main campus city</label><input id="ob-city" maxlength="100"></div>
            <div class="modal-field"><label for="ob-state">State</label><input id="ob-state" maxlength="50"></div>
            <div class="modal-field"><label for="ob-agency">State licensing agency</label><input id="ob-agency" maxlength="255"></div>
            <div class="modal-field"><label for="ob-alo">Accreditation Liaison Officer (ALO)</label><input id="ob-alo" maxlength="255"></div>
            <div class="modal-field"><label for="ob-director">Campus Director</label><input id="ob-director" maxlength="255"></div>
        </div>
        <div class="modal-field"><label for="ob-mission">Mission statement</label><textarea id="ob-mission" maxlength="5000"></textarea></div>
        <div class="modal-section"><h4>Programs</h4>
            <table class="row-table" id="gp-programs"><thead><tr><th>Program name</th><th>Credential</th><th>Clock hrs</th><th>Credit hrs</th><th>Delivery</th><th></th></tr></thead><tbody>
            ${programRowHtml({}, "")}</tbody></table>
            <button type="button" class="btn-light" style="margin-top: 6px;" onclick="addProfileRow('gp-programs', programRowHtml({}, ''))">+ Add program</button></div>
        ${OFFERINGS_HTML}`;
}

function drawOnboarding() {
    const panel = document.getElementById("main-content");
    const s = onboardingState;
    const saved = Boolean(chosenSchool(s) && chosenSchool(s).has_profile);
    // A user with several schools has to be able to tell them apart, so an added school needs a name.
    const canSkip = !saved && !(s.schools.length && s.schoolId === "new");
    panel.innerHTML = `<div class="onboard-card" id="onboarding-card">
        <h2>${s.adding ? "Add a school or application" : "Start your Self-Evaluation Report"}</h2>
        <p class="muted" style="margin: 0;">Two quick steps, about two minutes.</p>
        <div class="onboard-steps">
            <div class="onboard-step ${s.step === 1 ? "active" : ""}">Step 1 · Standard &amp; due date</div>
            <div class="onboard-step ${s.step === 2 ? "active" : ""}">Step 2 · Institutional profile</div>
        </div>
        <div id="onboard-body">${s.step === 1 ? onboardingStep1Html(s) : onboardingStep2Html(s)}</div>
        <div class="onboard-actions">
            ${s.step === 1 ? `${s.adding ? `<button type="button" class="btn-light" onclick="cancelAddSchool()">Cancel</button>` : "<span></span>"}<button type="button" class="btn-primary" id="onboard-next" onclick="onboardingNext()" ${s.packs.length ? "" : "disabled"}>Continue</button>`
                           : `<button type="button" class="btn-light" onclick="onboardingState.step = 1; drawOnboarding()">Back</button>
                              <span style="display: flex; gap: 8px; align-items: center;">
                                ${canSkip ? `<button type="button" class="link-btn" onclick="finishOnboarding(false)">Skip profile for now</button>` : ""}
                                <button type="button" class="btn-primary" id="onboard-finish" onclick="finishOnboarding(true)">Create my SER workspace</button></span>`}
        </div>
        <div id="create-app-status" class="save-indicator"></div></div>`;
}

function onboardingNext() {
    const due = document.getElementById("onboard-due");
    if (due) onboardingState.dueDate = due.value;
    onboardingState.step = 2;
    drawOnboarding();
}

function collectOnboardingProfile(pack) {
    const val = (id) => { const el = document.getElementById(id); const x = el ? el.value.trim() : ""; return x === "" ? null : x; };
    const year = val("ob-year");
    const city = val("ob-city"), state = val("ob-state");
    const type = packLabel(pack).type;
    return {
        institution_name: val("ob-name"),
        founding_year: year === null ? null : Number(year),
        mission_statement: val("ob-mission"),
        state_licensing_agency: val("ob-agency"),
        accreditation_type: type === "Initial" || type === "Renewal" ? type : null,
        campus_locations: city && state ? [{ city: city, state: state }] : [],
        programs: readRows("gp-programs", ["clock_hours", "credit_hours"]),
        key_leadership: { alo: { name: val("ob-alo") }, campus_director: { name: val("ob-director") } },
    };
}

async function finishOnboarding(withProfile) {
    const s = onboardingState;
    const pack = s.packs.find(p => p.id === s.packId);
    if (!pack) return;
    const status = (msg, kind) => setModalStatus("create-app-status", msg, kind);
    const btn = document.getElementById("onboard-finish");
    const school = chosenSchool(s);
    let profile = null, onboarding = null;
    if (withProfile) {
        if (!(school && school.has_profile)) {
            profile = collectOnboardingProfile(pack);
            if (s.schools.length && !school && !profile.institution_name) {
                status("Enter the institution name so you can tell your schools apart.", "error");
                return;
            }
        }
        onboarding = {
            ...(profile ? { institution_name: profile.institution_name, founding_year: profile.founding_year,
                            mission_statement: profile.mission_statement } : {}),
            offers_distance_education: document.getElementById("ob-dist-ed").checked,
            offers_esl: document.getElementById("ob-esl").checked,
            offers_graduate_degrees: document.getElementById("ob-grad").checked,
        };
    }
    if (btn) btn.disabled = true;
    const request = { standard_pack_id: pack.id, ...(school ? { portfolio_id: school.id } : { new_school: true }),
                      ...(onboarding ? { onboarding: onboarding } : {}) };
    status("Creating your SER workspace…");
    let createdId = null;
    const problems = [];
    try {
        const res = await fetch("/api/applications", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify(request),
        });
        const created = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error(created.details || created.error || `HTTP ${res.status}`);
        createdId = created.id;
        if (s.dueDate) {
            const r = await fetch(`/api/applications/${created.id}/due-date`, {
                method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ due_date: s.dueDate }) });
            if (!r.ok) problems.push("the due date was not saved");
        }
        if (profile) {
            const r = await fetch(`/api/applications/${created.id}/grounding`, {
                method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ profile: profile }) });
            if (!r.ok) {
                const b = await r.json().catch(() => ({}));
                problems.push(`the institution profile was not saved (${(b.details || []).map(d => d.loc.join(".") + ": " + d.msg).join("; ") || b.error || r.status})`);
            }
        }
    } catch (err) {
        status(`Could not create the application: ${err.message}`, "error");
        if (btn) btn.disabled = false;
        return;
    }
    groundingCache = null;
    if (problems.length) {
        alert(`Your SER workspace was created, but ${problems.join(" and ")}. You can fix this from the toolbar.`);
    }
    if (applicationId) {            // added next to an open application
        openApplication(createdId);
        return;
    }
    document.getElementById("main-content").innerHTML = "<p>Select a section from the sidebar to begin.</p>";
    await initializeApplication();
    const first = (currentSubsectionsList || [])[0];
    if (first) await selectSubsection(first.section_code, first.subsection_code);
}

// ---------- Submission Binder preview ----------

async function openBinderPreview() {
    if (!applicationId) return;
    openModal("Submission Binder Preview", `<p class="muted">Assembling the binder…</p>`);
    try {
        const [exRes, subRes, compRes] = await Promise.all([
            fetch(`/api/applications/${applicationId}/exhibits`),
            fetch(`/api/applications/${applicationId}/subsections`),
            fetch(`/api/applications/${applicationId}/completeness`),
        ]);
        for (const r of [exRes, subRes, compRes]) if (!r.ok) throw await readApiError(r, "Could not assemble the binder");
        const exhibits = await exRes.json();
        const subsections = await subRes.json();
        const completeness = await compRes.json();
        const grounding = await loadGrounding(true);
        document.getElementById("modal-body").innerHTML = binderHtml({
            app: currentApplicationInfo || {}, grounding: grounding, subsections: subsections,
            completeness: completeness, exhibits: exhibitIndex(exhibits, subsections), dueDate: currentApplicationDueDate });
    } catch (err) {
        document.getElementById("modal-body").innerHTML = `<p class="save-error">${escapeHtml(err.message)}</p>`;
    }
}

function binderHtml(b) {
    const p = (b.grounding && b.grounding.profile) || {};
    const alo = (p.key_leadership && p.key_leadership.alo && p.key_leadership.alo.name) || null;
    const campuses = (p.campus_locations || []).map(c => `${c.city}, ${c.state}`).join(" · ");
    let html = `<div class="binder">
        <div class="binder-cover" id="binder-cover">
            <div class="sub">ACCSC ${escapeHtml(p.accreditation_type || "")} Self-Evaluation Report</div>
            <h2>${escapeHtml(p.institution_name || "[Institution Name]")}</h2>
            ${campuses ? `<div class="sub">${escapeHtml(campuses)}</div>` : ""}
            <div class="sub" style="margin-top: 10px;">${alo ? `Accreditation Liaison Officer: ${escapeHtml(alo)} · ` : ""}${b.dueDate ? `Due ${escapeHtml(b.dueDate)}` : "No due date set"}</div>
            <div class="sub">Application #${escapeHtml(b.app.id || applicationId)} · ${escapeHtml(b.completeness.percentage)}% complete</div>
        </div>
        <h4>Table of Contents</h4>
        <table id="binder-toc"><thead><tr><th>Section</th><th>Subsection</th><th>Status</th></tr></thead><tbody>`;
    b.subsections.forEach(s => {
        const st = subsectionStatus(s, b.completeness, cockpitCitations);
        html += `<tr><td>${escapeHtml(s.section_code)} ${escapeHtml(s.section_name || "")}</td>
            <td>${escapeHtml(s.subsection_code || "")} ${escapeHtml(s.subsection_name || "")}</td>
            <td><span class="status-pill ${st.cls}">${st.label}</span> <span class="muted">${s.answered_count}/${s.criterion_count}</span></td></tr>`;
    });
    html += `</tbody></table><h4>Exhibit Cross-Reference</h4>`;
    if (!b.exhibits.length) {
        html += `<p class="muted">No exhibits uploaded yet.</p>`;
    } else {
        html += `<table id="binder-exhibits"><thead><tr><th>Exhibit</th><th>File</th><th>Criterion</th><th>Uploaded</th></tr></thead><tbody>` +
            b.exhibits.map(e => `<tr><td><b>${escapeHtml(e.exhibit_no)}</b></td><td>${escapeHtml(e.filename)}</td>
                <td>${escapeHtml(e.section_code)}${e.subsection_code ? "." + escapeHtml(e.subsection_code) : ""} item ${escapeHtml(e.item_number)}</td>
                <td>${escapeHtml((e.uploaded_at || "").slice(0, 10))}</td></tr>`).join("") + `</tbody></table>`;
    }
    html += `<p class="muted" style="margin-top: 12px;">Preview only: exhibit numbers are assigned in standard order for review. Use Generate Report for the PDF.</p></div>`;
    return html;
}
