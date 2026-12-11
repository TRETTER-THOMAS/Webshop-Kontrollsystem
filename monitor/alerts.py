"""Benachrichtigung: GitHub-Issue (Standard, ohne Passwörter) und optional E-Mail per SMTP.

GitHub-Issue-Logik je Prüfsuite:
- Befunde >= issue_min_severity  -> Issue öffnen bzw. aktualisieren; NEUE Befunde als Kommentar (= Mail)
- keine solchen Befunde mehr     -> Issue mit "✅ behoben" schließen (= Mail)
"""
from __future__ import annotations

import os
import re
import smtplib
from email.message import EmailMessage

import requests

from .core import SEV_ICON, SEV_RANK, THEMES, Result
from .report import ampel

API = "https://api.github.com"
FP_RE = re.compile(r"<!-- fp:(.*?) -->", re.S)


def _gh():
    token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if not token or not repo:
        return None, None
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
    return s, repo


def relevant(res: Result, min_sev: str):
    return [f for f in res.sorted_findings() if SEV_RANK[f.severity] <= SEV_RANK[min_sev]]


def github_issue(res: Result, cfg: dict, report_md: str):
    s, repo = _gh()
    if not s:
        print("ℹ️  Kein GITHUB_TOKEN – Issue-Alarm übersprungen (lokaler Lauf).")
        return
    ac = cfg.get("alerts", {})
    label = f"shop-alarm-{res.suite}"
    rel = relevant(res, ac.get("issue_min_severity", "HOCH"))
    run_url = f"{os.environ.get('GITHUB_SERVER_URL', 'https://github.com')}/{repo}/actions/runs/{os.environ.get('GITHUB_RUN_ID', '')}"

    s.post(f"{API}/repos/{repo}/labels", json={"name": label, "color": "d73a4a"})  # existiert evtl. schon
    found = s.get(f"{API}/repos/{repo}/issues", params={"labels": label, "state": "open"}).json()
    issue = found[0] if isinstance(found, list) and found else None

    if not rel:
        if issue:
            s.post(f"{API}/repos/{repo}/issues/{issue['number']}/comments",
                   json={"body": f"✅ Alle Befunde der Stufe {ac.get('issue_min_severity', 'HOCH')} behoben. "
                                 f"Issue wird automatisch geschlossen.\n\n[Lauf ansehen]({run_url})"})
            s.patch(f"{API}/repos/{repo}/issues/{issue['number']}", json={"state": "closed"})
            print(f"✅ Issue #{issue['number']} geschlossen.")
        return

    fps = [f.fingerprint for f in rel]
    body = (report_md + f"\n\n[Vollständigen Lauf + Report-Dateien ansehen]({run_url})\n\n"
            + "".join(f"<!-- fp:{fp} -->" for fp in fps))
    worst = rel[0].severity
    title = f"{SEV_ICON[worst]} Shop-Alarm ({res.suite}): {len(rel)} Befund(e), höchste Stufe {worst}"
    assignee = ac.get("github_assignee") or None

    if not issue:
        payload = {"title": title, "body": body[:65000], "labels": [label]}
        if assignee:
            payload["assignees"] = [assignee]
        r = s.post(f"{API}/repos/{repo}/issues", json=payload)
        print(f"🚨 Issue erstellt: {r.json().get('html_url')}")
        return

    old = set(FP_RE.findall(issue.get("body") or ""))
    new = [f for f in rel if f.fingerprint not in old]
    s.patch(f"{API}/repos/{repo}/issues/{issue['number']}", json={"title": title, "body": body[:65000]})
    if new:
        parts = ["**Neue Befunde seit dem letzten Lauf:**"]
        for theme in dict.fromkeys(f.theme for f in new):
            parts.append(f"\n**{THEMES.get(theme, '')} {theme}**")
            parts += [f"- {SEV_ICON[f.severity]} **{f.severity}** {f.title}" + (f" – {f.url}" if f.url else "")
                      + (f"\n  ➜ {f.todo}" if f.todo else "") for f in new if f.theme == theme]
        txt = "\n".join(parts) + f"\n\n[Lauf ansehen]({run_url})"
        s.post(f"{API}/repos/{repo}/issues/{issue['number']}/comments", json={"body": txt})
        print(f"🚨 Issue #{issue['number']} aktualisiert, {len(new)} neue Befunde.")
    else:
        print(f"ℹ️  Issue #{issue['number']} aktualisiert, keine neuen Befunde (keine erneute Mail).")


def email(res: Result, cfg: dict, report: dict, always: bool = False, bekannt=None):
    """Mail bei NEUEN Befunden ab email_min_severity (bekannt = Fingerprints aus dem letzten Lauf),
    beim täglichen Lauf optional immer (Tageszusammenfassung)."""
    host = os.environ.get("SMTP_HOST")
    if not host:
        return
    ac = cfg.get("alerts", {})
    rel = relevant(res, ac.get("email_min_severity", "HOCH"))
    if bekannt is not None:
        rel = [f for f in rel if f.fingerprint not in bekannt]
    if not rel and not (always and ac.get("email_daily_summary", True)):
        print("ℹ️  Keine neuen Befunde – keine Mail.")
        return
    msg = EmailMessage()
    msg["Subject"] = f"[Shop-Monitor] {res.suite}: {ampel(res)}"
    msg["From"] = os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER")
    msg["To"] = os.environ["ALERT_EMAIL_TO"]
    msg.set_content(report["markdown"])
    msg.add_alternative(report["html"], subtype="html")
    port = int(os.environ.get("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=30) as smtp:
        smtp.starttls()
        smtp.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        smtp.send_message(msg)
    print("📧 Mail versendet.")
