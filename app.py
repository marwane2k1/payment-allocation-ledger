"""Local web interface for the accountant. Run: python app.py"""

import os
from pathlib import Path

from flask import Flask, flash, g, redirect, render_template, request, session, url_for

import ledger

DEFAULT_DB = Path(__file__).with_name("payments.db")


def _villa_id(form):
    try:
        return int(form.get("villa_id", ""))
    except ValueError:
        raise ledger.LedgerError("Please choose a villa.")


def create_app(db_path=DEFAULT_DB):
    app = Flask(__name__)
    app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "local-dev-only")
    app.config["DB_PATH"] = str(db_path)

    conn = ledger.connect(app.config["DB_PATH"])
    try:
        ledger.init_db(conn)
    finally:
        conn.close()

    def db():
        if "db" not in g:
            g.db = ledger.connect(app.config["DB_PATH"])
        return g.db

    @app.teardown_appcontext
    def close_db(_exc):
        conn = g.pop("db", None)
        if conn is not None:
            conn.close()

    app.jinja_env.filters["mad"] = ledger.format_mad
    app.jinja_env.filters["ts"] = lambda iso: iso.replace("T", " ")[:19]

    @app.get("/")
    def index():
        conn = db()
        return render_template(
            "index.html",
            balances=ledger.balances(conn),
            total_received=ledger.total_received(conn),
            transfers=ledger.transfers_with_history(conn),
            user=session.get("user", ""),
        )

    @app.post("/payments")
    def record_payment():
        form = request.form
        session["user"] = form.get("user", "").strip()
        try:
            ledger.record_payment(
                db(),
                reference=form.get("reference"),
                amount_cents=ledger.parse_amount(form.get("amount", "")),
                villa=_villa_id(form),
                user=form.get("user"),
            )
        except ledger.DuplicateReference as e:
            flash(str(e), "duplicate")
        except ledger.LedgerError as e:
            flash(str(e), "error")
        else:
            flash(f"Payment {ledger.normalize_reference(form['reference'])} recorded.", "ok")
        return redirect(url_for("index"))

    @app.post("/transfers/<int:transfer_id>/reallocate")
    def reallocate(transfer_id):
        form = request.form
        session["user"] = form.get("user", "").strip()
        try:
            ledger.reallocate(
                db(),
                transfer_id=transfer_id,
                to_villa=_villa_id(form),
                user=form.get("user"),
                reason=form.get("reason"),
            )
        except ledger.LedgerError as e:
            flash(str(e), "error")
        else:
            flash("Allocation corrected. The original booking stays in the history.", "ok")
        return redirect(url_for("index"))

    return app


if __name__ == "__main__":
    create_app().run(host="127.0.0.1", port=5000, debug=False)
