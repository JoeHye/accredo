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
        renderNoApplicationState();
        return;
    }

    applicationId = apps[0].id;
    document.getElementById("app-id-display").textContent = applicationId;

    const currentApp = apps.find(a => a.id === applicationId);
    if (currentApp) {
        currentApplicationDueDate = currentApp.due_date || null;
        currentApplicationInfo = currentApp;
    }
    setToolbarEnabled(true);
    renderDueDateDisplay();

    await loadCompleteness();
    await loadSubsections();
}

function renderNoApplicationState() {
    document.getElementById("app-id-display").textContent = "-";
    document.getElementById("subsections-sidebar").innerHTML = "<h3>Application Sections</h3><p style='padding: 10px; font-size: 13px; color: #64748b;'>No sections available.</p>";

    const panel = document.getElementById("main-content");
    panel.innerHTML = `
        <div style="text-align: center; margin-top: 50px;">
            <h2>No Application Found</h2>
            <p style="color: #64748b; margin-bottom: 20px;">You do not have any accreditation applications started yet.</p>
            <div id="start-app-container">
                <button onclick="showStartChoice()" style="padding: 12px 24px; background: #3b82f6; color: white; border: none; border-radius: 6px; font-size: 15px; font-weight: bold; cursor: pointer; transition: background 0.2s;">Start New Application</button>
            </div>
            <div id="create-app-status" style="margin-top: 15px; font-size: 13px;"></div>
        </div>
    `;
}

function showStartChoice() {
    const container = document.getElementById("start-app-container");
    if (!container) return;

    container.innerHTML = `
        <div style="background: #f8fafc; border: 1px solid #e2e8f0; padding: 20px; border-radius: 8px; display: inline-block; text-align: left; max-width: 450px;">
            <p style="font-weight: bold; color: #1e293b; margin-top: 0; font-size: 16px;">How would you like to start?</p>
            <p style="font-size: 13px; color: #64748b; margin-bottom: 20px; line-height: 1.4;">Answer a few quick questions and we'll pre-fill your cover page and skip sections that don't apply to you — takes about 2 minutes.</p>
            <div style="display: flex; gap: 10px;">
                <button onclick="startBlankApplicationPrompt()" style="flex: 1; padding: 10px 16px; background: #e2e8f0; color: #334155; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: pointer;">Blank Application</button>
                <button onclick="showGuidedSetupForm()" style="flex: 1; padding: 10px 16px; background: #3b82f6; color: white; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: pointer;">Guided Setup</button>
            </div>
        </div>
    `;
}

async function startBlankApplicationPrompt(selectedPackId = null) {
    await startNewApplication(selectedPackId, null);
}

function showGuidedSetupForm(selectedPackId = null) {
    const container = document.getElementById("start-app-container");
    if (!container) return;

    container.innerHTML = `
        <div style="background: #f8fafc; border: 1px solid #e2e8f0; padding: 20px; border-radius: 8px; display: inline-block; text-align: left; max-width: 480px; width: 100%; box-sizing: border-box;">
            <p style="font-weight: bold; color: #1e293b; margin-top: 0; font-size: 16px;">Guided Setup</p>
            
            <div style="margin-bottom: 12px;">
                <label style="display: block; font-size: 12px; font-weight: bold; color: #334155; margin-bottom: 4px;">Institution Name</label>
                <input type="text" id="setup-inst-name" style="width: 100%; padding: 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 13px; box-sizing: border-box;" placeholder="e.g. Acme Technical Institute">
            </div>

            <div style="margin-bottom: 12px;">
                <label style="display: block; font-size: 12px; font-weight: bold; color: #334155; margin-bottom: 4px;">Founding Year</label>
                <input type="number" id="setup-founding-year" style="width: 100%; padding: 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 13px; box-sizing: border-box;" placeholder="e.g. 2018">
            </div>

            <div style="margin-bottom: 15px;">
                <label style="display: block; font-size: 12px; font-weight: bold; color: #334155; margin-bottom: 4px;">Mission Statement (Optional)</label>
                <textarea id="setup-mission" style="width: 100%; height: 80px; padding: 8px; border: 1px solid #cbd5e1; border-radius: 4px; font-size: 13px; resize: vertical; box-sizing: border-box;" placeholder="Enter institution mission..."></textarea>
            </div>

            <div style="margin-bottom: 15px; border-top: 1px solid #e2e8f0; paddingTop: 12px;">
                <label style="display: block; margin-bottom: 6px; cursor: pointer; color: #334155; font-size: 13px;">
                    <input type="checkbox" id="setup-dist-ed" style="margin-right: 8px;"> We offer distance education courses
                </label>
                <label style="display: block; margin-bottom: 6px; cursor: pointer; color: #334155; font-size: 13px;">
                    <input type="checkbox" id="setup-esl" style="margin-right: 8px;"> We offer ESL courses
                </label>
                <label style="display: block; margin-bottom: 6px; cursor: pointer; color: #334155; font-size: 13px;">
                    <input type="checkbox" id="setup-grad" style="margin-right: 8px;"> We offer graduate degree programs
                </label>
            </div>

            <div style="display: flex; gap: 10px;">
                <button onclick="submitGuidedSetup('${selectedPackId || ""}')" style="padding: 10px 20px; background: #3b82f6; color: white; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: pointer;">Continue</button>
                <button onclick="renderNoApplicationState()" style="padding: 10px 16px; background: #e2e8f0; color: #334155; border: none; border-radius: 6px; font-size: 13px; font-weight: bold; cursor: pointer;">Back</button>
            </div>
        </div>
    `;
}

