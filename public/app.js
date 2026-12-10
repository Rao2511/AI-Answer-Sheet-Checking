/* Answer Sheet Grader — Vercel Web Client */
const state = {
  user: null,
  isRegisteredUser: false,
  backend: "SQLite",
  keys: { claude_saved: false, gemini_saved: false, claude_ready: false, gemini_ready: false },
  provider: "Anthropic Claude",
  apiKeysByProvider: { "Anthropic Claude": "", "Google Gemini": "" },
  models: [],
  selectedModel: "",
  sessions: [],
  activeSessionId: null,
  sessionDetail: null,
  rotations: {},
  currentPage: "upload",
  selectedStudentIdx: 0,
  charts: [],
};

const $ = (id) => document.getElementById(id);

function esc(s) {
  return String(s ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;");
}

function toast(msg, kind = "ok") {
  const el = $("global-toast");
  el.textContent = msg;
  el.className = `toast alert-${kind}`;
  el.classList.remove("hidden");
  clearTimeout(el._timer);
  el._timer = setTimeout(() => el.classList.add("hidden"), 4200);
}

async function api(path, opts = {}) {
  const res = await fetch(path, { credentials: "same-origin", ...opts });
  const ct = res.headers.get("content-type") || "";
  if (ct.includes("application/json")) {
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || data.message || `HTTP ${res.status}`);
    return data;
  }
  if (!res.ok) throw new Error(await res.text() || `HTTP ${res.status}`);
  return res;
}

function letterGrade(pct) {
  if (pct >= 90) return "A+";
  if (pct >= 80) return "A";
  if (pct >= 70) return "B";
  if (pct >= 60) return "C";
  if (pct >= 50) return "D";
  return "F";
}

function questionNeedsReview(q) {
  if (q.manually_reviewed) return false;
  return (q.review_reasons && q.review_reasons.length > 0) || (q.confidence_score ?? 1) < 0.85;
}

function renderMath(rootEl) {
  try {
    if (rootEl && typeof window !== "undefined" && typeof window.renderMathInElement === "function") {
      window.renderMathInElement(rootEl, {
        delimiters: [
          { left: "$$", right: "$$", display: true },
          { left: "$", right: "$", display: false },
          { left: "\\(", right: "\\)", display: false },
          { left: "\\[", right: "\\]", display: true },
        ],
        throwOnError: false,
      });
    }
  } catch (_) {}
}

function questionCropHtml(sid, studentIdx, q) {
  if (!q || !Array.isArray(q.box_2d) || q.box_2d.length < 4) return "";
  if (q.box_2d.every((v) => Number(v) === 0)) return "";
  const url = `/api/sessions/${sid}/students/${studentIdx}/question-crop/${encodeURIComponent(q.question_number)}`;
  return `
    <div class="crop-box">
      <div class="tiny muted">✂️ Extracted Question Region (Page ${q.page_number || 1})</div>
      <img class="crop-thumb" src="${url}" alt="Question ${esc(q.question_number)} handwritten region" loading="lazy" onerror="this.closest('.crop-box').style.display='none'" />
    </div>`;
}

function renderCriteriaHtml(q) {
  const crits = q.criterion_results || [];
  if (!crits.length) return "";
  return `
    <div class="crit-list">
      ${crits.map((c) => {
        const cls = c.verdict === "met" ? "crit-met" : c.verdict === "partially_met" ? "crit-partial" : "crit-not";
        const lbl = c.verdict === "met" ? "✅ Met" : c.verdict === "partially_met" ? "🟡 Partial" : "❌ Not Met";
        return `
          <div class="crit-row">
            <div>
              <strong>${esc(c.step_description)}</strong>
              ${c.evidence ? `<div class="tiny muted">Evidence: "${esc(c.evidence)}"</div>` : ""}
            </div>
            <span class="crit-verdict ${cls}">${lbl} (${c.marks_awarded}/${c.allocated_marks})</span>
          </div>`;
      }).join("")}
    </div>`;
}

function renderDeductionsHtml(q) {
  const deds = q.deduction_reasons || [];
  if (!deds.length) return "";
  return `<div class="tiny" style="color:#991b1b; margin-top:6px;"><strong>Error Notes:</strong> ${deds.map(esc).join(" &bull; ")}</div>`;
}

// ─── Auth Bootstrapping ──────────────────────────────────────────────────────

async function bootstrap() {
  try {
    const info = await api("/api/auth/me");
    state.backend = info.backend || "SQLite";
    state.keys = info.keys || state.keys;
    $("sb-db-backend").textContent = state.backend;

    if (!info.authenticated) {
      $("app-shell").classList.add("hidden");
      $("auth-gate").classList.remove("hidden");
      if (info.needs_setup) {
        $("setup-form").classList.remove("hidden");
        if ($("auth-tabs")) $("auth-tabs").classList.add("hidden");
        $("login-form").classList.add("hidden");
        if ($("register-form")) $("register-form").classList.add("hidden");
      } else {
        $("setup-form").classList.add("hidden");
        const canSignup = info.allow_self_signup !== false;
        if ($("auth-tabs")) $("auth-tabs").classList.toggle("hidden", !canSignup);
        if ($("reg-invite-wrap")) $("reg-invite-wrap").classList.toggle("hidden", !info.requires_invite_code);
        switchAuthTab("login");
        $("login-user-hint").textContent = info.app_password_enabled && !info.has_users ? "(optional for shared password)" : "";
      }
      return;
    }

    state.user = info.user;
    state.isRegisteredUser = Boolean(info.is_registered_user);
    $("auth-gate").classList.add("hidden");
    $("app-shell").classList.remove("hidden");
    $("sb-user-name").textContent = state.user.full_name || state.user.username;
    $("sb-user-role").textContent = state.user.role || "faculty";

    // Profile nav button is visible to all users (Admin Profile for admin, My Profile for faculty)
    const adminBtn = document.querySelector('.nav-btn[data-page="admin"]');
    if (adminBtn) {
      adminBtn.classList.remove("hidden");
      const labelSpan = adminBtn.querySelector("span");
      if (labelSpan) {
        labelSpan.textContent = state.user.role === "admin" ? "👑 Admin Profile" : "👤 My Profile";
      }
    }
    const openPwBtn = $("btn-open-pw");
    if (openPwBtn) openPwBtn.classList.toggle("hidden", !state.isRegisteredUser);

    updateKeyStatusCaption();
    await loadSessions();
    await refreshModels();
    renderPage();
  } catch (err) {
    $("app-shell").classList.add("hidden");
    $("auth-gate").classList.remove("hidden");
    $("login-form").classList.remove("hidden");
    $("auth-alert").textContent = `Backend error: ${err.message}`;
    $("auth-alert").className = "alert alert-error";
  }
}

function updateKeyStatusCaption() {
  const isCustom = state.provider === "Custom Model";
  const isClaude = state.provider === "Anthropic Claude";
  const lbl = $("api-key-label");
  const inp = $("api-key-input");
  const el = $("key-status-caption");
  if (isCustom) {
    if (lbl) lbl.textContent = "🟣 CUSTOM ENDPOINT TOKEN (OPT.)";
    if (inp) inp.placeholder = "Bearer token (optional)";
    if (el) {
      el.textContent = state.keys.custom_ready
        ? "✓ Custom endpoint configured in Model Training"
        : "Set URL & Model in 🧠 Model Training tab";
    }
    return;
  }
  const saved = isClaude ? state.keys.claude_saved : state.keys.gemini_saved;
  const ready = isClaude ? state.keys.claude_ready : state.keys.gemini_ready;
  if (lbl) lbl.textContent = isClaude ? "🔴 CLAUDE API KEY" : "🟢 GEMINI API KEY";
  if (inp) inp.placeholder = isClaude ? "sk-ant-..." : "AIzaSy...";
  if (el) {
    if (saved) el.textContent = `✓ ${isClaude ? "Claude" : "Gemini"} key saved`;
    else if (ready) el.textContent = `✓ Key configured on server`;
    else el.textContent = "Enter or save an API key above";
  }
}

async function refreshModels() {
  try {
    const data = await api("/api/ai/models", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: state.provider, api_key: state.apiKeysByProvider[state.provider] || "" }),
    });
    state.models = data.models || [];
    const sel = $("model-select");
    if (sel) {
      sel.innerHTML = state.models.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
      if (state.models.length && !state.models.includes(state.selectedModel)) {
        state.selectedModel = state.models[0];
      }
      sel.value = state.selectedModel;
    }
  } catch (_) {}
}

async function loadSessions(preferredId = null) {
  const data = await api("/api/sessions");
  state.sessions = data.sessions || [];
  if (!state.sessions.length) {
    const created = await api("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exam_title: "New Examination" }),
    });
    state.activeSessionId = created.session_id;
    await loadSessions(state.activeSessionId);
    return;
  }

  const target = preferredId && state.sessions.some((s) => s.session_id === preferredId)
    ? preferredId
    : state.activeSessionId && state.sessions.some((s) => s.session_id === state.activeSessionId)
      ? state.activeSessionId
      : state.sessions[0].session_id;
  state.activeSessionId = target;

  const sel = $("db-session-select");
  if (sel) {
    sel.innerHTML = state.sessions
      .map((s) => `<option value="${esc(s.session_id)}">${esc(s.exam_title || "Exam")} (${esc(s.session_id)})</option>`)
      .join("");
    sel.value = state.activeSessionId;
  }
  const sbSid = $("sb-session-id");
  if (sbSid) sbSid.textContent = state.activeSessionId;

  await loadSessionDetail();
}

async function loadSessionDetail() {
  if (!state.activeSessionId) return;
  state.sessionDetail = await api(`/api/sessions/${state.activeSessionId}`);
  const gs = state.sessionDetail.grading_session;
  let reviewCount = 0;
  if (gs && gs.student_results) {
    for (const s of gs.student_results) {
      reviewCount += (s.results || []).filter(questionNeedsReview).length;
    }
  }
  const badge = $("nav-review-badge");
  if (badge) {
    if (reviewCount > 0) {
      badge.textContent = String(reviewCount);
      badge.classList.remove("hidden");
    } else {
      badge.classList.add("hidden");
    }
  }
}

// ─── Event Listeners (Auth & Sidebar) ────────────────────────────────────────

$("setup-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/auth/setup-admin", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        full_name: $("setup-name").value,
        username: $("setup-user").value,
        email: $("setup-email").value,
        password: $("setup-pass").value,
      }),
    });
    $("auth-alert").classList.add("hidden");
    await bootstrap();
  } catch (err) {
    $("auth-alert").textContent = err.message;
    $("auth-alert").className = "alert alert-error";
  }
});

$("login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        username: $("login-user").value,
        password: $("login-pass").value,
      }),
    });
    $("auth-alert").classList.add("hidden");
    await bootstrap();
  } catch (err) {
    $("auth-alert").textContent = err.message;
    $("auth-alert").className = "alert alert-error";
  }
});

