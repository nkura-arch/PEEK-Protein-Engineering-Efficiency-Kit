"""Saved work: library, share links, collaborators and comments."""
import json
from datetime import datetime

from flask import (Blueprint, abort, current_app, flash, g, jsonify, redirect,
                   render_template, request, url_for)
from flask_login import current_user, login_required
from werkzeug.datastructures import ImmutableMultiDict

from models import Collaborator, Comment, SavedItem, User, db

bp = Blueprint("library", __name__)

# Tools whose runs can be saved, keyed by Flask endpoint name.
TOOLS = {
    "silent_mutations": "Silent Mutations",
    "design_sdm_primers_route": "SDM Primers",
    "primer_design": "Primer Design",
    "sequence_visualizer": "Sequence Visualizer",
}

MAX_INPUT_BYTES = 1_000_000
MAX_INPUT_FIELDS = 100
MAX_TITLE = 200
MAX_NOTES = 5000
MAX_COMMENT = 2000


# ---------- helpers ----------

def clean_inputs(raw):
    """Validate a saved-run payload: a flat dict of short string keys to strings."""
    if not isinstance(raw, dict) or not raw or len(raw) > MAX_INPUT_FIELDS:
        return None
    cleaned = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str) or len(key) > 100:
            return None
        if key == "csrf_token":
            continue
        cleaned[key] = value
    if len(json.dumps(cleaned)) > MAX_INPUT_BYTES:
        return None
    return cleaned


def summarize(tool, inputs):
    """Short one-line description of a run for the library list."""
    parts = []
    dna = "".join((inputs.get("dna") or "").split())
    if dna:
        parts.append(f"{len(dna):,} bp")
    if tool == "silent_mutations":
        if inputs.get("cut_pos"):
            parts.append(f"cut position {inputs['cut_pos']}")
        if inputs.get("enable_optimization") == "on":
            parts.append(f"CAI scoring ({inputs.get('host_organism', 'ecoli')})")
    elif tool == "design_sdm_primers_route":
        if inputs.get("enzyme_name"):
            parts.append(f"introduces {inputs['enzyme_name']}")
    elif tool == "primer_design":
        mode = inputs.get("mode", "enzyme")
        if mode == "insert":
            aa = inputs.get("aa_seq", "")
            parts.append(f"insert {aa[:20]}{'…' if len(aa) > 20 else ''}")
        elif mode == "amplify":
            parts.append("indels & amplification")
        elif mode == "verify":
            parts.append("insertion verification")
        elif inputs.get("enzyme_name"):
            parts.append(f"insert {inputs['enzyme_name']} site")
        if mode in ("enzyme", "insert") and inputs.get("pos"):
            parts.append(f"at position {inputs['pos']}")
    elif tool == "sequence_visualizer":
        labels = {"sdm": "SDM view", "insertion": "insertion view",
                  "amplify": "amplification view", "primers": "primer view"}
        parts.append(labels.get(inputs.get("mode", "sdm"), "visualization"))
    return " · ".join(parts)[:300]


def get_item_or_404(item_id):
    item = db.session.get(SavedItem, item_id)
    if item is None:
        abort(404)
    return item


def role_for(item, user):
    """'owner', 'editor' (collaborator) or None."""
    if not user.is_authenticated:
        return None
    if item.owner_id == user.id:
        return "owner"
    if Collaborator.query.filter_by(item_id=item.id, user_id=user.id).first():
        return "editor"
    return None


def require_role(item, owner_only=False):
    role = role_for(item, current_user)
    if role is None:
        abort(404)  # don't reveal that the item exists
    if owner_only and role != "owner":
        abort(403)
    return role


def replay(item, ctx):
    """Re-run a saved item's inputs through its tool and render that tool's page.

    The tool views read request.form, so we hand them the saved inputs as if
    the form had just been submitted. Templates see the item through `g`.
    """
    view = current_app.view_functions.get(item.tool)
    if item.tool not in TOOLS or view is None:
        abort(404)
    g.peek_item = item
    g.peek_item_ctx = ctx
    req = request._get_current_object()
    req.form = ImmutableMultiDict(item.inputs)
    req.method = "POST"
    return view()


def copy_item(item, user):
    clone = SavedItem(owner_id=user.id, tool=item.tool,
                      title=f"{item.title} (copy)"[:MAX_TITLE], notes=item.notes,
                      inputs_json=item.inputs_json, summary=item.summary)
    db.session.add(clone)
    db.session.commit()
    return clone


