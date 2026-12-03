"""
Outgoing mail: the password-reset link and the link that confirms a new account's address.

Two ways out, configured by environment variables:

    CAMPUS_BREVO_API_KEY  Brevo's HTTP API (https://api.brevo.com). Preferred:
                          it goes over HTTPS, which every host allows — free
                          Render, for one, blocks the SMTP ports.
    CAMPUS_SMTP_HOST      an SMTP server, e.g. smtp.gmail.com, used when there
                          is no Brevo key
    CAMPUS_SMTP_PORT      587 by default (STARTTLS); 465 switches to implicit TLS
    CAMPUS_SMTP_USER      login, if the server wants one
    CAMPUS_SMTP_PASSWORD
    CAMPUS_MAIL_FROM      the sender; with Brevo it must be a sender verified
                          in the Brevo account. CAMPUS_SMTP_USER by default.

With neither configured nothing is sent: the link is written to the server log
instead, which is what you want on a laptop and never what you want in
production.
"""
from __future__ import annotations

import json
import logging
import os
import smtplib
import ssl
import urllib.error
import urllib.request
from email.message import EmailMessage
from html import escape

log = logging.getLogger("campus.mail")

BREVO_URL = "https://api.brevo.com/v3/smtp/email"
SENDER_NAME = "SDU Campus Assistant"
SUBJECT = "Reset your SDU Campus Assistant password"
VERIFY_SUBJECT = "Confirm your SDU Campus Assistant account"


def mail_configured() -> bool:
    return bool(os.environ.get("CAMPUS_BREVO_API_KEY") or os.environ.get("CAMPUS_SMTP_HOST"))


def _sender() -> str:
    return os.environ.get("CAMPUS_MAIL_FROM") or os.environ.get("CAMPUS_SMTP_USER", "")


def _texts(link: str, minutes: int) -> tuple[str, str]:
    text = (
        "Someone — hopefully you — asked to reset the password of your SDU Campus "
        "Assistant account.\n\n"
        f"Choose a new password here (the link works once, for {minutes} minutes):\n\n"
        f"{link}\n\n"
        "If it wasn't you, ignore this email: your password stays as it is.\n"
    )
    html = (
        "<p>Someone — hopefully you — asked to reset the password of your SDU Campus "
        "Assistant account.</p>"
        f'<p><a href="{escape(link)}">Choose a new password</a> — the link works once, '
        f"for {minutes} minutes.</p>"
        f'<p style="color:#555">If the button does not open, copy this address:<br>{escape(link)}</p>'
        "<p>If it wasn't you, ignore this email: your password stays as it is.</p>"
    )
    return text, html


def _verify_texts(link: str, hours: int) -> tuple[str, str]:
    text = (
        "Someone — hopefully you — created an SDU Campus Assistant account with this address.\n\n"
        f"Confirm it's yours to open the account (the link works once, for {hours} hours):\n\n"
        f"{link}\n\n"
        "If it wasn't you, ignore this email: without the link the account never opens.\n"
    )
    html = (
        "<p>Someone — hopefully you — created an SDU Campus Assistant account with this address.</p>"
        f'<p><a href="{escape(link)}">Confirm it\'s you</a> — the link works once, for {hours} hours.</p>'
        f'<p style="color:#555">If the button does not open, copy this address:<br>{escape(link)}</p>'
        "<p>If it wasn't you, ignore this email: without the link the account never opens.</p>"
    )
    return text, html


def send_reset_link(email: str, link: str, minutes: int) -> bool:
    """Mail the reset link. True when the mail service accepted it; a failure is
    logged, because the person has already been answered."""
    text, html = _texts(link, minutes)
    return _send(email, SUBJECT, text, html, "password reset", link)


def send_verify_link(email: str, link: str, hours: int) -> bool:
    """Mail the link that confirms a new account's address."""
    text, html = _verify_texts(link, hours)
    return _send(email, VERIFY_SUBJECT, text, html, "address confirmation", link)


