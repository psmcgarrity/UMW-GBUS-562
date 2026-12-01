// ABC Consulting annual review tool - page logic (no external libraries).
"use strict";

const $ = (sel) => document.querySelector(sel);
const when = (iso) => (iso ? new Date(iso).toLocaleString([], { dateStyle: "medium", timeStyle: "short" }) : "");
let employees = [];
let empDocs = {}, mgrDocs = {};
let mgrSelected = null, mgrData = null;

async function api(url, options = {}) {
  const resp = await fetch(url, options);
  let body = {};
  try { body = await resp.json(); } catch { /* empty */ }
  if (!resp.ok) throw new Error(body.error || `Request failed (${resp.status})`);
  return body;
}

function showError(el, message) {
  el.textContent = message || "";
  el.hidden = !message;
}

// ------------------------------------------------------------ tabs

function selectTab(name) {
  for (const t of ["employee", "manager"]) {
    $(`#tab-${t}`).setAttribute("aria-selected", String(t === name));
    $(`#panel-${t}`).hidden = t !== name;
  }
  refreshEmployees().then(() => (name === "employee" ? loadEmployee() : renderQueue()));
}
$("#tab-employee").addEventListener("click", () => selectTab("employee"));
$("#tab-manager").addEventListener("click", () => selectTab("manager"));

// ------------------------------------------------------------ documents (packet / final review)

function wrapChecks(container) {
  // Put the final review's "Checks for the manager" section in a highlighted box.
  const h = [...container.querySelectorAll("h2")].find((x) =>
    x.textContent.startsWith("Checks for the manager") || x.textContent.startsWith("Held by the guardrails"));
  if (!h) return;
  const box = document.createElement("div");
  box.className = "checks" + (/No warnings/.test(h.nextElementSibling?.textContent || "") ? " clear" : "");
  h.before(box);
  let node = h;
  while (node && !(node !== h && node.tagName === "H2")) {
    const next = node.nextElementSibling;
    box.appendChild(node);
    node = next;
  }
}

function showDoc(prefix, docs, which) {
  const tabs = $(`#${prefix}-doc-tabs`);
  const article = $(`#${prefix}-doc`);
  tabs.hidden = !docs.packet && !docs.final;
  for (const b of tabs.querySelectorAll("button")) {
    b.disabled = !docs[b.dataset.doc];
    b.setAttribute("aria-pressed", String(b.dataset.doc === which));
  }
  if (docs[which]) {
    article.innerHTML = docs[which]; // HTML is built and escaped by the server
    wrapChecks(article);
  }
}
for (const prefix of ["emp", "mgr"]) {
  $(`#${prefix}-doc-tabs`).addEventListener("click", (ev) => {
    const b = ev.target.closest("button");
    if (b && !b.disabled) showDoc(prefix, prefix === "emp" ? empDocs : mgrDocs, b.dataset.doc);
  });
}

// ------------------------------------------------------------ background jobs

function runJob(jobId, panel, onDone, onError) {
  panel.hidden = false;
  const tick = async () => {
    let j;
    try { j = await api(`/api/jobs/${jobId}`); } catch (e) { onError(e.message); panel.hidden = true; return; }
    const mins = Math.floor(j.elapsed / 60), secs = String(j.elapsed % 60).padStart(2, "0");
    panel.innerHTML = "";
    const h = document.createElement("h3");
    h.textContent = j.state === "running" ? `Working… ${mins}:${secs}` : `Finished in ${j.seconds} s`;
    const ol = document.createElement("ol");
    j.steps.forEach((s, i) => {
      const li = document.createElement("li");
      li.textContent = s;
      if (j.state === "running" && i === j.steps.length - 1) li.className = "current";
      ol.appendChild(li);
    });
    if (!j.steps.length) { const li = document.createElement("li"); li.textContent = "Starting"; li.className = "current"; ol.appendChild(li); }
    panel.append(h, ol);
    if (j.state === "running") setTimeout(tick, 2000);
    else if (j.state === "done") { panel.hidden = true; onDone(); }
    else { panel.hidden = true; onError(j.error); }
  };
  tick();
}

