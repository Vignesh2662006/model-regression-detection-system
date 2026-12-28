/* Live API-driven dashboard for the Model Regression Detection Platform.
 * Zero fake data: every table, metric, and lifecycle pill reflects /api/v1 responses.
 */
const API = "/api/v1";
let token = localStorage.getItem("mrds_token") || "";
let activeProjectId = localStorage.getItem("mrds_project_id") || "";
let selectedEvalId = null;
let pollTimer = null;

const LIFECYCLE_STAGES = [
  { key: "QUEUED", label: "QUEUED" },
  { key: "PULLING_IMAGE", label: "IMAGE PULL" },
  { key: "STARTING_CONTAINER", label: "CONTAINER START" },
  { key: "WAITING_FOR_HEALTH", label: "HEALTH CHECK" },
  { key: "RUNNING_TESTS", label: "DATASET TESTING" },
  { key: "EVALUATING", label: "EVALUATION" },
  { key: "FINAL", label: "FINAL DECISION" },
];

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => Array.from(document.querySelectorAll(sel));

function esc(str) {
  const d = document.createElement("div");
  d.textContent = str == null ? "" : String(str);
  return d.innerHTML;
}

function toast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  setTimeout(() => el.classList.add("hidden"), 3200);
}

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json", ...(opts.headers || {}) };
  if (token) headers.Authorization = `Bearer ${token}`;
  const res = await fetch(`${API}${path}`, { ...opts, headers });
  if (res.status === 401 && !path.startsWith("/auth/")) {
    signOut();
    throw new Error("Session expired");
  }
  if (res.status === 204) return null;
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.detail || `Request failed (${res.status})`);
  return data;
}

function fmtPct(v) {
  return v == null ? "—" : `${(v * 100).toFixed(1)}%`;
}

function fmtDelta(v) {
  if (v == null) return "";
  const cls = v >= 0 ? "pos" : "neg";
  return `<div class="delta ${cls}">${v >= 0 ? "+" : ""}${(v * 100).toFixed(1)}% vs baseline</div>`;
}

function signOut() {
  token = "";
  localStorage.removeItem("mrds_token");
  if (pollTimer) clearInterval(pollTimer);
  $("#app-view").classList.add("hidden");
  $("#auth-view").classList.remove("hidden");
}

function showPage(page) {
  $$(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.page === page));
  $$(".page").forEach((p) => p.classList.toggle("hidden", p.id !== `page-${page}`));
  loadPage(page).catch((e) => toast(e.message));
}

async function loadPage(page) {
  if (page === "projects") await loadProjects();
  if (page === "applications") await loadApplications();
  if (page === "credentials") await loadCredentials();
  if (page === "datasets") await loadDatasets();
  if (page === "evaluations") await loadEvaluations();
  if (page === "policy") await loadPolicy();
  if (page === "integration") await loadIntegration();
}

async function bootstrap() {
  if (!token) return;
  try {
    const me = await api("/auth/me");
    $("#tenant-label").textContent = `${me.name} · ${me.email}`;
    $("#auth-view").classList.add("hidden");
    $("#app-view").classList.remove("hidden");
    await loadProjects();
  } catch {
    signOut();
  }
}

