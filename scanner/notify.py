"""Email alerts via any SMTP account (Gmail app password works). Silent if not configured."""
from __future__ import annotations

import os
import smtplib
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText


def _table(rows: list[dict], cols: list[tuple[str, str]]) -> str:
    th = "".join(f"<th style='text-align:left;padding:4px 8px;border-bottom:1px solid #ccc'>{h}</th>" for _, h in cols)
    trs = ""
    for r in rows:
        tds = "".join(f"<td style='padding:4px 8px;border-bottom:1px solid #eee'>{r.get(k, '')}</td>" for k, _ in cols)
        trs += f"<tr>{tds}</tr>"
    return f"<table style='border-collapse:collapse;font:13px sans-serif'><tr>{th}</tr>{trs}</table>"


def send(subject: str, sections: list[tuple[str, list[dict], list[tuple[str, str]]]], footer: str = "") -> None:
    host = os.getenv("SMTP_HOST") or "smtp.gmail.com"   # unset secrets arrive as ""
    port = int(os.getenv("SMTP_PORT") or "465")
    user, pwd, to = os.getenv("SMTP_USER"), os.getenv("SMTP_PASS"), os.getenv("ALERT_TO")
    if not (user and pwd and to):
        print("Email not configured — skipping alert.")
        return
    body = "".join(f"<h3 style='font:600 15px sans-serif'>{t}</h3>{_table(r, c)}" for t, r, c in sections if r)
    body += f"<p style='font:12px sans-serif;color:#777'>{footer}</p>"
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, user, to
    msg.attach(MIMEText(body, "html"))
    try:
        with smtplib.SMTP_SSL(host, port, timeout=30) as s:
            s.login(user, pwd)
            s.sendmail(user, [a.strip() for a in to.split(",")], msg.as_string())
        print(f"Alert sent to {to}")
    except Exception as e:  # noqa: BLE001
        print(f"Email failed: {e}")
