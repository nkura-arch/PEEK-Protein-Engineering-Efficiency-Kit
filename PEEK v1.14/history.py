"""Run history: an automatic, private record of each signed-in user's past runs
and the primers they produced."""
import json
import logging
import re

from flask import (Blueprint, abort, flash, g, redirect, render_template,
                   request, template_rendered, url_for)
from flask_login import current_user, login_required

from library import MAX_TITLE, TOOLS, clean_inputs, replay, summarize
from models import RunHistory, SavedItem, db, utcnow

bp = Blueprint("history", __name__)
log = logging.getLogger("peek.history")

MAX_HISTORY_PER_USER = 100
DNA_RE = re.compile(r"^[ACGT]+$")

# Template variables that hold a primer design, and what to call each one.
RESULT_LABELS = {
    "enzyme_result": "Enzyme insertion",
    "insert_result": "Insertion",
    "insert_enzyme_result": "Enzyme site",
    "ligation_result": "Restriction-ligation",
    "amplify_result": "Indel / amplification",
    "verify_result": "Insertion verification",
    "sdm_result": "Site-directed mutagenesis",
    "primer_result": "Primers",
}
# Fields inside a design that are oligos someone would order.
OLIGO_FIELDS = [
    ("f_primer", "Forward", "f_tm"),
    ("r_primer", "Reverse", "r_tm"),
    ("insert_top", "Insert oligo (top)", None),
    ("insert_bottom", "Insert oligo (bottom)", None),
]


def extract_primers(context):
    """Pull the designed primers out of what a tool handed to its template."""
    primers = []
    for key, label in RESULT_LABELS.items():
        result = context.get(key)
        if not isinstance(result, dict):
            continue
        for field, name, tm_field in OLIGO_FIELDS:
            seq = result.get(field)
            if not isinstance(seq, str) or not seq or not DNA_RE.match(seq.upper()):
                continue
            entry = {"set": label, "name": name, "seq": seq.upper()}
            tm = result.get(tm_field) if tm_field else None
            if isinstance(tm, (int, float)):
                entry["tm"] = round(float(tm), 1)
            primers.append(entry)
    return primers


def _remember_context(sender, template, context, **extra):
    """Keep the tool's result (for this request only) so it can be recorded."""
    if request and request.method == "POST" and request.endpoint in TOOLS:
        g.peek_render_context = context


def record_run(response):
    """After a successful tool run by a signed-in user, add it to their history.
    Failures here are logged and never affect the page the user asked for."""
    try:
        context = g.pop("peek_render_context", None)
        if (context is None or response.status_code != 200
                or g.get("peek_item") is not None          # re-showing a saved item
                or not current_user.is_authenticated):
            return response

        primers = extract_primers(context)
        n_sites = len(context.get("results") or [])
        if not primers and not (context.get("success") and n_sites):
            return response                                  # the run produced nothing

        inputs = clean_inputs(request.form.to_dict())
        if inputs is None:
            return response
        tool = request.endpoint
        summary = summarize(tool, inputs)
        if n_sites:
            summary = f"{summary} · {n_sites} silent-mutation options" if summary else f"{n_sites} silent-mutation options"
        inputs_json = json.dumps(inputs, sort_keys=True)

        latest = (RunHistory.query.filter_by(user_id=current_user.id)
                  .order_by(RunHistory.id.desc()).first())
        if latest and latest.tool == tool and latest.inputs_json == inputs_json:
            latest.created_at = utcnow()      # same run again: don't list it twice
        else:
            db.session.add(RunHistory(user_id=current_user.id, tool=tool,
                                      inputs_json=inputs_json, summary=summary[:300],
                                      primers_json=json.dumps(primers)))
        db.session.commit()

        # Keep only the most recent runs.
        old = (RunHistory.query.filter_by(user_id=current_user.id)
               .order_by(RunHistory.id.desc()).offset(MAX_HISTORY_PER_USER).all())
        if old:
            for entry in old:
                db.session.delete(entry)
            db.session.commit()
    except Exception:
        db.session.rollback()
        log.exception("Could not record run history")
    return response


def init_app(app):
    template_rendered.connect(_remember_context, app)
    app.after_request(record_run)
    app.register_blueprint(bp)


# ---------- pages ----------

def _entry_or_404(entry_id):
    entry = db.session.get(RunHistory, entry_id)
    if entry is None or entry.user_id != current_user.id:
        abort(404)
    return entry


@bp.route("/history")
@login_required
def index():
    entries = (RunHistory.query.filter_by(user_id=current_user.id)
               .order_by(RunHistory.created_at.desc(), RunHistory.id.desc()).all())
    return render_template("history/index.html", entries=entries, tools=TOOLS,
                           max_entries=MAX_HISTORY_PER_USER)


@bp.route("/history/<int:entry_id>/open")
@login_required
def open_entry(entry_id):
    entry = _entry_or_404(entry_id)
    return replay(entry, {"history": True})


@bp.route("/history/<int:entry_id>/save", methods=["POST"])
@login_required
def save_entry(entry_id):
    entry = _entry_or_404(entry_id)
    title = request.form.get("title", "").strip()[:MAX_TITLE]
    if not title:
        title = f"{TOOLS.get(entry.tool, entry.tool)} – {entry.created_at.strftime('%b %d, %Y')}"
    item = SavedItem(owner_id=current_user.id, tool=entry.tool, title=title,
                     inputs_json=entry.inputs_json, summary=entry.summary)
    db.session.add(item)
    db.session.commit()
    flash("Saved to your library. Add notes or share it from here.", "success")
    return redirect(url_for("library.detail", item_id=item.id))


@bp.route("/history/<int:entry_id>/delete", methods=["POST"])
@login_required
def delete_entry(entry_id):
    db.session.delete(_entry_or_404(entry_id))
    db.session.commit()
    return redirect(url_for("history.index"))


@bp.route("/history/clear", methods=["POST"])
@login_required
def clear():
    RunHistory.query.filter_by(user_id=current_user.id).delete()
    db.session.commit()
    flash("Your history has been cleared.", "info")
    return redirect(url_for("history.index"))
