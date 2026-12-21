-- Amounts are stored as integer centimes (1 MAD = 100) to avoid float rounding.

CREATE TABLE IF NOT EXISTS buyers (
    id   INTEGER PRIMARY KEY,
    name TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS villas (
    id          INTEGER PRIMARY KEY,
    label       TEXT NOT NULL UNIQUE,
    buyer_id    INTEGER NOT NULL REFERENCES buyers(id),
    price_cents INTEGER NOT NULL CHECK (price_cents > 0)
);

-- Money that actually arrived in the company's bank account.
-- The bank reference is unique: the same transfer can never be recorded twice.
CREATE TABLE IF NOT EXISTS bank_transfers (
    id           INTEGER PRIMARY KEY,
    reference    TEXT NOT NULL UNIQUE,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    recorded_by  TEXT NOT NULL,
    recorded_at  TEXT NOT NULL
);

-- Append-only ledger saying which villa a transfer pays for.
-- A correction never edits a row: it adds a 'reversal' (negative amount)
-- pointing at the wrong entry, then a new 'allocation' to the right villa.
CREATE TABLE IF NOT EXISTS allocations (
    id           INTEGER PRIMARY KEY,
    transfer_id  INTEGER NOT NULL REFERENCES bank_transfers(id),
    villa_id     INTEGER NOT NULL REFERENCES villas(id),
    amount_cents INTEGER NOT NULL CHECK (amount_cents <> 0),
    kind         TEXT NOT NULL CHECK (kind IN ('allocation', 'reversal')),
    reverses_id  INTEGER UNIQUE REFERENCES allocations(id),
    reason       TEXT,
    created_by   TEXT NOT NULL,
    created_at   TEXT NOT NULL,
    CHECK (
        (kind = 'allocation' AND amount_cents > 0 AND reverses_id IS NULL)
        OR (kind = 'reversal' AND amount_cents < 0 AND reverses_id IS NOT NULL
            AND reason IS NOT NULL AND length(trim(reason)) > 0)
    )
);

-- Financial history is immutable, even if someone bypasses the application.
CREATE TRIGGER IF NOT EXISTS allocations_no_update
BEFORE UPDATE ON allocations
BEGIN SELECT RAISE(ABORT, 'allocations are append-only'); END;

CREATE TRIGGER IF NOT EXISTS allocations_no_delete
BEFORE DELETE ON allocations
BEGIN SELECT RAISE(ABORT, 'allocations are append-only'); END;

CREATE TRIGGER IF NOT EXISTS transfers_no_update
BEFORE UPDATE ON bank_transfers
BEGIN SELECT RAISE(ABORT, 'bank transfers are append-only'); END;

CREATE TRIGGER IF NOT EXISTS transfers_no_delete
BEFORE DELETE ON bank_transfers
BEGIN SELECT RAISE(ABORT, 'bank transfers are append-only'); END;
