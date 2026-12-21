"""Payment recording and allocation rules.

All business logic lives here, independent of the web layer, so it can be
tested directly. Balances are never stored: they are always derived from the
append-only ledger.
"""

import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

SEED_BUYERS = [
    # (buyer name, villa label, price in MAD)
    ("Buyer A", "Villa A", 300_000),
    ("Buyer B", "Villa B", 250_000),
]


class LedgerError(ValueError):
    """A request the accountant can fix (shown to them as a message)."""


class DuplicateReference(LedgerError):
    def __init__(self, existing):
        self.existing = existing
        super().__init__(
            f"Reference {existing['reference']} was already recorded on "
            f"{existing['recorded_at']} by {existing['recorded_by']} "
            f"({format_mad(existing['amount_cents'])}). Nothing was changed."
        )


# --- helpers -----------------------------------------------------------------

def now_utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_amount(text):
    """'200000' or '200 000,50' -> integer centimes."""
    cleaned = str(text).replace(" ", "").replace("\u00a0", "").replace(",", ".")
    try:
        value = Decimal(cleaned)
    except InvalidOperation:
        raise LedgerError(f"'{text}' is not a valid amount.")
    if value <= 0:
        raise LedgerError("The amount must be greater than zero.")
    if value != value.quantize(Decimal("0.01")):
        raise LedgerError("The amount cannot have more than 2 decimals.")
    return int(value * 100)


def format_mad(cents):
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole:,}.{frac:02d} MAD".replace(",", " ")


def normalize_reference(reference):
    ref = (reference or "").strip().upper()
    if not ref:
        raise LedgerError("The bank reference is required.")
    return ref


def _require(value, label):
    value = (value or "").strip()
    if not value:
        raise LedgerError(f"{label} is required.")
    return value


# --- database setup ----------------------------------------------------------

def connect(path):
    conn = sqlite3.connect(path, isolation_level=None)  # we manage transactions
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


@contextmanager
def transaction(conn):
    # IMMEDIATE takes the write lock up front, so the reads we validate
    # against cannot change before we write.
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


def init_db(conn):
    conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    with transaction(conn):
        if conn.execute("SELECT COUNT(*) FROM buyers").fetchone()[0] == 0:
            for name, villa, price in SEED_BUYERS:
                buyer_id = conn.execute(
                    "INSERT INTO buyers (name) VALUES (?)", (name,)
                ).lastrowid
                conn.execute(
                    "INSERT INTO villas (label, buyer_id, price_cents) VALUES (?, ?, ?)",
                    (villa, buyer_id, price * 100),
                )


# --- use cases ---------------------------------------------------------------

def villa_id(conn, label):
    row = conn.execute("SELECT id FROM villas WHERE label = ?", (label,)).fetchone()
    if row is None:
        raise LedgerError(f"Unknown villa: {label}")
    return row["id"]


def find_transfer(conn, reference):
    return conn.execute(
        "SELECT * FROM bank_transfers WHERE reference = ?",
        (normalize_reference(reference),),
    ).fetchone()


def record_payment(conn, reference, amount_cents, villa, user):
    """Record a bank transfer and allocate it to a villa.

    Raises DuplicateReference if the bank reference is already recorded;
    in that case nothing is written.
    """
    reference = normalize_reference(reference)
    user = _require(user, "Your name")
    if not isinstance(amount_cents, int) or amount_cents <= 0:
        raise LedgerError("The amount must be greater than zero.")

    with transaction(conn):
        existing = find_transfer(conn, reference)
        if existing is not None:
            raise DuplicateReference(existing)
        if conn.execute("SELECT 1 FROM villas WHERE id = ?", (villa,)).fetchone() is None:
            raise LedgerError("Unknown villa.")

        ts = now_utc()
        try:
            transfer_id = conn.execute(
                "INSERT INTO bank_transfers (reference, amount_cents, recorded_by, recorded_at)"
                " VALUES (?, ?, ?, ?)",
                (reference, amount_cents, user, ts),
            ).lastrowid
        except sqlite3.IntegrityError:
            # Another writer got there first; the UNIQUE constraint is the last line of defence.
            raise DuplicateReference(find_transfer(conn, reference))
        conn.execute(
            "INSERT INTO allocations (transfer_id, villa_id, amount_cents, kind, created_by, created_at)"
            " VALUES (?, ?, ?, 'allocation', ?, ?)",
            (transfer_id, villa, amount_cents, user, ts),
        )
    return transfer_id