function switchAuthTab(mode) {
  const isReg = mode === "register";
  if ($("login-form")) $("login-form").classList.toggle("hidden", isReg);
  if ($("register-form")) $("register-form").classList.toggle("hidden", !isReg);
  if ($("tab-login")) $("tab-login").style.border = isReg ? "1px solid var(--border)" : "1.5px solid var(--red)";
  if ($("tab-register")) $("tab-register").style.border = isReg ? "1.5px solid var(--red)" : "1px solid var(--border)";
  if ($("auth-alert")) $("auth-alert").classList.add("hidden");
}

if ($("tab-login")) $("tab-login").addEventListener("click", () => switchAuthTab("login"));
if ($("tab-register")) $("tab-register").addEventListener("click", () => switchAuthTab("register"));

if ($("register-form")) {
  $("register-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const p1 = $("reg-pass").value;
    const p2 = $("reg-pass2").value;
    if (p1 !== p2) {
      $("auth-alert").textContent = "Password and confirmation do not match.";
      $("auth-alert").className = "alert alert-error";
      return;
    }
    try {
      await api("/api/auth/register", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          full_name: $("reg-name").value,
          username: $("reg-user").value,
          email: $("reg-email").value,
          password: p1,
          invite_code: $("reg-invite") ? $("reg-invite").value : "",
        }),
      });
      $("auth-alert").classList.add("hidden");
      $("register-form").reset();
      await bootstrap();
    } catch (err) {
      $("auth-alert").textContent = err.message;
      $("auth-alert").className = "alert alert-error";
    }
  });
}

$("btn-logout").addEventListener("click", async () => {
  await api("/api/auth/logout", { method: "POST" });
  location.reload();
});

async function submitChangePassword(currentPassword, newPassword, confirmPassword) {
  if (!currentPassword) throw new Error("Please enter your current password.");
  if (!newPassword || newPassword.length < 6) {
    throw new Error("New password must be at least 6 characters long.");
  }
  if (newPassword !== confirmPassword) {
    throw new Error("New password and confirmation do not match.");
  }
  return api("/api/auth/change-password", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
}

function openPwModal() {
  const modal = $("pw-modal");
  if (!modal) return;
  if ($("pw-modal-user")) $("pw-modal-user").textContent = state.user?.username || "";
  if ($("pw-modal-alert")) $("pw-modal-alert").className = "alert hidden";
  if ($("pw-modal-form")) $("pw-modal-form").reset();
  modal.classList.remove("hidden");
  if ($("pw-modal-curr")) $("pw-modal-curr").focus();
}

function closePwModal() {
  const modal = $("pw-modal");
  if (modal) modal.classList.add("hidden");
}

if ($("btn-open-pw")) $("btn-open-pw").addEventListener("click", openPwModal);
if ($("pw-modal-close")) $("pw-modal-close").addEventListener("click", closePwModal);
if ($("pw-modal-cancel")) $("pw-modal-cancel").addEventListener("click", closePwModal);
if ($("pw-modal")) {
  $("pw-modal").addEventListener("click", (e) => {
    if (e.target === $("pw-modal")) closePwModal();
  });
}
if ($("pw-modal-form")) {
  $("pw-modal-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const alertEl = $("pw-modal-alert");
    const submitBtn = $("pw-modal-submit");
    if (submitBtn) submitBtn.disabled = true;
    try {
      await submitChangePassword(
        $("pw-modal-curr").value,
        $("pw-modal-new").value,
        $("pw-modal-conf").value
      );
      closePwModal();
      toast("Password updated successfully!");
    } catch (err) {
      if (alertEl) {
        alertEl.textContent = err.message;
        alertEl.className = "alert alert-error";
      } else {
        toast(err.message, "error");
      }
    } finally {
      if (submitBtn) submitBtn.disabled = false;
    }
  });
}

const _provRadios = $("provider-radios");
if (_provRadios) {
  _provRadios.addEventListener("change", async (e) => {
    if (e.target && e.target.name === "ai_provider") {
      state.provider = e.target.value;
      $("api-key-input").value = state.apiKeysByProvider[state.provider] || "";
      updateKeyStatusCaption();
      await refreshModels();
    }
  });
}

const _toggleKeyBtn = $("btn-toggle-key");
if (_toggleKeyBtn) {
  _toggleKeyBtn.addEventListener("click", () => {
    const inp = $("api-key-input");
    if (inp) inp.type = inp.type === "password" ? "text" : "password";
  });
}

$("api-key-input").addEventListener("input", (e) => {
  state.apiKeysByProvider[state.provider] = e.target.value;
});

$("model-select").addEventListener("change", (e) => {
  state.selectedModel = e.target.value;
});

$("btn-save-key").addEventListener("click", async () => {
  const key = $("api-key-input").value.trim();
  if (!key) return toast("Enter an API key first.", "warn");
  try {
    await api("/api/settings/api-key", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ provider: state.provider, api_key: key }),
    });
    if (state.provider === "Anthropic Claude") {
      state.keys.claude_saved = true;
      state.keys.claude_ready = true;
    } else {
      state.keys.gemini_saved = true;
      state.keys.gemini_ready = true;
    }
    updateKeyStatusCaption();
    await refreshModels();
    toast("API key saved to database!");
  } catch (err) {
    toast(err.message, "error");
  }
});

$("btn-clear-key").addEventListener("click", async () => {
  const slug = state.provider === "Anthropic Claude" ? "claude" : "gemini";
  await api(`/api/settings/api-key/${slug}`, { method: "DELETE" });
  state.apiKeysByProvider[state.provider] = "";
  $("api-key-input").value = "";
  if (slug === "claude") state.keys.claude_saved = false;
  else state.keys.gemini_saved = false;
  updateKeyStatusCaption();
  toast("Saved API key cleared.");
});

$("btn-test-ai").addEventListener("click", async () => {
  const el = $("ai-test-msg");
  el.textContent = "Testing connection...";
  try {
    const res = await api("/api/ai/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        provider: state.provider,
        api_key: state.apiKeysByProvider[state.provider] || "",
        model_name: state.selectedModel,
      }),
    });
    el.textContent = res.ok ? `✅ ${res.message}` : `❌ ${res.message}`;
    if (res.ok && res.models && res.models.length) {
      state.models = res.models;
      $("model-select").innerHTML = res.models.map((m) => `<option value="${esc(m)}">${esc(m)}</option>`).join("");
    }
  } catch (err) {
    el.textContent = `❌ ${err.message}`;
  }
});

$("sidebar-nav").addEventListener("click", (e) => {
  const btn = e.target.closest(".nav-btn");
  if (!btn) return;
  state.currentPage = btn.dataset.page;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b === btn));
  renderPage();
});

function navigateTo(page) {
  state.currentPage = page;
  document.querySelectorAll(".nav-btn").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  renderPage();
}

// ─── Page Router ─────────────────────────────────────────────────────────────

function renderPage() {
  state.charts.forEach((c) => c.destroy());
  state.charts = [];
  const container = $("page-container");
  if (container) {
    container.classList.remove("page-fade");
    void container.offsetWidth;
    container.classList.add("page-fade");
  }
  const p = state.currentPage;
  if (p === "upload") return renderUploadPage();
  if (p === "rubric") return renderRubricPage();
  if (p === "grade") return renderGradePage();
  if (p === "review") return renderReviewPage();
  if (p === "reports") return renderReportsPage();
  if (p === "analytics") return renderAnalyticsPage();
  if (p === "downloads") return renderDownloadsPage();
  if (p === "accuracy") return renderAccuracyPage();
  if (p === "training") return renderTrainingPage();
  if (p === "admin") return renderAdminPage();
}

// ─── 1. Upload Page ──────────────────────────────────────────────────────────

