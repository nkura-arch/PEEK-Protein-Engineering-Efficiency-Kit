"""Wires accounts, the database and the saved-work library into the Flask app.

app.py calls configure(app) right after creating the app and finalize(app)
once all tool routes are defined.

Configuration (environment variables):
  SESSION_SECRET  Secret key for sessions. If unset, a random key is generated
                  once and kept in instance/secret_key.
  PEEK_DATA_DIR   Folder that survives deploys (the Fly volume, /data). The
                  SQLite database peek.db and the secret key are kept there.
                  If unset, the app's instance/ folder is used (fine locally).
  DATABASE_URL    Optional. A full database URL (e.g. a hosted Postgres) to
                  use instead of the SQLite file.
  PEEK_HTTPS      Set to 1 on the live site so cookies are HTTPS-only.
"""
import logging
import os
import secrets
import sqlite3

from flask import g, jsonify, redirect, request, url_for
from flask_login import LoginManager
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import event
from sqlalchemy.engine import Engine

from models import User, db

log = logging.getLogger("peek.platform")
login_manager = LoginManager()
csrf = CSRFProtect()


def _data_dir(app):
    """Folder for files that must survive restarts and deploys (the database,
    the generated secret key). On the live site PEEK_DATA_DIR points at the
    mounted storage volume; locally it is the app's instance/ folder."""
    path = os.environ.get("PEEK_DATA_DIR") or app.instance_path
    os.makedirs(path, exist_ok=True)
    return path


def _secret_key(app):
    key = os.environ.get("SESSION_SECRET")
    if key:
        return key
    path = os.path.join(_data_dir(app), "secret_key")
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as fh:
            key = fh.read().strip()
        if key:
            return key
    key = secrets.token_hex(32)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(key)
    return key


def _database_url(app):
    url = os.environ.get("DATABASE_URL")
    if url:
        # Some hosts still hand out the legacy scheme SQLAlchemy rejects.
        if url.startswith("postgres://"):
            url = "postgresql://" + url[len("postgres://"):]
        return url
    return "sqlite:///" + os.path.join(_data_dir(app), "peek.db")


@event.listens_for(Engine, "connect")
def _tune_sqlite(dbapi_connection, connection_record):
    """The live site runs several server processes against one SQLite file.
    WAL mode lets them read while one writes, and the timeout makes a writer
    wait its turn instead of failing with "database is locked"."""
    if not isinstance(dbapi_connection, sqlite3.Connection):
        return
    cursor = dbapi_connection.cursor()
    try:
        cursor.execute("PRAGMA busy_timeout=10000")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
    except sqlite3.Error:
        pass  # e.g. an in-memory database; the defaults are fine there
    finally:
        cursor.close()


def configure(app):
    app.secret_key = _secret_key(app)
    app.config["SQLALCHEMY_DATABASE_URI"] = _database_url(app)
    app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True}
    if os.environ.get("FLY_APP_NAME") and not (
            os.environ.get("PEEK_DATA_DIR") or os.environ.get("DATABASE_URL")):
        log.error("PEEK is running on Fly without PEEK_DATA_DIR or DATABASE_URL: "
                  "accounts and saved work will be ERASED at the next deploy. See DEPLOY.md.")
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
    app.config["REMEMBER_COOKIE_HTTPONLY"] = True
    if os.environ.get("PEEK_HTTPS") == "1":
        app.config["SESSION_COOKIE_SECURE"] = True
        app.config["REMEMBER_COOKIE_SECURE"] = True
    app.config["WTF_CSRF_TIME_LIMIT"] = None  # token lives as long as the session

    db.init_app(app)
    csrf.init_app(app)
    login_manager.init_app(app)

    @login_manager.user_loader
    def load_user(user_id):
        try:
            return db.session.get(User, int(user_id))
        except (TypeError, ValueError):
            return None

    @login_manager.unauthorized_handler
    def unauthorized():
        if request.is_json:
            return jsonify(error="Please sign in first."), 401
        # After sign-in, go back to the page the user was on.
        target = request.full_path if request.method == "GET" else (request.referrer or "")
        if target.startswith(request.host_url):
            target = "/" + target[len(request.host_url):]
        return redirect(url_for("auth.login", next=target.rstrip("?")))


# Columns added to a table after it first went live. db.create_all() makes
# missing tables but never changes an existing one, so these are added by hand.
# Each entry only ever ADDS a column with a default; nothing is changed or removed.
_LATER_COLUMNS = [
    ("messages", "status", "VARCHAR(10) NOT NULL DEFAULT ''", None),
    # Accounts made before email confirmation existed count as confirmed.
    ("users", "email_confirmed_at", "DATETIME",
     "UPDATE users SET email_confirmed_at = created_at"),
]


def _add_missing_columns():
    from sqlalchemy import inspect, text
    inspector = inspect(db.engine)
    for table, column, ddl, fill in _LATER_COLUMNS:
        try:
            if not inspector.has_table(table):
                continue
            if column in {c["name"] for c in inspector.get_columns(table)}:
                continue
            with db.engine.begin() as conn:
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}"))
                if fill:  # runs once, in the same step that adds the column
                    conn.execute(text(fill))
            log.warning("Added column %s.%s to the database.", table, column)
        except Exception:  # e.g. another process added it a moment earlier
            log.exception("Could not add column %s.%s", table, column)


def finalize(app):
    from auth import bp as auth_bp
    from library import TOOLS, bp as library_bp

    import history

    app.register_blueprint(auth_bp)
    app.register_blueprint(library_bp)
    history.init_app(app)   # records each signed-in run; adds the History page

    import profiles
    profiles.init_app(app)  # profile pages and the avatar helpers templates use

    import inbox
    inbox.init_app(app)     # messages between users about saved work

    # The tool forms are stateless calculations (nothing is stored or changed),
    # so they don't need CSRF tokens. Every account/library route is protected.
    for endpoint in TOOLS:
        csrf.exempt(app.view_functions[endpoint])

    @app.context_processor
    def inject_library_context():
        item = g.get("peek_item")
        run = None
        if item is None and request.method == "POST" and request.endpoint in TOOLS:
            run = {"tool": request.endpoint, "inputs": request.form.to_dict()}
        return {
            "peek_run": run,
            "peek_item": item,
            "peek_item_ctx": g.get("peek_item_ctx") or {},
        }

    with app.app_context():
        db.create_all()
        _add_missing_columns()
        # Gunicorn loads the app once and then copies it into each worker
        # process. Close the connection used above so every worker opens its
        # own instead of sharing one, which databases don't allow.
        db.engine.dispose()

    import backups
    backups.init_app(app)   # one safety copy of the database per day
