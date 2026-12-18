"""Profiles: a small page about each user.

/profile            your own profile: see it and edit it (sign-in required)
/people/<slug>      someone's profile, as other people see it
/profile/photo      upload (or remove) your profile photo
/photo/<token>      a profile photo

A profile shows the name plus whatever the user chose to add: role, lab or
institution, a short bio and a website. The email address is never shown.
A profile that its owner has hidden answers "not found" to everyone else.
"""
import re
import secrets

from flask import (Blueprint, Response, abort, flash, jsonify, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required

from models import Avatar, Profile, RunHistory, SavedItem, db, utcnow

bp = Blueprint("profiles", __name__)

MAX_BIO = 600
MAX_PHOTO_BYTES = 400 * 1024   # the browser sends a small square, far below this
WEBSITE_RE = re.compile(r"^https?://[^\s<>\"']+\.[^\s<>\"']+$", re.IGNORECASE)


def profile_for(user, create=False):
    """The user's profile row, optionally creating an empty one."""
    profile = user.profile
    if profile is None and create:
        profile = Profile(user_id=user.id, slug=Profile.new_slug())
        db.session.add(profile)
        db.session.commit()
    return profile


def initials(name):
    """Up to two letters for the avatar circle, e.g. "Ada Lovelace" -> "AL"."""
    parts = [p for p in re.split(r"[\s\-_.]+", (name or "").strip()) if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        return parts[0][:2].upper()
    return (parts[0][0] + parts[-1][0]).upper()


def avatar_hue(user):
    """A stable colour per user for the avatar circle (0-359)."""
    return (int(user.id) * 47 + 205) % 360


def profile_url(user):
    """Address of the user's profile if other people may see it, else None."""
    if user is None:
        return None
    if current_user.is_authenticated and current_user.id == user.id:
        return url_for("profiles.mine")
    profile = user.profile
    if profile is not None and profile.is_public:
        return url_for("profiles.public", slug=profile.slug)
    return None


def avatar_url(user):
    """Address of the user's profile photo, or None if they have not added one."""
    avatar = getattr(user, "avatar", None) if user is not None else None
    if avatar is None:
        return None
    return url_for("profiles.photo", token=avatar.token, v=int(avatar.updated_at.timestamp()))


def _photo_type(data):
    """The image type, judged from the file's first bytes and never its name."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _clean_website(value):
    value = value.strip()[:255]
    if not value:
        return "", None
    if not re.match(r"^[a-z][a-z0-9+.\-]*://", value, re.IGNORECASE):
        value = "https://" + value
    if not WEBSITE_RE.match(value):
        return None, "That website address doesn't look right. Use something like https://example.org."
    return value, None


@bp.route("/profile", methods=["GET", "POST"])
@login_required
def mine():
    profile = profile_for(current_user, create=True)
    if request.method == "POST":
        name = request.form.get("name", "").strip()[:120]
        website, error = _clean_website(request.form.get("website", ""))
        bio = request.form.get("bio", "").strip()
        if not name:
            error = "Name can't be empty."
        elif not error and len(bio) > MAX_BIO:
            error = f"Please keep the bio under {MAX_BIO} characters."
        if error:
            flash(error, "error")
            return render_template("profile/mine.html", profile=profile, editing=True,
                                   form=request.form, max_bio=MAX_BIO, stats=_stats())
        current_user.name = name
        profile.role = request.form.get("role", "").strip()[:120]
        profile.affiliation = request.form.get("affiliation", "").strip()[:160]
        profile.bio = bio
        profile.website = website
        profile.is_public = request.form.get("is_public") == "on"
        db.session.commit()
        flash("Profile saved.", "success")
        return redirect(url_for("profiles.mine"))
    return render_template("profile/mine.html", profile=profile,
                           editing=request.args.get("edit") == "1",
                           form=None, max_bio=MAX_BIO, stats=_stats())


def _stats():
    """Private counts shown only to the owner on their own profile."""
    return {
        "saved": SavedItem.query.filter_by(owner_id=current_user.id).count(),
        "runs": RunHistory.query.filter_by(user_id=current_user.id).count(),
    }


@bp.route("/people/<slug>")
def public(slug):
    profile = Profile.query.filter_by(slug=slug).first()
    if profile is None:
        abort(404)
    is_owner = current_user.is_authenticated and current_user.id == profile.user_id
    if is_owner:
        return redirect(url_for("profiles.mine"))
    if not profile.is_public:
        abort(404)
    return render_template("profile/public.html", profile=profile, person=profile.user)


@bp.route("/profile/photo", methods=["POST"])
@login_required
def upload_photo():
    upload = request.files.get("photo")
    data = upload.read(MAX_PHOTO_BYTES + 1) if upload else b""
    if not data:
        return jsonify(error="Choose a photo first."), 400
    if len(data) > MAX_PHOTO_BYTES:
        return jsonify(error="That photo is too large."), 413
    mime = _photo_type(data)
    if mime is None:
        return jsonify(error="Please use a JPG, PNG or WebP picture."), 400
    avatar = current_user.avatar
    if avatar is None:
        avatar = Avatar(user_id=current_user.id)
        db.session.add(avatar)
    avatar.token = secrets.token_urlsafe(12)   # new address, so the old picture is not shown from cache
    avatar.mime = mime
    avatar.data = data
    avatar.updated_at = utcnow()
    db.session.commit()
    flash("Profile photo saved.", "success")
    return jsonify(ok=True)


@bp.route("/profile/photo/remove", methods=["POST"])
@login_required
def remove_photo():
    if current_user.avatar is not None:
        db.session.delete(current_user.avatar)
        db.session.commit()
        flash("Profile photo removed.", "info")
    return redirect(url_for("profiles.mine"))


@bp.route("/photo/<token>")
def photo(token):
    avatar = Avatar.query.filter_by(token=token).first()
    if avatar is None:
        abort(404)
    response = Response(avatar.data, mimetype=avatar.mime)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Content-Disposition"] = "inline"
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
    return response


def init_app(app):
    app.register_blueprint(bp)
    app.jinja_env.globals.update(
        peek_initials=initials, peek_avatar_hue=avatar_hue, peek_profile_url=profile_url,
        peek_avatar_url=avatar_url)
