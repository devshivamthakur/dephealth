"""Output formats: terminal table, JSON, Markdown (PR comments) and self-contained HTML."""

from __future__ import annotations

import html
import json
import os
import sys
from pathlib import Path

from . import __version__
from .models import Status
from .policy import SIGNAL_NAMES
from .scan import ScanResult

LABELS = {
    "bus_factor": "Bus factor",
    "release_drought": "Release drought",
    "cadence_decay": "Cadence decay",
    "activity_drop": "Activity drop",
    "backlog_growth": "Backlog growth",
    "new_release_authority": "New release authority",
    "license_change": "License change",
    "archived_or_yanked": "Archived or yanked",
}
_ICONS = {"pass": "✓", "warn": "!", "fail": "✗", "unknown": "?"}
_EMOJI = {"pass": "🟢", "warn": "🟡", "fail": "🔴", "unknown": "⚪"}


def to_dict(result: ScanResult) -> dict:
    return {
        "tool": "dephealth",
        "version": __version__,
        "lockfile": result.lockfile,
        "policy": result.policy.source,
        "summary": result.counts(),
        "exit_code": result.exit_code(),
        "stats": result.stats,
        "warnings": result.warnings,
        "packages": [r.to_dict() for r in result.reports],
    }


def render_json(result: ScanResult) -> str:
    return json.dumps(to_dict(result), indent=2)


# --- terminal ----------------------------------------------------------------------------


def _color(enabled: bool):
    codes = {"pass": "32", "warn": "33", "fail": "31", "unknown": "90", "dim": "2", "bold": "1"}

    def paint(text: str, kind: str) -> str:
        return f"\033[{codes[kind]}m{text}\033[0m" if enabled else text

    return paint


def render_text(result: ScanResult, verbose: bool = False, color: bool | None = None) -> str:
    if color is None:
        color = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
    c = _color(color)
    lines: list[str] = []
    shown = 0
    for r in result.reports:
        if r.ignored:
            continue
        flagged = [f for f in r.findings if f.status in (Status.WARN, Status.FAIL)]
        if not flagged and not verbose:
            continue
        shown += 1
        kind = (
            "direct" if r.package.direct else f"via {', '.join(sorted(r.package.parent_names)[:3])}"
        )
        status = r.status.value
        eco = "" if r.package.ecosystem == "pypi" else f" {r.package.ecosystem}"
        lines.append(
            f"{c(_ICONS[status], status)} {c(r.package.name, 'bold')} {r.package.version}"
            f"  {c(kind + eco, 'dim')}"
        )
        for f in r.findings if verbose else flagged:
            lines.append(
                f"    {c(_ICONS[f.status.value], f.status.value)} "
                f"{LABELS.get(f.signal, f.signal):<22} {f.summary}"
            )
    if not shown:
        lines.append(c("No maintenance risks found at the configured thresholds.", "pass"))

    counts = result.counts()
    lines.append("")
    lines.append(
        f"{result.stats['packages']} packages · "
        + " · ".join(
            c(f"{counts[k]} {k}", k) for k in ("fail", "warn", "unknown", "pass") if counts[k]
        )
        + c(
            f"  ({result.stats['duration_s']}s, {result.stats['cache_hits']} cached lookups)",
            "dim",
        )
    )
    for w in result.warnings:
        lines.append(c(f"note: {w}", "dim"))
    return "\n".join(lines)


# --- markdown ----------------------------------------------------------------------------

MARKER = "<!-- dephealth-report -->"