# ---------- library ----------

@bp.route("/library")
@login_required
def index():
    mine = (SavedItem.query.filter_by(owner_id=current_user.id)
            .order_by(SavedItem.updated_at.desc()).all())
    shared = (SavedItem.query.join(Collaborator, Collaborator.item_id == SavedItem.id)
              .filter(Collaborator.user_id == current_user.id)
              .order_by(SavedItem.updated_at.desc()).all())
    return render_template("library/index.html", mine=mine, shared=shared, tools=TOOLS)


@bp.route("/library/save", methods=["POST"])
@login_required
def save():
    """Save the current run (JSON). With item_id, update that item's run instead."""
    data = request.get_json(silent=True) or {}
    tool = data.get("tool")
    inputs = clean_inputs(data.get("inputs"))
    if tool not in TOOLS or inputs is None:
        return jsonify(error="That result can't be saved."), 400

    title = str(data.get("title") or "").strip()[:MAX_TITLE]
    notes = str(data.get("notes") or "").strip()[:MAX_NOTES]

    item_id = data.get("item_id")
    if item_id:
        item = db.session.get(SavedItem, item_id) if isinstance(item_id, int) else None
        if item is None or role_for(item, current_user) is None:
            return jsonify(error="You can't update that item."), 403
        item.tool = tool
        item.inputs = inputs
        item.summary = summarize(tool, inputs)
        if title:
            item.title = title
        if notes:
            item.notes = notes
    else:
        if not title:
            title = f"{TOOLS[tool]} – {datetime.now().strftime('%b %d, %Y')}"
        item = SavedItem(owner_id=current_user.id, tool=tool, title=title, notes=notes,
                         summary=summarize(tool, inputs))
        item.inputs = inputs
        db.session.add(item)
    db.session.commit()
    return jsonify(ok=True, id=item.id, title=item.title,
                   url=url_for("library.detail", item_id=item.id))


@bp.route("/library/<int:item_id>")
@login_required
def detail(item_id):
    item = get_item_or_404(item_id)
    role = require_role(item)
    share_url = (url_for("library.shared", token=item.share_token, _external=True)
                 if item.share_token else None)
    from models import Message
    invites = (Message.query.filter_by(item_id=item.id, kind="share", status="pending",
                                       sender_id=item.owner_id).all()
               if role == "owner" else [])
    return render_template("library/detail.html", item=item, role=role, invites=invites,
                           share_url=share_url, tool_label=TOOLS.get(item.tool, item.tool))


@bp.route("/library/<int:item_id>/open")
@login_required
def open_item(item_id):
    item = get_item_or_404(item_id)
    role = require_role(item)
    return replay(item, {"role": role})


@bp.route("/library/<int:item_id>/edit", methods=["POST"])
@login_required
def edit(item_id):
    item = get_item_or_404(item_id)
    require_role(item)
    title = request.form.get("title", "").strip()[:MAX_TITLE]
    if not title:
        flash("Title can't be empty.", "error")
    else:
        item.title = title
        item.notes = request.form.get("notes", "").strip()[:MAX_NOTES]
        db.session.commit()
        flash("Saved.", "success")
    return redirect(url_for("library.detail", item_id=item.id))


@bp.route("/library/<int:item_id>/delete", methods=["POST"])
@login_required
def delete(item_id):
    item = get_item_or_404(item_id)
    require_role(item, owner_only=True)
    db.session.delete(item)
    db.session.commit()
    flash(f"Deleted “{item.title}”.", "info")
    return redirect(url_for("library.index"))


@bp.route("/library/<int:item_id>/copy", methods=["POST"])
@login_required
def copy(item_id):
    item = get_item_or_404(item_id)
    require_role(item)
    clone = copy_item(item, current_user)
    flash("Copy saved to your library.", "success")
    return redirect(url_for("library.detail", item_id=clone.id))


# ---------- sharing & collaboration ----------

@bp.route("/library/<int:item_id>/share", methods=["POST"])
@login_required
def share(item_id):
    item = get_item_or_404(item_id)
    require_role(item, owner_only=True)
    action = request.form.get("action")
    if action == "disable":
        item.share_token = None
        flash("Link turned off. The old link no longer works.", "info")
    elif action in ("enable", "regenerate"):
        if action == "regenerate" or not item.share_token:
            item.new_share_token()
        mode = request.form.get("mode", item.share_mode)
        item.share_mode = mode if mode in ("view", "edit") else "view"
        flash("Share link is ready.", "success")
    elif action == "mode":
        mode = request.form.get("mode")
        if mode in ("view", "edit"):
            item.share_mode = mode
    db.session.commit()
    return redirect(url_for("library.detail", item_id=item.id))


