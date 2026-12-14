// InboxFlow review page: list the queue, show one draft, approve or reject it.
const $ = (sel) => document.querySelector(sel);
let tab = "pending";
let selected = null;
let items = [];

const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const label = (s) => String(s).replace(/_/g, " ");

async function api(path, opts = {}) {
  const headers = { "Content-Type": "application/json" };
  const token = localStorage.getItem("inboxflow-token");
  if (token) headers.Authorization = `Bearer ${token}`;
  const r = await fetch(path, { ...opts, headers });
  if (r.status === 401) { $("#tokenRow").hidden = false; throw new Error("This service needs an API token."); }
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.detail || `HTTP ${r.status}`);
  return data;
}

function toast(msg) {
  const t = document.createElement("div");
  t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
  setTimeout(() => t.remove(), 3500);
}

async function refresh() {
  try {
    const health = await api("/api/health");
    $("#provider").textContent = `Model: ${health.provider}${health.provider === "mock" ? " (offline, no API key)" : ""}`;
    const s = await api("/api/stats");
    const d = s.drafts || {};
    $("#stats").innerHTML = [["pending", "to review"], ["approved", "approved"], ["sent", "sent"], ["rejected", "rejected"]]
      .map(([k, l]) => `<div class="stat"><b>${d[k] || 0}</b><span>${l}</span></div>`).join("");
    if (tab === "alerts") {
      items = (await api("/api/alerts")).alerts;
    } else {
      items = (await api(`/api/drafts?status=${tab}`)).drafts;
    }
    renderList();
  } catch (e) { $("#list").innerHTML = `<li class="muted">${esc(e.message)}</li>`; }
}

function renderList() {
  if (!items.length) { $("#list").innerHTML = `<li class="muted">Nothing here yet</li>`; return; }
  $("#list").innerHTML = items.map((it, i) => {
    if (tab === "alerts") {
      return `<li data-i="${i}" class="${selected === it.id ? "active" : ""}"><div class="who"><span>${esc(it.title)}</span><span class="pill ${it.kind === "security" ? "security" : "high"}">${esc(label(it.kind))}</span></div><div class="subj">${esc(it.at)}</div></li>`;
    }
    const t = it.triage;
    return `<li data-i="${i}" class="${selected === it.id ? "active" : ""}">
      <div class="who"><span>${esc(it.to_name || it.to)}</span><span class="pill ${t.route}">${t.route === "escalate" ? "escalated" : esc(t.urgency)}</span></div>
      <div class="subj">${esc(it.email.subject)}</div></li>`;
  }).join("");
  document.querySelectorAll("#list li[data-i]").forEach((li) => li.addEventListener("click", () => show(items[+li.dataset.i])));
}

