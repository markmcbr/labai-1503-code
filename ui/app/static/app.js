"use strict";
/* The lab page. No libraries and no build step: plain DOM calls only, and text is always
   put in with textContent, never as HTML, so nothing the agent or a tool returns can run. */

const $ = (sel, root = document) => root.querySelector(sel);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === false || v == null) continue;
    if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const kid of kids.flat()) {
    if (kid == null || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

async function api(path, body) {
  const opts = { credentials: "same-origin" };
  if (body !== undefined) {
    opts.method = "POST";
    opts.headers = { "Content-Type": "application/json" };
    opts.body = JSON.stringify(body);
  }
  let r;
  try { r = await fetch(path, opts); } catch { setConn(false, "no connection"); return { ok: false, status: 0, data: null }; }
  let data = null;
  try { data = await r.json(); } catch { /* not JSON */ }
  if (r.status === 401) setConn(false, "open the link from the terminal again");
  return { ok: r.ok, status: r.status, data };
}

function setConn(up, text) {
  const el = $("#conn");
  el.textContent = text || (up ? "connected" : "disconnected");
  el.classList.toggle("up", up);
}

/* ------------------------------------------------------------------ tabs */

let currentTab = "setup";
function showTab(name) {
  currentTab = name;
  for (const b of document.querySelectorAll("#tabs button")) b.classList.toggle("active", b.dataset.tab === name);
  for (const s of document.querySelectorAll(".tab")) s.hidden = s.id !== "tab-" + name;
  if (name === "audit") loadAudit();
  if (name === "reports") loadReports();
  if (name === "agent") scrollChat(true);
  poll();
}
$("#tabs").addEventListener("click", e => { const b = e.target.closest("button[data-tab]"); if (b) showTab(b.dataset.tab); });

/* ----------------------------------------------------------------- setup */

const stepCards = {};
const STATE_LABEL = { done: "DONE", running: "RUNNING", failed: "FAILED", pending: "TO DO", blocked: "WAIT" };

function buildStep(s, index) {
  const c = { id: s.id, manual: s.manual, key: s.env_key };
  c.badge = h("span", { class: "badge" });
  c.detail = h("div", { class: "detail" });
  c.result = h("pre", { class: "result lines", hidden: true });
  c.run = h("button", { type: "button" }, "Run");
  c.run.addEventListener("click", () => runStep(c));
  c.root = h("div", { class: "card step" },
    h("div", { class: "top" }, h("span", { class: "num" }, index + 1), h("span", { class: "title" }, s.title + (s.manual ? " (by hand)" : "")), c.badge),
    h("div", { class: "how" }, s.how), c.detail);
  if (s.manual) {
    c.input = h("input", { type: s.secret ? "password" : "text", autocomplete: "off", spellcheck: "false",
                           placeholder: s.secret ? "Type or paste it (hidden)" : "Paste it here", "aria-label": s.env_key });
    c.save = h("button", { type: "button", class: "primary" }, "Save and test");
    c.save.addEventListener("click", () => saveAndRun(c));
    c.input.addEventListener("keydown", e => { if (e.key === "Enter") saveAndRun(c); });
    c.entry = h("div", { class: "entry" }, c.input, c.save);
    c.note = h("div", { class: "how" });
    c.root.append(c.entry, c.note);
  }
  c.actions = h("div", { class: "actions" }, c.run);
  c.root.append(c.actions, c.result);
  $("#steps").append(c.root);
  return c;
}

function updateStep(c, s) {
  c.badge.className = "badge " + s.state;
  c.badge.textContent = STATE_LABEL[s.state] || s.state;
  c.detail.textContent = s.detail;
  const busy = s.state === "running";
  c.run.disabled = busy;
  c.run.textContent = s.state === "done" ? "Run again" : (c.manual ? "Test what is saved" : "Run");
  if (c.manual) {
    const needsValue = s.state !== "done";
    c.entry.hidden = !needsValue;
    c.save.disabled = busy;
    c.actions.hidden = false;
  }
  const m = s.message;
  const lines = m ? [m.detail, ...(m.lines || [])].filter(Boolean) : [];
  c.result.hidden = !lines.length;
  c.result.textContent = lines.join("\n");
}

async function runStep(c) {
  c.run.disabled = true;
  const r = await api(`/api/steps/${c.id}/run`, {});
  if (!r.ok && r.status !== 409) c.detail.textContent = (r.data && r.data.error) || "Could not start the step";
  setTimeout(poll, 400);
}

async function saveAndRun(c) {
  const value = c.input.value;
  if (!value.trim()) { c.note.textContent = "Enter a value first."; return; }
  c.save.disabled = true;
  const r = await api("/api/env", { key: c.key, value });
  if (!r.ok) {
    c.note.textContent = (r.data && (r.data.error || r.data.detail)) ? String(r.data.error || "That value was not accepted") : "That value was not accepted";
    c.save.disabled = false;
    return;
  }
  c.input.value = "";
  c.note.textContent = `Saved ${c.key} to .env (${r.data.characters} characters).`;
  await runStep(c);
}

async function loadSteps() {
  const r = await api("/api/steps");
  if (!r.ok) return;
  r.data.forEach((s, i) => updateStep(stepCards[s.id] || (stepCards[s.id] = buildStep(s, i)), s));
  const check = r.data.find(s => s.id === "lab_check");
  if (check) renderCheck(check);
}

/* ---------------------------------------------------------------- status */

async function loadFabric() {
  const r = await api("/api/fabric");
  if (!r.ok) return;
  const f = r.data;
  const pct = f.registered ? Math.round((f.active / f.registered) * 100) : (f.state === "done" ? 100 : 0);
  const fill = h("div");
  fill.style.width = pct + "%";            // set through the DOM: the page's CSP does not allow style="" attributes
  $("#fabric").replaceChildren(
    h("div", {}, h("span", { class: "badge " + f.state }, STATE_LABEL[f.state] || f.state), " ", f.detail),
    h("div", { class: "progress" }, fill),
    h("div", { class: "muted" }, `Registered ${f.registered}, active ${f.active}, waiting to be discovered ${f.pending}`));
}

function renderCheck(s) {
  const m = s.message;
  $("#btn-check").disabled = s.state === "running";
  $("#check-state").textContent = s.state === "running" ? "Running..." : s.detail;
  const lines = m && m.lines && m.lines.length ? m.lines : [];
  $("#check-lines").hidden = !lines.length;
  $("#check-lines").textContent = lines.join("\n");
}
$("#btn-check").addEventListener("click", async () => {
  $("#btn-check").disabled = true;
  await api("/api/steps/lab_check/run", {});
  setTimeout(poll, 400);
});

/* ----------------------------------------------------------------- audit */

async function loadAudit() {
  const r = await api("/api/audit");
  if (!r.ok) return;
  if (!r.data.length) { $("#audit").replaceChildren(h("span", { class: "muted" }, "Nothing yet. Ask the agent a question.")); return; }
  const rows = r.data.map(e => h("tr", {},
    h("td", {}, (e.ts || "").replace("T", " ")), h("td", {}, e.server || ""), h("td", {}, e.tool || ""),
    h("td", {}, h("span", { class: "badge " + (e.status === "ok" ? "done" : e.status === "denied" ? "pending" : "failed") }, e.status || "")),
    h("td", {}, e.ms != null ? e.ms + " ms" : ""),
    h("td", { class: "args" }, JSON.stringify(e.args || {}).slice(0, 240))));
  $("#audit").replaceChildren(h("table", { class: "audit" },
    h("thead", {}, h("tr", {}, ["Time", "Server", "Tool", "Status", "Took", "Arguments"].map(t => h("th", {}, t)))),
    h("tbody", {}, rows)));
}
$("#btn-audit").addEventListener("click", loadAudit);

/* --------------------------------------------------------------- reports */

const REPORT_NAME = "[A-Za-z0-9][A-Za-z0-9._-]*\\.(?:html|pdf)";
const reportLink = (name, label) => h("a", { href: "/reports/" + encodeURIComponent(name), target: "_blank", rel: "noopener noreferrer" }, label || name);
/* The agent names a report by its path in the container, e.g. /app/reports/20261212-...-report.html.
   Turn that into a link to the page's own /reports/<file>. Only a path that starts at a word boundary
   counts, so /some/other/reports/x.html is left alone. */
const REPORT_PATH = new RegExp("(?<![\\w./-])((?:/app/|\\./)?reports/" + REPORT_NAME + ")");
const linkReports = text => text.split(REPORT_PATH).map((p, i) => i % 2 ? reportLink(p.split("/").pop(), p) : p).filter(p => p !== "");
const niceSize = n => n < 1024 ? n + " B" : n < 1048576 ? Math.round(n / 1024) + " KB" : (n / 1048576).toFixed(1) + " MB";

async function loadReports() {
  const r = await api("/api/reports");
  if (!r.ok) {
    const why = r.status === 404 ? "This page is running older code that cannot list reports. On the VM, run ./lab.sh ui restart (it ends any open chat)."
      : r.status === 401 ? "Open the page by its address again." : `Could not load the reports (${r.status || "no connection"}).`;
    $("#reports").replaceChildren(h("span", { class: "muted" }, why));
    return;
  }
  if (!r.data.length) { $("#reports").replaceChildren(h("span", { class: "muted" }, "No reports yet. Ask the agent to create one, for example: create a data center health report.")); return; }
  const rows = r.data.map(f => h("tr", {},
    h("td", {}, reportLink(f.name)), h("td", {}, f.kind.toUpperCase()), h("td", {}, niceSize(f.size)),
    h("td", {}, new Date(f.modified * 1000).toLocaleString())));
  $("#reports").replaceChildren(h("table", { class: "audit" },
    h("thead", {}, h("tr", {}, ["Report", "Type", "Size", "Created"].map(t => h("th", {}, t)))),
    h("tbody", {}, rows)));
}
$("#btn-reports").addEventListener("click", loadReports);

/* --------------------------------------------------------------- polling */

let polling = false;
async function poll() {
  if (polling) return;
  polling = true;
  try {
    if (currentTab === "setup" || currentTab === "status") await loadSteps();
    if (currentTab === "status") await loadFabric();
  } finally { polling = false; }
}
setInterval(poll, 2500);

/* ----------------------------------------------------- markdown (safe) */

const INLINE = /(`[^`\n]+`|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[[^\]\n]+\]\(https?:\/\/[^)\s]+\))/;

function inline(text) {
  const out = [];
  for (const part of text.split(INLINE)) {
    if (!part) continue;
    if (part.startsWith("`") && part.endsWith("`") && part.length > 2) out.push(h("code", {}, linkReports(part.slice(1, -1))));
    else if (part.startsWith("**") && part.endsWith("**") && part.length > 4) out.push(h("strong", {}, part.slice(2, -2)));
    else if (part.startsWith("*") && part.endsWith("*") && part.length > 2) out.push(h("em", {}, part.slice(1, -1)));
    else if (part.startsWith("[")) {
      const m = part.match(/^\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)$/);
      out.push(m ? h("a", { href: m[2], target: "_blank", rel: "noopener noreferrer" }, m[1]) : part);
    } else out.push(...linkReports(part));
  }
  return out;
}

const splitRow = line => line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map(c => c.trim());
const isSeparator = line => /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/.test(line);
const LIST_ITEM = /^\s*([-*]|\d+\.)\s+(.*)$/;

function renderMarkdown(src) {
  const root = document.createDocumentFragment();
  const lines = String(src).replace(/\r/g, "").split("\n");
  let i = 0;
  const startsBlock = (l, next) => /^```/.test(l) || /^#{1,6}\s/.test(l) || LIST_ITEM.test(l) ||
    (l.includes("|") && next !== undefined && isSeparator(next));
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    if (/^```/.test(line)) {
      const code = [];
      i++;
      while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
      i++;
      root.append(h("pre", {}, h("code", {}, code.join("\n"))));
    } else if (/^#{1,6}\s/.test(line)) {
      const level = Math.min(line.match(/^#+/)[0].length + 2, 5);
      root.append(h("h" + level, {}, inline(line.replace(/^#+\s*/, ""))));
      i++;
    } else if (line.includes("|") && i + 1 < lines.length && isSeparator(lines[i + 1])) {
      const head = splitRow(line);
      i += 2;
      const body = [];
      while (i < lines.length && lines[i].includes("|") && lines[i].trim()) body.push(splitRow(lines[i++]));
      root.append(h("table", {}, h("thead", {}, h("tr", {}, head.map(c => h("th", {}, inline(c))))),
        h("tbody", {}, body.map(r => h("tr", {}, head.map((_, k) => h("td", {}, inline(r[k] || ""))))))));
    } else if (LIST_ITEM.test(line)) {
      const ordered = /^\s*\d+\./.test(line);
      const items = [];
      while (i < lines.length && LIST_ITEM.test(lines[i])) items.push(h("li", {}, inline(lines[i++].match(LIST_ITEM)[2])));
      root.append(h(ordered ? "ol" : "ul", {}, items));
    } else {
      const para = [];
      do {                                   // always takes at least one line, so it cannot loop forever
        if (para.length) para.push(h("br"));
        para.push(...inline(lines[i++]));
      } while (i < lines.length && lines[i].trim() && !startsBlock(lines[i], lines[i + 1]));
      root.append(h("p", {}, para));
    }
  }
  return root;
}

/* ------------------------------------------------------------------ chat */

const chat = $("#chat");
const agent = { ready: false, busy: false, pending: new Set(), cards: {} };
let ws = null, retry = 0;

let stickToBottom = true;      // false once the person scrolls up to read something
chat.addEventListener("scroll", () => {
  stickToBottom = chat.scrollHeight - chat.scrollTop - chat.clientHeight < 80;
});
function scrollChat(force) {
  if (force || stickToBottom) { chat.scrollTop = chat.scrollHeight; stickToBottom = true; }
}

function addMsg(cls, ...kids) {
  const el = h("div", { class: "msg " + cls }, kids);
  chat.append(el);
  scrollChat();
  return el;
}

function prettyJson(text) {
  try { return JSON.stringify(JSON.parse(text), null, 2); } catch { return text; }
}

function addToolCard(ev) {
  const status = h("span", { class: "badge running" }, "RUNNING");
  const body = h("div", { class: "body" }, h("div", { class: "label" }, "Arguments"),
    h("pre", {}, JSON.stringify(ev.args, null, 2)));
  const card = h("details", { class: "tool", open: ev.kind === "write" },
    h("summary", {}, h("span", { class: "kind " + ev.kind }, ev.kind), h("span", { class: "name" }, `${ev.server}.${ev.tool}`), status), body);
  chat.append(card);
  agent.cards[ev.id] = { card, status, body };
  scrollChat();
}

function sendApproval(id, allow, box) {
  for (const b of box.querySelectorAll("button")) b.disabled = true;
  box.querySelector(".state").textContent = allow ? "Approved. Running..." : "Denied.";
  ws.send(JSON.stringify({ type: "approve", id, allow }));
}

function addApproval(ev) {
  const c = agent.cards[ev.id];
  if (!c) return;
  c.card.open = true;
  const waiting = agent.pending.has(ev.id);
  if (waiting) { c.status.className = "badge pending"; c.status.textContent = "WAITING FOR YOU"; }
  const state = h("span", { class: "state muted" }, waiting ? "" : "This question has expired.");
  const approve = h("button", { type: "button", class: "good", disabled: !waiting }, "Approve");
  const deny = h("button", { type: "button", class: "bad", disabled: !waiting }, "Deny");
  const box = h("div", { class: "approval" },
    h("strong", {}, `This tool CHANGES the ${ev.server} environment.`),
    h("div", {}, "The agent wants to run ", h("code", {}, ev.tool), " with the arguments above. Nothing happens until you approve."),
    h("div", { class: "buttons" }, approve, deny, state));
  approve.addEventListener("click", () => sendApproval(ev.id, true, box));
  deny.addEventListener("click", () => sendApproval(ev.id, false, box));
  c.card.append(box);
  c.approval = box;
  scrollChat();
}

function finishToolCard(ev) {
  const c = agent.cards[ev.id];
  if (!c) return;
  const cls = ev.status === "ok" ? "done" : ev.status === "denied" ? "pending" : "failed";
  c.status.className = "badge " + cls;
  c.status.textContent = ev.status === "ok" ? `OK ${ev.ms} ms` : ev.status.toUpperCase();
  if (c.approval) { c.approval.remove(); c.approval = null; }
  if (ev.status !== "denied") {
    const shown = prettyJson(ev.text);
    c.body.append(h("div", { class: "label" }, "Result"), h("pre", {}, shown.length > 6000 ? shown.slice(0, 6000) + "\n... (shortened here; the full result went to the agent)" : shown));
  } else {
    c.body.append(h("div", { class: "label" }, "You denied this action, so it did not run."));
  }
  agent.pending.delete(ev.id);
}

function onChatEvent(ev) {
  switch (ev.type) {
    case "user": addMsg("user", ev.text); break;
    case "tool_call": addToolCard(ev); break;
    case "approval_needed": addApproval(ev); break;
    case "tool_result": finishToolCard(ev); break;
    case "answer": addMsg("agent", renderMarkdown(ev.content)); break;
    case "error": addMsg("error", ev.message); break;
    case "limit": addMsg("sys", `Stopped after ${ev.steps} steps.`); break;
    case "stopped": addMsg("sys", "Stopped."); break;
  }
}

function clearChat() { chat.replaceChildren(); agent.cards = {}; }

function showServers(m) {
  const chips = (m.servers || []).map(s => h("span", { class: "srv" + (s.ok ? "" : " down"), title: s.error || "" },
    s.ok ? `${s.server}: ${s.tools} tools` : `${s.server}: down`));
  if (!m.ready && !m.error && !chips.length) chips.push(h("span", { class: "srv wait" }, "Starting the tool servers..."));
  $("#agent-servers").replaceChildren(...chips);
  const note = $("#agent-note");
  note.hidden = !m.error;
  note.textContent = m.error || "";
  const rows = (m.tools || []).map(t => h("div", { class: "tool-row" }, h("span", { class: "kind " + t.kind }, t.kind),
    h("span", { class: "name" }, t.name), h("span", { class: "muted" }, `(${t.server}) ${t.description}`)));
  $("#tools-panel").replaceChildren(h("div", { class: "card" }, rows.length ? rows : "No tools yet."));
}

const ASK_PLACEHOLDER = $("#q").placeholder;
function updateControls() {
  $("#btn-send").disabled = !agent.ready || agent.busy;
  $("#btn-stop").hidden = !agent.busy;
  $("#q").placeholder = agent.ready ? ASK_PLACEHOLDER : "The tool servers are starting...";
}

function onMessage(m) {
  if (["hello", "ready", "starting"].includes(m.type)) {
    agent.ready = m.ready;
    agent.busy = m.busy;
    agent.pending = new Set(m.pending || []);
    showServers(m);
    if (m.type === "hello") {
      clearChat();
      for (const ev of m.transcript || []) onChatEvent(ev);
      scrollChat(true);
    }
  } else if (m.type === "busy") agent.busy = m.busy;
  else if (m.type === "reset") clearChat();
  else if (m.type === "notice") { const n = $("#agent-note"); n.hidden = false; n.textContent = m.text; }
  else {
    if (m.type === "approval_needed") agent.pending.add(m.id);
    onChatEvent(m);
    if (m.type === "tool_result") setTimeout(() => { if (currentTab === "audit") loadAudit(); }, 100);
  }
  updateControls();
}

function connectChat() {
  ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws/agent`);
  ws.onopen = () => { retry = 0; setConn(true); };
  ws.onmessage = e => { try { onMessage(JSON.parse(e.data)); } catch (err) { console.error(err); } };
  ws.onclose = () => {
    agent.ready = false;
    updateControls();
    setConn(false, "reconnecting");
    setTimeout(connectChat, Math.min(10000, 1000 * ++retry));
  };
}

function send(msg) { if (ws && ws.readyState === 1) ws.send(JSON.stringify(msg)); }

$("#ask-form").addEventListener("submit", e => {
  e.preventDefault();
  const q = $("#q");
  const text = q.value.trim();
  if (!text || !agent.ready || agent.busy) return;
  $("#agent-note").hidden = true;
  send({ type: "ask", text });
  q.value = "";
});
$("#q").addEventListener("keydown", e => {
  if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); $("#ask-form").requestSubmit(); }
});
$("#btn-stop").addEventListener("click", () => send({ type: "stop" }));
$("#btn-reset").addEventListener("click", () => send({ type: "reset" }));
$("#btn-restart").addEventListener("click", () => send({ type: "restart" }));
$("#btn-tools").addEventListener("click", () => { const p = $("#tools-panel"); p.hidden = !p.hidden; });

/* ------------------------------------------------------------------ start */

updateControls();
connectChat();
poll();