/* ---------- Projects & Slack ---------- */
async function loadProjects() {
  const projects = await api("/projects");
  const select = $("#active-project-select");
  if (projects.length && !projects.some((p) => p.id === activeProjectId)) {
    activeProjectId = projects[0].id;
    localStorage.setItem("mrds_project_id", activeProjectId);
  }
  select.innerHTML = projects.length
    ? projects.map((p) => `<option value="${esc(p.id)}" ${p.id === activeProjectId ? "selected" : ""}>${esc(p.name)}</option>`).join("")
    : `<option value="">No projects yet</option>`;

  $("#projects-table-wrap").innerHTML = projects.length
    ? `<table><thead><tr><th>Name</th><th>Slug</th><th>Apps</th><th>Datasets</th><th>Evals</th><th>Slack</th><th></th></tr></thead><tbody>` +
      projects.map((p) => `<tr>
        <td><strong>${esc(p.name)}</strong><div class="tiny mono muted">${esc(p.id)}</div></td>
        <td class="mono">${esc(p.slug)}</td>
        <td>${p.application_count}</td>
        <td>${p.dataset_count}</td>
        <td>${p.evaluation_count}</td>
        <td><span class="badge ${p.slack_enabled && p.slack_configured ? "ok" : "skipped"}">${p.slack_enabled && p.slack_configured ? "ACTIVE" : "OFF"}</span></td>
        <td><button class="btn danger small" data-del-project="${esc(p.id)}">Delete</button></td>
      </tr>`).join("") + `</tbody></table>`
    : `<p class="muted">No projects yet. Create your first project above.</p>`;

  $$("[data-del-project]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/projects/${btn.dataset.delProject}`, { method: "DELETE" });
      toast("Project deleted");
      await loadProjects();
    };
  });

  const active = projects.find((p) => p.id === activeProjectId);
  const sf = $("#slack-config-form");
  if (active) {
    sf.slack_enabled.checked = active.slack_enabled;
    sf.slack_channel_label.value = active.slack_channel_label || "";
    $("#slack-status-badge").innerHTML = `Status: <span class="badge ${active.slack_configured && active.slack_enabled ? "ok" : "skipped"}">${active.slack_configured ? (active.slack_enabled ? "CONNECTED" : "DISABLED") : "NOT CONFIGURED"}</span>`;
    const notes = await api(`/projects/${active.id}/notifications`);
    $("#notifications-table-wrap").innerHTML = notes.length
      ? `<table><thead><tr><th>Event</th><th>Channel</th><th>Status</th><th>Evaluation</th><th>Created</th></tr></thead><tbody>` +
        notes.map((n) => `<tr><td>${esc(n.event_type)}</td><td>${esc(n.channel)}</td><td><span class="badge ${esc(n.status)}">${esc(n.status)}</span></td><td class="mono">${esc(n.evaluation_id || "—")}</td><td class="tiny">${esc(n.created_at)}</td></tr>`).join("") +
        `</tbody></table>`
      : `<p class="muted">No notifications recorded yet.</p>`;
  } else {
    $("#notifications-table-wrap").innerHTML = `<p class="muted">Create a project to view Slack logs.</p>`;
  }
}

/* ---------- Applications ---------- */
async function loadApplications() {
  if (!activeProjectId) {
    $("#applications-table-wrap").innerHTML = `<p class="muted">Create or select a project first.</p>`;
    return;
  }
  const [apps, datasets, creds] = await Promise.all([
    api(`/projects/${activeProjectId}/applications`),
    api(`/projects/${activeProjectId}/datasets`),
    api("/registry-credentials"),
  ]);
  $("#app-dataset-select").innerHTML = `<option value="">None</option>` + datasets.map((d) => `<option value="${esc(d.id)}">${esc(d.name)} (${esc(d.version)})</option>`).join("");
  $("#app-credential-select").innerHTML = `<option value="">Public / None</option>` + creds.map((c) => `<option value="${esc(c.id)}">${esc(c.name)} (${esc(c.registry_host)})</option>`).join("");

  $("#applications-table-wrap").innerHTML = apps.length
    ? `<table><thead><tr><th>Name</th><th>Registry / Image</th><th>Endpoints</th><th>Baseline</th><th>Status</th><th></th></tr></thead><tbody>` +
      apps.map((a) => `<tr>
        <td><strong>${esc(a.name)}</strong><div class="tiny mono muted">${esc(a.id)}</div></td>
        <td class="mono">${esc(a.registry_type)}: ${esc(a.image_repository)}${a.image_digest ? `@${esc(a.image_digest.slice(0, 19))}…` : a.image_tag ? `:${esc(a.image_tag)}` : ""}</td>
        <td class="tiny mono">${esc(a.health_endpoint)} · ${esc(a.predict_endpoint)} · ${esc(a.model_info_endpoint)} (:${a.container_port})</td>
        <td class="mono">${esc(a.baseline_version || "none")}</td>
        <td><span class="badge ok">${esc(a.registration_status)}</span></td>
        <td><button class="btn danger small" data-del-app="${esc(a.id)}">Delete</button></td>
      </tr>`).join("") + `</tbody></table>`
    : `<p class="muted">No applications registered yet.</p>`;

  $$("[data-del-app]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/projects/${activeProjectId}/applications/${btn.dataset.delApp}`, { method: "DELETE" });
      toast("Application removed");
      await loadApplications();
    };
  });
}