function show(it) {
  selected = it.id;
  renderList();
  if (tab === "alerts") return showAlert(it);
  const t = it.triage, e = it.email;
  const flags = t.flags.map((f) => `<span class="pill flag">${esc(label(f))}</span>`).join("");
  const reasons = t.reasons.map((r) => `<div class="reason ${t.route === "escalate" ? "bad" : ""}">${esc(r)}</div>`).join("");
  const pending = it.status === "pending";
  $("#main").innerHTML = `
    <div class="head"><div>
      <h1>${esc(e.subject || "(no subject)")}</h1>
      <span class="pill cat">${esc(label(t.category))}</span><span class="pill ${t.urgency}">${esc(t.urgency)} urgency</span>
      <span class="pill ${t.route}">route: ${esc(t.route)}</span><span class="pill">${esc(t.sentiment)}</span>
      <span class="pill">team: ${esc(t.team)}</span><span class="pill ${it.status}">${esc(it.status)}</span>
    </div></div>
    <div class="grid">
      <div class="card"><h3>Incoming email</h3>
        <div class="meta">From <b>${esc(e.from_name)}</b> &lt;${esc(e.from_email)}&gt; · via ${esc(e.source)}</div>
        <div class="mail">${esc(e.body)}</div>
      </div>
      <div class="card"><h3>AI triage</h3>
        <p style="margin-top:0">${esc(t.summary)}</p>
        <dl class="kv">
          <dt>Orders</dt><dd>${esc(t.entities.order_ids.join(", ") || "none")}</dd>
          <dt>Amounts</dt><dd>${esc(t.entities.amounts.join(", ") || "none")}</dd>
          <dt>Confidence</dt><dd>${Math.round(t.confidence * 100)}%</dd>
          <dt>Model</dt><dd>${esc(t.provider)}</dd>
        </dl>
        ${flags ? `<div>${flags}</div>` : ""}${reasons}
      </div>
    </div>
    <div class="card ${pending ? "review" : ""}"><h3>${pending ? "Draft reply: edit, then approve or reject" : "Reply"}</h3>
      <div class="meta">To ${esc(it.to)} · ${esc(it.subject)}</div>
      ${pending ? `<textarea id="reply" rows="9">${esc(it.reply)}</textarea>
      <div class="actions">
        <button class="primary" id="approve">Approve and send</button>
        <button class="reject" id="reject">Reject</button>
        <span class="note">Approving hands the reply to the n8n send workflow. Nothing is sent before this.</span>
      </div>` : `<div class="mail">${esc(it.reply)}</div>${it.reject_reason ? `<div class="reason bad">Rejected: ${esc(it.reject_reason)}</div>` : ""}${it.send_error ? `<div class="reason bad">Hand-off to n8n failed: ${esc(it.send_error)}</div>` : ""}`}
    </div>
    <div class="card"><h3>History</h3><ul class="history">${it.history.map((h) => `<li>${esc(h.at)} · <b>${esc(label(h.event))}</b> by ${esc(h.by)}${h.reason ? ` · ${esc(h.reason)}` : ""}${h.detail ? ` · ${esc(h.detail)}` : ""}</li>`).join("")}</ul></div>`;
  if (pending) {
    $("#approve").onclick = () => act(it, "approve", { reviewer: reviewer(), edited_reply: $("#reply").value });
    $("#reject").onclick = () => {
      const reason = prompt("Why reject this draft? (saved in the history)");
      if (reason) act(it, "reject", { reviewer: reviewer(), reason });
    };
  }
}

function showAlert(a) {
  $("#main").innerHTML = `<div class="head"><div><h1>${esc(a.title)}</h1>
    <span class="pill ${a.kind === "security" ? "security" : "high"}">${esc(label(a.kind))}</span><span class="pill">${esc(a.at)}</span></div></div>
    <div class="card"><h3>Details</h3><pre class="mail">${esc(JSON.stringify(a.detail, null, 2))}</pre></div>`;
}

const reviewer = () => $("#reviewer").value.trim() || "reviewer";

async function act(it, action, body) {
  document.querySelectorAll(".actions button").forEach((b) => (b.disabled = true));
  try {
    const res = await api(`/api/drafts/${it.id}/${action}`, { method: "POST", body: JSON.stringify(body) });
    toast(action === "reject" ? "Rejected" : res.handed_off ? "Approved and handed to n8n" : `Approved. ${res.detail || ""}`);
    selected = null;
    $("#main").innerHTML = `<div class="empty"><h1>${action === "reject" ? "Rejected" : "Approved"}</h1><p class="muted">Pick the next one on the left.</p></div>`;
    await refresh();
  } catch (e) { toast(e.message); document.querySelectorAll(".actions button").forEach((b) => (b.disabled = false)); }
}

document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => {
  document.querySelectorAll("#tabs button").forEach((x) => x.classList.remove("active"));
  b.classList.add("active"); tab = b.dataset.tab; selected = null; refresh();
}));
$("#reviewer").value = localStorage.getItem("inboxflow-reviewer") || $("#reviewer").value;
$("#reviewer").addEventListener("change", () => localStorage.setItem("inboxflow-reviewer", reviewer()));
$("#token").addEventListener("change", () => { localStorage.setItem("inboxflow-token", $("#token").value); refresh(); });
refresh();
setInterval(() => { if (!document.querySelector("#reply")) refresh(); }, 5000);
