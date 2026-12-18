"""Daily safety copies of the SQLite database.

Once a day (on the first visit of the day, UTC) the site saves a clean copy of
peek.db into <data folder>/backups/peek-YYYY-MM-DD.db and keeps the newest
KEEP copies. The copy is made with SQLite's own backup feature, so it is safe
while the site is in use, and it is checked before it replaces anything.

This guards against a bad update or a damaged file. It lives on the same disk
as the database, so it does NOT guard against losing the disk itself; the
host's volume snapshots cover that (see DEPLOY.md, "Backups").

To restore, see DEPLOY.md. To make a copy right now:  python backups.py <data folder>
"""
import logging
import os
import sqlite3
import sys
import threading
import time
from datetime import datetime, timezone

log = logging.getLogger("peek.backups")

KEEP = 14                 # how many daily copies to keep
CHECK_EVERY = 600         # seconds between "is today's copy there?" checks, per process
STALE_PART = 3600         # a half-written copy older than this is abandoned and retried

_state = {"db": None, "dir": None, "next_check": 0.0}
_lock = threading.Lock()


def _today():
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _name(day):
    return f"peek-{day}.db"


def list_backups(folder):
    """Finished copies, newest first."""
    try:
        names = [n for n in os.listdir(folder)
                 if n.startswith("peek-") and n.endswith(".db")]
    except FileNotFoundError:
        return []
    return sorted(names, reverse=True)


def make_backup(db_path, folder, day=None):
    """Write today's copy if it isn't there yet. Returns its path, or None if
    nothing was done (already there, another process is writing it, no database)."""
    day = day or _today()
    final = os.path.join(folder, _name(day))
    if os.path.exists(final) or not os.path.exists(db_path):
        return None
    os.makedirs(folder, exist_ok=True)
    part = final + ".part"
    try:
        if time.time() - os.path.getmtime(part) > STALE_PART:
            os.remove(part)
    except OSError:
        pass
    try:
        # Creating the file is the claim: only one process gets to make the copy.
        os.close(os.open(part, os.O_CREAT | os.O_EXCL | os.O_WRONLY))
    except FileExistsError:
        return None
    src = dst = None
    try:
        src = sqlite3.connect(db_path, timeout=30)
        dst = sqlite3.connect(part)
        src.backup(dst)
        ok = dst.execute("PRAGMA integrity_check").fetchone()[0]
        dst.close()
        dst = None
        if ok != "ok":
            raise RuntimeError(f"copy failed its check: {ok}")
        os.replace(part, final)
    except Exception:
        log.exception("Database backup failed")
        if dst is not None:
            dst.close()
        try:
            os.remove(part)
        except OSError:
            pass
        return None
    finally:
        if src is not None:
            src.close()
    for old in list_backups(folder)[KEEP:]:
        try:
            os.remove(os.path.join(folder, old))
        except OSError:
            pass
    log.warning("Database backup written: %s", final)
    return final


def _maybe_backup():
    now = time.monotonic()
    if now < _state["next_check"]:
        return
    with _lock:
        if now < _state["next_check"]:
            return
        _state["next_check"] = now + CHECK_EVERY
    if os.path.exists(os.path.join(_state["dir"], _name(_today()))):
        return
    threading.Thread(target=make_backup, args=(_state["db"], _state["dir"]),
                     daemon=True).start()


def init_app(app):
    url = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    if not url.startswith("sqlite:///") or os.environ.get("PEEK_BACKUPS") == "0":
        return  # a hosted database has its own backups
    db_path = url[len("sqlite:///"):]
    _state["db"] = db_path
    _state["dir"] = os.path.join(os.path.dirname(db_path), "backups")
    _state["next_check"] = 0.0
    app.before_request(_maybe_backup)


if __name__ == "__main__":
    data = sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PEEK_DATA_DIR", "instance")
    logging.basicConfig(level=logging.WARNING)
    made = make_backup(os.path.join(data, "peek.db"), os.path.join(data, "backups"))
    print(made or "Nothing to do (today's copy already exists, or no database found).")
    print("Copies:", ", ".join(list_backups(os.path.join(data, "backups"))) or "none")