function renderUploadPage() {
  const d = state.sessionDetail || {};
  const sheets = d.answer_sheets || [];
  const qp = d.question_paper_file;
  const rub = d.rubric_file;
  const parsed = d.parsed_rubric;
  const savedCount = state.sessions.length;

  $("page-container").innerHTML = `
    <div class="page-header">
      <h1>📤 Upload Examination Documents</h1>
      <div class="muted">Upload scanned student answer sheets (.pdf), official question paper (.pdf / .docx), and examination grading rubric scheme (.docx / .pdf).</div>
    </div>

    <details class="db-expander">
      <summary>🗄️ Database Records &amp; Past Exams (${savedCount} saved)</summary>
      <div class="db-expander-body">
        <div class="btn-row">
          <div style="flex:1; min-width:240px;">
            <select id="db-session-select">
              ${state.sessions.map((s) => `<option value="${esc(s.session_id)}" ${s.session_id === state.activeSessionId ? "selected" : ""}>${esc(s.exam_title || "Exam")} (${esc(s.session_id)})</option>`).join("")}
            </select>
          </div>
          <button id="db-new-session" class="btn btn-sm">+ New Exam</button>
          <button id="db-del-session" class="btn btn-sm">🗑️ Delete Exam</button>
        </div>
      </div>
    </details>

    <div class="grid-3">
      <!-- Column 1: Answer Sheets -->
      <div>
        <div class="glass-top-card">
          <h3>📄 Answer Sheets</h3>
          <p>Upload PDFs or phone photos (.pdf, .jpg, .png)</p>
        </div>
        <div class="dropzone" id="dz-sheets">
          <div class="dropzone-title">Drag and drop student sheets or photos here</div>
          <div class="dropzone-bar">
            <button type="button" class="btn btn-sm" id="btn-pick-sheets">⬆️ Upload</button>
            <span class="dropzone-meta">PDF, JPG, PNG &bull; Auto-deskew</span>
          </div>
          <input id="up-sheets" type="file" accept=".pdf,.jpg,.jpeg,.png,.webp" multiple class="hidden" />
        </div>
        <div id="up-sheets-progress" class="tiny muted"></div>
        <div id="sheet-list" style="margin-top:8px;">
          ${sheets.map((f) => `
            <div class="file-item">
              <div><strong>${esc(f.name)}</strong> <span class="muted">(${(f.size/1024).toFixed(1)} KB)</span></div>
              <div class="btn-row">
                <select class="btn-sm rot-sel" data-name="${esc(f.name)}" style="width:72px">
                  <option value="0">0°</option><option value="90">90°</option>
                  <option value="180">180°</option><option value="270">270°</option>
                </select>
                <button class="btn btn-sm btn-ocr" data-name="${esc(f.name)}">🔍 OCR</button>
                <button class="btn btn-sm btn-del-file" data-type="answer_sheet" data-name="${esc(f.name)}">🗑️</button>
              </div>
            </div>
          `).join("")}
        </div>
        <div id="ocr-preview-box" class="alert hidden" style="margin-top:10px; white-space:pre-wrap;"></div>
      </div>

      <!-- Column 2: Question Paper -->
      <div>
        <div class="glass-top-card">
          <h3>📑 Question Paper</h3>
          <p>Upload exam paper (.pdf or .docx)</p>
        </div>
        <div class="dropzone" id="dz-qp">
          <div class="dropzone-title">Drag and drop question paper here</div>
          <div class="dropzone-bar">
            <button type="button" class="btn btn-sm" id="btn-pick-qp">⬆️ Upload</button>
            <span class="dropzone-meta">PDF, DOCX</span>
          </div>
          <input id="up-qp" type="file" accept=".pdf,.docx" class="hidden" />
        </div>
        ${qp ? `<div class="file-item"><span>✅ ${esc(qp.name)} (${(qp.size/1024).toFixed(1)} KB)</span>
          <button class="btn btn-sm btn-del-file" data-type="question_paper" data-name="${esc(qp.name)}">🗑️</button></div>` : `
          <div class="eval-tip">
            💡 <strong>Evaluation Tip:</strong> Uploading the Question Paper gives the AI the exact questions, options, and sub-parts to evaluate student answers with highest accuracy.
          </div>
        `}
      </div>

      <!-- Column 3: Rubric Document -->
      <div>
        <div class="glass-top-card">
          <h3>📋 Rubric Document</h3>
          <p>Upload marking scheme (.docx or .pdf)</p>
        </div>
        <div class="dropzone" id="dz-rubric">
          <div class="dropzone-title">Drag and drop rubric here</div>
          <div class="dropzone-bar">
            <button type="button" class="btn btn-sm" id="btn-pick-rubric">⬆️ Upload</button>
            <span class="dropzone-meta">DOCX, PDF</span>
          </div>
          <input id="up-rubric" type="file" accept=".pdf,.docx" class="hidden" />
        </div>
        ${rub ? `<div class="file-item"><span>✅ ${esc(rub.name)} (${(rub.size/1024).toFixed(1)} KB)</span>
          <button class="btn btn-sm btn-del-file" data-type="rubric" data-name="${esc(rub.name)}">🗑️</button></div>` : ""}
        ${parsed ? `<div class="alert alert-ok" style="margin-top:10px;">Active: <strong>${esc(parsed.exam_title)}</strong> — ${parsed.questions.length} Qs (${parsed.total_marks} marks)</div>` : ""}
      </div>
    </div>

    <div style="margin-top:22px;">
      <button id="btn-parse-rubric" class="btn btn-primary" style="min-width:290px;">⚙️ Parse Rubric &amp; Question Paper</button>
      <div id="parse-status" class="tiny muted" style="margin-top:8px;"></div>
    </div>
  `;

  $("db-session-select").addEventListener("change", async (e) => {
    state.activeSessionId = e.target.value;
    if ($("sb-session-id")) $("sb-session-id").textContent = state.activeSessionId;
    state.selectedStudentIdx = 0;
    await loadSessionDetail();
    renderUploadPage();
  });

  $("db-new-session").addEventListener("click", async () => {
    const title = prompt("Exam Title:", "Midterm Examination") || "New Examination";
    const res = await api("/api/sessions", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ exam_title: title }),
    });
    await loadSessions(res.session_id);
    renderUploadPage();
  });

  $("db-del-session").addEventListener("click", async () => {
    if (!state.activeSessionId || !confirm("Delete this exam session and all its files/reports?")) return;
    await api(`/api/sessions/${state.activeSessionId}`, { method: "DELETE" });
    state.activeSessionId = null;
    await loadSessions();
    renderUploadPage();
  });

  async function uploadSingleFile(file, fileType) {
    const fd = new FormData();
    fd.append("file_type", fileType);
    fd.append("file", file);
    return api(`/api/sessions/${state.activeSessionId}/files`, { method: "POST", body: fd });
  }

  async function handleFiles(files, fileType) {
    if (!files || !files.length) return;
    if (fileType === "answer_sheet") {
      for (let i = 0; i < files.length; i++) {
        $("up-sheets-progress").textContent = `Uploading ${i + 1}/${files.length}: ${files[i].name}...`;
        try { await uploadSingleFile(files[i], "answer_sheet"); } catch (err) { toast(err.message, "error"); }
      }
      await loadSessionDetail();
      renderUploadPage();
      toast(`Uploaded ${files.length} answer sheet(s).`);
    } else {
      try {
        await uploadSingleFile(files[0], fileType);
        await loadSessionDetail();
        renderUploadPage();
        toast(`${fileType === "question_paper" ? "Question paper" : "Rubric"} uploaded.`);
      } catch (err) { toast(err.message, "error"); }
    }
  }

  function wireDropzone(dzId, btnId, inputId, fileType) {
    const dz = $(dzId);
    const btn = $(btnId);
    const inp = $(inputId);
    if (btn && inp) btn.addEventListener("click", () => inp.click());
    if (inp) inp.addEventListener("change", (e) => handleFiles(Array.from(e.target.files || []), fileType));
    if (dz) {
      dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("drag-over"); });
      dz.addEventListener("dragleave", () => dz.classList.remove("drag-over"));
      dz.addEventListener("drop", (e) => {
        e.preventDefault();
        dz.classList.remove("drag-over");
        handleFiles(Array.from(e.dataTransfer?.files || []), fileType);
      });
    }
  }

  wireDropzone("dz-sheets", "btn-pick-sheets", "up-sheets", "answer_sheet");
  wireDropzone("dz-qp", "btn-pick-qp", "up-qp", "question_paper");
  wireDropzone("dz-rubric", "btn-pick-rubric", "up-rubric", "rubric");

  document.querySelectorAll(".rot-sel").forEach((s) => {
    s.value = String(state.rotations[s.dataset.name] || 0);
    s.addEventListener("change", () => { state.rotations[s.dataset.name] = Number(s.value); });
  });

  document.querySelectorAll(".btn-del-file").forEach((b) => {
    b.addEventListener("click", async () => {
      await api(`/api/sessions/${state.activeSessionId}/files/${b.dataset.type}/${encodeURIComponent(b.dataset.name)}`, { method: "DELETE" });
      await loadSessionDetail();
      renderUploadPage();
      toast(`Deleted ${b.dataset.name}.`);
    });
  });

  document.querySelectorAll(".btn-ocr").forEach((b) => {
    b.addEventListener("click", async () => {
      const box = $("ocr-preview-box");
      box.className = "alert";
      box.textContent = "Running handwriting OCR preview...";
      try {
        const res = await api(`/api/sessions/${state.activeSessionId}/files/preview-ocr`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: b.dataset.name,
            provider: state.provider,
            api_key: state.apiKeysByProvider[state.provider] || "",
            model_name: state.selectedModel,
            rotation_offset: state.rotations[b.dataset.name] || 0,
          }),
        });
        box.textContent = `${res.filename} (${res.page_count} page(s)):\n\n${res.transcript}`;
        renderMath(box);
      } catch (err) {
        box.className = "alert alert-error";
        box.textContent = err.message;
      }
    });
  });

  $("btn-parse-rubric").addEventListener("click", async () => {
    const btn = $("btn-parse-rubric");
    btn.disabled = true;
    $("parse-status").textContent = "🔍 Parsing documents with AI... (please wait)";
    try {
      await api(`/api/sessions/${state.activeSessionId}/parse-rubric`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          provider: state.provider,
          api_key: state.apiKeysByProvider[state.provider] || "",
          model_name: state.selectedModel,
        }),
      });
      await loadSessions(state.activeSessionId);
      toast("Rubric parsed & saved!");
      navigateTo("rubric");
    } catch (err) {
      $("parse-status").textContent = "";
      toast(err.message, "error");
    } finally {
      btn.disabled = false;
    }
  });
}

// ─── 2. Rubric Review Page ───────────────────────────────────────────────────

function renderRubricPage() {
  const r = state.sessionDetail?.parsed_rubric;
  if (!r) {
    $("page-container").innerHTML = `<div class="page-header"><h1>📋 Rubric Review & Editor</h1></div>
      <div class="alert alert-warn">No rubric parsed yet. Go to Upload Documents first.</div>`;
    return;
  }

  const clone = JSON.parse(JSON.stringify(r));
  const paint = () => {
    const qSum = clone.questions.reduce((a, q) => a + Number(q.max_marks || 0), 0);
    $("page-container").innerHTML = `
      <div class="page-header"><h1>📋 Rubric Review & Editor</h1></div>
      <div class="card">
        <div class="grid-3">
          <div><label>Exam Title</label><input id="ed-title" value="${esc(clone.exam_title)}" /></div>
          <div><label>Subject</label><input id="ed-subject" value="${esc(clone.subject || "")}" /></div>
          <div><label>Official Total Marks (sum: ${qSum.toFixed(1)})</label><input id="ed-total" type="number" step="0.5" value="${clone.total_marks || qSum}" /></div>
        </div>
        <label>General Grading Instructions</label>
        <textarea id="ed-instr" rows="2">${esc(clone.instructions || "")}</textarea>
      </div>

      ${clone.questions.map((q, qi) => `
        <div class="card">
          <div class="grid-3">
            <div><label>Q. Number</label><input data-qi="${qi}" class="q-num" value="${esc(q.question_number)}" /></div>
            <div><label>Type</label>
              <select data-qi="${qi}" class="q-type">
                ${["mcq", "subjective", "numerical", "mathematical"].map((t) => `<option value="${t}" ${q.question_type === t ? "selected" : ""}>${t}</option>`).join("")}
              </select>
            </div>
            <div><label>Max Marks</label><input data-qi="${qi}" class="q-marks" type="number" step="0.5" value="${q.max_marks}" /></div>
          </div>
          <label>Question Text</label>
          <textarea data-qi="${qi}" class="q-text" rows="2">${esc(q.question_text || "")}</textarea>
          <label>Model Answer</label>
          <textarea data-qi="${qi}" class="q-ans" rows="2">${esc(q.model_answer || "")}</textarea>
          <label>Grading Criteria</label>
          ${(q.criteria || []).map((c, ci) => `
            <div class="grid-2" style="margin-bottom:6px;">
              <input data-qi="${qi}" data-ci="${ci}" class="c-desc" value="${esc(c.step_description)}" placeholder="Step description" />
              <input data-qi="${qi}" data-ci="${ci}" class="c-marks" type="number" step="0.5" value="${c.allocated_marks}" />
            </div>
          `).join("")}
        </div>
      `).join("")}

      <div class="card">
        <h3>🎯 Optional Choice Rules (Best N of M)</h3>
        ${(clone.choice_rules || []).map((cr, ri) => `
          <div class="grid-3" style="margin-bottom:8px;">
            <div><label>Section Name</label><input data-ri="${ri}" class="cr-name" value="${esc(cr.group_name)}" /></div>
            <div><label>Question Numbers (comma separated)</label><input data-ri="${ri}" class="cr-qs" value="${esc((cr.question_numbers || []).join(","))}" /></div>
            <div><label>Count Best N</label><input data-ri="${ri}" class="cr-n" type="number" min="1" value="${cr.required_count || 1}" /></div>
          </div>
        `).join("") || `<p class="muted">No optional section rules defined.</p>`}
        <button id="btn-add-cr" class="btn btn-sm">+ Add Choice Group</button>
      </div>

      <button id="btn-save-rubric" class="btn btn-primary">💾 Save Changes</button>
    `;

    $("ed-title").oninput = (e) => (clone.exam_title = e.target.value);
    $("ed-subject").oninput = (e) => (clone.subject = e.target.value || null);
    $("ed-total").oninput = (e) => (clone.total_marks = Number(e.target.value));
    $("ed-instr").oninput = (e) => (clone.instructions = e.target.value || null);
    document.querySelectorAll(".q-num").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].question_number = el.value)));
    document.querySelectorAll(".q-type").forEach((el) => (el.onchange = () => (clone.questions[el.dataset.qi].question_type = el.value)));
    document.querySelectorAll(".q-marks").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].max_marks = Number(el.value))));
    document.querySelectorAll(".q-text").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].question_text = el.value || null)));
    document.querySelectorAll(".q-ans").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].model_answer = el.value)));
    document.querySelectorAll(".c-desc").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].criteria[el.dataset.ci].step_description = el.value)));
    document.querySelectorAll(".c-marks").forEach((el) => (el.oninput = () => (clone.questions[el.dataset.qi].criteria[el.dataset.ci].allocated_marks = Number(el.value))));
    document.querySelectorAll(".cr-name").forEach((el) => (el.oninput = () => (clone.choice_rules[el.dataset.ri].group_name = el.value)));
    document.querySelectorAll(".cr-qs").forEach((el) => (el.oninput = () => (clone.choice_rules[el.dataset.ri].question_numbers = el.value.split(",").map((x) => x.trim()).filter(Boolean))));
    document.querySelectorAll(".cr-n").forEach((el) => (el.oninput = () => (clone.choice_rules[el.dataset.ri].required_count = Number(el.value))));

    $("btn-add-cr").onclick = () => {
      clone.choice_rules = clone.choice_rules || [];
      clone.choice_rules.push({ group_name: `Optional Group ${clone.choice_rules.length + 1}`, question_numbers: [], required_count: 1 });
      paint();
    };
    $("btn-save-rubric").onclick = async () => {
      clone.choice_rules = (clone.choice_rules || []).filter((c) => (c.question_numbers || []).length > 0);
      try {
        await api(`/api/sessions/${state.activeSessionId}/rubric`, {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(clone),
        });
        await loadSessions(state.activeSessionId);
        toast("Rubric updated and saved!");
      } catch (err) { toast(err.message, "error"); }
    };
  };
  paint();
}