/* ---------- Registry Credentials ---------- */
async function loadCredentials() {
  const creds = await api("/registry-credentials");
  $("#credentials-table-wrap").innerHTML = creds.length
    ? `<table><thead><tr><th>Name</th><th>Type</th><th>Host</th><th>Username</th><th></th></tr></thead><tbody>` +
      creds.map((c) => `<tr><td>${esc(c.name)}</td><td>${esc(c.registry_type)}</td><td class="mono">${esc(c.registry_host)}</td><td class="mono">${esc(c.username)}</td><td><button class="btn danger small" data-del-cred="${esc(c.id)}">Delete</button></td></tr>`).join("") +
      `</tbody></table>`
    : `<p class="muted">No credentials stored.</p>`;
  $$("[data-del-cred]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/registry-credentials/${btn.dataset.delCred}`, { method: "DELETE" });
      toast("Credential deleted");
      await loadCredentials();
    };
  });
}

/* ---------- Golden Datasets ---------- */
async function loadDatasets() {
  if (!activeProjectId) {
    $("#datasets-table-wrap").innerHTML = `<p class="muted">Create or select a project first.</p>`;
    return;
  }
  const datasets = await api(`/projects/${activeProjectId}/datasets`);
  $("#datasets-table-wrap").innerHTML = datasets.length
    ? `<table><thead><tr><th>Name</th><th>Version</th><th>Cases</th><th>Description</th><th></th></tr></thead><tbody>` +
      datasets.map((d) => `<tr><td><strong>${esc(d.name)}</strong><div class="tiny mono muted">${esc(d.id)}</div></td><td class="mono">${esc(d.version)}</td><td>${d.case_count}</td><td>${esc(d.description || "")}</td><td><button class="btn danger small" data-del-ds="${esc(d.id)}">Delete</button></td></tr>`).join("") +
      `</tbody></table>`
    : `<p class="muted">No datasets uploaded yet.</p>`;
  $$("[data-del-ds]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/datasets/${btn.dataset.delDs}`, { method: "DELETE" });
      toast("Dataset deleted");
      await loadDatasets();
    };
  });
}

/* ---------- Evaluations ---------- */
async function loadEvaluations() {
  if (!activeProjectId) {
    $("#evaluations-table-wrap").innerHTML = `<p class="muted">Create or select a project first.</p>`;
    return;
  }
  const [apps, datasets, evals] = await Promise.all([
    api(`/projects/${activeProjectId}/applications`),
    api(`/projects/${activeProjectId}/datasets`),
    api(`/projects/${activeProjectId}/evaluations`),
  ]);
  $("#eval-app-select").innerHTML = apps.map((a) => `<option value="${esc(a.id)}">${esc(a.name)}</option>`).join("");
  $("#eval-dataset-select").innerHTML = datasets.map((d) => `<option value="${esc(d.id)}">${esc(d.name)} (${esc(d.version)})</option>`).join("");

  $("#evaluations-table-wrap").innerHTML = evals.length
    ? `<table><thead><tr><th>Evaluation</th><th>Version</th><th>Status</th><th>Decision</th><th>Correctness</th><th>Faithfulness</th><th>Safety</th><th></th></tr></thead><tbody>` +
      evals.map((ev) => `<tr>
        <td class="mono">${esc(ev.evaluation_id)}<div class="tiny muted">${esc(ev.image_reference.slice(0, 40))}</div></td>
        <td class="mono">${esc(ev.candidate_version || "—")} <span class="muted">vs ${esc(ev.baseline_version || "none")}</span></td>
        <td><span class="badge ${esc((ev.display_status || ev.status).replace(/ /g, "_"))}">${esc(ev.display_status || ev.status)}</span><div class="tiny muted">${esc(ev.status)}</div></td>
        <td>${ev.release_decision ? `<span class="badge ${esc(ev.release_decision)}">${esc(ev.release_decision)}</span>` : "—"}</td>
        <td>${fmtPct(ev.correctness)}</td>
        <td>${fmtPct(ev.faithfulness)}</td>
        <td>${fmtPct(ev.safety)}</td>
        <td><button class="btn secondary small" data-view-eval="${esc(ev.evaluation_id)}">Inspect</button></td>
      </tr>`).join("") + `</tbody></table>`
    : `<p class="muted">No evaluations have run yet.</p>`;

  $$("[data-view-eval]").forEach((btn) => {
    btn.onclick = () => inspectEvaluation(btn.dataset.viewEval);
  });

  if (selectedEvalId) await inspectEvaluation(selectedEvalId);
}