// ------------------------------------------------------------ employee tab

async function refreshEmployees() {
  employees = await api("/api/employees");
  const sel = $("#emp-select");
  const current = sel.value;
  sel.innerHTML = "";
  for (const e of employees) {
    const o = document.createElement("option");
    o.value = e.employee_id;
    o.textContent = `${e.employee_id} – ${e.name} (${e.level}, ${e.track})`;
    sel.appendChild(o);
  }
  if (current) sel.value = current;
}

function statusText(s, manager) {
  if (s.packet === "none") return "No draft yet.";
  let t = s.packet === "sent" ? `Sent to ${manager} on ${when(s.sent_at)}.`
    : s.packet === "held" ? `Draft generated ${when(s.generated_at)} and held by the guardrails (see the top of the draft).`
    : `Draft generated ${when(s.generated_at)}; not sent yet.`;
  if (s.final !== "none") t += s.final_stale ? " A final review exists for an earlier draft." : ` Final review: ${s.final}.`;
  return t;
}

const FEEDBACK = [8, 9, 10];

function buildSelfAssessment(questions, answers, onFile) {
  const box = $("#sa-questions");
  box.innerHTML = "";
  questions.forEach((q, i) => {
    const n = i + 1;
    const div = document.createElement("div");
    div.className = "question" + (FEEDBACK.includes(n) ? " feedback" : "");
    const label = document.createElement("label");
    const num = document.createElement("span"); num.className = "num"; num.textContent = `${n}.`;
    label.append(num, q);
    div.appendChild(label);
    const value = (answers && answers[n]) || "";
    if (n === questions.length) { // the 1-5 scale
      label.id = `sa-label-${n}`;
      const scale = document.createElement("div");
      scale.className = "scale"; scale.setAttribute("role", "radiogroup"); scale.setAttribute("aria-labelledby", label.id);
      for (let s = 1; s <= 5; s++) {
        const l = document.createElement("label");
        const r = document.createElement("input");
        r.type = "radio"; r.name = `sa_${n}`; r.value = String(s); r.checked = value === String(s);
        l.append(r, String(s));
        scale.appendChild(l);
      }
      const ends = document.createElement("span"); ends.className = "ends";
      const lo = document.createElement("span"); lo.textContent = "1 = not at all likely";
      const hi = document.createElement("span"); hi.textContent = "5 = extremely likely";
      ends.append(lo, hi);
      scale.appendChild(ends);
      div.appendChild(scale);
    } else {
      const ta = document.createElement("textarea");
      ta.id = `sa_${n}`; ta.name = `sa_${n}`; ta.rows = 3; ta.value = value;
      label.htmlFor = ta.id;
      div.appendChild(ta);
    }
    box.appendChild(div);
  });
  $("#sa-note").textContent = answers ? "Your saved answers are filled in; edit them as needed."
    : onFile ? "Your current self-assessment on file is free-form. Answering these questions replaces it; leave them all empty to keep it."
    : "Answer all ten questions.";
  updateSaCount();
}

function updateSaCount() {
  const total = document.querySelectorAll("#sa-questions .question").length;
  let done = 0;
  for (let n = 1; n <= total; n++) {
    const el = document.querySelector(`[name="sa_${n}"]${n === total ? ":checked" : ""}`);
    if (el && el.value.trim()) done++;
  }
  const c = $("#sa-count");
  c.textContent = `(${done} of ${total} answered)`;
  c.className = "count" + (done === total ? " done" : "");
}
$("#sa-questions").addEventListener("input", updateSaCount);
$("#sa-questions").addEventListener("change", updateSaCount);

