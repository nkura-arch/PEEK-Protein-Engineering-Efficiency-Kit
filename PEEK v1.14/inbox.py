"""Inbox: messages between PEEK users about saved work.

/inbox                      messages you received (and, with ?box=sent, sent)
/inbox/<id>/reply           answer the person who wrote to you
/inbox/<id>/accept          accept an invitation to collaborate
/inbox/<id>/decline         turn an invitation or a copy down
/inbox/<id>/withdraw        take back an invitation you sent
/inbox/<id>/save-copy       take the copy of a saved item someone sent you
/inbox/<id>/delete          remove a message from your inbox

Messages start from a saved item: its owner invites a collaborator or sends a
copy (see library.invite). Nothing is shared until the other person accepts.
An answered invitation stays in the inbox, marked accepted or declined.
After that the two people can reply to each other.
You cannot write to someone out of the blue: a plain note is only accepted if
the other person has written to you or you already share a saved item. That
keeps the inbox from being used for spam.
"""
from datetime import timedelta

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from sqlalchemy import or_

from models import Collaborator, Message, SavedItem, db, utcnow

bp = Blueprint("inbox", __name__)

MAX_BODY = 1000
MAX_PER_HOUR = 30
PAGE_SIZE = 100


def too_many_sent(user):
    since = utcnow() - timedelta(hours=1)
    return Message.query.filter(Message.sender_id == user.id,
                                Message.created_at >= since).count() >= MAX_PER_HOUR


def shares_an_item(a_id, b_id):
    """True if one of the two owns an item the other collaborates on."""
    return db.session.query(Collaborator.id).join(
        SavedItem, SavedItem.id == Collaborator.item_id).filter(or_(
            (SavedItem.owner_id == a_id) & (Collaborator.user_id == b_id),
            (SavedItem.owner_id == b_id) & (Collaborator.user_id == a_id),
        )).first() is not None


def can_write_to(sender, recipient_id):
    if sender.id == recipient_id:
        return False
    wrote_to_me = Message.query.filter_by(sender_id=recipient_id,
                                          recipient_id=sender.id).first() is not None
    return wrote_to_me or shares_an_item(sender.id, recipient_id)


def send(sender, recipient, kind, body="", item=None):
    """Put a message in recipient's inbox. Returns it, or None if over the limit."""
    if too_many_sent(sender):
        return None
    msg = Message(sender_id=sender.id, recipient_id=recipient.id, kind=kind,
                  status="pending" if kind in ("share", "copy") else "",
                  body=(body or "").strip()[:MAX_BODY],
                  item_id=item.id if item is not None else None,
                  item_title=item.title if item is not None else "")
    db.session.add(msg)
    return msg


def unread_count(user):
    return Message.query.filter_by(recipient_id=user.id, read_at=None,
                                   hidden_by_recipient=False).count()


def pending_count(user):
    """Invitations and copies waiting for this user's answer."""
    return Message.query.filter_by(recipient_id=user.id, status="pending",
                                   hidden_by_recipient=False).count()


def pending_invite(item, user):
    """The unanswered invitation for this user on this item, if there is one."""
    return Message.query.filter_by(recipient_id=user.id, item_id=item.id,
                                   kind="share", status="pending").first()


def _my_message_or_404(message_id):
    msg = db.session.get(Message, message_id)
    if msg is None or msg.recipient_id != current_user.id or msg.hidden_by_recipient:
        abort(404)
    return msg


def _decorate(messages, viewer):
    """Work out, for each message, what the viewer may still do with its item."""
    from library import TOOLS, role_for
    rows = []
    for m in messages:
        item = db.session.get(SavedItem, m.item_id) if m.item_id else None
        role = role_for(item, viewer) if item is not None else None
        rows.append({
            "m": m,
            "item": item,
            "role": role,
            # An offer can be answered while it is pending and the sender
            # still owns the item.
            "open_offer": (m.status == "pending" and item is not None
                           and item.owner_id == m.sender_id),
            "tool_label": TOOLS.get(item.tool, item.tool) if item is not None else "",
        })
    return rows


@bp.route("/inbox")
@login_required
def index():
    box = "sent" if request.args.get("box") == "sent" else "inbox"
    if box == "sent":
        messages = (Message.query.filter_by(sender_id=current_user.id)
                    .order_by(Message.created_at.desc()).limit(PAGE_SIZE).all())
        new_ids = set()
    else:
        messages = (Message.query.filter_by(recipient_id=current_user.id, hidden_by_recipient=False)
                    .order_by(Message.created_at.desc()).limit(PAGE_SIZE).all())
        new_ids = {m.id for m in messages if m.read_at is None}
    rows = _decorate(messages, current_user)
    extra = {"inbox_unread": 0} if box == "inbox" else {}   # being here reads them
    html = render_template("inbox/index.html", rows=rows, box=box, new_ids=new_ids,
                           max_body=MAX_BODY, **extra)
    if new_ids:
        # Seeing the inbox marks what was shown as read.
        now = utcnow()
        for m in messages:
            if m.read_at is None:
                m.read_at = now
        db.session.commit()
    return html