// ─── 3. Auto-Grade Page ──────────────────────────────────────────────────────

function renderGradePage() {
  const d = state.sessionDetail || {};
  const sheets = d.answer_sheets || [];
  const rub = d.parsed_rubric;
  const gs = d.grading_session;
  const students = gs?.student_results || [];

  if (!sheets.length || !rub) {
    $("page-container").innerHTML = `<div class="page-header"><h1>⚡ Execute Auto-Grading</h1></div>
      <div class="alert alert-warn">Upload answer sheets and parse a rubric first on Upload Documents.</div>`;
    return;
  }

  const avg = students.length
    ? (students.reduce((a, s) => a + Number(s.percentage || 0), 0) / students.length).toFixed(1)
    : "0.0";

  $("page-container").innerHTML = `
    <div class="page-header"><h1>⚡ Execute Auto-Grading</h1></div>
    <div class="grid-4" style="margin-bottom:14px;">
      <div class="metric-card"><div class="metric-label">Answer Sheets</div><div class="metric-val">${sheets.length}</div></div>
      <div class="metric-card"><div class="metric-label">Questions</div><div class="metric-val">${rub.questions.length}</div></div>
      <div class="metric-card"><div class="metric-label">Total Marks</div><div class="metric-val">${rub.total_marks}</div></div>
      <div class="metric-card"><div class="metric-label">AI Model</div><div class="metric-val" style="font-size:0.95rem;">${esc(state.selectedModel || "Default")}</div></div>
    </div>

    ${(d.rubric_warnings || []).map((w) => `<div class="alert alert-warn">${esc(w)}</div>`).join("")}

    <div class="card">
      <div class="btn-row" style="align-items:flex-end; justify-content:space-between;">
        <div style="flex:1; min-width:180px;">
          <label>Official Exam Total Marks (Scored Out Of)</label>
          <input id="grade-total-input" type="number" step="0.5" value="${rub.total_marks}" />
        </div>
        <div style="flex:1; min-width:210px;">
          <label>Grading Passes (Consistency Audit)</label>
          <select id="grade-passes-sel">
            <option value="1">1-Pass (Fast Standard)</option>
            <option value="2">2-Pass Audit (Flags Divergent Scores)</option>
          </select>
        </div>
        <div class="btn-row">
          <button id="btn-recalc-total" class="btn">🔄 Recalculate Total</button>
          <button id="btn-start-grade" class="btn btn-primary">🚀 Start Auto-Grading (${sheets.length} sheets)</button>
        </div>
      </div>
      <div id="grade-progress-wrap" class="hidden">
        <div class="progress-wrap"><div id="grade-progress-fill" class="progress-fill"></div></div>
        <div id="grade-progress-text" class="tiny muted"></div>
      </div>
    </div>

    ${students.length ? `
      <div class="card">
        <div class="btn-row" style="justify-content:space-between; align-items:center; margin-bottom:12px;">
          <div><strong>🎉 Graded ${students.length} Student(s)</strong> • Class Avg: <strong>${avg}%</strong></div>
          <div class="btn-row">
            <a href="/api/sessions/${state.activeSessionId}/download/zip" class="btn btn-sm">📦 Download ZIP Bundle</a>
            <button id="btn-del-all-students" class="btn btn-sm">🗑️ Delete All Student Reports</button>
          </div>
        </div>
        ${students.map((s, idx) => `
          <div class="file-item">
            <div>
              <strong>👤 ${esc(s.student_name_or_id)}</strong>
              <span style="color:var(--red); font-weight:700; margin-left:10px;">
                ${Number(s.total_marks_awarded).toFixed(1)} / ${Number(s.total_max_marks).toFixed(1)} (${Number(s.percentage || 0).toFixed(1)}%)
              </span>
              ${(s.results || []).some(questionNeedsReview) ? `<span class="badge">Needs Review</span>` : ""}
            </div>
            <div class="btn-row">
              <a href="/api/sessions/${state.activeSessionId}/download/report-card/${idx}" class="btn btn-sm">📑 Report Card</a>
              <a href="/api/sessions/${state.activeSessionId}/download/annotated/${idx}" class="btn btn-sm">📝 Graded Sheet</a>
              <button class="btn btn-sm btn-regrade" data-file="${esc(s.source_filename || (s.student_name_or_id + '.pdf'))}" data-name="${esc(s.student_name_or_id)}">🔄 Re-Grade</button>
              <button class="btn btn-sm btn-del-student" data-name="${esc(s.student_name_or_id)}" data-file="${esc(s.source_filename || '')}">🗑️ Delete Report</button>
            </div>
          </div>
        `).join("")}
      </div>
    ` : ""}
  `;

  $("btn-recalc-total").onclick = async () => {
    const t = Number($("grade-total-input").value);
    await api(`/api/sessions/${state.activeSessionId}/recalculate-total`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ total_marks: t }),
    });
    await loadSessionDetail();
    renderGradePage();
    toast(`Recalculated out of ${t} marks.`);
  };

  $("btn-start-grade").onclick = async () => {
    const btn = $("btn-start-grade");
    btn.disabled = true;
    $("grade-progress-wrap").classList.remove("hidden");
    const totalMarks = Number($("grade-total-input").value) || rub.total_marks;
    const gradingPasses = Number($("grade-passes-sel")?.value || 1);
    let errors = 0;

    for (let i = 0; i < sheets.length; i++) {
      const f = sheets[i];
      $("grade-progress-text").textContent = `Grading ${i + 1}/${sheets.length}: ${f.name}...`;
      try {
        await api(`/api/sessions/${state.activeSessionId}/grade-student`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: f.name,
            provider: state.provider,
            api_key: state.apiKeysByProvider[state.provider] || "",
            model_name: state.selectedModel,
            rotation_offset: state.rotations[f.name] || 0,
            exam_total_marks: totalMarks,
            grading_passes: gradingPasses,
          }),
        });
      } catch (err) {
        errors++;
        toast(`Failed grading ${f.name}: ${err.message}`, "error");
      }
      $("grade-progress-fill").style.width = `${Math.round(((i + 1) / sheets.length) * 100)}%`;
    }

    await loadSessionDetail();
    renderGradePage();
    toast(errors ? `Finished with ${errors} error(s).` : "All answer sheets graded!", errors ? "warn" : "ok");
  };

  const delAllBtn = $("btn-del-all-students");
  if (delAllBtn) {
    delAllBtn.onclick = async () => {
      if (!confirm("Delete ALL student reports in this session?")) return;
      await api(`/api/sessions/${state.activeSessionId}/students`, { method: "DELETE" });
      await loadSessionDetail();
      renderGradePage();
      toast("Deleted all student reports.");
    };
  }

  document.querySelectorAll(".btn-regrade").forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      b.textContent = "⏳ Re-grading...";
      try {
        await api(`/api/sessions/${state.activeSessionId}/grade-student`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            filename: b.dataset.file,
            provider: state.provider,
            api_key: state.apiKeysByProvider[state.provider] || "",
            model_name: state.selectedModel,
            rotation_offset: state.rotations[b.dataset.file] || 0,
          }),
        });
        await loadSessionDetail();
        renderGradePage();
        toast(`Re-graded ${b.dataset.name}!`);
      } catch (err) {
        toast(err.message, "error");
        b.disabled = false;
        b.textContent = "🔄 Re-Grade";
      }
    };
  });

  document.querySelectorAll(".btn-del-student").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/sessions/${state.activeSessionId}/students/${encodeURIComponent(b.dataset.name)}?source_filename=${encodeURIComponent(b.dataset.file)}`, {
        method: "DELETE",
      });
      await loadSessionDetail();
      renderGradePage();
      toast(`Deleted report for ${b.dataset.name}.`);
    };
  });
}

// ─── 4. Manual Review Page ───────────────────────────────────────────────────

async function renderReviewPage() {
  const gs = state.sessionDetail?.grading_session;
  const students = gs?.student_results || [];
  if (!students.length) {
    $("page-container").innerHTML = `<div class="page-header"><h1>🔍 Manual Review</h1></div>
      <div class="alert alert-warn">No grading results available yet.</div>`;
    return;
  }

  const sid = state.activeSessionId;
  const flagged = [];
  const diverged = [];
  students.forEach((s, stuIdx) => {
    let sheetAiTotal = 0;
    let sheetHumanTotal = 0;
    let sheetDivCount = 0;
    for (const q of (s.results || [])) {
      if (questionNeedsReview(q)) flagged.push({ student: s, stuIdx, q });
      const origAi = q.ai_marks !== null && q.ai_marks !== undefined ? Number(q.ai_marks) : Number(q.marks_awarded);
      const cur = Number(q.marks_awarded);
      if (q.counted_in_total !== false) {
        sheetAiTotal += origAi;
        sheetHumanTotal += cur;
      }
      if (q.manually_reviewed && Math.abs(origAi - cur) >= 0.01) {
        sheetDivCount += 1;
      }
    }
    if (sheetDivCount > 0 || Math.abs(sheetAiTotal - sheetHumanTotal) >= 0.5) {
      diverged.push({
        student_name_or_id: s.student_name_or_id,
        ai_total: sheetAiTotal.toFixed(1),
        human_total: sheetHumanTotal.toFixed(1),
        diff: (sheetAiTotal - sheetHumanTotal).toFixed(1),
        diverged_questions: sheetDivCount,
      });
    }
  });

  let logs = [];
  try { logs = (await api(`/api/sessions/${sid}/review-log`)).logs || []; } catch (_) {}

  $("page-container").innerHTML = `
    <div class="page-header"><h1>🔍 Manual Review Queue</h1></div>
    ${!flagged.length ? `<div class="alert alert-ok">🎉 No answers are waiting for review.</div>` : `
      <div class="alert alert-warn"><strong>${flagged.length}</strong> answer(s) flagged for faculty review. Original AI marks are preserved for accuracy auditing.</div>
      ${flagged.map(({ student, stuIdx, q }, idx) => `
        <div class="card">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <strong>👤 ${esc(student.student_name_or_id)} — Question ${esc(q.question_number)}</strong>
            <span class="badge">AI Score: ${q.marks_awarded} / ${q.max_marks}</span>
          </div>
          <p class="tiny muted">Why flagged: ${esc((q.review_reasons || ["Low confidence"]).join("; "))}</p>
          ${questionCropHtml(sid, stuIdx, q)}
          <label>Student Transcription</label>
          <div class="alert" style="white-space:pre-wrap;">${esc(q.transcription || "(blank)")}</div>
          <p class="muted">${esc(q.step_by_step_feedback || "")}</p>
          ${renderDeductionsHtml(q)}
          ${renderCriteriaHtml(q)}
          <div class="grid-3" style="margin-top:8px;">
            <div><label>Final Marks</label><input id="rev-m-${idx}" type="number" step="0.5" min="0" max="${q.max_marks}" value="${q.marks_awarded}" /></div>
            <div><label>Review Note</label><input id="rev-n-${idx}" placeholder="Reason for override / approval" /></div>
            <div style="align-self:flex-end;" class="btn-row">
              <button class="btn btn-primary btn-apply-rev" data-idx="${idx}" data-stu="${esc(student.student_name_or_id)}" data-q="${esc(q.question_number)}">✅ Save & Approve</button>
            </div>
          </div>
        </div>
      `).join("")}
    `}

    ${diverged.length ? `
      <div class="card">
        <h3>🚩 Flagged Sheets — AI vs Human Grade Divergences (${diverged.length})</h3>
        <table>
          <thead><tr><th>Student</th><th>AI Total</th><th>Human Total</th><th>Delta (AI - Human)</th><th>Modified Questions</th></tr></thead>
          <tbody>
            ${diverged.map((d) => `
              <tr>
                <td><strong>${esc(d.student_name_or_id)}</strong></td>
                <td>${d.ai_total}</td>
                <td><strong>${d.human_total}</strong></td>
                <td><span class="diverge-badge">${Number(d.diff) > 0 ? "+" : ""}${d.diff}</span></td>
                <td>${d.diverged_questions}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : ""}

    ${logs.length ? `
      <div class="card">
        <h3>📜 Audit Log</h3>
        <table>
          <thead><tr><th>Time</th><th>Student</th><th>Q#</th><th>AI Marks</th><th>Final Marks</th><th>Reviewer</th><th>Note</th></tr></thead>
          <tbody>
            ${logs.slice(0, 25).map((l) => `
              <tr>
                <td>${esc((l.reviewed_at || "").slice(0, 19))}</td>
                <td>${esc(l.student_name_or_id)}</td>
                <td>${esc(l.question_number)}</td>
                <td>${l.old_marks}</td>
                <td><strong>${l.new_marks}</strong></td>
                <td>${esc(l.reviewed_by)}</td>
                <td>${esc(l.note || "")}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    ` : ""}
  `;
  renderMath($("page-container"));

  document.querySelectorAll(".btn-apply-rev").forEach((b) => {
    b.onclick = async () => {
      const i = b.dataset.idx;
      try {
        await api(`/api/sessions/${sid}/review`, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            student_name_or_id: b.dataset.stu,
            question_number: b.dataset.q,
            new_marks: Number($(`rev-m-${i}`).value),
            note: $(`rev-n-${i}`).value,
            action: "override",
          }),
        });
        await loadSessionDetail();
        renderReviewPage();
        toast("Review saved & logged!");
      } catch (err) { toast(err.message, "error"); }
    };
  });
}

