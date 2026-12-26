// Front End (IVECO: Web interface) of the mock-up. Plain JavaScript, no external code (strict CSP).
// Talks only to the Application Gateway: /identity (sign-in), /api/public (UI Backend No Auth),
// /api (UI Backend Auth). Data is always inserted with textContent, never as HTML.
"use strict";
const $ = (s) => document.querySelector(s);
const state = { token: sessionStorage.getItem("token"), me: null, conv: null, cfg: null };

function el(tag, text, cls) { const e = document.createElement(tag); if (text !== undefined) e.textContent = text; if (cls) e.className = cls; return e; }

async function api(path, opts = {}) {
  const headers = Object.assign({}, opts.headers || {});
  if (state.token) headers.Authorization = "Bearer " + state.token;
  if (opts.json !== undefined) { headers["Content-Type"] = "application/json"; opts.body = JSON.stringify(opts.json); }
  const r = await fetch(path, { method: opts.method || "GET", headers, body: opts.body });
  if (r.status === 401 && path.startsWith("/api/") && !path.startsWith("/api/public")) { signOut(); throw new Error("session expired"); }
  const data = (r.headers.get("content-type") || "").includes("json") ? await r.json() : {};
  if (!r.ok) throw new Error(data.detail || ("HTTP " + r.status));
  return data;
}

async function signIn(ev) {
  ev.preventDefault();
  const f = new FormData(ev.target);
  const body = new URLSearchParams({ grant_type: "password", client_id: state.cfg.client_id,
    username: f.get("username"), password: f.get("password") });
  const err = $("#login-error"); err.hidden = true;
  try {
    const r = await fetch(state.cfg.token_endpoint, { method: "POST", body });
    const data = await r.json();
    if (!r.ok) throw new Error(data.detail || "sign-in failed");
    state.token = data.access_token; sessionStorage.setItem("token", state.token);
    ev.target.reset(); await start();
  } catch (e) { err.textContent = e.message; err.hidden = false; }
}

function signOut() { sessionStorage.removeItem("token"); state.token = null; state.me = null; show("login"); $("#nav").hidden = true; }

function show(id) {
  for (const s of document.querySelectorAll("main > section")) s.hidden = s.id !== id;
  for (const b of document.querySelectorAll("nav button[data-tab]")) b.classList.toggle("active", b.dataset.tab === id);
}

async function start() {
  state.me = await api("/api/me");
  $("#who").textContent = state.me.name + " · " + state.me.roles.join(", ");
  $("#nav").hidden = false; $("#nav-admin").hidden = !state.me.admin;
  const sel = $("#kb-select"); sel.replaceChildren(...state.me.kbs.map((k) => el("option", k)));
  $("#upload-form").hidden = !state.me.upload;
  $("#upload-note").textContent = state.me.upload ? "Files pass the security gate (type from magic bytes, size, page limits) before extraction." : "Your role may not upload documents.";
  show("chat"); await loadConversations();
}

async function loadConversations() {
  const { conversations } = await api("/api/conversations");
  const ul = $("#conv-list"); ul.replaceChildren();
  for (const c of conversations) {
    const li = el("li", c.title + " · " + c.created_at.slice(0, 16).replace("T", " "));
    if (state.conv === c.id) li.classList.add("active");
    li.addEventListener("click", () => openConversation(c.id));
    ul.append(li);
  }
  if (!state.conv && conversations.length) await openConversation(conversations[0].id);
}

function renderMessage(m) {
  const d = el("div", m.content, "msg " + m.role);
  if (m.role === "assistant" && m.model) d.append(el("div", `${m.model} · ${m.latency_ms} ms · $${Number(m.cost_usd || 0).toFixed(6)}`, "meta"));
  $("#messages").append(d); d.scrollIntoView({ block: "end" });
}

async function openConversation(id) {
  state.conv = id;
  const { messages } = await api(`/api/conversations/${id}/messages`);
  $("#messages").replaceChildren(); messages.forEach(renderMessage);
  for (const li of document.querySelectorAll("#conv-list li")) li.classList.remove("active");
}

async function ask(ev) {
  ev.preventDefault();
  const text = new FormData(ev.target).get("content").trim(); if (!text) return;
  if (!state.conv) { const c = await api("/api/conversations", { method: "POST", json: { title: text.slice(0, 60) } }); state.conv = c.id; await loadConversations(); }
  renderMessage({ role: "user", content: text }); ev.target.reset();
  const btn = ev.target.querySelector("button"); btn.disabled = true;
  try { renderMessage(await api(`/api/conversations/${state.conv}/messages`, { method: "POST", json: { content: text } })); }
  catch (e) { renderMessage({ role: "assistant", content: "Error: " + e.message }); }
  finally { btn.disabled = false; }
}

async function upload(ev) {
  ev.preventDefault();
  const note = $("#upload-note");
  try { const r = await api("/api/documents", { method: "POST", body: new FormData(ev.target) }); note.textContent = `Accepted: ${r.doc_id} (${r.content_type}); extraction queued.`; ev.target.reset(); }
  catch (e) { note.textContent = "Rejected: " + e.message; }
  await loadDocuments();
}

async function loadDocuments() {
  const { documents } = await api("/api/documents");
  $("#doc-rows").replaceChildren(...documents.map((d) => { const tr = el("tr"); [d.filename, d.kb, d.doc_id, d.status].forEach((v) => tr.append(el("td", v))); return tr; }));
}

async function loadWorkflows() {
  const { workflows } = await api("/api/admin/workflows");
  $("#wf-rows").replaceChildren(...workflows.map((w) => {
    const tr = el("tr"); tr.append(el("td", w.name + (w.running ? " (running)" : "")), el("td", w.actions.join(" → ")), el("td", w.next_run || "manual only"));
    const b = el("button", "Start"); b.disabled = w.running;
    b.addEventListener("click", async () => { try { const r = await api(`/api/admin/workflows/${w.name}/runs`, { method: "POST" }); $("#wf-note").textContent = `Started ${w.name}: run ${r.run_id}`; } catch (e) { $("#wf-note").textContent = e.message; } loadWorkflows(); });
    const td = el("td"); td.append(b); tr.append(td); return tr;
  }));
}

async function loadStatus() {
  const { components } = await api("/api/public/status");
  $("#status-rows").replaceChildren(...Object.entries(components).map(([k, v]) => { const tr = el("tr"); tr.append(el("td", k), el("td", v, v)); return tr; }));
}

document.addEventListener("DOMContentLoaded", async () => {
  state.cfg = await api("/api/public/config");
  $("#login-form").addEventListener("submit", signIn);
  $("#ask-form").addEventListener("submit", ask);
  $("#upload-form").addEventListener("submit", upload);
  $("#new-conv").addEventListener("click", () => { state.conv = null; $("#messages").replaceChildren(); });
  $("#logout").addEventListener("click", signOut);
  for (const b of document.querySelectorAll("nav button[data-tab]")) b.addEventListener("click", async () => {
    show(b.dataset.tab);
    if (b.dataset.tab === "docs") await loadDocuments();
    if (b.dataset.tab === "admin") await loadWorkflows();
    if (b.dataset.tab === "status") await loadStatus();
  });
  if (state.token) { try { await start(); } catch { signOut(); } } else show("login");
});