async function loadEmployee() {
  const id = $("#emp-select").value;
  if (!id) return;
  showError($("#emp-error"), "");
  const d = await api(`/api/employee/${id}`);
  $("#resume-current").textContent = d.resume ? `Current: ${d.resume.name} (updated ${d.resume.updated})` : "No resume on file.";
  $("#resume").value = "";
  $("#sa-file").value = "";
  buildSelfAssessment(d.sa_questions, d.sa_answers, d.sa_on_file);
  const r = d.last_request || {};
  $("#target").value = r.target_role || "";
  $("#hours").value = r.hours_per_week ?? "";
  $("#budget").value = r.budget_per_year ?? "";
  $("#emp-status").textContent = statusText(d.status, d.profile.manager);
  empDocs = { packet: d.packet_html, final: d.status.final_stale ? null : d.final_html };
  $("#emp-actions").hidden = !d.packet_html;
  $("#send").disabled = d.status.packet === "sent";
  $("#send").textContent = d.status.packet === "held" ? "Send anyway…" : "Send to manager";
  $("#send").dataset.held = String(d.status.packet === "held");
  $("#send-note").textContent = d.status.packet === "sent" ? "In your manager's queue."
    : d.status.packet === "held" ? "Regenerating is recommended." : "";
  if (empDocs.packet || empDocs.final) showDoc("emp", empDocs, empDocs.final ? "final" : "packet");
  else { $("#emp-doc-tabs").hidden = true; $("#emp-doc").innerHTML = '<p class="empty">No draft yet. Fill in the form and press <strong>Generate draft</strong>.</p>'; }
}
$("#emp-select").addEventListener("change", loadEmployee);

$("#emp-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const id = $("#emp-select").value;
  const err = $("#emp-error");
  showError(err, "");
  if (!$("#target").value.trim() || $("#hours").value === "" || $("#budget").value === "") {
    showError(err, "Please give your five-year target role, hours a week and yearly budget.");
    return;
  }
  const btn = $("#generate");
  btn.disabled = true;
  try {
    const { job_id } = await api(`/api/employee/${id}/generate`, { method: "POST", body: new FormData($("#emp-form")) });
    runJob(job_id, $("#emp-progress"),
      async () => { btn.disabled = false; await refreshEmployees(); await loadEmployee(); showDoc("emp", empDocs, "packet"); },
      (msg) => { btn.disabled = false; showError(err, msg); });
  } catch (e) {
    btn.disabled = false;
    showError(err, e.message);
  }
});

$("#send").addEventListener("click", async () => {
  const held = $("#send").dataset.held === "true";
  if (held && !window.confirm("This draft was held by the guardrails. Send it anyway? Your manager will see why it was held.")) return;
  try {
    await api(`/api/employee/${$("#emp-select").value}/send`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ send_held: held }),
    });
    await refreshEmployees();
    await loadEmployee();
  } catch (e) { showError($("#emp-error"), e.message); }
});

// ------------------------------------------------------------ manager tab

function badgeFor(s) {
  if (s.final === "none") return ["waiting", "Waiting for your review"];
  if (s.final_stale) return ["waiting", "New draft since your review"];
  return s.final === "ready to share" ? ["ok", "Final: ready to share"] : ["check", "Final: check before sharing"];
}

function renderQueue() {
  const ul = $("#queue");
  ul.innerHTML = "";
  const sent = employees.filter((e) => e.status.packet === "sent");
  if (!sent.length) {
    const li = document.createElement("li");
    li.className = "empty";
    li.textContent = "No packets yet.";
    ul.appendChild(li);
  }
  for (const e of sent) {
    const li = document.createElement("li");
    const b = document.createElement("button");
    b.type = "button";
    b.setAttribute("aria-pressed", String(e.employee_id === mgrSelected));
    const [cls, text] = badgeFor(e.status);
    const name = document.createElement("span"); name.className = "name"; name.textContent = `${e.name} (${e.employee_id})`;
    const meta = document.createElement("span"); meta.className = "meta";
    meta.textContent = `${e.level}, ${e.track} · wants: ${e.status.target_role} · sent ${when(e.status.sent_at)}`;
    const badge = document.createElement("span"); badge.className = `badge ${cls}`; badge.textContent = text;
    b.append(name, meta, badge);
    b.addEventListener("click", () => loadManager(e.employee_id));
    li.appendChild(b);
    ul.appendChild(li);
  }
  if (mgrSelected && !sent.some((e) => e.employee_id === mgrSelected)) { mgrSelected = null; $("#mgr-form").hidden = true; }
}