async function submitGuidedSetup(packId) {
    const instName = document.getElementById("setup-inst-name").value;
    const foundingYearVal = document.getElementById("setup-founding-year").value;
    const mission = document.getElementById("setup-mission").value;
    const distEd = document.getElementById("setup-dist-ed").checked;
    const esl = document.getElementById("setup-esl").checked;
    const grad = document.getElementById("setup-grad").checked;

    const onboarding = {
        institution_name: instName ? instName : null,
        founding_year: foundingYearVal ? parseInt(foundingYearVal, 10) : null,
        mission_statement: mission ? mission : null,
        offers_distance_education: distEd,
        offers_esl: esl,
        offers_graduate_degrees: grad
    };

    await startNewApplication(packId ? packId : null, onboarding);
}

async function startNewApplication(selectedPackId = null, onboardingObj = null) {
    const statusDiv = document.getElementById("create-app-status");
    if (statusDiv) {
        statusDiv.style.color = "#ca8a04";
        statusDiv.textContent = "Creating new application...";
    }

    try {
        const payload = {};
        if (selectedPackId) payload.standard_pack_id = selectedPackId;
        if (onboardingObj) payload.onboarding = onboardingObj;

        const response = await fetch("/api/applications", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });

        const result = await response.json();
        
        if (response.status === 400 && result.available_standard_packs) {
            if (statusDiv) statusDiv.textContent = "";
            const startContainer = document.getElementById("start-app-container") || document.getElementById("main-content");
            
            let formHtml = `
                <div style="margin-top: 20px; text-align: left; display: inline-block; background: #f8fafc; padding: 20px; border-radius: 8px; border: 1px solid #e2e8f0;">
                    <p style="font-weight: bold; margin-bottom: 12px; color: #1e293b;">Select an Accreditation Standard Pack:</p>
            `;
            
            result.available_standard_packs.forEach((pack, idx) => {
                const checked = idx === 0 ? "checked" : "";
                const appTypeDisplay = pack.application_type ? pack.application_type.charAt(0).toUpperCase() + pack.application_type.slice(1) : "";
                const labelText = `${pack.accrediting_body} — ${appTypeDisplay}`;
                formHtml += `
                    <label style="display: block; margin-bottom: 8px; cursor: pointer; color: #334155; font-size: 14px;">
                        <input type="radio" name="standard_pack_choice" value="${pack.id}" ${checked} style="margin-right: 8px;">
                        ${labelText}
                    </label>
                `;
            });

            formHtml += `
                    <button type="button" onclick="submitPackPicker()" style="margin-top: 15px; padding: 10px 20px; background: #3b82f6; color: white; border: none; border-radius: 6px; font-size: 14px; font-weight: bold; cursor: pointer;">Continue</button>
                </div>
            `;
            
            startContainer.innerHTML = formHtml;
            return;
        }

        if (!response.ok) {
            throw new Error(result.error || result.message || "Failed to create application");
        }

        if (statusDiv) {
            statusDiv.style.color = "#16a34a";
            statusDiv.textContent = "Application created successfully! Loading wizard...";
        }

        setTimeout(() => {
            window.location.reload();
        }, 600);

    } catch (err) {
        if (statusDiv) {
            statusDiv.style.color = "#dc2626";
            statusDiv.textContent = `Failed to create application: ${err.message}`;
        }
    }
}