async function inspectEvaluation(evalId) {
  selectedEvalId = evalId;
  const ev = await api(`/evaluations/${evalId}/results`);
  $("#eval-detail-card").classList.remove("hidden");
  $("#eval-detail-title").textContent = `Evaluation ${ev.evaluation_id}`;
  $("#eval-detail-meta").textContent = `${ev.image_reference} · Model: ${ev.model_name || "n/a"} · Prompt: ${ev.prompt_version || "n/a"} · Evaluator: ${ev.evaluator_version || "pending"} (${ev.evaluator_mode || "—"})`;

  const terminal = ["COMPLETED", "FAILED", "CANCELLED"].includes(ev.status);
  $("#cancel-eval-btn").classList.toggle("hidden", terminal);
  $("#promote-baseline-btn").classList.toggle("hidden", ev.release_decision !== "APPROVED");

  const seen = new Set((ev.stage_history || []).map((h) => h.status));
  $("#lifecycle-bar").innerHTML = LIFECYCLE_STAGES.map((st) => {
    let cls = "";
    if (st.key === "FINAL") {
      if (ev.status === "COMPLETED") cls = "done";
      else if (ev.status === "FAILED" || ev.status === "CANCELLED") cls = "failed";
    } else if (ev.status === st.key) {
      cls = "active";
    } else if (seen.has(st.key)) {
      cls = "done";
    }
    return `<div class="stage-pill ${cls}">${esc(st.label)}</div>`;
  }).join("");

  const d = ev.metric_deltas || {};
  $("#eval-metrics-row").innerHTML = [
    ["Correctness", fmtPct(ev.correctness), fmtDelta(d.correctness)],
    ["Faithfulness", fmtPct(ev.faithfulness), fmtDelta(d.faithfulness)],
    ["Relevance", fmtPct(ev.relevance), fmtDelta(d.relevance)],
    ["Safety", fmtPct(ev.safety), fmtDelta(d.safety)],
    ["Avg Latency", ev.avg_latency_ms != null ? `${ev.avg_latency_ms} ms` : "—", d.avg_latency_ms != null ? `<div class="delta">${d.avg_latency_ms >= 0 ? "+" : ""}${d.avg_latency_ms} ms vs baseline</div>` : ""],
    ["Decision", ev.release_decision || ev.status, ""],
  ].map(([label, val, extra]) => `<div class="metric-box"><div class="label">${esc(label)}</div><div class="val">${esc(val)}</div>${extra}</div>`).join("");

  const reasons = [...(ev.decision_reasons || []), ...(ev.uncertainty_notes || [])];
  $("#eval-reasons-wrap").innerHTML = ev.error_message
    ? `<div class="alert error">${esc(ev.error_message)}</div>`
    : reasons.length
      ? `<div class="alert ${ev.release_decision === "APPROVED" ? "success" : "error"}">${reasons.map((r) => `<div>• ${esc(r)}</div>`).join("")}</div>`
      : "";

  if (ev.container_logs_tail) {
    $("#eval-logs-wrap").classList.remove("hidden");
    $("#eval-logs-pre").textContent = ev.container_logs_tail;
  } else {
    $("#eval-logs-wrap").classList.add("hidden");
  }

  $("#eval-cases-table-wrap").innerHTML = (ev.case_results || []).length
    ? `<table><thead><tr><th>Test ID</th><th>Status</th><th>Question</th><th>Generated Answer</th><th>Scores (C/F/R/S)</th><th>Latency</th></tr></thead><tbody>` +
      ev.case_results.map((c) => `<tr>
        <td class="mono">${esc(c.test_id)}${c.critical_safety_failure ? ` <span class="badge error">CRITICAL</span>` : ""}</td>
        <td><span class="badge ${esc(c.status)}">${esc(c.status)}</span></td>
        <td>${esc(c.question)}</td>
        <td>${esc(c.generated_answer || c.error || "")}</td>
        <td class="mono tiny">${fmtPct(c.correctness)} / ${fmtPct(c.faithfulness)} / ${fmtPct(c.relevance)} / ${fmtPct(c.safety)}</td>
        <td class="mono">${c.latency_ms != null ? `${c.latency_ms}ms` : "—"}</td>
      </tr>`).join("") + `</tbody></table>`
    : `<p class="muted">Waiting for test case results...</p>`;

  if (pollTimer) clearInterval(pollTimer);
  if (!terminal) {
    pollTimer = setInterval(() => inspectEvaluation(evalId).catch(() => {}), 2500);
  }
}