def render_markdown(result: ScanResult, max_rows: int = 30) -> str:
    counts = result.counts()
    code = result.exit_code()
    head = "🔴 Dependency health check failed" if code else "🟢 Dependency health check passed"
    out = [
        MARKER,
        f"### {head}",
        "",
        f"`{_lock_names(result)}` · {result.stats['packages']} packages · "
        f"{counts['fail']} fail · {counts['warn']} warn · {counts['unknown']} unknown",
        "",
    ]
    flagged = [
        r for r in result.reports if not r.ignored and r.status in (Status.FAIL, Status.WARN)
    ]
    if flagged:
        out += ["| | Package | Version | Finding |", "|---|---|---|---|"]
        for r in flagged[:max_rows]:
            bad = [f for f in r.findings if f.status in (Status.FAIL, Status.WARN)]
            text = "<br>".join(
                f"{_EMOJI[f.status.value]} **{LABELS[f.signal]}**: {_md(f.summary)}" for f in bad
            )
            notes = [] if r.package.ecosystem == "pypi" else [r.package.ecosystem]
            if not r.package.direct:
                notes.append("transitive")
            name = f"`{r.package.name}`" + (f" *({', '.join(notes)})*" if notes else "")
            out.append(f"| {_EMOJI[r.status.value]} | {name} | {r.package.version} | {text} |")
        if len(flagged) > max_rows:
            out.append(f"\n…and {len(flagged) - max_rows} more in the full report.")
    else:
        out.append("No maintenance risks found at the configured thresholds.")
    if result.warnings:
        out += ["", "<details><summary>Notes</summary>", ""]
        out += [f"- {_md(w)}" for w in result.warnings]
        out += ["", "</details>"]
    out += [
        "",
        "<sub>Signals describe risk you carry as a consumer, not the conduct of maintainers. "
        "Generated by dephealth "
        f"{__version__}.</sub>",
    ]
    return "\n".join(out)


def _lock_names(result: ScanResult) -> str:
    return ", ".join(Path(p.strip()).name for p in result.lockfile.split(","))


def _md(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


# --- html --------------------------------------------------------------------------------


def render_html(result: ScanResult) -> str:
    payload = json.dumps(to_dict(result), separators=(",", ":")).replace("</", "<\\/")
    labels = json.dumps({k: LABELS[k] for k in SIGNAL_NAMES})
    title = f"Dependency health · {html.escape(_lock_names(result))}"
    return (
        _HTML.replace("{{TITLE}}", title).replace("{{DATA}}", payload).replace("{{LABELS}}", labels)
    )


_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{TITLE}}</title>
<style>
:root{--bg:#fbfbfa;--fg:#1c1c1a;--muted:#6b6b66;--line:#e4e3df;--card:#fff;
--pass:#2f7d4f;--warn:#a36a00;--fail:#c2362b;--unknown:#8a8a84;--chip:#f1f0ec}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--fg:#ecebe7;--muted:#9a9993;
--line:#2c2c29;--card:#1d1d1b;--pass:#5fbf83;--warn:#e0a63a;--fail:#ef6a5e;--unknown:#8a8a84;--chip:#262624}}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,-apple-system,"Segoe UI",sans-serif}
main{max-width:1080px;margin:0 auto;padding:32px 16px 64px}
h1{font-size:22px;margin:0 0 4px}
.sub{color:var(--muted);font-size:13px;margin-bottom:24px}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:12px;margin-bottom:24px}
.tile{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:14px 16px;cursor:pointer;text-align:left;color:inherit;font:inherit}
.tile[aria-pressed=true]{outline:2px solid var(--fg)}
.tile b{display:block;font-size:26px;font-variant-numeric:tabular-nums}
.tile span{color:var(--muted);font-size:13px}
.fail b{color:var(--fail)}.warn b{color:var(--warn)}.pass b{color:var(--pass)}.unknown b{color:var(--unknown)}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:12px}
input,select{font:inherit;padding:7px 10px;border:1px solid var(--line);border-radius:8px;background:var(--card);color:var(--fg)}
input{flex:1;min-width:180px}
.pkg{background:var(--card);border:1px solid var(--line);border-radius:10px;margin-bottom:8px}
.pkg summary{display:flex;gap:10px;align-items:center;padding:10px 14px;cursor:pointer;list-style:none;flex-wrap:wrap}
.pkg summary::-webkit-details-marker{display:none}
.dot{width:10px;height:10px;border-radius:50%;flex:none}
.d-pass{background:var(--pass)}.d-warn{background:var(--warn)}.d-fail{background:var(--fail)}.d-unknown{background:var(--unknown)}
.name{font-weight:600}.ver{color:var(--muted);font-variant-numeric:tabular-nums}
.chip{font-size:12px;background:var(--chip);border-radius:99px;padding:1px 8px;color:var(--muted)}
.flags{margin-left:auto;color:var(--muted);font-size:13px}
table{width:100%;border-collapse:collapse;font-size:14px}
td{padding:7px 14px;border-top:1px solid var(--line);vertical-align:top}
td:first-child{width:200px;white-space:nowrap}
.s-pass{color:var(--pass)}.s-warn{color:var(--warn)}.s-fail{color:var(--fail)}.s-unknown{color:var(--unknown)}
.notes{color:var(--muted);font-size:13px;margin-top:24px}
a{color:inherit}
@media (max-width:560px){td:first-child{width:auto;white-space:normal}.flags{margin-left:0;width:100%}}
</style>
</head>
<body>
<main>
<h1 id="title"></h1>
<div class="sub" id="sub"></div>
<div class="tiles" id="tiles"></div>
<div class="bar">
  <input id="q" type="search" placeholder="Filter packages" aria-label="Filter packages">
  <select id="scope" aria-label="Scope"><option value="all">Direct and transitive</option>
  <option value="direct">Direct only</option><option value="transitive">Transitive only</option></select>
