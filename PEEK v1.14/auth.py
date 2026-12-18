"""Account routes: register, sign in, sign out, account settings, password reset."""
import logging
import os
import re
import time

from flask import (Blueprint, current_app, flash, make_response, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required, login_user, logout_user
from itsdangerous import BadSignature, URLSafeTimedSerializer

import mailer
from models import User, db

bp = Blueprint("auth", __name__)
log = logging.getLogger("peek.auth")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LEN = 8

RESET_LINK_MINUTES = 60
RESET_REQUESTS_PER_WINDOW = 5      # per visitor address
RESET_WINDOW_SECONDS = 15 * 60
_reset_requests = {}               # address -> recent request times (per server process)


def safe_next(target):
    """Only follow same-site relative redirects after sign-in."""
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return None


def _after_login():
    return redirect(safe_next(request.values.get("next")) or url_for("library.index"))


@bp.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return _after_login()
    name = email = ""
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:120]
        email = request.form.get("email", "").strip().lower()[:255]
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        error = None
        if not name:
            error = "Please enter your name."
        elif not EMAIL_RE.match(email):
            error = "Please enter a valid email address."
        elif len(password) < MIN_PASSWORD_LEN:
            error = f"Password must be at least {MIN_PASSWORD_LEN} characters."
        elif password != confirm:
            error = "The two passwords don't match."
        elif User.query.filter_by(email=email).first():
            error = "An account with that email already exists. Try signing in."

        if error:
            flash(error, "error")
        else:
            user = User(name=name, email=email)
            user.set_password(password)
            db.session.add(user)
            db.session.commit()
            login_user(user, remember=True)
            flash(f"Welcome to PEEK, {user.name}.", "success")
            return _after_login()
    return render_template("auth/register.html", name=name, email=email,
                           next=safe_next(request.values.get("next")) or "")


@bp.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return _after_login()
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email).first()
        if user and user.check_password(password):
            login_user(user, remember=request.form.get("remember") == "on")
            return _after_login()
        flash("Wrong email or password.", "error")
    return render_template("auth/login.html", email=email,
                           next=safe_next(request.values.get("next")) or "")


# ---------- forgot / reset password ----------
#
# A reset link carries a signed token (signed with the app's secret key) holding
# the user's id and a fingerprint of their current password hash. It therefore
#   - can't be forged or altered,
#   - expires after RESET_LINK_MINUTES,
#   - stops working once the password changes (so each link works only once).
# Nothing about pending resets is stored in the database.

def _reset_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="peek-password-reset")


def _password_fingerprint(user):
    return user.password_hash[-16:]


def make_reset_token(user):
    return _reset_serializer().dumps({"id": user.id, "fp": _password_fingerprint(user)})


def user_for_reset_token(token):
    try:
        data = _reset_serializer().loads(token, max_age=RESET_LINK_MINUTES * 60)
        user = db.session.get(User, int(data["id"]))
    except (BadSignature, KeyError, TypeError, ValueError):
        return None
    if user is None or data.get("fp") != _password_fingerprint(user):
        return None
    return user


def _reset_url(token):
    # In production set PEEK_BASE_URL (e.g. https://peekbiology.com) so emailed
    # links never depend on the address the request claims to be for.
    base = os.environ.get("PEEK_BASE_URL", "").rstrip("/")
    if base:
        return base + url_for("auth.reset_password", token=token)
    return url_for("auth.reset_password", token=token, _external=True)


def _too_many_reset_requests():
    now = time.time()
    # On Fly every request arrives through Fly's proxy, so remote_addr is the
    # proxy; Fly puts the visitor's real address in Fly-Client-IP.
    key = ((os.environ.get("FLY_APP_NAME") and request.headers.get("Fly-Client-IP"))
           or request.remote_addr or "unknown")
    recent = [t for t in _reset_requests.get(key, []) if now - t < RESET_WINDOW_SECONDS]
    limited = len(recent) >= RESET_REQUESTS_PER_WINDOW
    if not limited:
        recent.append(now)
    _reset_requests[key] = recent
    return limited


def _is_local_developer():
    """True only when the browser is on the same computer as the app, with no
    proxy in between. Used to show the reset link on screen while no email
    service is connected, which must never happen on a public server."""
    return (request.remote_addr in ("127.0.0.1", "::1")
            and "X-Forwarded-For" not in request.headers
            and not os.environ.get("FLY_APP_NAME"))


@bp.route("/forgot-password", methods=["GET", "POST"])
def forgot_password():
    email = ""
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        if _too_many_reset_requests():
            flash("Too many reset requests. Please wait a few minutes and try again.", "error")
            return render_template("auth/forgot.html", email=email)

        user = User.query.filter_by(email=email).first() if EMAIL_RE.match(email) else None
        local_link = None
        if user:
            link = _reset_url(make_reset_token(user))
            sent = mailer.send_email(
                user.email,
                "Reset your PEEK password",
                f"Hi {user.name},\n\n"
                "Someone asked to reset the password for your PEEK account. "
                f"Use this link to choose a new one (it works for {RESET_LINK_MINUTES} minutes):\n\n"
                f"{link}\n\n"
                "If this wasn't you, you can ignore this email. Your password stays the same.\n\n"
                "PEEK - Protein Engineering Efficiency Kit\n",
            )
            if not sent and not mailer.is_configured():
                log.warning("Email is not set up, so the reset email for user %s was not sent.", user.id)
                if _is_local_developer():
                    local_link = link
        # Same answer whether or not the account exists, so this page can't be
        # used to find out who has a PEEK account.
        return render_template("auth/forgot.html", email=email, submitted=True, local_link=local_link)
    return render_template("auth/forgot.html", email=email)


@bp.route("/reset-password/<token>", methods=["GET", "POST"])
def reset_password(token):
    user = user_for_reset_token(token)
    if user is None:
        flash("That reset link has expired or was already used. Request a new one below.", "error")
        return redirect(url_for("auth.forgot_password"))

    if request.method == "POST":
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")
        if len(password) < MIN_PASSWORD_LEN:
            flash(f"Password must be at least {MIN_PASSWORD_LEN} characters.", "error")
        elif password != confirm:
            flash("The two passwords don't match.", "error")
        else:
            user.set_password(password)
            db.session.commit()
            logout_user()
            flash("Your password has been changed. Sign in with the new one.", "success")
            return redirect(url_for("auth.login"))

    resp = make_response(render_template("auth/reset.html", token=token, email=user.email))
    # The address contains the token; don't pass it on to other sites or caches.
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.route("/logout", methods=["POST"])
def logout():
    logout_user()
    flash("You've been signed out.", "info")
    return redirect(url_for("silent_mutations"))


@bp.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        action = request.form.get("action")
        if action == "profile":
            name = request.form.get("name", "").strip()[:120]
            if not name:
                flash("Name can't be empty.", "error")
            else:
                current_user.name = name
                db.session.commit()
                flash("Profile updated.", "success")
        elif action == "password":
            current = request.form.get("current_password", "")
            new = request.form.get("new_password", "")
            confirm = request.form.get("confirm", "")
            if not current_user.check_password(current):
                flash("Current password is wrong.", "error")
            elif len(new) < MIN_PASSWORD_LEN:
                flash(f"New password must be at least {MIN_PASSWORD_LEN} characters.", "error")
            elif new != confirm:
                flash("The two new passwords don't match.", "error")
            else:
                current_user.set_password(new)
                db.session.commit()
                flash("Password changed.", "success")
        return redirect(url_for("auth.account"))
    return render_template("auth/account.html")