function updateMeritHint() {
  if (!mgrData) return;
  const range = mgrData.merit[$("#rating").value];
  const pct = parseFloat($("#raise").value);
  const hint = $("#merit-hint");
  if (!range) { hint.textContent = ""; return; }
  hint.textContent = `ABC's merit range for this rating: ${range[0]}–${range[1]}%.`;
  if (!Number.isNaN(pct) && (pct < range[0] || pct > range[1])) hint.textContent += " This raise is outside it and will be flagged.";
}
$("#rating").addEventListener("change", updateMeritHint);
$("#raise").addEventListener("input", updateMeritHint);

async function loadManager(id) {
  mgrSelected = id;
  renderQueue();
  showError($("#mgr-error"), "");
  mgrData = await api(`/api/manager/${id}`);
  const f = mgrData.form || {};
  const rating = $("#rating");
  rating.innerHTML = '<option value="">Choose a rating</option>';
  for (const r of mgrData.ratings) {
    const o = document.createElement("option");
    o.value = r;
    o.textContent = r === mgrData.suggested_rating ? `${r} (employee's suggestion)` : r;
    rating.appendChild(o);
  }
  rating.value = mgrData.ratings.find((r) => r.toLowerCase() === (f.rating || "").toLowerCase()) || "";
  $("#rating-hint").textContent = `The employee's draft suggested: ${mgrData.suggested_rating}.`;
  $("#raise").value = (f.raise_pct || "").replace("%", "");
  const dec = $("#decisions");
  dec.innerHTML = "";
  for (const d of mgrData.decisions) {
    const label = document.createElement("label");
    const input = document.createElement("input");
    input.type = "radio"; input.name = "plan_decision"; input.value = d;
    input.checked = (f.plan_decision || "").toLowerCase() === d;
    label.append(input, ` ${d[0].toUpperCase()}${d.slice(1)}`);
    dec.appendChild(label);
  }
  $("#year-comments").value = f.year_comments || "";
  $("#plan-comments").value = f.plan_comments || "";
  updateMeritHint();
  $("#mgr-form").hidden = false;
  mgrDocs = { packet: mgrData.packet_html, final: mgrData.status.final_stale ? null : mgrData.final_html };
  showDoc("mgr", mgrDocs, mgrDocs.final ? "final" : "packet");
}

$("#mgr-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const err = $("#mgr-error");
  showError(err, "");
  const body = {
    rating: $("#rating").value,
    raise_pct: $("#raise").value,
    plan_decision: document.querySelector('input[name="plan_decision"]:checked')?.value || "",
    year_comments: $("#year-comments").value,
    plan_comments: $("#plan-comments").value,
  };
  const btn = $("#finalize");
  btn.disabled = true;
  try {
    const { job_id } = await api(`/api/manager/${mgrSelected}/finalize`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
    });
    runJob(job_id, $("#mgr-progress"),
      async () => { btn.disabled = false; await refreshEmployees(); await loadManager(mgrSelected); showDoc("mgr", mgrDocs, "final"); },
      (msg) => { btn.disabled = false; showError(err, msg); });
  } catch (e) {
    btn.disabled = false;
    showError(err, e.message);
  }
});

// ------------------------------------------------------------ start
refreshEmployees().then(loadEmployee).catch((e) => showError($("#emp-error"), e.message));