def active_allocation(conn, transfer_id):
    """The allocation of a transfer that has not been reversed."""
    return conn.execute(
        """
        SELECT a.*, v.label AS villa_label FROM allocations a
        JOIN villas v ON v.id = a.villa_id
        WHERE a.transfer_id = ? AND a.kind = 'allocation'
          AND NOT EXISTS (SELECT 1 FROM allocations r WHERE r.reverses_id = a.id)
        """,
        (transfer_id,),
    ).fetchone()


def reallocate(conn, transfer_id, to_villa, user, reason):
    """Move a transfer to another villa without erasing history.

    Writes a reversal of the current allocation and a new allocation, both
    stamped with who, when and why.
    """
    user = _require(user, "Your name")
    reason = _require(reason, "A reason for the correction")

    with transaction(conn):
        current = active_allocation(conn, transfer_id)
        if current is None:
            raise LedgerError("Unknown transfer.")
        if current["villa_id"] == to_villa:
            raise LedgerError(f"This transfer is already allocated to {current['villa_label']}.")
        if conn.execute("SELECT 1 FROM villas WHERE id = ?", (to_villa,)).fetchone() is None:
            raise LedgerError("Unknown villa.")

        ts = now_utc()
        conn.execute(
            "INSERT INTO allocations (transfer_id, villa_id, amount_cents, kind, reverses_id,"
            " reason, created_by, created_at) VALUES (?, ?, ?, 'reversal', ?, ?, ?, ?)",
            (transfer_id, current["villa_id"], -current["amount_cents"], current["id"],
             reason, user, ts),
        )
        conn.execute(
            "INSERT INTO allocations (transfer_id, villa_id, amount_cents, kind, reason,"
            " created_by, created_at) VALUES (?, ?, ?, 'allocation', ?, ?, ?)",
            (transfer_id, to_villa, current["amount_cents"], reason, user, ts),
        )


# --- read models -------------------------------------------------------------

def balances(conn):
    """One row per buyer: price, amount paid and amount still owed (in centimes)."""
    rows = conn.execute(
        """
        SELECT b.name AS buyer, v.id AS villa_id, v.label AS villa, v.price_cents,
               COALESCE(SUM(a.amount_cents), 0) AS paid_cents
        FROM villas v
        JOIN buyers b ON b.id = v.buyer_id
        LEFT JOIN allocations a ON a.villa_id = v.id
        GROUP BY v.id ORDER BY v.label
        """
    ).fetchall()
    return [
        {**dict(r), "outstanding_cents": r["price_cents"] - r["paid_cents"]}
        for r in rows
    ]


def total_received(conn):
    """Money that actually arrived in the bank, independent of allocations."""
    return conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM bank_transfers"
    ).fetchone()[0]


def transfers_with_history(conn):
    transfers = [dict(t) for t in conn.execute(
        "SELECT * FROM bank_transfers ORDER BY id DESC"
    )]
    for t in transfers:
        t["entries"] = [dict(e) for e in conn.execute(
            """
            SELECT a.*, v.label AS villa_label FROM allocations a
            JOIN villas v ON v.id = a.villa_id
            WHERE a.transfer_id = ? ORDER BY a.id
            """,
            (t["id"],),
        )]
        current = active_allocation(conn, t["id"])
        t["current_villa_id"] = current["villa_id"]
        t["current_villa"] = current["villa_label"]
    return transfers
