"""Erzeugt den priorisierten Fehlerreport als Markdown, HTML und JSON."""
from __future__ import annotations

import html
import json
import os
from collections import Counter
from datetime import datetime
from zoneinfo import ZoneInfo

from .core import SEV_ICON, SEVERITIES, THEMES, Result

TZ = ZoneInfo("Europe/Berlin")


def ampel(res: Result) -> str:
    w = res.worst()
    if w == "KRITISCH":
        return "🔴 KRITISCH – sofort handeln"
    if w == "HOCH":
        return "🟠 Handlungsbedarf heute"
    if w in ("MITTEL",):
        return "🟡 Läuft, aber es gibt To-dos"
    return "🟢 Alles in Ordnung"


def counts(res: Result) -> str:
    c = Counter(f.severity for f in res.findings)
    return " · ".join(f"{SEV_ICON[s]} {s}: {c[s]}" for s in SEVERITIES if c[s]) or "keine Auffälligkeiten"


def _theme_counts(items) -> str:
    c = Counter(f.severity for f in items)
    return " · ".join(f"{SEV_ICON[s]} {c[s]}" for s in SEVERITIES if c[s])


def _passed_by_theme(res: Result):
    groups = {}
    for theme, label in res.passed:
        groups.setdefault(theme, []).append(label)
    order = list(THEMES)
    return sorted(groups.items(), key=lambda kv: order.index(kv[0]) if kv[0] in order else 99)


def to_markdown(res: Result, base_url: str) -> str:
    now = datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
    lines = [f"# Shop-Monitor: {res.suite} – {now}", "",
             f"**Status:** {ampel(res)}  ", f"**Shop:** {base_url}  ", f"**Befunde:** {counts(res)}", ""]
    themes = res.by_theme()
    if themes:
        lines += ["## Überblick nach Themen", "", "| Thema | Befunde |", "|---|---|"]
        lines += [f"| {THEMES.get(t, '')} {t} | {_theme_counts(fs)} |" for t, fs in themes]
        ok_only = [t for t, _ in _passed_by_theme(res) if t not in dict(themes)]
        lines += [f"| {THEMES.get(t, '')} {t} | ✅ ok |" for t in ok_only] + [""]
    n = 0
    for theme, fs in themes:
        lines += [f"## {THEMES.get(theme, '')} {theme}", ""]
        for f in fs:
            if f.severity == "INFO":
                lines.append(f"- ⚪ *Info:* {f.title}" + (f" – {f.detail}" if f.detail else "")
                             + (f"\n   - ➜ {f.todo}" if f.todo else ""))
                continue
            n += 1
            lines.append(f"{n}. {SEV_ICON[f.severity]} **{f.severity}:** {f.title}")
            if f.url:
                lines.append(f"   - URL: {f.url}")
            if f.detail:
                lines.append(f"   - Details: {f.detail}")
            if f.todo:
                lines.append(f"   - ➜ **To-do:** {f.todo}")
        lines.append("")
    if res.passed:
        lines += [f"<details><summary>✅ Erfolgreiche Prüfungen ({len(res.passed)})</summary>", ""]
        for theme, labels in _passed_by_theme(res):
            lines += [f"**{THEMES.get(theme, '')} {theme}**", ""] + [f"- {l}" for l in labels] + [""]
        lines += ["</details>", ""]
    return "\n".join(lines)


def to_html(res: Result, base_url: str) -> str:
    now = datetime.now(TZ).strftime("%d.%m.%Y %H:%M")
    colors = {"KRITISCH": "#c62828", "HOCH": "#ef6c00", "MITTEL": "#f9a825", "NIEDRIG": "#1565c0", "INFO": "#757575"}
    sections = []
    for theme, fs in res.by_theme():
        rows = []
        for f in fs:
            url = f'<a href="{html.escape(f.url)}">{html.escape(f.url)}</a>' if f.url else ""
            rows.append(
                f'<tr><td><span class="b" style="background:{colors[f.severity]}">{f.severity}</span></td>'
                f"<td><b>{html.escape(f.title)}</b><br><small>{url}</small>"
                f"{'<br><small>' + html.escape(f.detail) + '</small>' if f.detail else ''}</td>"
                f"<td>{html.escape(f.todo)}</td></tr>")
        sections.append(f"<h2>{THEMES.get(theme, '')} {html.escape(theme)} <small>{_theme_counts(fs)}</small></h2>"
                        f"<table><tr><th>Stufe</th><th>Befund</th><th>To-do</th></tr>{''.join(rows)}</table>")
    passed = "".join(
        f"<h3>{THEMES.get(t, '')} {html.escape(t)}</h3><ul>" + "".join(f"<li>{html.escape(l)}</li>" for l in ls) + "</ul>"
        for t, ls in _passed_by_theme(res))
    return f"""<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Shop-Monitor {res.suite} {now}</title>
<style>body{{font-family:system-ui,sans-serif;max-width:1100px;margin:2rem auto;padding:0 1rem;color:#222}}
table{{border-collapse:collapse;width:100%;margin-bottom:1.5rem}}td,th{{border-bottom:1px solid #eee;padding:.5rem;vertical-align:top;text-align:left}}
h2{{margin-top:2rem;border-bottom:2px solid #222;padding-bottom:.3rem}}h2 small{{font-weight:400;font-size:.9rem}}
.b{{color:#fff;padding:2px 8px;border-radius:10px;font-size:.75rem;font-weight:600}}small{{color:#666;word-break:break-all}}
.st{{font-size:1.2rem;margin:.5rem 0 1.5rem}}</style></head><body>
<h1>Shop-Monitor: {res.suite}</h1><p>{now} · {html.escape(base_url)}</p>
<p class="st"><b>{ampel(res)}</b><br>{counts(res)}</p>
{''.join(sections) or '<p>Keine Befunde 🎉</p>'}
<details><summary>✅ Erfolgreiche Prüfungen ({len(res.passed)})</summary>{passed}</details>
</body></html>"""


def write_all(res: Result, base_url: str, outdir: str = "reports") -> dict:
    os.makedirs(outdir, exist_ok=True)
    md, ht = to_markdown(res, base_url), to_html(res, base_url)
    paths = {}
    for name, content in (("report.md", md), ("report.html", ht)):
        p = os.path.join(outdir, f"{res.suite}-{name}")
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(content)
        paths[name] = p
    with open(os.path.join(outdir, f"{res.suite}-result.json"), "w", encoding="utf-8") as fh:
        json.dump({"suite": res.suite, "time": datetime.now(TZ).isoformat(), "worst": res.worst(),
                   "stats": res.stats, "passed": res.passed,
                   "findings": [f.to_dict() for f in res.sorted_findings()]}, fh, ensure_ascii=False, indent=2)
    for name, content in res.attachments.items():
        with open(os.path.join(outdir, name), "w", encoding="utf-8") as fh:
            fh.write(content)
    # In GitHub Actions: Zusammenfassung direkt in der Lauf-Übersicht anzeigen
    summ = os.environ.get("GITHUB_STEP_SUMMARY")
    if summ:
        with open(summ, "a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    return {"markdown": md, "html": ht, **paths}