@bp.route("/library/<int:item_id>/invite", methods=["POST"])
@login_required
def invite(item_id):
    item = get_item_or_404(item_id)
    require_role(item, owner_only=True)
    import inbox
    email = request.form.get("email", "").strip().lower()
    note = request.form.get("message", "").strip()[:inbox.MAX_BODY]
    as_copy = request.form.get("how") == "copy"
    user = User.query.filter_by(email=email).first()
    if not current_user.email_confirmed:
        flash("Confirm your email address first. Then you can invite people.", "error")
    elif user is None or not user.email_confirmed:
        # An account whose address was never confirmed is treated as not there,
        # so nobody can be reached through an address someone else typed in.
        flash("No PEEK account uses that email. Send them the share link instead.", "error")
    elif user.id == item.owner_id:
        flash("You already own this item.", "info")
    elif as_copy:
        # They get a message in their inbox with a button that saves their own
        # copy. Nothing is shared: later changes on either side stay separate.
        if inbox.send(current_user, user, "copy", note, item) is None:
            flash("You've sent a lot of messages in the last hour. Please try again later.", "error")
        else:
            db.session.commit()
            flash(f"Sent to {user.name}'s inbox. They can save their own copy.", "success")
    elif role_for(item, user):
        flash(f"{user.name} is already a collaborator.", "info")
    elif inbox.pending_invite(item, user):
        flash(f"{user.name} already has an invitation waiting in their inbox.", "info")
    else:
        # An invitation: they become a collaborator only when they accept it.
        if inbox.send(current_user, user, "share", note, item) is None:
            flash("You've sent a lot of messages in the last hour. Please try again later.", "error")
        else:
            db.session.commit()
            flash(f"Invitation sent to {user.name}'s inbox. They can edit and comment once they accept.", "success")
    return redirect(url_for("library.detail", item_id=item.id))


@bp.route("/library/<int:item_id>/collaborators/<int:user_id>/remove", methods=["POST"])
@login_required
def remove_collaborator(item_id, user_id):
    item = get_item_or_404(item_id)
    role = require_role(item)
    # The owner can remove anyone; a collaborator can only remove themselves.
    if role != "owner" and user_id != current_user.id:
        abort(403)
    collab = Collaborator.query.filter_by(item_id=item.id, user_id=user_id).first()
    if collab:
        db.session.delete(collab)
        db.session.commit()
    if user_id == current_user.id:
        flash("You left that item.", "info")
        return redirect(url_for("library.index"))
    return redirect(url_for("library.detail", item_id=item.id))


@bp.route("/library/<int:item_id>/comments", methods=["POST"])
@login_required
def comment(item_id):
    item = get_item_or_404(item_id)
    require_role(item)
    body = request.form.get("body", "").strip()[:MAX_COMMENT]
    if body:
        db.session.add(Comment(item_id=item.id, user_id=current_user.id, body=body))
        db.session.commit()
    return redirect(url_for("library.detail", item_id=item.id) + "#comments")


def shared_item_or_404(token):
    item = SavedItem.query.filter_by(share_token=token).first() if token else None
    if item is None:
        abort(404)
    return item


@bp.route("/s/<token>")
def shared(token):
    """Public share link: anyone with the link sees the result, no account needed."""
    item = shared_item_or_404(token)
    role = role_for(item, current_user)
    return replay(item, {
        "role": role,
        "token": token,
        "can_join": role is None and item.share_mode == "edit",
    })


@bp.route("/s/<token>/copy", methods=["POST"])
@login_required
def shared_copy(token):
    item = shared_item_or_404(token)
    clone = copy_item(item, current_user)
    flash("Copy saved to your library.", "success")
    return redirect(url_for("library.detail", item_id=clone.id))


@bp.route("/s/<token>/join", methods=["POST"])
@login_required
def shared_join(token):
    item = shared_item_or_404(token)
    if item.share_mode != "edit":
        abort(403)
    if role_for(item, current_user) is None:
        db.session.add(Collaborator(item_id=item.id, user_id=current_user.id))
        db.session.commit()
        flash("You're now a collaborator on this item.", "success")
    return redirect(url_for("library.detail", item_id=item.id))
