"""Zero-dependency Multilingual & RTL Web Studio for My Brain.

Runs exclusively on localhost (`127.0.0.1`), auto-shuts down after 30 minutes
of inactivity, supports `--read-only`, live language switching (including RTL
layout for Persian & Arabic), dark/light themes, multilingual full-text search,
Task Board, interactive HTML5 Canvas Knowledge Graph, Receipts timeline, Doctor
health checkup, and Quick Capture.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from my_brain import __version__
from my_brain.capture import capture_item
from my_brain.hygiene import doctor, lint_vault, recap
from my_brain.i18n import list_languages, load_locale, normalize_lang, text_direction
from my_brain.notes import note_read
from my_brain.sync import SyncEngine

_WEB_HTML = r"""<!DOCTYPE html>
<html lang="__LANG__" dir="__DIR__">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>My Brain Studio</title>
<style>
  :root {
    --bg: #0f1117; --surface: #181b24; --surface2: #222634; --border: #2c3144;
    --text: #e8ecf5; --muted: #939db6; --accent: #6c8cff; --accent2: #38d9a9;
    --warn: #ffb020; --danger: #ff5d73; --radius: 12px;
  }
  [data-theme="light"] {
    --bg: #f6f7fb; --surface: #ffffff; --surface2: #eef1f7; --border: #dce1ec;
    --text: #141926; --muted: #5a647a; --accent: #3b5bdb; --accent2: #0ca678;
    --warn: #d97706; --danger: #dc2626;
  }
  * { box-sizing: border-box; }
  body { margin: 0; font-family: system-ui, -apple-system, 'Segoe UI', Roboto, Vazirmatn, sans-serif; background: var(--bg); color: var(--text); }
  .layout { display: grid; grid-template-columns: 240px 1fr; min-height: 100vh; }
  aside { background: var(--surface); border-inline-end: 1px solid var(--border); padding: 20px 14px; display: flex; flex-direction: column; gap: 6px; }
  .brand { font-size: 1.2rem; font-weight: 700; display: flex; align-items: center; gap: 10px; padding: 6px 10px 16px; }
  .badge { font-size: 0.72rem; background: var(--surface2); border: 1px solid var(--border); padding: 2px 7px; border-radius: 999px; color: var(--muted); }
  nav button { width: 100%; text-align: start; background: transparent; border: none; color: var(--muted); padding: 10px 12px; border-radius: 8px; cursor: pointer; font-size: 0.94rem; transition: .15s; }
  nav button:hover, nav button.active { background: var(--surface2); color: var(--text); font-weight: 600; }
  .sidebar-footer { margin-top: auto; display: flex; flex-direction: column; gap: 8px; padding-top: 12px; border-top: 1px solid var(--border); }
  select, input, textarea { background: var(--surface2); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 9px 12px; font: inherit; }
  main { padding: 26px 32px; max-width: 1200px; width: 100%; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 14px; margin-bottom: 24px; }
  .card { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 16px 18px; }
  .card .label { font-size: 0.82rem; color: var(--muted); }
  .card .val { font-size: 1.85rem; font-weight: 700; margin-top: 4px; }
  .panel { background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); padding: 18px 20px; margin-bottom: 18px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .btn { background: var(--accent); color: #fff; border: none; border-radius: 8px; padding: 9px 16px; cursor: pointer; font-weight: 600; }
  .btn.secondary { background: var(--surface2); color: var(--text); border: 1px solid var(--border); }
  .list-item { padding: 12px 0; border-bottom: 1px solid var(--border); }
  .list-item:last-child { border-bottom: none; }
  .pill { display: inline-block; font-size: 0.74rem; padding: 2px 8px; border-radius: 999px; background: var(--surface2); color: var(--accent2); border: 1px solid var(--border); }
  .pill.warn { color: var(--warn); }
  .pill.danger { color: var(--danger); }
  .muted { color: var(--muted); font-size: 0.86rem; }
  pre { background: var(--surface2); padding: 12px; border-radius: 8px; overflow-x: auto; white-space: pre-wrap; font-size: 0.86rem; }
  canvas#graph { width: 100%; height: 480px; background: var(--surface2); border-radius: 10px; border: 1px solid var(--border); display: block; }
  .hidden { display: none !important; }
  @media (max-width: 780px) { .layout { grid-template-columns: 1fr; } aside { border-inline-end: none; border-bottom: 1px solid var(--border); } }
</style>
</head>
<body>
<div class="layout">
  <aside>
    <div class="brand">🧠 <span data-i18n="web.title">My Brain Studio</span> <span class="badge">v__VER__</span></div>
    <nav id="nav">
      <button data-tab="dashboard" class="active" data-i18n="web.nav.dashboard">Dashboard</button>
      <button data-tab="search" data-i18n="web.nav.search">Search</button>
      <button data-tab="tasks" data-i18n="web.nav.tasks">Tasks</button>
      <button data-tab="graph" data-i18n="web.nav.graph">Knowledge Graph</button>
      <button data-tab="receipts" data-i18n="web.nav.receipts">Receipts</button>
      <button data-tab="doctor" data-i18n="web.nav.doctor">Doctor</button>
      <button data-tab="capture" id="nav-capture" data-i18n="web.nav.capture">Quick Capture</button>
    </nav>
    <div class="sidebar-footer">
      <select id="lang-select" aria-label="Language"></select>
      <button class="btn secondary" id="theme-toggle">🌓 Theme</button>
      <span id="ro-badge" class="badge hidden" data-i18n="web.readonly">Read-only mode</span>
    </div>
  </aside>
  <main>
    <section id="tab-dashboard">
      <div class="cards">
        <div class="card"><div class="label" data-i18n="web.stats.notes">Notes</div><div class="val" id="stat-notes">-</div></div>
        <div class="card"><div class="label" data-i18n="web.stats.tasks">Active Tasks</div><div class="val" id="stat-tasks">-</div></div>
        <div class="card"><div class="label" data-i18n="web.stats.receipts">Receipts</div><div class="val" id="stat-receipts">-</div></div>
        <div class="card"><div class="label" data-i18n="web.stats.health">Health Score</div><div class="val" id="stat-health">-</div></div>
      </div>
      <div class="panel"><h3 data-i18n="web.nav.receipts">Receipts</h3><div id="dash-receipts"></div></div>
      <div class="panel"><h3 data-i18n="web.nav.tasks">Tasks</h3><div id="dash-tasks"></div></div>
    </section>

    <section id="tab-search" class="hidden">
      <div class="panel">
        <div class="row">
          <input id="q" style="flex:1;min-width:220px" placeholder="Search..." />
          <input id="q-also" style="width:220px" placeholder="--also (2nd language)" />
          <button class="btn" id="btn-search" data-i18n="web.search.button">Search</button>
        </div>
      </div>
      <div id="search-results"></div>
    </section>

    <section id="tab-tasks" class="hidden">
      <div class="panel"><h3 data-i18n="web.nav.tasks">Tasks</h3><div id="tasks-list"></div></div>
    </section>

    <section id="tab-graph" class="hidden">
      <div class="panel">
        <h3 data-i18n="web.nav.graph">Knowledge Graph</h3>
        <canvas id="graph" width="960" height="480"></canvas>
        <div id="graph-meta" class="muted" style="margin-top:8px"></div>
      </div>
    </section>

    <section id="tab-receipts" class="hidden">
      <div class="panel"><h3 data-i18n="web.nav.receipts">Receipts</h3><div id="receipts-list"></div></div>
    </section>

    <section id="tab-doctor" class="hidden">
      <div class="panel"><h3 data-i18n="web.nav.doctor">Doctor</h3><pre id="doctor-json"></pre></div>
    </section>

    <section id="tab-capture" class="hidden">
      <div class="panel">
        <h3 data-i18n="web.nav.capture">Quick Capture</h3>
        <div style="display:flex;flex-direction:column;gap:10px">
          <input id="cap-title" placeholder="Title (optional)" />
          <input id="cap-url" placeholder="https://... (optional)" />
          <textarea id="cap-text" rows="5"></textarea>
          <div><button class="btn" id="btn-capture" data-i18n="web.capture.submit">Save to Inbox</button> <span id="cap-status" class="muted"></span></div>
        </div>
      </div>
    </section>

    <div id="note-modal" class="panel hidden">
      <div class="row" style="justify-content:space-between"><strong id="note-title"></strong><button class="btn secondary" id="note-close">✕</button></div>
      <pre id="note-body"></pre>
    </div>
  </main>
</div>
<script>
let STATE = { lang: "__LANG__", strings: {}, readOnly: false };

async function api(path, opts) {
  const r = await fetch(path, opts);
  return await r.json();
}

function applyTranslations() {
  document.querySelectorAll("[data-i18n]").forEach(el => {
    const k = el.getAttribute("data-i18n");
    if (STATE.strings[k]) el.textContent = STATE.strings[k];
  });
  const q = document.getElementById("q");
  if (STATE.strings["web.search.placeholder"]) q.placeholder = STATE.strings["web.search.placeholder"];
  const ct = document.getElementById("cap-text");
  if (STATE.strings["web.capture.placeholder"]) ct.placeholder = STATE.strings["web.capture.placeholder"];
}

async function setLanguage(lang) {
  const data = await api("/api/i18n?lang=" + encodeURIComponent(lang));
  STATE.lang = data.lang;
  STATE.strings = data.strings;
  document.documentElement.lang = data.lang;
  document.documentElement.dir = data.dir;
  applyTranslations();
}

function esc(s) {
  return String(s ?? "").replace(/[&<>"]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
}

async function openNote(src) {
  const data = await api("/api/note?source=" + encodeURIComponent(src));
  document.getElementById("note-title").textContent = src;
  document.getElementById("note-body").textContent = data.text || data.error || "";
  document.getElementById("note-modal").classList.remove("hidden");
}

async function loadOverview() {
  const ov = await api("/api/overview");
  STATE.readOnly = ov.read_only;
  if (ov.read_only) {
    document.getElementById("ro-badge").classList.remove("hidden");
    document.getElementById("nav-capture").classList.add("hidden");
  }
  document.getElementById("stat-notes").textContent = ov.doctor.counts.records;
  document.getElementById("stat-tasks").textContent = ov.doctor.counts.active_tasks;
  document.getElementById("stat-receipts").textContent = ov.doctor.counts.receipts;
  document.getElementById("stat-health").textContent = ov.doctor.score + "/100";
  document.getElementById("doctor-json").textContent = JSON.stringify(ov.doctor, null, 2);

  const rHtml = (ov.recap.entries || []).map(r =>
    `<div class="list-item"><div><strong>${esc(r.event_id)}</strong> <span class="pill">${esc(r.harness)}</span> <span class="muted">${esc(r.date)}</span></div><div>${esc(r.summary)}</div></div>`
  ).join("") || `<div class="muted">${esc(STATE.strings["web.empty"] || "Empty")}</div>`;
  document.getElementById("dash-receipts").innerHTML = rHtml;
  document.getElementById("receipts-list").innerHTML = rHtml;

  const tHtml = (ov.tasks || []).map(t =>
    `<div class="list-item"><a href="#" onclick="openNote('${esc(t.source)}');return false" style="color:var(--accent)">${esc(t.title)}</a> <span class="pill">${esc(t.status || 'active')}</span> ${t.completion_contract === 'strict' ? '<span class="pill warn">strict</span>' : ''} <span class="muted">${esc(t.source)}</span></div>`
  ).join("") || `<div class="muted">${esc(STATE.strings["web.empty"] || "Empty")}</div>`;
  document.getElementById("dash-tasks").innerHTML = tHtml;
  document.getElementById("tasks-list").innerHTML = tHtml;
}

async function doSearch() {
  const q = document.getElementById("q").value.trim();
  const also = document.getElementById("q-also").value.trim();
  if (!q) return;
  const res = await api("/api/search?q=" + encodeURIComponent(q) + "&also=" + encodeURIComponent(also));
  const el = document.getElementById("search-results");
  if (!res.records || !res.records.length) {
    el.innerHTML = `<div class="panel muted">${esc(STATE.strings["cli.context.empty"] || "No results")}</div>`;
    return;
  }
  el.innerHTML = res.records.map(r =>
    `<div class="panel"><div class="row" style="justify-content:space-between"><a href="#" onclick="openNote('${esc(r.source)}');return false" style="color:var(--accent);font-weight:700">${esc(r.title)}</a><span class="pill">score ${r.score}</span></div><div class="muted">${esc(r.source)}</div><pre>${esc(r.text.slice(0, 600))}</pre></div>`
  ).join("");
}

async function drawGraph() {
  const g = await api("/api/graph");
  const canvas = document.getElementById("graph");
  const ctx = canvas.getContext("2d");
  const W = canvas.width, H = canvas.height;
  ctx.clearRect(0, 0, W, H);
  const nodes = g.nodes || [];
  const edges = g.edges || [];
  const pos = {};
  nodes.forEach((n, i) => {
    const a = (2 * Math.PI * i) / Math.max(nodes.length, 1);
    const rad = Math.min(W, H) * 0.36;
    pos[n.source] = { x: W / 2 + Math.cos(a) * rad, y: H / 2 + Math.sin(a) * rad, n };
  });
  ctx.strokeStyle = "rgba(108,140,255,0.35)";
  ctx.lineWidth = 1.4;
  edges.forEach(e => {
    const a = pos[e.from], b = pos[e.to];
    if (!a || !b) return;
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  });
  nodes.forEach(n => {
    const p = pos[n.source];
    ctx.fillStyle = n.kind === "task" ? "#38d9a9" : "#6c8cff";
    ctx.beginPath(); ctx.arc(p.x, p.y, 7, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = getComputedStyle(document.body).getPropertyValue("--text");
    ctx.font = "12px system-ui";
    ctx.fillText((n.title || n.source).slice(0, 22), p.x + 10, p.y + 4);
  });
  document.getElementById("graph-meta").textContent = `${nodes.length} nodes · ${edges.length} links · ${g.broken_link_count} broken · ${g.orphan_count} orphans`;
}

document.querySelectorAll("#nav button").forEach(btn => {
  btn.addEventListener("click", () => {
    document.querySelectorAll("#nav button").forEach(b => b.classList.remove("active"));
    btn.classList.add("active");
    const tab = btn.getAttribute("data-tab");
    document.querySelectorAll("main section").forEach(s => s.classList.add("hidden"));
    document.getElementById("tab-" + tab).classList.remove("hidden");
    if (tab === "graph") drawGraph();
  });
});

document.getElementById("btn-search").addEventListener("click", doSearch);
document.getElementById("q").addEventListener("keydown", e => { if (e.key === "Enter") doSearch(); });
document.getElementById("note-close").addEventListener("click", () => document.getElementById("note-modal").classList.add("hidden"));
document.getElementById("theme-toggle").addEventListener("click", () => {
  const cur = document.documentElement.getAttribute("data-theme") || "dark";
  document.documentElement.setAttribute("data-theme", cur === "dark" ? "light" : "dark");
});
document.getElementById("btn-capture").addEventListener("click", async () => {
  const res = await api("/api/capture", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      title: document.getElementById("cap-title").value,
      url: document.getElementById("cap-url").value || null,
      text: document.getElementById("cap-text").value,
    }),
  });
  document.getElementById("cap-status").textContent = res.source ? ("Saved: " + res.source) : (res.error || "Error");
  if (res.source) {
    document.getElementById("cap-text").value = "";
    loadOverview();
  }
});

(async () => {
  const langs = await api("/api/languages");
  const sel = document.getElementById("lang-select");
  langs.languages.forEach(l => {
    const opt = document.createElement("option");
    opt.value = l.code;
    opt.textContent = `${l.native} (${l.code})`;
    if (l.code === STATE.lang) opt.selected = true;
    sel.appendChild(opt);
  });
  sel.addEventListener("change", () => setLanguage(sel.value));
  await setLanguage(STATE.lang);
  await loadOverview();
})();
</script>
</body>
</html>
"""


def build_web_server(
    engine: SyncEngine,
    *,
    host: str = "127.0.0.1",
    port: int = 8787,
    lang: str = "en",
    read_only: bool = False,
    idle_minutes: int = 30,
) -> ThreadingHTTPServer:
    """Create the local My Brain Web Studio HTTP server (callable in tests or CLI)."""
    code = normalize_lang(lang)
    last_activity = [time.monotonic()]

    class StudioHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            return

        def _json(self, status: int, payload: dict[str, Any]) -> None:
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            last_activity[0] = time.monotonic()
            parsed = urllib.parse.urlparse(self.path)
            qs = urllib.parse.parse_qs(parsed.query)

            if parsed.path == "/":
                html = (
                    _WEB_HTML.replace("__LANG__", code)
                    .replace("__DIR__", text_direction(code))
                    .replace("__VER__", __version__)
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
                return

            if parsed.path == "/api/languages":
                self._json(200, {"languages": list_languages()})
                return

            if parsed.path == "/api/i18n":
                req_lang = normalize_lang((qs.get("lang") or [code])[0])
                self._json(200, {"lang": req_lang, "dir": text_direction(req_lang), "strings": load_locale(req_lang)})
                return

            if parsed.path == "/api/overview":
                records = engine.store.list_records()
                tasks = [r for r in records if r.get("kind") == "task" and r.get("visibility") != "private"]
                self._json(
                    200,
                    {
                        "read_only": read_only,
                        "doctor": doctor(engine),
                        "recap": recap(engine, days=14, limit=20),
                        "tasks": tasks[:50],
                    },
                )
                return

            if parsed.path == "/api/search":
                q = (qs.get("q") or [""])[0]
                also = (qs.get("also") or [None])[0]
                res = engine.store.retrieve(q, also_query=also, limit=10, use_glossary=True, harness="web")
                self._json(200, res)
                return

            if parsed.path == "/api/graph":
                records = [r for r in engine.store.list_records() if r.get("visibility") != "private"]
                lint = lint_vault(engine)
                nodes = [{"source": r["source"], "title": r.get("title"), "kind": r.get("kind")} for r in records[:120]]
                self._json(
                    200,
                    {
                        "nodes": nodes,
                        "edges": lint["edges"],
                        "broken_link_count": lint["broken_link_count"],
                        "orphan_count": lint["orphan_count"],
                    },
                )
                return

            if parsed.path == "/api/note":
                src = (qs.get("source") or [""])[0]
                try:
                    rec = next((r for r in engine.store.list_records() if r["source"] == src), None)
                    if rec and rec.get("visibility") == "private":
                        self._json(403, {"error": "Private note hidden in web studio"})
                        return
                    self._json(200, note_read(engine, src))
                except Exception as exc:
                    self._json(404, {"error": str(exc)})
                return

            self._json(404, {"error": "not_found"})

        def do_POST(self) -> None:
            last_activity[0] = time.monotonic()
            if read_only:
                self._json(403, {"error": "read_only_mode"})
                return
            if self.path == "/api/capture":
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                    data = json.loads(self.rfile.read(length).decode("utf-8"))
                    res = capture_item(
                        engine,
                        text=str(data.get("text") or ""),
                        url=data.get("url"),
                        title=data.get("title"),
                        source_channel="web",
                    )
                    self._json(201, res)
                except Exception as exc:
                    self._json(400, {"error": str(exc)})
                return
            self._json(404, {"error": "not_found"})

    server = ThreadingHTTPServer((host, port), StudioHandler)

    if idle_minutes > 0:
        def _watchdog() -> None:
            while True:
                time.sleep(10)
                if time.monotonic() - last_activity[0] >= idle_minutes * 60:
                    server.shutdown()
                    break
        threading.Thread(target=_watchdog, daemon=True).start()

    return server
