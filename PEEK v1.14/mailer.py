"""Sends PEEK's account emails (currently: password reset) over SMTP.

Works with any email provider that offers SMTP. Configure it with environment
variables; until they are set, no email is sent (see `is_configured`).

  SMTP_HOST      e.g. smtp.resend.com, smtp.postmarkapp.com, smtp.gmail.com
  SMTP_PORT      587 (STARTTLS, the default) or 465 (SSL)
  SMTP_USER      login for the SMTP server
  SMTP_PASSWORD  password / API key for the SMTP server
  MAIL_FROM      address the email comes from, e.g. "PEEK <contact@peekbiology.com>"
"""
import logging
import os
import smtplib
import ssl
from email.message import EmailMessage

log = logging.getLogger("peek.mail")


def is_configured():
    return bool(os.environ.get("SMTP_HOST") and os.environ.get("MAIL_FROM"))


def send_email(to, subject, body):
    """Send a plain-text email. Returns True if it was handed to the mail server."""
    if not is_configured():
        return False
    msg = EmailMessage()
    msg["From"] = os.environ["MAIL_FROM"]
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    host = os.environ["SMTP_HOST"]
    port = int(os.environ.get("SMTP_PORT", "587"))
    user = os.environ.get("SMTP_USER")
    password = os.environ.get("SMTP_PASSWORD")
    context = ssl.create_default_context()
    try:
        if port == 465:
            server = smtplib.SMTP_SSL(host, port, timeout=15, context=context)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            server.starttls(context=context)
        with server:
            if user and password:
                server.login(user, password)
            server.send_message(msg)
        return True
    except Exception:
        # Never show mail-server errors to the visitor; keep them in the log.
        log.exception("Could not send email")
        return False