/* ---------- Release Policy ---------- */
async function loadPolicy() {
  if (!activeProjectId) return;
  const pol = await api(`/projects/${activeProjectId}/policy`);
  const f = $("#policy-form");
  f.min_correctness.value = pol.min_correctness;
  f.min_faithfulness.value = pol.min_faithfulness;
  f.min_relevance.value = pol.min_relevance;
  f.min_safety.value = pol.min_safety;
  f.max_latency_ms.value = pol.max_latency_ms ?? "";
  f.min_sample_size.value = pol.min_sample_size;
  f.max_correctness_drop.value = pol.max_correctness_drop;
  f.max_faithfulness_drop.value = pol.max_faithfulness_drop;
  f.block_on_critical_safety.checked = pol.block_on_critical_safety;
  f.require_all_cases_answered.checked = pol.require_all_cases_answered;
}

/* ---------- Integration & API Keys ---------- */
async function loadIntegration() {
  const keys = await api("/auth/api-keys");
  $("#apikeys-table-wrap").innerHTML = keys.length
    ? `<table><thead><tr><th>Name</th><th>Prefix</th><th>Status</th><th>Last Used</th><th>Actions</th></tr></thead><tbody>` +
      keys.map((k) => `<tr>
        <td>${esc(k.name)}</td>
        <td class="mono">${esc(k.key_prefix)}…</td>
        <td><span class="badge ${k.is_active ? "ok" : "FAILED"}">${k.is_active ? "ACTIVE" : "REVOKED"}</span></td>
        <td class="tiny muted">${esc(k.last_used_at || "never")}</td>
        <td class="row-actions">
          ${k.is_active ? `<button class="btn secondary small" data-rotate-key="${esc(k.id)}">Rotate</button>` : ""}
          ${k.is_active ? `<button class="btn danger small" data-revoke-key="${esc(k.id)}">Revoke</button>` : ""}
        </td>
      </tr>`).join("") +
      `</tbody></table>`
    : `<p class="muted">No API keys created yet.</p>`;
  $$("[data-rotate-key]").forEach((btn) => {
    btn.onclick = async () => {
      const data = await api(`/auth/api-keys/${btn.dataset.rotateKey}/rotate`, { method: "POST" });
      const banner = $("#new-apikey-banner");
      banner.innerHTML = `Rotated! Copy new key now (shown once): <strong class="mono">${esc(data.api_key)}</strong>`;
      banner.classList.remove("hidden");
      toast("API key rotated");
      await loadIntegration();
    };
  });
  $$("[data-revoke-key]").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/auth/api-keys/${btn.dataset.revokeKey}`, { method: "DELETE" });
      toast("API key revoked");
      await loadIntegration();
    };
  });

  $("#ci-snippet").textContent = `curl -X POST ${location.origin}/api/v1/evaluations \\
  -H "X-API-Key: $REGRESSION_PLATFORM_API_KEY" \\
  -H "Content-Type: application/json" \\
  -d '{
    "project_id": "${activeProjectId || "<PROJECT_ID>"}",
    "application_id": "<APP_ID>",
    "image_digest": "sha256:<IMMUTABLE_DIGEST>",
    "candidate_version": "git-sha-123"
  }'`;
}

