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
import security_log
from models import Collaborator, Comment, User, db, utcnow

bp = Blueprint("auth", __name__)
log = logging.getLogger("peek.auth")

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MIN_PASSWORD_LEN = 8

RESET_LINK_MINUTES = 60
RESET_REQUESTS_PER_WINDOW = 5      # per visitor address
RESET_WINDOW_SECONDS = 15 * 60
_reset_requests = {}               # address -> recent request times (per server process)

CONFIRM_LINK_HOURS = 24
CONFIRM_SENDS_PER_WINDOW = 3       # per account
CONFIRM_WINDOW_SECONDS = 15 * 60
_confirm_sends = {}                # user id -> recent send times (per server process)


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
            if not mailer.is_configured():
                # No email service (e.g. running on your own computer): there is
                # no way to check the address, so it is not asked for.
                user.email_confirmed_at = utcnow()
            db.session.add(user)
            db.session.commit()
            login_user(user, remember=True)
            security_log.record("account_created", user)
            if user.email_confirmed:
                flash(f"Welcome to PEEK, {user.name}.", "success")
            else:
                send_confirmation(user)
                flash(f"Welcome to PEEK, {user.name}. We sent a link to {user.email}; "
                      "open it to confirm your email address.", "success")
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
            security_log.record("sign_in", user)
            return _after_login()
        security_log.record("sign_in_failed", user)   # user is None for an unknown email
        flash("Wrong email or password.", "error")
    return render_template("auth/login.html", email=email,
                           next=safe_next(request.values.get("next")) or "")


# ---------- confirm email address ----------
#
# A new account can be used straight away, but it cannot send invitations or
# messages, or be invited, until the person opens a link emailed to the address
# they gave. That proves the address is theirs. The link is a signed token
# holding the user id and the address; nothing extra is stored.

def _confirm_serializer():
    return URLSafeTimedSerializer(current_app.secret_key, salt="peek-email-confirm")


def make_confirm_token(user):
    return _confirm_serializer().dumps({"id": user.id, "email": user.email})


def user_for_confirm_token(token):
    try:
        data = _confirm_serializer().loads(token, max_age=CONFIRM_LINK_HOURS * 3600)
        user = db.session.get(User, int(data["id"]))
    except (BadSignature, KeyError, TypeError, ValueError):
        return None
    if user is None or data.get("email") != user.email:
        return None
    return user


def send_confirmation(user):
    """Email the confirmation link. Returns True if it was handed to the mail server."""
    token = make_confirm_token(user)
    base = os.environ.get("PEEK_BASE_URL", "").rstrip("/")
    link = (base + url_for("auth.confirm_email", token=token) if base
            else url_for("auth.confirm_email", token=token, _external=True))
    return mailer.send_email(
        user.email,
        "Confirm your email for PEEK",
        f"Hi {user.name},\n\n"
        "Thanks for creating a PEEK account. Open this link to confirm that this "
        f"email address is yours (it works for {CONFIRM_LINK_HOURS} hours):\n\n"
        f"{link}\n\n"
        "If you did not create a PEEK account, you can ignore this email.\n\n"
        "PEEK - Protein Engineering Efficiency Kit\n",
    )


@bp.route("/confirm-email/<token>")
def confirm_email(token):
    user = user_for_confirm_token(token)
    if user is None:
        flash("That confirmation link has expired or is not valid. "
              "Sign in and use \"Send it again\" to get a new one.", "error")
    elif user.email_confirmed:
        flash("Your email address is already confirmed.", "info")
    else:
        user.email_confirmed_at = utcnow()
        db.session.commit()
        flash("Thanks, your email address is confirmed.", "success")
    resp = redirect(url_for("library.index") if current_user.is_authenticated
                    else url_for("auth.login"))
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@bp.route("/confirm-email/resend", methods=["POST"])
@login_required
def resend_confirmation():
    back = safe_next(request.form.get("next")) or url_for("auth.account")
    if current_user.email_confirmed:
        flash("Your email address is already confirmed.", "info")
        return redirect(back)
    now = time.time()
    recent = [t for t in _confirm_sends.get(current_user.id, []) if now - t < CONFIRM_WINDOW_SECONDS]
    if len(recent) >= CONFIRM_SENDS_PER_WINDOW:
        flash("We just sent that email a few times. Please check your spam folder, "
              "or try again in a few minutes.", "error")
    else:
        recent.append(now)
        if send_confirmation(current_user):
            flash(f"Sent. Check {current_user.email} for the link.", "success")
        else:
            flash("The email could not be sent right now. Please try again later.", "error")
    _confirm_sends[current_user.id] = recent
    return redirect(back)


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
    key = security_log.client_ip()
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
            if not user.email_confirmed:
                # They opened a link sent to this address, which proves it is theirs.
                user.email_confirmed_at = utcnow()
            db.session.commit()
            security_log.record("password_reset", user)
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
                security_log.record("password_changed", current_user)
                flash("Password changed.", "success")
        return redirect(url_for("auth.account"))
    return render_template("auth/account.html",
                           sign_ins=security_log.recent_sign_ins(current_user))


@bp.route("/account/delete", methods=["POST"])
@login_required
def delete_account():
    """Permanently remove the signed-in account and everything it owns."""
    if not current_user.check_password(request.form.get("password", "")):
        flash("Wrong password. Your account was not deleted.", "error")
        return redirect(url_for("auth.account") + "#delete")
    user = db.session.get(User, current_user.id)
    # Rows that point at this user from other people's items. Everything the
    # user owns (saved items with their comments and collaborators, history,
    # profile, photo, messages sent and received) goes with the account itself.
    Collaborator.query.filter_by(user_id=user.id).delete()
    Comment.query.filter_by(user_id=user.id).delete()
    security_log.forget(user)
    logout_user()
    db.session.delete(user)
    db.session.commit()
    security_log.record("account_deleted")
    log.warning("An account was deleted at its owner's request.")
    flash("Your account and everything saved in it have been deleted.", "info")
    return redirect(url_for("auth.login"))


@bp.route("/privacy")
def privacy():
    return render_template("privacy.html")
