"""The sign-in log: a record of account security events.

It only records and shows. It never blocks or changes a sign-in.

Recorded: sign-ins, failed sign-in attempts, password changes and resets,
accounts created and deleted, each with the time (UTC), the account if there
is one, and the visitor's internet address. Never a password, and never the
email typed in a failed attempt. Lines older than KEEP_DAYS are removed.

Each user sees their own recent sign-ins on the Account page. To read the
whole log on the server:   python security_log.py [how many lines]
"""
import logging
import os
import sys
import time
from datetime import timedelta

from flask import request

from models import SecurityEvent, User, db, utcnow

log = logging.getLogger("peek.security")

KEEP_DAYS = 90
PRUNE_EVERY = 3600      # seconds between clean-ups, per server process
_next_prune = [0.0]

LABELS = {
    "sign_in": "Signed in",
    "sign_in_failed": "Failed sign-in",
    "password_changed": "Password changed",
    "password_reset": "Password reset by email",
    "account_created": "Account created",
    "account_deleted": "Account deleted",
}


def client_ip():
    """The visitor's address. On Fly every request arrives through Fly's proxy,
    so remote_addr is the proxy; Fly puts the real address in Fly-Client-IP."""
    return ((os.environ.get("FLY_APP_NAME") and request.headers.get("Fly-Client-IP"))
            or request.remote_addr or "unknown")


def record(kind, user=None):
    """Add one line. A problem here must never get in the way of signing in."""
    try:
        db.session.add(SecurityEvent(kind=kind, user_id=user.id if user is not None else None,
                                     ip=client_ip()[:64]))
        now = time.monotonic()
        if now >= _next_prune[0]:
            _next_prune[0] = now + PRUNE_EVERY
            SecurityEvent.query.filter(
                SecurityEvent.created_at < utcnow() - timedelta(days=KEEP_DAYS)).delete()
        db.session.commit()
    except Exception:
        db.session.rollback()
        log.exception("Could not write to the sign-in log")


def recent_sign_ins(user, limit=10):
    return (SecurityEvent.query.filter_by(user_id=user.id, kind="sign_in")
            .order_by(SecurityEvent.created_at.desc(), SecurityEvent.id.desc())
            .limit(limit).all())


def forget(user):
    """When an account is deleted its lines stay as anonymous counts."""
    SecurityEvent.query.filter_by(user_id=user.id).update({"user_id": None})


def report(limit=50):
    """Text summary for the people who run PEEK (see the module note)."""
    since = utcnow() - timedelta(days=1)
    lines = ["Last 24 hours:"]
    for kind, label in LABELS.items():
        n = SecurityEvent.query.filter(SecurityEvent.kind == kind,
                                       SecurityEvent.created_at >= since).count()
        lines.append(f"  {label:26} {n}")
    failed = (db.session.query(SecurityEvent.ip, db.func.count())
              .filter(SecurityEvent.kind == "sign_in_failed", SecurityEvent.created_at >= since)
              .group_by(SecurityEvent.ip).order_by(db.func.count().desc()).limit(5).all())
    if failed:
        lines.append("Most failed sign-ins by address (24 hours):")
        lines += [f"  {ip:40} {n}" for ip, n in failed]
    lines.append(f"Latest {limit} lines (UTC):")
    names = dict(db.session.query(User.id, User.email).all())
    for e in SecurityEvent.query.order_by(SecurityEvent.id.desc()).limit(limit):
        who = names.get(e.user_id, "(deleted account)") if e.user_id else "-"
        lines.append(f"  {e.created_at:%Y-%m-%d %H:%M}  {LABELS.get(e.kind, e.kind):26} {e.ip:40} {who}")
    return "\n".join(lines)


if __name__ == "__main__":
    from app import app
    with app.app_context():
        print(report(int(sys.argv[1]) if len(sys.argv) > 1 else 50))