</div>
<div id="list"></div>
<div class="notes" id="notes"></div>
</main>
<script>
const R = {{DATA}};
const L = {{LABELS}};
const $ = id => document.getElementById(id);
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
let filter = R.summary.fail ? "fail" : (R.summary.warn ? "warn" : "all");
$("title").textContent = "Dependency health";
$("sub").textContent = `${R.lockfile} · ${R.stats.packages} packages · ${R.stats.repositories} repositories · scanned ${R.stats.scanned_at} · dephealth ${R.version}`;
function tiles(){
  const t = [["fail","Fail"],["warn","Warn"],["unknown","Unknown"],["pass","Pass"],["all","All"]];
  $("tiles").innerHTML = t.map(([k,l]) => `<button class="tile ${k}" data-k="${k}" aria-pressed="${filter===k}"><b>${k==="all"?R.stats.packages:R.summary[k]}</b><span>${l}</span></button>`).join("");
  $("tiles").querySelectorAll(".tile").forEach(b => b.onclick = () => { filter = b.dataset.k; tiles(); list(); });
}
function list(){
  const q = $("q").value.trim().toLowerCase(), scope = $("scope").value;
  const rows = R.packages.filter(p => !p.ignored
    && (filter === "all" || p.status === filter)
    && (scope === "all" || (scope === "direct") === p.direct)
    && (!q || p.name.toLowerCase().includes(q)));
  $("list").innerHTML = rows.map(p => {
    const bad = p.findings.filter(f => f.status === "fail" || f.status === "warn");
    const via = p.direct ? "direct" : "via " + p.via.slice(0,3).join(", ");
    const repo = p.repo ? `<a class="chip" href="https://github.com/${esc(p.repo)}" target="_blank" rel="noopener">${esc(p.repo)}</a>` : "";
    const vul = p.known_vulnerabilities ? `<span class="chip">${p.known_vulnerabilities} known advisories</span>` : "";
    return `<details class="pkg" ${bad.length && rows.length < 40 ? "open" : ""}><summary>
      <span class="dot d-${p.status}"></span><span class="name">${esc(p.name)}</span>
      <span class="ver">${esc(p.version)}</span>${p.ecosystem !== "pypi" ? `<span class="chip">${esc(p.ecosystem)}</span>` : ""}<span class="chip">${esc(via)}</span>${repo}${vul}
      <span class="flags">${bad.map(f => esc(L[f.signal])).join(" · ")}</span></summary>
      <table>${p.findings.map(f => `<tr><td class="s-${f.status}">${esc(L[f.signal])}</td><td>${esc(f.summary)}</td></tr>`).join("")}</table></details>`;
  }).join("") || `<p class="sub">Nothing matches.</p>`;
}
$("notes").innerHTML = (R.warnings.map(w => `<p>Note: ${esc(w)}</p>`).join("")) +
  "<p>Signals describe risk you carry as a consumer of these packages, not the conduct of their maintainers.</p>";
$("q").oninput = list; $("scope").onchange = list;
tiles(); list();
</script>
</body>
</html>
"""