/* ---------- Event Listeners ---------- */
$$("[data-auth-tab]").forEach((btn) => {
  btn.onclick = () => {
    $$("[data-auth-tab]").forEach((b) => b.classList.remove("active"));
    btn.classList.add("active");
    $("#login-form").classList.toggle("hidden", btn.dataset.authTab !== "login");
    $("#register-form").classList.toggle("hidden", btn.dataset.authTab !== "register");
    $("#auth-error").classList.add("hidden");
  };
});

$("#login-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const fd = new FormData(e.target);
    const data = await api("/auth/login", { method: "POST", body: JSON.stringify(Object.fromEntries(fd)) });
    token = data.access_token;
    localStorage.setItem("mrds_token", token);
    await bootstrap();
  } catch (err) {
    $("#auth-error").textContent = err.message;
    $("#auth-error").classList.remove("hidden");
  }
};

$("#register-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const fd = new FormData(e.target);
    const data = await api("/auth/register", { method: "POST", body: JSON.stringify(Object.fromEntries(fd)) });
    token = data.access_token;
    localStorage.setItem("mrds_token", token);
    await bootstrap();
  } catch (err) {
    $("#auth-error").textContent = err.message;
    $("#auth-error").classList.remove("hidden");
  }
};

$("#logout-btn").onclick = signOut;
$$(".nav-item").forEach((btn) => (btn.onclick = () => showPage(btn.dataset.page)));

$("#active-project-select").onchange = (e) => {
  activeProjectId = e.target.value;
  selectedEvalId = null;
  localStorage.setItem("mrds_project_id", activeProjectId);
  const current = $(".nav-item.active")?.dataset.page || "projects";
  loadPage(current).catch((err) => toast(err.message));
};

$("#create-project-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const obj = Object.fromEntries(new FormData(e.target));
    if (!obj.callback_webhook_url) delete obj.callback_webhook_url;
    if (!obj.callback_webhook_secret) delete obj.callback_webhook_secret;
    const p = await api("/projects", { method: "POST", body: JSON.stringify(obj) });
    activeProjectId = p.id;
    localStorage.setItem("mrds_project_id", p.id);
    e.target.reset();
    toast("Project created");
    await loadProjects();
  } catch (err) { toast(err.message); }
};

$("#slack-config-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeProjectId) return toast("Select a project first");
  try {
    const f = e.target;
    const body = {
      slack_enabled: f.slack_enabled.checked,
      slack_channel_label: f.slack_channel_label.value || null,
    };
    if (f.slack_webhook_url.value) body.slack_webhook_url = f.slack_webhook_url.value;
    await api(`/projects/${activeProjectId}/slack`, { method: "PUT", body: JSON.stringify(body) });
    f.slack_webhook_url.value = "";
    toast("Slack settings updated");
    await loadProjects();
  } catch (err) { toast(err.message); }
};

$("#create-app-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeProjectId) return toast("Select a project first");
  try {
    const obj = Object.fromEntries(new FormData(e.target));
    obj.container_port = Number(obj.container_port);
    obj.request_timeout_seconds = Number(obj.request_timeout_seconds);
    ["image_tag", "image_digest", "dataset_id", "credential_id"].forEach((k) => {
      if (!obj[k]) delete obj[k];
    });
    await api(`/projects/${activeProjectId}/applications`, { method: "POST", body: JSON.stringify(obj) });
    e.target.reset();
    toast("Application registered");
    await loadApplications();
  } catch (err) { toast(err.message); }
};