// ─── 5. Detailed Student Reports ─────────────────────────────────────────────

function renderReportsPage() {
  const gs = state.sessionDetail?.grading_session;
  const students = gs?.student_results || [];
  if (!students.length) {
    $("page-container").innerHTML = `<div class="page-header"><h1>📑 Detailed Student Reports</h1></div>
      <div class="alert alert-warn">No graded student reports yet.</div>`;
    return;
  }

  if (state.selectedStudentIdx >= students.length) state.selectedStudentIdx = 0;
  const sid = state.activeSessionId;
  const stuIdx = state.selectedStudentIdx;
  const s = students[stuIdx];
  const pct = Number(s.percentage || 0);
  const srcFile = s.source_filename || `${s.student_name_or_id}.pdf`;

  $("page-container").innerHTML = `
    <div class="page-header"><h1>📑 Detailed Student Reports</h1></div>
    <div class="card">
      <div class="grid-2" style="align-items:end;">
        <div>
          <label>Select Student</label>
          <select id="rep-student-sel">
            ${students.map((st, idx) => `<option value="${idx}" ${idx === stuIdx ? "selected" : ""}>
              ${esc(st.student_name_or_id)} — ${Number(st.total_marks_awarded).toFixed(1)}/${Number(st.total_max_marks).toFixed(1)} (${Number(st.percentage || 0).toFixed(1)}%)
            </option>`).join("")}
          </select>
        </div>
        <div class="btn-row">
          <a href="/api/sessions/${sid}/download/report-card/${stuIdx}" class="btn btn-sm">📑 Report Card PDF</a>
          <a href="/api/sessions/${sid}/download/annotated/${stuIdx}" class="btn btn-sm">📝 Graded Sheet PDF</a>
          <button id="sr-regrade" class="btn btn-sm">🔄 Re-Grade</button>
          <button id="sr-delete" class="btn btn-sm">🗑️ Delete Report</button>
          <button id="sr-delete-all" class="btn btn-sm">🗑️ Delete All</button>
        </div>
      </div>
    </div>

    <div class="grid-4" style="margin-bottom:14px;">
      <div class="metric-card"><div class="metric-label">Student</div><div class="metric-val" style="font-size:1.05rem;">${esc(s.student_name_or_id)}</div></div>
      <div class="metric-card"><div class="metric-label">Total Score</div><div class="metric-val">${Number(s.total_marks_awarded).toFixed(1)} / ${Number(s.total_max_marks).toFixed(1)}</div></div>
      <div class="metric-card"><div class="metric-label">Percentage</div><div class="metric-val">${pct.toFixed(1)}%</div></div>
      <div class="metric-card"><div class="metric-label">Letter Grade</div><div class="metric-val">${letterGrade(pct)}</div></div>
    </div>

    ${(s.results || []).map((q) => {
      const ratio = q.max_marks > 0 ? (q.marks_awarded / q.max_marks) : 0;
      const cls = ratio >= 0.8 ? "score-high" : ratio >= 0.5 ? "score-mid" : "score-low";
      const aiOrig = q.ai_marks !== null && q.ai_marks !== undefined ? Number(q.ai_marks) : null;
      const hasDiv = aiOrig !== null && Math.abs(aiOrig - Number(q.marks_awarded)) >= 0.01;
      return `
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; flex-wrap:wrap; gap:8px;">
          <div>
            <strong>Question ${esc(q.question_number)} <span class="muted">(Page ${q.page_number || 1})</span></strong>
            ${hasDiv ? `<span class="diverge-badge">⚠️ AI ${aiOrig} → Human ${q.marks_awarded}</span>` : ""}
          </div>
          <span class="score-pill ${cls}">${q.marks_awarded} / ${q.max_marks}</span>
        </div>
        ${questionCropHtml(sid, stuIdx, q)}
        <div class="alert" style="white-space:pre-wrap;">${esc(q.transcription || "(Not attempted)")}</div>
        <p class="muted" style="margin:6px 0 0;"><strong>Feedback:</strong> ${esc(q.step_by_step_feedback || "")}</p>
        ${renderDeductionsHtml(q)}
        ${renderCriteriaHtml(q)}
      </div>
    `;
    }).join("")}
  `;
  renderMath($("page-container"));

  $("rep-student-sel").onchange = (e) => { state.selectedStudentIdx = Number(e.target.value); renderReportsPage(); };
  $("sr-regrade").onclick = async () => {
    $("sr-regrade").disabled = true;
    $("sr-regrade").textContent = "⏳ Re-grading...";
    try {
      await api(`/api/sessions/${state.activeSessionId}/grade-student`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          filename: srcFile,
          provider: state.provider,
          api_key: state.apiKeysByProvider[state.provider] || "",
          model_name: state.selectedModel,
        }),
      });
      await loadSessionDetail();
      renderReportsPage();
      toast(`Re-graded ${s.student_name_or_id}!`);
    } catch (err) { toast(err.message, "error"); $("sr-regrade").disabled = false; }
  };
  $("sr-delete").onclick = async () => {
    await api(`/api/sessions/${state.activeSessionId}/students/${encodeURIComponent(s.student_name_or_id)}?source_filename=${encodeURIComponent(s.source_filename || "")}`, { method: "DELETE" });
    state.selectedStudentIdx = 0;
    await loadSessionDetail();
    renderReportsPage();
    toast("Deleted student report.");
  };
  $("sr-delete-all").onclick = async () => {
    if (!confirm("Delete ALL student reports in this session?")) return;
    await api(`/api/sessions/${state.activeSessionId}/students`, { method: "DELETE" });
    state.selectedStudentIdx = 0;
    await loadSessionDetail();
    renderReportsPage();
    toast("Deleted all student reports.");
  };
}

// ─── 6. Class Analytics ──────────────────────────────────────────────────────

function renderAnalyticsPage() {
  const gs = state.sessionDetail?.grading_session;
  const students = gs?.student_results || [];
  if (!students.length) {
    $("page-container").innerHTML = `<div class="page-header"><h1>📊 Class Analytics</h1></div>
      <div class="alert alert-warn">No grading data available yet.</div>`;
    return;
  }

  const pcts = students.map((s) => Number(s.percentage || 0));
  const avg = (pcts.reduce((a, b) => a + b, 0) / pcts.length).toFixed(1);
  const high = Math.max(...pcts).toFixed(1);
  const low = Math.min(...pcts).toFixed(1);
  const passCount = pcts.filter((p) => p >= 50).length;
  const passRate = ((passCount / pcts.length) * 100).toFixed(1);

  const qTotals = {};
  for (const s of students) {
    for (const q of (s.results || [])) {
      const k = `Q${q.question_number}`;
      qTotals[k] = qTotals[k] || [];
      qTotals[k].push(q.max_marks > 0 ? (q.marks_awarded / q.max_marks) * 100 : 0);
    }
  }
  const qLabels = Object.keys(qTotals);
  const qAvgs = qLabels.map((k) => +(qTotals[k].reduce((a, b) => a + b, 0) / qTotals[k].length).toFixed(1));

  $("page-container").innerHTML = `
    <div class="page-header"><h1>📊 Class Analytics</h1></div>
    <div class="grid-5" style="margin-bottom:16px;">
      <div class="metric-card"><div class="metric-label">Total Students</div><div class="metric-val">${students.length}</div></div>
      <div class="metric-card"><div class="metric-label">Class Average</div><div class="metric-val">${avg}%</div></div>
      <div class="metric-card"><div class="metric-label">Highest</div><div class="metric-val">${high}%</div></div>
      <div class="metric-card"><div class="metric-label">Lowest</div><div class="metric-val">${low}%</div></div>
      <div class="metric-card"><div class="metric-label">Pass Rate</div><div class="metric-val">${passRate}%</div></div>
    </div>
    <div class="grid-2">
      <div class="card"><h3>Student Scores (%)</h3><canvas id="ch-students"></canvas></div>
      <div class="card"><h3>Question-wise Avg (%)</h3><canvas id="ch-questions"></canvas></div>
    </div>
  `;

  if (window.Chart) {
    state.charts.push(new Chart($("ch-students"), {
      type: "bar",
      data: {
        labels: students.map((s) => s.student_name_or_id),
        datasets: [{ label: "Score %", data: pcts, backgroundColor: "#eb1c24" }],
      },
      options: { scales: { y: { beginAtZero: true, max: 100 } } },
    }));
    state.charts.push(new Chart($("ch-questions"), {
      type: "bar",
      data: {
        labels: qLabels,
        datasets: [{ label: "Avg %", data: qAvgs, backgroundColor: "#0f172a" }],
      },
      options: { scales: { y: { beginAtZero: true, max: 100 } } },
    }));
  }
}