@bp.route("/inbox/<int:message_id>/reply", methods=["POST"])
@login_required
def reply(message_id):
    msg = _my_message_or_404(message_id)
    body = request.form.get("body", "").strip()
    if not current_user.email_confirmed:
        flash("Confirm your email address first. Then you can send messages.", "error")
    elif not body:
        flash("Write something first.", "error")
    elif len(body) > MAX_BODY:
        flash(f"Please keep messages under {MAX_BODY} characters.", "error")
    elif not can_write_to(current_user, msg.sender_id):
        abort(403)
    else:
        item = db.session.get(SavedItem, msg.item_id) if msg.item_id else None
        sent = send(current_user, msg.sender, "note", body)
        if sent is None:
            flash("You've sent a lot of messages in the last hour. Please try again later.", "error")
        else:
            # Keep the reply tied to the item being discussed, as a label only.
            sent.item_title = msg.item_title
            if item is not None:
                from library import role_for
                if role_for(item, msg.sender):
                    sent.item_id = item.id
            db.session.commit()
            flash(f"Reply sent to {msg.sender.name}.", "success")
    return redirect(url_for("inbox.index"))


@bp.route("/inbox/<int:message_id>/save-copy", methods=["POST"])
@login_required
def save_copy(message_id):
    from library import copy_item
    msg = _my_message_or_404(message_id)
    item = db.session.get(SavedItem, msg.item_id) if msg.item_id else None
    if (msg.kind != "copy" or msg.status != "pending" or item is None
            or item.owner_id != msg.sender_id):
        flash("That item is no longer available.", "error")
        return redirect(url_for("inbox.index"))
    msg.status = "accepted"
    clone = copy_item(item, current_user)
    flash("Copy saved to your library.", "success")
    return redirect(url_for("library.detail", item_id=clone.id))


@bp.route("/inbox/<int:message_id>/accept", methods=["POST"])
@login_required
def accept(message_id):
    from library import role_for
    msg = _my_message_or_404(message_id)
    item = db.session.get(SavedItem, msg.item_id) if msg.item_id else None
    if (msg.kind != "share" or msg.status != "pending" or item is None
            or item.owner_id != msg.sender_id):
        flash("That invitation is no longer open.", "error")
        return redirect(url_for("inbox.index"))
    if role_for(item, current_user) is None:
        db.session.add(Collaborator(item_id=item.id, user_id=current_user.id))
    msg.status = "accepted"
    db.session.commit()
    flash(f"Accepted. You can now edit and comment on “{item.title}”.", "success")
    return redirect(url_for("inbox.index"))


@bp.route("/inbox/<int:message_id>/decline", methods=["POST"])
@login_required
def decline(message_id):
    msg = _my_message_or_404(message_id)
    if msg.status == "pending":
        msg.status = "declined"
        db.session.commit()
        flash("Declined.", "info")
    return redirect(url_for("inbox.index"))


@bp.route("/inbox/<int:message_id>/withdraw", methods=["POST"])
@login_required
def withdraw(message_id):
    """The sender takes back an invitation that has not been answered yet."""
    msg = db.session.get(Message, message_id)
    if msg is None or msg.sender_id != current_user.id:
        abort(404)
    if msg.status == "pending":
        msg.status = "withdrawn"
        db.session.commit()
        flash("Invitation withdrawn.", "info")
    target = request.form.get("next", "")
    if msg.item_id and target == "item":
        return redirect(url_for("library.detail", item_id=msg.item_id))
    return redirect(url_for("inbox.index", box="sent"))


@bp.route("/inbox/<int:message_id>/delete", methods=["POST"])
@login_required
def delete(message_id):
    msg = _my_message_or_404(message_id)
    if msg.status == "pending":
        msg.status = "declined"   # removing an unanswered invitation turns it down
    msg.hidden_by_recipient = True
    if msg.read_at is None:
        msg.read_at = utcnow()
    db.session.commit()
    flash("Message removed from your inbox.", "info")
    return redirect(url_for("inbox.index"))


def init_app(app):
    app.register_blueprint(bp)

    @app.context_processor
    def inject_unread():
        if current_user.is_authenticated:
            return {"inbox_unread": unread_count(current_user),
                    "inbox_pending": pending_count(current_user)}
        return {"inbox_unread": 0, "inbox_pending": 0}