def _developer_texts(report: dict, link: str) -> tuple[str, str, str]:
    what = "service" if report["kind"] == "service" else "room"
    subject = f"Report #{report['report_id']}: {report['label']} ({what}) needs the plan changed"
    handed = report.get("developer_by") or "an administrator"
    text = (
        f"{handed} handed you a wrong-location report the administrators' form can't fix.\n\n"
        f"About: {report['label']} ({what} {report['target_id']})\n"
        f"The reporter wrote: {report['comment']}\n\n"
        "Fix the place in data/campus.sql, rebuild with tools/build_db.py and deploy; "
        "then mark the report fixed on the administrators' page:\n\n"
        f"{link}\n"
    )
    html = (
        f"<p>{escape(handed)} handed you a wrong-location report the administrators' form can't fix.</p>"
        f"<p><b>{escape(report['label'])}</b> ({what} {escape(report['target_id'])})<br>"
        f"The reporter wrote: <i>{escape(report['comment'])}</i></p>"
        "<p>Fix the place in <code>data/campus.sql</code>, rebuild with <code>tools/build_db.py</code> "
        "and deploy; then mark the report fixed on "
        f'<a href="{escape(link)}">the administrators\' page</a>.</p>'
    )
    return subject, text, html


def send_developer_note(email: str, report: dict, link: str) -> bool:
    """Tell a developer that a report was handed to them (US27). The report itself
    stays in the database; this only says there is one."""
    subject, text, html = _developer_texts(report, link)
    return _send(email, subject, text, html, "report for the developer", link)


def _send(email: str, subject: str, text: str, html: str, what: str, link: str) -> bool:
    if os.environ.get("CAMPUS_BREVO_API_KEY"):
        return _send_brevo(email, subject, text, html, what)
    if os.environ.get("CAMPUS_SMTP_HOST"):
        return _send_smtp(email, subject, text, html, what)
    log.warning("No mail service configured (CAMPUS_BREVO_API_KEY or CAMPUS_SMTP_HOST) — "
                "%s link for %s: %s", what, email, link)
    return False


def _send_brevo(email: str, subject: str, text: str, html: str, what: str) -> bool:
    payload = {
        "sender": {"email": _sender(), "name": SENDER_NAME},
        "to": [{"email": email}],
        "subject": subject,
        "textContent": text,
        "htmlContent": html,
    }
    request = urllib.request.Request(
        BREVO_URL, data=json.dumps(payload).encode(), method="POST",
        headers={"api-key": os.environ["CAMPUS_BREVO_API_KEY"],
                 "content-type": "application/json", "accept": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=15) as response:
            log.info("The %s email to %s was accepted by Brevo (%s)", what, email, response.status)
            return True
    except urllib.error.HTTPError as err:
        # Brevo says why: an unverified sender, a bad key, a blocked account
        log.error("Brevo refused the %s email to %s: %s %s",
                  what, email, err.code, err.read().decode(errors="replace")[:500])
    except OSError:
        log.exception("Could not reach Brevo to send the %s email to %s", what, email)
    return False


def _send_smtp(email: str, subject: str, text: str, html: str, what: str) -> bool:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = _sender()
    msg["To"] = email
    msg.set_content(text)
    msg.add_alternative(html, subtype="html")

    host = os.environ["CAMPUS_SMTP_HOST"]
    port = int(os.environ.get("CAMPUS_SMTP_PORT", "587"))
    user = os.environ.get("CAMPUS_SMTP_USER")
    password = os.environ.get("CAMPUS_SMTP_PASSWORD")
    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, context=context, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            server.starttls(context=context)
        with server:
            if user:
                server.login(user, password or "")
            server.send_message(msg)
        return True
    except (OSError, smtplib.SMTPException):
        # the request has already been answered; all that is left is to say so
        log.exception("Could not send the %s email to %s", what, email)
        return False