function submitPackPicker() {
    const selectedRadio = document.querySelector('input[name="standard_pack_choice"]:checked');
    if (!selectedRadio) {
        alert("Please select a standard pack.");
        return;
    }
    startBlankApplicationPrompt(selectedRadio.value);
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
                <div class="subsection-title">${sub.subsection_code}: ${sub.subsection_name}</div>
                <div class="subsection-meta">
                    <span>Sec ${sub.section_code}</span>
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
    const panel = document.getElementById("main-content");
    panel.innerHTML = "";

    const otherApps = allUserApplications.filter(a => a.id !== applicationId);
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
            throw new Error(result.error || result.message || "Cloning failed");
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
                    <div class="criterion-header">Item ${sc.item_number}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${sc.question_text}</div>
                    <div id="table-container-${sc.id}">Loading table...</div>
                    <div id="status-${sc.id}" class="save-indicator"></div>
                `;
                setTimeout(() => loadTableRows(applicationId, sc.id, sc.table_columns), 0);
            } else if (sc.answer_type === "exhibit") {
                subCriteriaHtml += `
                    <div class="criterion-header">Item ${sc.item_number}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${sc.question_text}</div>
                    <div id="exhibit-container-${sc.id}">Loading attachments...</div>
                    <div id="status-${sc.id}" class="save-indicator"></div>
                `;
                setTimeout(() => loadExhibits(applicationId, sc.id), 0);
            } else {
                const draftButtonHtml = sc.answer_type === "narrative" ? `
                    <button type="button" id="draft-btn-${sc.id}" onclick="draftAnswer('${sc.id}')" style="margin-top: 6px; padding: 4px 10px; background: #8b5cf6; color: white; border: none; border-radius: 4px; font-size: 12px; font-weight: bold; cursor: pointer;">Draft this answer</button>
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
                            optionsHtml += `<option value="${src.id}">Item ${src.item_number}: ${excerpt}</option>`;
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
                    <div class="criterion-header">Item ${sc.item_number}</div>
                    ${scClonedBadgeHtml}
                    <div class="question-text">${sc.question_text}</div>
                    <textarea id="response-${sc.id}" onblur="saveResponse('${sc.id}')">${sc.response.narrative_text || ""}</textarea>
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
            <div class="criterion-header">Criterion ${crit.item_number} (${crit.id})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${crit.question_text}</div>
            <div id="table-container-${crit.id}">Loading table...</div>
            <div id="status-${crit.id}" class="save-indicator"></div>
            ${subCriteriaHtml}
        `;
        setTimeout(() => loadTableRows(applicationId, crit.id, crit.table_columns), 0);
    } else if (crit.answer_type === "exhibit") {
        card.innerHTML = `
            <div class="criterion-header">Criterion ${crit.item_number} (${crit.id})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${crit.question_text}</div>
            <div id="exhibit-container-${crit.id}">Loading attachments...</div>
            <div id="status-${crit.id}" class="save-indicator"></div>
            ${subCriteriaHtml}
        `;
        setTimeout(() => loadExhibits(applicationId, crit.id), 0);
    } else {
        const topDraftButtonHtml = crit.answer_type === "narrative" ? `
            <button type="button" id="draft-btn-${crit.id}" onclick="draftAnswer('${crit.id}')" style="margin-top: 6px; padding: 4px 10px; background: #8b5cf6; color: white; border: none; border-radius: 4px; font-size: 12px; font-weight: bold; cursor: pointer;">Draft this answer</button>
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
                    optionsHtml += `<option value="${src.id}">Item ${src.item_number}: ${excerpt}</option>`;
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
            <div class="criterion-header">Criterion ${crit.item_number} (${crit.id})</div>
            ${topClonedBadgeHtml}
            <div class="question-text">${crit.question_text}</div>
            <textarea id="response-${crit.id}" onblur="saveResponse('${crit.id}')">${crit.response.narrative_text || ""}</textarea>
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
                    <button type="button" onclick="deleteExhibit('${appId}', '${criterionId}', ${f.id})" style="background: none; border: none; color: #dc2626; cursor: pointer; font-weight: bold; font-size: 12px;">Delete</button>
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
        btn.textContent = "Draft this answer";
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

async function saveResponse(criterionId) {
    if (!applicationId) return;
    const textarea = document.getElementById(`response-${criterionId}`);
    const statusDiv = document.getElementById(`status-${criterionId}`);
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
        statusDiv.textContent = `Saved at ${new Date(result.saved_at).toLocaleTimeString()}`;
        loadCompleteness();
        loadSubsections();
    } catch (err) {
        statusDiv.className = "save-indicator save-error";
        statusDiv.textContent = `Save failed — retry (${err.message})`;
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
    ["btn-institution-profile", "btn-scan-citations", "btn-scan-full-ser", "btn-team-assignments"].forEach(id => {
        const b = document.getElementById(id);
        if (b) b.disabled = !enabled;
    });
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
        html += `<div class="finding"><b>⚠ This draft cites guidance rescinded by 91 FR 79690.</b> Replace these references before submitting:<ul style="margin: 6px 0 0 18px; padding: 0;">`;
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
        setModalStatus("gp-status", `Saved at ${new Date().toLocaleTimeString()}`, "ok");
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