// ─── 7. Exports & Downloads ──────────────────────────────────────────────────

function renderDownloadsPage() {
  const gs = state.sessionDetail?.grading_session;
  const students = gs?.student_results || [];
  if (!students.length) {
    $("page-container").innerHTML = `<div class="page-header"><h1>📥 Export & Downloads</h1></div>
      <div class="alert alert-warn">No grading results yet.</div>`;
    return;
  }
  const sid = state.activeSessionId;
  $("page-container").innerHTML = `
    <div class="page-header"><h1>📥 Export & Downloads</h1></div>
    <div class="card">
      <h3>📊 Class Reports</h3>
      <div class="btn-row">
        <a href="/api/sessions/${sid}/download/excel" class="btn btn-primary">📉 Download Excel Report (.xlsx)</a>
        <a href="/api/sessions/${sid}/download/csv" class="btn">📄 Download CSV Report (.csv)</a>
        <a href="/api/sessions/${sid}/download/zip" class="btn">📦 Download Full ZIP Archive</a>
      </div>
    </div>
    <div class="card">
      <h3>📝 Individual Graded PDFs & Report Cards</h3>
      ${students.map((s, idx) => `
        <div class="file-item">
          <strong>${esc(s.student_name_or_id)} (${Number(s.percentage || 0).toFixed(1)}%)</strong>
          <div class="btn-row">
            <a href="/api/sessions/${sid}/download/report-card/${idx}" class="btn btn-sm">📑 Report Card</a>
            <a href="/api/sessions/${sid}/download/annotated/${idx}" class="btn btn-sm">📝 Graded Sheet</a>
          </div>
        </div>
      `).join("")}
    </div>
  `;
}

// ─── 8. Accuracy Check ───────────────────────────────────────────────────────

function renderAccuracyPage() {
  $("page-container").innerHTML = `
    <div class="page-header"><h1>🎯 Accuracy Benchmark</h1>
      <div class="muted">Compare AI original marks against a teacher-marked CSV (<code>student_id,question_number,teacher_marks</code>).</div>
    </div>
    <div class="card">
      <input id="acc-csv" type="file" accept=".csv" />
      <div id="acc-results" style="margin-top:14px;"></div>
    </div>
  `;
  $("acc-csv").onchange = async (e) => {
    const f = e.target.files?.[0];
    if (!f) return;
    const fd = new FormData();
    fd.append("file", f);
    try {
      const r = await api(`/api/sessions/${state.activeSessionId}/accuracy`, { method: "POST", body: fd });
      if (!r.n) {
        $("acc-results").innerHTML = `<div class="alert alert-warn">No matching student/question rows found.</div>`;
        return;
      }
      const o = r.overall;
      const fs = r.flagged_sheets || [];
      $("acc-results").innerHTML = `
        <div class="grid-5" style="margin-bottom:14px;">
          <div class="metric-card"><div class="metric-label">Matched Answers</div><div class="metric-val">${r.n}</div></div>
          <div class="metric-card"><div class="metric-label">Mean Abs Error</div><div class="metric-val">${o.mean_abs_error}</div></div>
          <div class="metric-card"><div class="metric-label">Within ±1 Mark</div><div class="metric-val">${o.within_1_pct}%</div></div>
          <div class="metric-card"><div class="metric-label">Bias (AI - Teacher)</div><div class="metric-val">${o.bias_ai_minus_teacher}</div></div>
          <div class="metric-card"><div class="metric-label">Flagged Sheets</div><div class="metric-val" style="color:${fs.length ? 'var(--red)' : 'var(--green)'};">${fs.length}</div></div>
        </div>
        ${fs.length ? `
          <h4 style="margin:14px 0 8px;">🚩 Flagged Sheets (AI vs Human Score Divergence)</h4>
          <table style="margin-bottom:16px;">
            <thead><tr><th>Student Sheet</th><th>AI Total</th><th>Teacher Total</th><th>Delta (AI - Human)</th><th>Gap %</th><th>Divergent Qs</th></tr></thead>
            <tbody>${fs.map((s) => `
              <tr>
                <td><strong>${esc(s.student_id)}</strong></td>
                <td>${s.ai_total} / ${s.max_total}</td>
                <td>${s.teacher_total} / ${s.max_total}</td>
                <td><span class="diverge-badge">${s.diff > 0 ? "+" : ""}${s.diff}</span></td>
                <td>${s.pct_gap}%</td>
                <td>${s.divergent_questions}</td>
              </tr>`).join("")}
            </tbody>
          </table>
        ` : `<div class="alert alert-ok" style="margin-bottom:12px;">✅ No sheets exceeded the AI vs Human divergence threshold.</div>`}
        <h4 style="margin:10px 0 8px;">Top Per-Question Discrepancies</h4>
        <table>
          <thead><tr><th>Student</th><th>Q#</th><th>AI Marks</th><th>Teacher Marks</th><th>Max</th></tr></thead>
          <tbody>${(r.worst || []).map((w) => `<tr><td>${esc(w.student_id)}</td><td>${esc(w.question_number)}</td><td>${w.ai_marks}</td><td>${w.teacher_marks}</td><td>${w.max_marks}</td></tr>`).join("")}</tbody>
        </table>
      `;
    } catch (err) { toast(err.message, "error"); }
  };
}

// ─── 8b. Model Training & Calibration Tab ────────────────────────────────────