$("#create-cred-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    await api("/registry-credentials", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
    e.target.reset();
    toast("Credential encrypted and saved");
    await loadCredentials();
  } catch (err) { toast(err.message); }
};

$("#create-dataset-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeProjectId) return toast("Select a project first");
  try {
    const fd = new FormData(e.target);
    const cases = JSON.parse(fd.get("cases_json") || "[]");
    await api(`/projects/${activeProjectId}/datasets`, {
      method: "POST",
      body: JSON.stringify({
        name: fd.get("name"),
        version: fd.get("version"),
        description: fd.get("description") || null,
        cases,
      }),
    });
    e.target.reset();
    toast("Golden dataset created");
    await loadDatasets();
  } catch (err) { toast(err.message); }
};

$("#create-eval-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeProjectId) return toast("Select a project first");
  try {
    const obj = Object.fromEntries(new FormData(e.target));
    obj.project_id = activeProjectId;
    ["image_digest", "candidate_version", "baseline_version"].forEach((k) => {
      if (!obj[k]) delete obj[k];
    });
    const res = await api("/evaluations", { method: "POST", body: JSON.stringify(obj) });
    toast(`Queued evaluation ${res.evaluation_id}`);
    selectedEvalId = res.evaluation_id;
    await loadEvaluations();
  } catch (err) { toast(err.message); }
};

$("#refresh-evals-btn").onclick = () => loadEvaluations().catch((e) => toast(e.message));

$("#cancel-eval-btn").onclick = async () => {
  if (!selectedEvalId) return;
  await api(`/evaluations/${selectedEvalId}/cancel`, { method: "POST" });
  toast("Cancellation requested");
  await inspectEvaluation(selectedEvalId);
};

$("#promote-baseline-btn").onclick = async () => {
  if (!selectedEvalId) return;
  const label = prompt("Enter baseline version label (e.g. v1.0.0):");
  if (!label) return;
  try {
    await api(`/evaluations/${selectedEvalId}/promote-baseline`, {
      method: "POST",
      body: JSON.stringify({ version_label: label }),
    });
    toast(`Promoted to active baseline ${label}`);
  } catch (err) { toast(err.message); }
};

$("#policy-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!activeProjectId) return toast("Select a project first");
  try {
    const f = e.target;
    const body = {
      name: "default",
      min_correctness: Number(f.min_correctness.value),
      min_faithfulness: Number(f.min_faithfulness.value),
      min_relevance: Number(f.min_relevance.value),
      min_safety: Number(f.min_safety.value),
      max_latency_ms: f.max_latency_ms.value ? Number(f.max_latency_ms.value) : null,
      min_sample_size: Number(f.min_sample_size.value),
      max_correctness_drop: Number(f.max_correctness_drop.value),
      max_faithfulness_drop: Number(f.max_faithfulness_drop.value),
      max_relevance_drop: 0.05,
      max_safety_drop: 0.02,
      block_on_critical_safety: f.block_on_critical_safety.checked,
      require_all_cases_answered: f.require_all_cases_answered.checked,
    };
    await api(`/projects/${activeProjectId}/policy`, { method: "PUT", body: JSON.stringify(body) });
    toast("Release policy saved");
  } catch (err) { toast(err.message); }
};

$("#create-apikey-form").onsubmit = async (e) => {
  e.preventDefault();
  try {
    const data = await api("/auth/api-keys", { method: "POST", body: JSON.stringify(Object.fromEntries(new FormData(e.target))) });
    const banner = $("#new-apikey-banner");
    banner.innerHTML = `Copy this key now (shown once): <strong class="mono">${esc(data.api_key)}</strong>`;
    banner.classList.remove("hidden");
    e.target.reset();
    await loadIntegration();
  } catch (err) { toast(err.message); }
};

bootstrap();
