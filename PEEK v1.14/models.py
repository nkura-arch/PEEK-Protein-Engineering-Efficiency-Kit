"""Database models for PEEK accounts, saved work and sharing."""
import json
import secrets
from datetime import datetime, timezone

from flask_login import UserMixin
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()


def utcnow():
    """Naive UTC timestamp (portable across SQLite and Postgres)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class User(UserMixin, db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(255), unique=True, nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    # Set when the person clicks the link emailed to them (or resets their
    # password by email). Empty means the address has not been proven theirs.
    email_confirmed_at = db.Column(db.DateTime, nullable=True)

    @property
    def email_confirmed(self):
        return self.email_confirmed_at is not None

    items = db.relationship("SavedItem", back_populates="owner",
                            cascade="all, delete-orphan")

    def set_password(self, password):
        self.password_hash = generate_password_hash(password)

    def check_password(self, password):
        return check_password_hash(self.password_hash, password)


class Profile(db.Model):
    """Optional details a user chooses to show about themselves.

    Kept in its own table (rather than as extra columns on users) so it can be
    added to an existing database without a migration. The page address uses a
    random slug, not the user id, so profiles can't be found by counting.
    The email address is never part of a profile.
    """
    __tablename__ = "profiles"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False,
                        unique=True, index=True)
    slug = db.Column(db.String(32), unique=True, nullable=False, index=True)
    role = db.Column(db.String(120), nullable=False, default="")         # e.g. PhD student
    affiliation = db.Column(db.String(160), nullable=False, default="")  # lab / institution
    bio = db.Column(db.Text, nullable=False, default="")
    website = db.Column(db.String(255), nullable=False, default="")
    is_public = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    user = db.relationship("User", backref=db.backref(
        "profile", uselist=False, cascade="all, delete-orphan"))

    @staticmethod
    def new_slug():
        return secrets.token_urlsafe(9)


class Avatar(db.Model):
    """A user's profile photo, kept in the database so it survives redeploys.

    The browser shrinks the photo to a small square before sending it, so each
    one is only a few tens of kilobytes. Its address uses a random token rather
    than the user id or profile slug.
    """
    __tablename__ = "avatars"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False,
                        unique=True, index=True)
    token = db.Column(db.String(32), unique=True, nullable=False, index=True)
    mime = db.Column(db.String(20), nullable=False)
    data = db.deferred(db.Column(db.LargeBinary, nullable=False))  # loaded only when served
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    user = db.relationship("User", backref=db.backref(
        "avatar", uselist=False, cascade="all, delete-orphan"))


class Message(db.Model):
    """One inbox message from one user to another.

    kind "share": the sender invites the recipient to collaborate on item_id.
                  Nothing is shared until the recipient accepts.
    kind "copy":  the sender offers the recipient their own copy of item_id.
    kind "note":  a plain text reply.
    item_id is a plain number, not a database link: if the item is deleted the
    message stays and simply says the item is gone.
    """
    __tablename__ = "messages"

    id = db.Column(db.Integer, primary_key=True)
    sender_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    recipient_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    kind = db.Column(db.String(8), nullable=False, default="note")
    item_id = db.Column(db.Integer, nullable=True)
    item_title = db.Column(db.String(200), nullable=False, default="")
    body = db.Column(db.Text, nullable=False, default="")
    # For "share" and "copy": pending -> accepted | declined | withdrawn.
    # Empty for plain notes. An answered invite stays in the inbox as a record.
    status = db.Column(db.String(10), nullable=False, default="", server_default="")
    read_at = db.Column(db.DateTime, nullable=True)
    hidden_by_recipient = db.Column(db.Boolean, nullable=False, default=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    sender = db.relationship("User", foreign_keys=[sender_id], backref=db.backref(
        "sent_messages", cascade="all, delete-orphan"))
    recipient = db.relationship("User", foreign_keys=[recipient_id], backref=db.backref(
        "received_messages", cascade="all, delete-orphan"))


class SavedItem(db.Model):
    """One saved run of a PEEK tool.

    We store the tool and its exact inputs rather than the rendered output.
    Every PEEK tool is deterministic, so re-running the inputs reproduces the
    result exactly, and a saved item never goes stale when the tool improves.
    """
    __tablename__ = "saved_items"

    id = db.Column(db.Integer, primary_key=True)
    owner_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    tool = db.Column(db.String(64), nullable=False)       # Flask endpoint name
    title = db.Column(db.String(200), nullable=False)
    notes = db.Column(db.Text, nullable=False, default="")
    inputs_json = db.Column(db.Text, nullable=False)
    summary = db.Column(db.String(300), nullable=False, default="")
    # Sharing: a random token makes the item reachable at /s/<token>.
    share_token = db.Column(db.String(64), unique=True, nullable=True, index=True)
    share_mode = db.Column(db.String(8), nullable=False, default="view")  # view | edit
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=utcnow, onupdate=utcnow)

    owner = db.relationship("User", back_populates="items")
    collaborators = db.relationship("Collaborator", back_populates="item",
                                    cascade="all, delete-orphan")
    comments = db.relationship("Comment", back_populates="item",
                               cascade="all, delete-orphan",
                               order_by="Comment.created_at")

    @property
    def inputs(self):
        try:
            return json.loads(self.inputs_json)
        except ValueError:
            return {}

    @inputs.setter
    def inputs(self, value):
        self.inputs_json = json.dumps(value)

    def new_share_token(self):
        self.share_token = secrets.token_urlsafe(24)
        return self.share_token


class RunHistory(db.Model):
    """Automatic record of a run by a signed-in user ("past primers").

    Unlike SavedItem, nobody has to press Save: every successful run is kept
    here, private to the user, with a snapshot of the primers it produced so
    the History page can show them without re-running anything.
    """
    __tablename__ = "run_history"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    tool = db.Column(db.String(64), nullable=False)
    inputs_json = db.Column(db.Text, nullable=False)
    summary = db.Column(db.String(300), nullable=False, default="")
    primers_json = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)

    user = db.relationship("User", backref=db.backref("history", cascade="all, delete-orphan"))

    @property
    def inputs(self):
        try:
            return json.loads(self.inputs_json)
        except ValueError:
            return {}

    @property
    def primers(self):
        try:
            return json.loads(self.primers_json)
        except ValueError:
            return []


class Collaborator(db.Model):
    """A user (other than the owner) who can edit and comment on an item."""
    __tablename__ = "collaborators"
    __table_args__ = (db.UniqueConstraint("item_id", "user_id"),)

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("saved_items.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    item = db.relationship("SavedItem", back_populates="collaborators")
    user = db.relationship("User")


class Comment(db.Model):
    __tablename__ = "comments"

    id = db.Column(db.Integer, primary_key=True)
    item_id = db.Column(db.Integer, db.ForeignKey("saved_items.id"), nullable=False, index=True)
    user_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=False)
    body = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow)

    item = db.relationship("SavedItem", back_populates="comments")
    user = db.relationship("User")


class SecurityEvent(db.Model):
    """One line of the sign-in log: who did what, when, from which address.

    user_id is a plain number, not a database link, so a line can outlive the
    account it is about (it is blanked when the account is deleted). Passwords
    are never recorded, and neither is the email typed in a failed sign-in.
    """
    __tablename__ = "security_events"

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, nullable=True, index=True)
    kind = db.Column(db.String(24), nullable=False)
    ip = db.Column(db.String(64), nullable=False, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=utcnow, index=True)