async function renderTrainingPage() {
  const sid = state.activeSessionId || "";
  let data;
  try {
    data = await api(`/api/training/overview${sid ? `?session_id=${encodeURIComponent(sid)}` : ""}`);
  } catch (err) {
    $("page-container").innerHTML = `<div class="page-header"><h1>🧠 Model Training &amp; Calibration</h1></div>
      <div class="alert alert-error">${esc(err.message)}</div>`;
    return;
  }

  const cfg = data.config || {};
  const stats = data.stats || {};
  const examples = data.calibration_examples || [];
  const preview = data.sample_preview || [];
  const target = stats.recommended_target || 100;
  const pctReady = Math.min(100, Math.round(((stats.total_samples || 0) / target) * 100));
  const customActive = Boolean((cfg.custom_endpoint_url && cfg.custom_endpoint_model) || cfg.custom_gemini_tuned_model);

  $("page-container").innerHTML = `
    <div class="page-header">
      <h1>🧠 Model Training &amp; Faculty Calibration</h1>
      <div class="muted">Calibrate AI grading using teacher feedback, export fine-tuning JSONL datasets, or connect your own tuned Gemini / Qwen2.5-VL LoRA model.</div>
    </div>

    <div class="grid-4" style="margin-bottom:14px;">
      <div class="metric-card"><div class="metric-label">Verified Samples</div><div class="metric-val">${stats.total_samples || 0}</div></div>
      <div class="metric-card"><div class="metric-label">Faculty Reviewed</div><div class="metric-val">${stats.reviewed_samples || 0}</div></div>
      <div class="metric-card"><div class="metric-label">Active Exemplars</div><div class="metric-val">${stats.calibration_count || 0}</div></div>
      <div class="metric-card"><div class="metric-label">Custom Model</div><div class="metric-val" style="font-size:0.95rem;">${customActive ? "Configured" : "Not Set"}</div></div>
    </div>

    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
        <strong>Fine-Tuning Dataset Readiness</strong>
        <span class="muted tiny">${stats.total_samples || 0} / ${target} recommended SFT examples (${pctReady}%)</span>
      </div>
      <div class="progress-wrap"><div class="progress-fill" style="width:${pctReady}%;"></div></div>
      <div class="tiny muted">Current exam session contributes <strong>${stats.session_samples || 0}</strong> graded question-answer sample(s).</div>
    </div>

    <!-- Section 1: Active In-Context Calibration -->
    <div class="card">
      <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
        <div>
          <h3 style="margin:0;">🎯 Active In-Context Calibration (Zero GPU)</h3>
          <div class="tiny muted">Injects faculty-verified examples into the grading prompt so the AI matches your strictness and partial-credit rubric style.</div>
        </div>
        <div class="btn-row">
          <button id="tr-sync-btn" class="btn btn-sm">🔄 Sync Reviewed Answers from Current Session</button>
        </div>
      </div>

      <label style="display:flex; align-items:center; gap:8px; cursor:pointer; margin:6px 0 12px;">
        <input id="tr-use-cal" type="checkbox" style="width:16px; height:16px; accent-color:var(--red);" ${cfg.use_calibration_few_shot !== false ? "checked" : ""} />
        <span>Enable automatic few-shot faculty calibration during grading</span>
      </label>

      <details class="db-expander" style="margin-bottom:12px;">
        <summary>➕ Add Manual Calibration Example</summary>
        <div class="db-expander-body">
          <form id="tr-add-ex-form">
            <div class="grid-4">
              <div><label>Subject</label><input id="ex-subj" placeholder="Physics / Math" /></div>
              <div><label>Q#</label><input id="ex-qnum" placeholder="1" /></div>
              <div><label>Type</label>
                <select id="ex-qtype"><option value="subjective">subjective</option><option value="mathematical">mathematical</option><option value="numerical">numerical</option><option value="mcq">mcq</option></select>
              </div>
              <div><label>Teacher Marks / Max</label>
                <div class="btn-row" style="flex-wrap:nowrap;">
                  <input id="ex-marks" type="number" step="0.5" value="3.5" required />
                  <input id="ex-max" type="number" step="0.5" value="5" required />
                </div>
              </div>
            </div>
            <label>Model Answer (optional)</label>
            <input id="ex-model" placeholder="Expected answer or key formula" />
            <label>Student Answer Sample</label>
            <textarea id="ex-student" rows="2" placeholder="Paste representative handwritten transcription..." required></textarea>
            <label>Faculty Rationale / Feedback</label>
            <input id="ex-fb" placeholder="Why these marks were awarded or deducted" />
            <button type="submit" class="btn btn-primary btn-sm" style="margin-top:10px;">💾 Save Calibration Example</button>
          </form>
        </div>
      </details>

      ${examples.length ? `
        <table>
          <thead><tr><th>Subject / Q#</th><th>Student Sample</th><th>Marks</th><th>Rationale</th><th>Action</th></tr></thead>
          <tbody>
            ${examples.slice(0, 20).map((ex) => `
              <tr>
                <td><strong>${esc(ex.subject || "General")}</strong><br/><span class="muted tiny">Q${esc(ex.question_number || "—")} (${esc(ex.question_type || "subjective")})</span></td>
                <td style="max-width:260px;">${esc((ex.student_answer || "").slice(0, 110))}${(ex.student_answer || "").length > 110 ? "..." : ""}</td>
                <td><strong>${ex.teacher_marks} / ${ex.max_marks}</strong></td>
                <td class="muted tiny">${esc((ex.teacher_feedback || "").slice(0, 100))}</td>
                <td><button class="btn btn-sm tr-del-ex" data-id="${ex.id}">🗑️</button></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      ` : `<div class="alert">No calibration examples saved yet. Grade &amp; review an exam, then click <strong>Sync Reviewed Answers</strong> or add an example above.</div>`}
    </div>

    <!-- Section 2: Supervised Fine-Tuning Dataset & Script Export -->
    <div class="card">
      <h3>📦 Export Fine-Tuning Dataset (.jsonl) &amp; Training Script</h3>
      <p class="muted" style="margin-top:0;">Download verified grading pairs for <strong>Google Gemini Supervised Fine-Tuning</strong> or <strong>Qwen2.5 / OpenAI / Unsloth QLoRA</strong> training on Colab/GPU.</p>
      <div class="grid-3" style="margin-bottom:12px;">
        <div>
          <label>Dataset Format</label>
          <select id="tr-export-fmt">
            <option value="gemini">Google Gemini SFT (.jsonl)</option>
            <option value="openai_qwen">Qwen2.5 / OpenAI / Unsloth Chat (.jsonl)</option>
          </select>
        </div>
        <div>
          <label>Session Scope</label>
          <select id="tr-export-scope">
            <option value="">All Saved Exam Sessions</option>
            ${sid ? `<option value="${esc(sid)}">Current Session Only (${esc(sid)})</option>` : ""}
          </select>
        </div>
        <div style="align-self:end;">
          <label style="display:flex; align-items:center; gap:8px; cursor:pointer; margin:0 0 8px;">
            <input id="tr-reviewed-only" type="checkbox" style="width:16px; height:16px; accent-color:var(--red);" />
            <span>Human-reviewed only</span>
          </label>
        </div>
      </div>
      <div class="btn-row">
        <button id="tr-dl-jsonl" class="btn btn-primary">⬇️ Download Training Dataset (.jsonl)</button>
        <a href="/api/training/export/script" class="btn">🐍 Download Colab / GPU Training Script (.py)</a>
      </div>

      ${preview.length ? `
        <details class="db-expander" style="margin-top:14px;">
          <summary>👀 Preview Collected Training Samples (${preview.length} shown)</summary>
          <div class="db-expander-body">
            <table>
              <thead><tr><th>Student</th><th>Q#</th><th>Type</th><th>Score</th><th>Verified</th></tr></thead>
              <tbody>
                ${preview.map((s) => `
                  <tr>
                    <td>${esc(s.student_id)}</td>
                    <td>Q${esc(s.question_number)}</td>
                    <td>${esc(s.question_type)}</td>
                    <td>${s.marks_awarded} / ${s.max_marks}</td>
                    <td>${s.manually_reviewed ? "✅ Human" : "🤖 AI"}</td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </details>
      ` : ""}
    </div>

    <!-- Section 3: Connect Tuned or Custom Trained Model -->
    <div class="card">
      <h3>🚀 Connect Fine-Tuned or Self-Hosted Model</h3>
      <p class="muted" style="margin-top:0;">Plug in your tuned Gemini model ID or an OpenAI-compatible multimodal endpoint (vLLM, RunPod, Modal, Qwen2.5-VL LoRA).</p>
      <form id="tr-cfg-form">
        <div class="grid-2">
          <div>
            <label>Google Gemini Tuned Model ID (appears in Gemini Model list)</label>
            <input id="tr-gem-tuned" value="${esc(cfg.custom_gemini_tuned_model || "")}" placeholder="tunedModels/answer-sheet-grader-v1" />
          </div>
          <div>
            <label>Custom Endpoint URL (for 🟣 Custom Trained Model)</label>
            <input id="tr-ep-url" value="${esc(cfg.custom_endpoint_url || "")}" placeholder="https://your-vllm-endpoint/v1" />
          </div>
        </div>
        <div class="grid-2">
          <div>
            <label>Custom Endpoint Model Name</label>
            <input id="tr-ep-model" value="${esc(cfg.custom_endpoint_model || "")}" placeholder="Qwen/Qwen2.5-VL-7B-Instruct-LoRA" />
          </div>
          <div>
            <label>Custom Endpoint API Key / Token ${cfg.has_endpoint_key ? "(saved — leave blank to keep)" : "(optional)"}</label>
            <input id="tr-ep-key" type="password" placeholder="Bearer token..." />
          </div>
        </div>
        <div class="btn-row" style="margin-top:14px;">
          <button type="submit" class="btn btn-primary">💾 Save Trained Model Settings</button>
          <button type="button" id="tr-test-ep" class="btn">🔌 Test Custom Endpoint</button>
        </div>
        <div id="tr-ep-msg" class="tiny" style="margin-top:8px;"></div>
      </form>
    </div>
  `;

  $("tr-use-cal").onchange = async (e) => {
    try {
      await api("/api/training/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ use_calibration_few_shot: e.target.checked }),
      });
      toast(e.target.checked ? "Few-shot calibration enabled." : "Few-shot calibration paused.");
    } catch (err) { toast(err.message, "error"); }
  };

  $("tr-sync-btn").onclick = async () => {
    if (!sid) return toast("Select an active exam session first.", "warn");
    try {
      const r = await api(`/api/training/calibration/sync/${sid}`, { method: "POST" });
      toast(r.added ? `Imported ${r.added} reviewed answer(s) into calibration memory!` : "No new manually reviewed answers found in this session.");
      renderTrainingPage();
    } catch (err) { toast(err.message, "error"); }
  };

  $("tr-add-ex-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/training/calibration", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subject: $("ex-subj").value,
          question_number: $("ex-qnum").value,
          question_type: $("ex-qtype").value,
          model_answer: $("ex-model").value,
          student_answer: $("ex-student").value,
          teacher_marks: Number($("ex-marks").value),
          max_marks: Number($("ex-max").value),
          teacher_feedback: $("ex-fb").value,
        }),
      });
      toast("Calibration example saved!");
      renderTrainingPage();
    } catch (err) { toast(err.message, "error"); }
  };

  document.querySelectorAll(".tr-del-ex").forEach((b) => {
    b.onclick = async () => {
      await api(`/api/training/calibration/${b.dataset.id}`, { method: "DELETE" });
      toast("Removed calibration example.");
      renderTrainingPage();
    };
  });

  $("tr-dl-jsonl").onclick = () => {
    const fmt = $("tr-export-fmt").value;
    const scope = $("tr-export-scope").value;
    const revOnly = $("tr-reviewed-only").checked ? "true" : "false";
    const qs = new URLSearchParams({ fmt, reviewed_only: revOnly });
    if (scope) qs.set("session_id", scope);
    window.location.href = `/api/training/export/jsonl?${qs.toString()}`;
  };

  $("tr-cfg-form").onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/training/config", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          use_calibration_few_shot: $("tr-use-cal").checked,
          custom_gemini_tuned_model: $("tr-gem-tuned").value,
          custom_endpoint_url: $("tr-ep-url").value,
          custom_endpoint_model: $("tr-ep-model").value,
          custom_endpoint_api_key: $("tr-ep-key").value || null,
        }),
      });
      state.keys.custom_ready = Boolean($("tr-ep-url").value.trim());
      updateKeyStatusCaption();
      await refreshModels();
      toast("Custom model configuration saved!");
      renderTrainingPage();
    } catch (err) { toast(err.message, "error"); }
  };

  $("tr-test-ep").onclick = async () => {
    const el = $("tr-ep-msg");
    el.textContent = "Testing custom endpoint...";
    try {
      const r = await api("/api/training/test-endpoint", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          custom_endpoint_url: $("tr-ep-url").value,
          custom_endpoint_model: $("tr-ep-model").value,
          custom_endpoint_api_key: $("tr-ep-key").value,
        }),
      });
      el.textContent = r.ok ? `✅ ${r.message}` : `❌ ${r.message}`;
    } catch (err) {
      el.textContent = `❌ ${err.message}`;
    }
  };
}

// ─── 9. My Profile & Admin User Management ───────────────────────────────────

