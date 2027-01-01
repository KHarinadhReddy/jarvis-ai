from __future__ import annotations

import html
from typing import Literal

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

from ..live import run_web_intelligence, status
from ..security import require_browser_session, require_device

router = APIRouter(tags=["webintel"])


class WebSearchRequest(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    mode: Literal["auto", "standard", "deep"] = "auto"
    previous_query: str | None = Field(default=None, max_length=500)


@router.get("/v1/webintel/status", dependencies=[Depends(require_device)])
async def webintel_status() -> dict:
    """Live engine status, provider configuration, cache, and recent queries."""
    return status()


@router.post("/v1/webintel/search", dependencies=[Depends(require_device)])
async def webintel_search(request: WebSearchRequest) -> dict:
    """Run the retrieval pipeline without calling the language model.

    Useful for the HUD, diagnostics, and testing source quality directly.
    """
    ctx = await run_web_intelligence(
        request.query,
        request.previous_query,
        mode=request.mode,
    )
    if ctx is None:
        return {
            "query": request.query,
            "needs_live": False,
            "mode": "none",
            "sources": [],
            "verification": None,
            "phases": [],
        }
    return {
        "query": ctx.intent.query,
        "needs_live": True,
        "category": ctx.intent.category,
        "intent_class": ctx.intent.intent_class,
        "mode": ctx.mode,
        "deep": ctx.deep,
        "retrieved_at": ctx.retrieved_at,
        "source_count": ctx.source_count(),
        "sources": ctx.sources_summary(),
        "verification": ctx.verification.to_dict() if ctx.verification else None,
        "phases": ctx.phases,
        "timings": {
            "router_ms": ctx.router_ms,
            "search_ms": ctx.search_ms,
            "fetch_ms": ctx.fetch_ms,
            "specialist_ms": ctx.specialist_ms,
            "total_ms": ctx.total_ms,
        },
        "gaps": list(getattr(ctx.research, "gaps", []) or []),
    }


@router.get("/webintel", response_class=HTMLResponse, dependencies=[Depends(require_browser_session)])
async def webintel_page() -> str:
    """Operator HUD for the web intelligence engine.

    Requires an authenticated browser session cookie. Mutating requests carry
    the per-session CSRF token; no credential is stored in localStorage.
    """
    providers = status()["search_providers"]
    provider_badges = "".join(
        f'<span class="badge">{html.escape(name)}</span>' for name in providers
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>J.A.R.V.I.S. / Web Intelligence</title>
<style>
:root {{ color-scheme: dark; }}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; padding: 24px; min-height: 100vh;
  background: radial-gradient(circle at 20% 0%, #0b2a3a 0%, #04121b 45%, #02090f 100%);
  color: #d7faff; font: 14px/1.5 system-ui, -apple-system, Segoe UI, sans-serif;
}}
h1 {{ margin: 0 0 4px; color: #31e6ff; letter-spacing: .14em; font-size: 20px; font-weight: 700; }}
h2 {{ margin: 0 0 10px; color: #9fefff; font-size: 13px; letter-spacing: .12em; text-transform: uppercase; }}
.sub {{ color: #87a7b4; margin-bottom: 20px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; margin-bottom: 18px; }}
.card {{
  background: linear-gradient(180deg, rgba(7,27,38,.96), rgba(5,20,29,.96));
  border: 1px solid #164154; border-radius: 12px; padding: 14px;
  box-shadow: 0 0 24px rgba(49,230,255,.06) inset;
}}
.metric {{ color: #31e6ff; font-size: 26px; font-weight: 700; }}
.label {{ color: #87a7b4; font-size: 12px; letter-spacing: .08em; text-transform: uppercase; }}
.row {{ display: flex; gap: 10px; flex-wrap: wrap; align-items: center; }}
input {{
  flex: 1; min-width: 220px; background: #061822; color: #d7faff;
  border: 1px solid #1d5d75; border-radius: 8px; padding: 10px 12px; font: inherit;
}}
input:focus {{ outline: none; border-color: #31e6ff; box-shadow: 0 0 0 2px rgba(49,230,255,.15); }}
button {{
  background: #0d3a4d; color: #9fefff; border: 1px solid #31e6ff; border-radius: 8px;
  padding: 10px 16px; font: inherit; font-weight: 600; cursor: pointer; letter-spacing: .06em;
}}
button:hover {{ background: #12506a; }}
button:disabled {{ opacity: .5; cursor: wait; }}
.badge {{
  display: inline-block; border: 1px solid #1d5d75; border-radius: 999px;
  padding: 2px 8px; margin: 2px 2px 2px 0; color: #9fefff; font-size: 11px;
}}
.badge.ok {{ border-color: #4dffb8; color: #4dffb8; }}
.badge.warn {{ border-color: #ffcf5c; color: #ffcf5c; }}
table {{ width: 100%; border-collapse: collapse; background: #071b26; border-radius: 10px; overflow: hidden; }}
th, td {{ border-bottom: 1px solid #123647; padding: 8px 10px; text-align: left; vertical-align: top; }}
th {{ color: #31e6ff; font-size: 11px; letter-spacing: .1em; text-transform: uppercase; }}
a {{ color: #5fe9ff; text-decoration: none; }}
a:hover {{ text-decoration: underline; }}
.muted {{ color: #87a7b4; }}
.error {{ color: #ff8080; }}
#results {{ margin-top: 18px; }}
.source {{ padding: 8px 0; border-bottom: 1px solid #123647; }}
.source:last-child {{ border-bottom: 0; }}
.tier {{ font-size: 10px; text-transform: uppercase; letter-spacing: .1em; color: #87a7b4; }}
.tier.official {{ color: #4dffb8; }}
.tier.established {{ color: #9fefff; }}
</style>
</head>
<body>
<h1>J.A.R.V.I.S. / WEB INTELLIGENCE</h1>
<div class="sub">Universal live retrieval, source verification, and deep research. Authenticated browser session required.</div>

<div class="card" style="margin-bottom:16px">
  <div class="row">
    <span class="muted" style="flex:1">Signed in with a short-lived HttpOnly session cookie.</span>
    <button id="logout" type="button">Sign out</button>
  </div>
  <div id="authmsg" class="muted" style="margin-top:8px"></div>
</div>

<div class="grid">
  <div class="card"><div class="label">Engine</div><div class="metric" id="enabled">—</div><div class="muted" id="mode"></div></div>
  <div class="card"><div class="label">Sources cached</div><div class="metric" id="cache">—</div><div class="muted">query contexts</div></div>
  <div class="card"><div class="label">Deep research</div><div class="metric" id="deep">—</div><div class="muted" id="deepbudget"></div></div>
  <div class="card"><div class="label">Search providers</div><div style="margin-top:8px">{provider_badges}</div><div class="muted" id="keys"></div></div>
</div>

<div class="card" style="margin-bottom:16px">
  <h2>Test retrieval</h2>
  <div class="row">
    <input id="query" placeholder="e.g. gold rate in Bangalore today, or research solid state batteries">
    <button id="search">Search</button>
  </div>
  <div class="row" style="margin-top:8px">
    <label class="muted"><input type="radio" name="mode" value="auto" checked> Auto</label>
    <label class="muted"><input type="radio" name="mode" value="deep"> Deep research</label>
  </div>
</div>

<div class="card" id="results" style="display:none">
  <h2>Retrieval result</h2>
  <div id="summary" class="muted" style="margin-bottom:10px"></div>
  <div id="sources"></div>
</div>

<div class="card">
  <h2>Recent queries</h2>
  <table>
    <thead><tr><th>Query</th><th>Mode</th><th>Sources</th><th>Confidence</th><th>Time</th><th>When</th></tr></thead>
    <tbody id="history"><tr><td colspan="6" class="muted">Connect to load history.</td></tr></tbody>
  </table>
</div>

<script>
const $ = (id) => document.getElementById(id);
let csrfToken = "";

function setAuth(message, isError) {{
  const el = $("authmsg");
  el.textContent = message;
  el.className = isError ? "error" : "muted";
}}

async function loadSession() {{
  const response = await fetch("/v1/auth/session", {{ credentials: "include" }});
  if (!response.ok) {{
    window.location.href = "/login?next=/webintel";
    throw new Error("Session expired");
  }}
  const data = await response.json();
  csrfToken = data.csrf_token || "";
}}

async function signOut() {{
  try {{
    await fetch("/v1/auth/logout", {{
      method: "POST",
      credentials: "include",
      headers: {{ "X-CSRF-Token": csrfToken }}
    }});
  }} finally {{
    window.location.href = "/login?next=/webintel";
  }}
}}

async function api(path, options = {{}}) {{
  const headers = Object.assign({{}}, options.headers || {{}});
  if (options.body) headers["Content-Type"] = "application/json";
  const method = (options.method || "GET").toUpperCase();
  if (method !== "GET" && method !== "HEAD" && csrfToken) {{
    headers["X-CSRF-Token"] = csrfToken;
  }}
  const response = await fetch(path, Object.assign({{}}, options, {{ headers, credentials: "include" }}));
  if (response.status === 401) {{
    window.location.href = "/login?next=/webintel";
  }}
  if (!response.ok) {{
    let detail = response.status + " " + response.statusText;
    try {{ const body = await response.json(); detail = body.detail || detail; }} catch (_) {{}}
    throw new Error(detail);
  }}
  return response.json();
}}

function fmtMs(value) {{ return value == null ? "—" : Math.round(value) + " ms"; }}
function fmtTime(value) {{ if (!value) return "—"; const d = new Date(value); return isNaN(d) ? value : d.toLocaleString(); }}

async function loadStatus() {{
  try {{
    const data = await api("/v1/webintel/status");
    $("enabled").textContent = data.enabled ? "ONLINE" : "OFF";
    $("enabled").className = "metric";
    $("mode").textContent = data.mode + " retrieval";
    $("cache").textContent = data.cache_entries;
    $("deep").textContent = data.deep_research_enabled ? "ON" : "OFF";
    $("deepbudget").textContent = data.limits.deep_budget_seconds + "s budget";
    $("keys").textContent = data.keyed_providers.length
      ? "Keyed: " + data.keyed_providers.join(", ")
      : "No search API keys; using zero-key fallbacks";
    const rows = (data.history || []).map((item) => {{
      const tr = document.createElement("tr");
      const values = [
        item.query, item.mode, item.source_count, item.confidence == null ? "—" : item.confidence,
        fmtMs(item.total_ms), fmtTime(item.at)
      ];
      for (const value of values) {{
        const td = document.createElement("td");
        td.textContent = value == null ? "—" : value;
        tr.appendChild(td);
      }}
      return tr;
    }});
    const body = $("history");
    body.replaceChildren();
    if (!rows.length) {{
      const tr = document.createElement("tr");
      const td = document.createElement("td");
      td.colSpan = 6; td.className = "muted"; td.textContent = "No live queries yet.";
      tr.appendChild(td); body.appendChild(tr);
    }} else {{
      rows.forEach((row) => body.appendChild(row));
    }}
    setAuth("Connected. Status refreshes every 15 seconds.", false);
  }} catch (error) {{
    setAuth("Cannot read status: " + error.message, true);
  }}
}}

$("logout").addEventListener("click", signOut);

$("search").addEventListener("click", async () => {{
  const query = $("query").value.trim();
  if (!query) return;
  const mode = document.querySelector('input[name="mode"]:checked').value;
  const button = $("search");
  button.disabled = true;
  button.textContent = mode === "deep" ? "RESEARCHING…" : "SEARCHING…";
  try {{
    const data = await api("/v1/webintel/search", {{
      method: "POST",
      body: JSON.stringify({{ query, mode }})
    }});
    renderResult(data);
    await loadStatus();
  }} catch (error) {{
    setAuth("Search failed: " + error.message, true);
  }} finally {{
    button.disabled = false;
    button.textContent = "Search";
  }}
}});

function renderResult(data) {{
  $("results").style.display = "block";
  const v = data.verification || {{}};
  const summary = $("summary");
  summary.replaceChildren();
  const bits = [
    "mode: " + data.mode,
    "category: " + (data.category || "none"),
    "sources: " + (data.source_count || 0),
    "confidence: " + (v.confidence == null ? "—" : v.confidence),
    "freshness: " + (v.freshness || "unknown"),
    "retrieved: " + fmtTime(data.retrieved_at),
    "total: " + fmtMs(data.timings && data.timings.total_ms)
  ];
  if (data.gaps && data.gaps.length) bits.push("gaps: " + data.gaps.join(" "));
  summary.textContent = bits.join(" · ");

  const list = $("sources");
  list.replaceChildren();
  const sources = data.sources || [];
  if (!sources.length) {{
    const p = document.createElement("div");
    p.className = "muted";
    p.textContent = data.needs_live === false
      ? "This question did not need live data."
      : "No sources were retrieved. Add a search API key for better coverage.";
    list.appendChild(p);
    return;
  }}
  for (const source of sources) {{
    const row = document.createElement("div");
    row.className = "source";
    const tier = document.createElement("span");
    tier.className = "tier " + (source.tier || "");
    tier.textContent = (source.tier || "unknown") + " · " + (source.type || "source") + " ";
    row.appendChild(tier);
    const link = document.createElement("a");
    link.href = source.url || "#";
    link.target = "_blank";
    link.rel = "noopener noreferrer";
    link.textContent = source.title || source.url || "(untitled)";
    row.appendChild(link);
    const meta = document.createElement("div");
    meta.className = "muted";
    meta.textContent = (source.domain || "") + " · " + fmtTime(source.retrieved_at);
    row.appendChild(meta);
    list.appendChild(row);
  }}
}}

(async () => {{
  try {{
    await loadSession();
    await loadStatus();
    setInterval(loadStatus, 15000);
  }} catch (error) {{
    setAuth("Session unavailable: " + error.message, true);
  }}
}})();
</script>
</body>
</html>"""