async function renderAdminPage() {
  const isAdmin = state.user?.role === "admin";
  let users = [];
  let regCfg = { allow_self_signup: true, requires_invite_code: false };
  let actLogs = [];
  let memberSummary = [];
  let myLogs = [];

  if (isAdmin) {
    try {
      const [uData, aData] = await Promise.all([
        api("/api/admin/users"),
        api("/api/admin/activity-log?limit=200"),
      ]);
      users = uData.users || [];
      if (uData.registration) regCfg = uData.registration;
      actLogs = aData.logs || [];
      memberSummary = aData.member_summary || [];
    } catch (err) {
      toast(err.message, "error");
    }
  } else {
    try {
      myLogs = (await api("/api/auth/my-activity?limit=40")).logs || [];
    } catch (_) {}
  }

  function renderActivityRows(logs, showUserCol = true) {
    if (!logs.length) {
      return `<tr><td colspan="${showUserCol ? 7 : 6}" class="muted">No activity recorded yet.</td></tr>`;
    }
    return logs.map((l) => `
      <tr>
        <td class="tiny">${esc((l.created_at || "").slice(0, 19).replace("T", " "))}</td>
        ${showUserCol ? `<td><strong>${esc(l.username)}</strong><br/><span class="muted tiny">${esc(l.full_name || l.user_role || "")}</span></td>` : ""}
        <td><code>${esc(l.action)}</code></td>
        <td>${esc(l.target || "—")}</td>
        <td class="tiny"><code>${esc(l.session_id || "—")}</code></td>
        <td><span class="score-pill ${l.status === "ok" ? "score-high" : "score-low"}">${esc(l.status || "ok")}</span></td>
        <td class="tiny muted">${esc(l.ip_address || "—")}</td>
      </tr>
    `).join("");
  }

  $("page-container").innerHTML = `
    <div class="page-header">
      <h1>${isAdmin ? "👑 Admin Profile &amp; Member Activity Logs" : "👤 My Profile &amp; Security"}</h1>
    </div>

    <div class="grid-2">
      <div class="card">
        <h3>👤 Account Details</h3>
        <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; margin-bottom:10px;">
          <div>
            <div style="font-size:1.12rem; font-weight:800;">${esc(state.user?.full_name || state.user?.username || "User")}</div>
            <div class="muted" style="margin-top:3px;">Username: <code>${esc(state.user?.username || "—")}</code></div>
          </div>
          <span class="badge">${esc(state.user?.role || "faculty")}</span>
        </div>
        <p class="muted" style="margin:0;">
          Database backend: <strong>${esc(state.backend)}</strong>
        </p>
      </div>

      <div class="card">
        <h3>🔒 Change Password</h3>
        ${state.isRegisteredUser ? `
          <div id="prof-pw-alert" class="alert hidden"></div>
          <form id="prof-pw-form">
            <label>Current Password</label>
            <input id="prof-pw-curr" type="password" autocomplete="current-password" required />
            <label>New Password (min 6 characters)</label>
            <input id="prof-pw-new" type="password" autocomplete="new-password" minlength="6" required />
            <label>Confirm New Password</label>
            <input id="prof-pw-conf" type="password" autocomplete="new-password" minlength="6" required />
            <button type="submit" id="prof-pw-submit" class="btn btn-primary" style="margin-top:12px;">🔒 Update Password</button>
          </form>
        ` : `
          <div class="alert alert-warn" style="margin:0;">
            Signed in with shared/local bypass mode. Password changes are only available for registered user accounts.
          </div>
        `}
      </div>
    </div>

    ${!isAdmin ? `
      <div class="card">
        <h3>📜 My Recent Activity</h3>
        <table>
          <thead><tr><th>Time (UTC)</th><th>Action</th><th>Target</th><th>Session</th><th>Status</th><th>IP</th></tr></thead>
          <tbody>${renderActivityRows(myLogs, false)}</tbody>
        </table>
      </div>
    ` : `
      <div class="card">
        <h3>🌐 Universal Login &amp; Self-Registration Settings</h3>
        <p class="muted" style="margin-top:0;">Control whether anyone visiting the login portal can create their own faculty login credentials.</p>
        <form id="adm-reg-form">
          <label style="display:flex; align-items:center; gap:8px; cursor:pointer; margin:8px 0 12px;">
            <input id="adm-self-signup" type="checkbox" style="width:16px; height:16px; accent-color:var(--red);" ${regCfg.allow_self_signup !== false ? "checked" : ""} />
            <span>Allow any user to create login credentials from the Sign In screen</span>
          </label>
          <div class="grid-2" style="align-items:end;">
            <div>
              <label>Optional Invite Code ${regCfg.requires_invite_code ? "(currently required — enter new code to replace)" : "(leave blank for open signup)"}</label>
              <input id="adm-invite-code" type="text" placeholder="e.g. UPGRAD2026" />
            </div>
            <div class="btn-row">
              <button type="submit" class="btn btn-primary btn-sm">💾 Save Registration Settings</button>
              ${regCfg.requires_invite_code ? `<button type="button" id="adm-clear-invite" class="btn btn-sm">🗑️ Remove Invite Code</button>` : ""}
            </div>
          </div>
        </form>
      </div>

      <div class="card">
        <h3>👥 Member Activity Summary (${memberSummary.length} active member(s))</h3>
        <table>
          <thead><tr><th>Member</th><th>Role</th><th>Total Actions</th><th>Last Action</th><th>Last Active (UTC)</th></tr></thead>
          <tbody>
            ${memberSummary.length ? memberSummary.map((m) => `
              <tr>
                <td><strong>${esc(m.username)}</strong><br/><span class="muted tiny">${esc(m.full_name || "")}</span></td>
                <td>${esc(m.user_role || "—")}</td>
                <td><strong>${m.total_actions}</strong></td>
                <td><code>${esc(m.last_action || "—")}</code> <span class="muted tiny">${esc(m.last_target || "")}</span></td>
                <td class="tiny">${esc((m.last_active_at || "").slice(0, 19).replace("T", " "))}</td>
              </tr>
            `).join("") : `<tr><td colspan="5" class="muted">No member activity recorded yet.</td></tr>`}
          </tbody>
        </table>
      </div>

      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:10px; margin-bottom:10px;">
          <h3 style="margin:0;">📜 Live Member Activity Audit Log (<span id="act-count">${actLogs.length}</span> events)</h3>
          <div class="btn-row">
            <button type="button" id="act-refresh" class="btn btn-sm">🔄 Refresh</button>
            <button type="button" id="act-export" class="btn btn-sm">⬇️ Export CSV</button>
          </div>
        </div>
        <div class="grid-3" style="margin-bottom:12px;">
          <div>
            <label>Filter by Member</label>
            <select id="act-filter-user">
              <option value="">All Members</option>
              ${Array.from(new Set([...users.map((u) => u.username), ...memberSummary.map((m) => m.username)])).filter(Boolean).map((u) => `<option value="${esc(u)}">${esc(u)}</option>`).join("")}
            </select>
          </div>
          <div>
            <label>Filter by Action Category</label>
            <select id="act-filter-action">
              <option value="">All Actions</option>
              <option value="auth.">Authentication (login/register/pw)</option>
              <option value="file.">Files &amp; OCR</option>
              <option value="rubric.">Rubric Parsing &amp; Edits</option>
              <option value="grading.">Auto-Grading</option>
              <option value="review.">Manual Review Overrides</option>
              <option value="export.">Downloads &amp; Exports</option>
              <option value="accuracy.">Accuracy Benchmark</option>
              <option value="training.">Model Training &amp; Calibration</option>
              <option value="admin.">Admin Governance</option>
            </select>
          </div>
          <div>
            <label>Search Details / Target</label>
            <input id="act-filter-search" type="text" placeholder="Search username, file, action..." />
          </div>
        </div>
        <div style="overflow-x:auto;">
          <table>
            <thead><tr><th>Time (UTC)</th><th>Member</th><th>Action</th><th>Target</th><th>Session</th><th>Status</th><th>IP</th></tr></thead>
            <tbody id="act-log-tbody">${renderActivityRows(actLogs, true)}</tbody>
          </table>
        </div>
      </div>

      <div class="grid-2">
        <div class="card">
          <h3>➕ Create Faculty / Admin Account</h3>
          <form id="adm-create-form">
            <label>Full Name</label><input id="adm-name" required />
            <label>Username</label><input id="adm-user" required />
            <label>Email</label><input id="adm-email" type="email" />
            <label>Role</label><select id="adm-role"><option value="faculty">faculty</option><option value="admin">admin</option></select>
            <label>Password (min 6 chars)</label><input id="adm-pass" type="password" required />
            <button type="submit" class="btn btn-primary" style="margin-top:12px;">Create Account</button>
          </form>
        </div>
        <div class="card">
          <h3>👥 Registered Accounts (${users.length})</h3>
          <table>
            <thead><tr><th>User</th><th>Role</th><th>Status</th><th>Action</th></tr></thead>
            <tbody>
              ${users.map((u) => `
                <tr>
                  <td><strong>${esc(u.username)}</strong><br/><span class="muted tiny">${esc(u.full_name)}</span></td>
                  <td>${esc(u.role)}</td>
                  <td>${u.is_active ? "Active" : "Disabled"}</td>
                  <td><button class="btn btn-sm btn-toggle-u" data-u="${esc(u.username)}" data-act="${u.is_active ? 0 : 1}">${u.is_active ? "Disable" : "Enable"}</button></td>
                </tr>
              `).join("")}
            </tbody>
          </table>
        </div>
      </div>
    `}
  `;

  if ($("prof-pw-form")) {
    $("prof-pw-form").onsubmit = async (e) => {
      e.preventDefault();
      const alertEl = $("prof-pw-alert");
      const btn = $("prof-pw-submit");
      if (btn) btn.disabled = true;
      try {
        await submitChangePassword(
          $("prof-pw-curr").value,
          $("prof-pw-new").value,
          $("prof-pw-conf").value
        );
        $("prof-pw-form").reset();
        if (alertEl) {
          alertEl.textContent = "Password updated successfully.";
          alertEl.className = "alert alert-ok";
        }
        toast("Password updated successfully!");
      } catch (err) {
        if (alertEl) {
          alertEl.textContent = err.message;
          alertEl.className = "alert alert-error";
        } else {
          toast(err.message, "error");
        }
      } finally {
        if (btn) btn.disabled = false;
      }
    };
  }

  async function refreshActivityTable() {
    const qs = new URLSearchParams({ limit: "250" });
    if ($("act-filter-user")?.value) qs.set("username", $("act-filter-user").value);
    if ($("act-filter-action")?.value) qs.set("action", $("act-filter-action").value);
    if ($("act-filter-search")?.value?.trim()) qs.set("search", $("act-filter-search").value.trim());
    try {
      const r = await api(`/api/admin/activity-log?${qs.toString()}`);
      const rows = r.logs || [];
      if ($("act-log-tbody")) $("act-log-tbody").innerHTML = renderActivityRows(rows, true);
      if ($("act-count")) $("act-count").textContent = String(rows.length);
    } catch (err) { toast(err.message, "error"); }
  }

  if (isAdmin) {
    if ($("act-refresh")) $("act-refresh").onclick = refreshActivityTable;
    if ($("act-filter-user")) $("act-filter-user").onchange = refreshActivityTable;
    if ($("act-filter-action")) $("act-filter-action").onchange = refreshActivityTable;
    if ($("act-filter-search")) $("act-filter-search").oninput = refreshActivityTable;
    if ($("act-export")) {
      $("act-export").onclick = () => {
        const qs = new URLSearchParams({ limit: "1000" });
        if ($("act-filter-user")?.value) qs.set("username", $("act-filter-user").value);
        if ($("act-filter-action")?.value) qs.set("action", $("act-filter-action").value);
        if ($("act-filter-search")?.value?.trim()) qs.set("search", $("act-filter-search").value.trim());
        window.location.href = `/api/admin/activity-log/export?${qs.toString()}`;
      };
    }
  }

  if (isAdmin && $("adm-reg-form")) {
    $("adm-reg-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("/api/admin/registration-settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            allow_self_signup: $("adm-self-signup").checked,
            invite_code: $("adm-invite-code").value.trim() || null,
          }),
        });
        toast("Registration settings updated!");
        renderAdminPage();
      } catch (err) { toast(err.message, "error"); }
    };
    if ($("adm-clear-invite")) {
      $("adm-clear-invite").onclick = async () => {
        await api("/api/admin/registration-settings", {
          method: "PUT",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ clear_invite_code: true }),
        });
        toast("Invite code removed — signup is open.");
        renderAdminPage();
      };
    }
  }

  if (isAdmin && $("adm-create-form")) {
    $("adm-create-form").onsubmit = async (e) => {
      e.preventDefault();
      try {
        await api("/api/admin/users", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({
            full_name: $("adm-name").value,
            username: $("adm-user").value,
            email: $("adm-email").value,
            role: $("adm-role").value,
            password: $("adm-pass").value,
          }),
        });
        toast("Account created!");
        renderAdminPage();
      } catch (err) { toast(err.message, "error"); }
    };

    document.querySelectorAll(".btn-toggle-u").forEach((b) => {
      b.onclick = async () => {
        await api(`/api/admin/users/${encodeURIComponent(b.dataset.u)}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ is_active: b.dataset.act === "1" }),
        });
        renderAdminPage();
      };
    });
  }
}

bootstrap();
