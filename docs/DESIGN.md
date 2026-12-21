# Design: payment allocation ledger

How the app records a bank transfer, corrects a wrong allocation and refuses a
duplicate, and why it is built that way. Read this before changing
`ledger.py` or `schema.sql`.

**Contents:** [Summary](#summary) ·
[The scenario](#the-scenario-step-by-step) ·
[Architecture](#architecture) ·
[Data model](#data-model) ·
[Case 1: correcting an allocation](#case-1-correcting-an-allocation) ·
[Case 2: refusing a duplicate](#case-2-refusing-a-duplicate-transfer) ·
[Tests](#tests) ·
[Design questions](#design-questions) ·
[Out of scope](#out-of-scope) ·
[Files](#files)

## Summary

A wrong booking is fixed by **adding** entries, never by editing them, and a
repeated bank transfer is **refused**.

- Money that arrived at the bank (`bank_transfers`) is stored separately from
  the villa it pays for (`allocations`). A booking mistake can never change the
  company's total.
- A correction appends a reversal and a new allocation, each with who, when and
  why. The original entry stays visible.
- Balances are always calculated from the entries, never stored.
- The bank reference is unique, so the same transfer cannot be counted twice.

Final state of the scenario: **Buyer A owes 100 000 MAD, Buyer B owes
250 000 MAD, the company has received 200 000 MAD.**

## The scenario, step by step

Buyer A owes 300 000 MAD for Villa A; Buyer B owes 250 000 MAD for Villa B.
Buyer A sends 200 000 MAD, reference TRX-1042.

| Step | What happens | Buyer A owes | Buyer B owes | Received |
|---|---|---:|---:|---:|
| Start | Both buyers loaded, nothing paid | 300 000 | 250 000 | 0 |
| Wrong booking | TRX-1042 booked to Villa B: Buyer B looks paid, Buyer A looks unpaid | 300 000 | 50 000 | 200 000 |
| Correction | Reversal of the wrong entry plus a new allocation to Villa A | **100 000** | **250 000** | **200 000** |
| Duplicate | TRX-1042 entered again: refused, nothing written | 100 000 | 250 000 | 200 000 |

After the correction, the ledger for TRX-1042 reads:

| # | Entry | Villa | Amount (MAD) | By | Reason |
|---:|---|---|---:|---|---|
| 1 | Allocation | Villa B | +200 000 | Accountant | |
| 2 | Reversal of 1 | Villa B | −200 000 | Head accountant | Transfer came from Buyer A |
| 3 | Allocation | Villa A | +200 000 | Head accountant | Transfer came from Buyer A |

Villa B's entries sum to zero and Villa A's to 200 000. The bank total never
moved, because it is calculated only from `bank_transfers`.

## Architecture

The web layer is thin and every business rule lives in one module.

```mermaid
flowchart LR
    B["Browser<br/>index.html"] -- "form POST" --> A["app.py<br/>Flask routes"]
    A -- "calls" --> L["ledger.py<br/>business rules"]
    L -- "SQL, one transaction" --> D[("SQLite<br/>schema.sql")]
    T["tests/test_scenario.py"] -. "test client" .-> A
    T -. "direct calls" .-> L
```

- **`app.py`** only turns form posts into function calls, and `LedgerError`
  exceptions into messages on the page. Every POST ends in a redirect, so
  refreshing the browser never resubmits a form.
- **`ledger.py`** holds every rule and owns the transactions. It has no web
  code, so the tests call it directly.
- **`schema.sql`** repeats the most important rules as database constraints, so
  they hold even if someone bypasses the application.

## Data model

```mermaid
erDiagram
    BUYERS ||--o{ VILLAS : buys
    VILLAS ||--o{ ALLOCATIONS : "is paid by"
    BANK_TRANSFERS ||--|{ ALLOCATIONS : "is allocated through"

    BUYERS {
        int id PK
        text name
    }
    VILLAS {
        int id PK
        text label UK
        int buyer_id FK
        int price_cents
    }
    BANK_TRANSFERS {
        int id PK
        text reference UK "bank reference, e.g. TRX-1042"
        int amount_cents
        text recorded_by
        text recorded_at
    }
    ALLOCATIONS {
        int id PK
        int transfer_id FK
        int villa_id FK
        int amount_cents "negative for a reversal"
        text kind "allocation or reversal"
        int reverses_id FK "unique: an entry is reversed once"
        text reason
        text created_by
        text created_at
    }
```

- **Amounts are integers in centimes** (1 MAD = 100), so every sum is exact.
- **`bank_transfers` and `allocations` are append-only.** Triggers abort any
  `UPDATE` or `DELETE`, even from a SQL console.
- **A balance is never stored.** Outstanding = villa price − the sum of that
  villa's allocation entries.
- **Timestamps are UTC**, in ISO 8601.

## Case 1: correcting an allocation

**The problem.** Editing the villa on the wrong row would make the screen right,
but it would destroy the evidence: nobody could see that Buyer B was wrongly
credited for a while, or who changed it. Accounting practice is to cancel a wrong
entry with an opposite entry and post the right one.

**What `reallocate` does**, in one transaction:

1. Requires a name and a reason.
2. Finds the *active* allocation: the one no reversal points at.
3. Refuses a move to the villa it is already on.
4. Inserts a **reversal**: same villa, negative amount, `reverses_id` pointing
   at the original.
5. Inserts a new **allocation** to the right villa.

Steps 4 and 5 either both happen or neither does.

```mermaid
sequenceDiagram
    actor Acc as Accountant
    participant App as app.py
    participant L as ledger.py
    participant DB as SQLite

    Acc->>App: POST /transfers/1/reallocate
    App->>L: reallocate(1, Villa A, user, reason)
    L->>L: name and reason required
    L->>DB: BEGIN IMMEDIATE
    L->>DB: find active allocation
    DB-->>L: entry 1, Villa B, 200 000
    alt same villa or unknown transfer
        L->>DB: ROLLBACK
        L-->>App: LedgerError
    else otherwise
        L->>DB: INSERT reversal, Villa B, -200 000
        L->>DB: INSERT allocation, Villa A, +200 000
        L->>DB: COMMIT
    end
    App-->>Acc: redirect with a message
```

**Rules the correction enforces:**

| Rule | Where it is enforced |
|---|---|
| A name and a reason are required | `ledger.py`, and a `CHECK` that refuses a reversal without a reason |
| Only the active allocation can be reversed | `active_allocation()`, and `reverses_id` is `UNIQUE` |
| Moving to the same villa is refused | `ledger.py` ("This transfer is already allocated to Villa B.") |
| History cannot be rewritten | Triggers on both ledger tables |

```python
# ledger.py (column lists shortened)
def reallocate(conn, transfer_id, to_villa, user, reason):
    user = _require(user, "Your name")
    reason = _require(reason, "A reason for the correction")

    with transaction(conn):            # BEGIN IMMEDIATE ... COMMIT or ROLLBACK
        current = active_allocation(conn, transfer_id)
        if current is None:
            raise LedgerError("Unknown transfer.")
        if current["villa_id"] == to_villa:
            raise LedgerError(f"This transfer is already allocated to {current['villa_label']}.")

        ts = now_utc()
        # reversal: same villa, negative amount, points at the original entry
        conn.execute("INSERT INTO allocations (...) VALUES (..., 'reversal', ...)",
                     (..., -current["amount_cents"], current["id"], reason, user, ts))
        # new allocation to the right villa
        conn.execute("INSERT INTO allocations (...) VALUES (..., 'allocation', ...)",
                     (transfer_id, to_villa, current["amount_cents"], reason, user, ts))
```

## Case 2: refusing a duplicate transfer

**The problem.** Duplicates happen in real life: a statement imported twice, two
colleagues entering the same transfer, a double click. If the app accepted
TRX-1042 a second time, the company would appear to have received 400 000 MAD.

**Four layers**, each catching what the one before could miss:

1. **Normalize.** `" trx-1042 "` becomes `TRX-1042`, so spacing and case cannot
   get a duplicate through.
2. **Check first, for a clear message.** If the reference exists, raise
   `DuplicateReference` with the original row: *"Reference TRX-1042 was already
   recorded on … by Accountant (200 000.00 MAD). Nothing was changed."*
3. **Lock while checking.** `BEGIN IMMEDIATE` takes the write lock before the
   check, so no one can insert between the check and the insert.
4. **Database guarantee.** `reference TEXT NOT NULL UNIQUE`. If anything slips
   through, the insert fails and becomes the same message.

```mermaid
sequenceDiagram
    actor Acc as Accountant
    participant App as app.py
    participant L as ledger.py
    participant DB as SQLite

    Acc->>App: POST /payments TRX-1042, 200000
    App->>App: parse_amount to centimes
    App->>L: record_payment(...)
    L->>L: normalize to TRX-1042
    L->>DB: BEGIN IMMEDIATE
    L->>DB: SELECT by reference
    alt the reference exists
        L->>DB: ROLLBACK
        L-->>App: DuplicateReference(existing)
        App-->>Acc: warning, nothing changed
    else otherwise
        L->>DB: INSERT bank_transfers (UNIQUE reference)
        L->>DB: INSERT allocation, then COMMIT
        App-->>Acc: Payment TRX-1042 recorded
    end
```

```python
# ledger.py (column lists shortened)
def record_payment(conn, reference, amount_cents, villa, user):
    reference = normalize_reference(reference)
    user = _require(user, "Your name")

    with transaction(conn):
        existing = find_transfer(conn, reference)
        if existing is not None:
            raise DuplicateReference(existing)      # rollback, nothing written
        ts = now_utc()
        try:
            transfer_id = conn.execute(
                "INSERT INTO bank_transfers (reference, amount_cents, recorded_by, recorded_at)"
                " VALUES (?, ?, ?, ?)", (reference, amount_cents, user, ts)).lastrowid
        except sqlite3.IntegrityError:              # UNIQUE(reference): last line of defence
            raise DuplicateReference(find_transfer(conn, reference))
        conn.execute("INSERT INTO allocations (...) VALUES (..., 'allocation', ...)",
                     (transfer_id, villa, amount_cents, ...))
    return transfer_id
```

```sql
-- schema.sql (excerpt)
CREATE TABLE bank_transfers (
    id           INTEGER PRIMARY KEY,
    reference    TEXT NOT NULL UNIQUE,
    amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
    ...
);

CREATE TRIGGER allocations_no_update BEFORE UPDATE ON allocations
BEGIN SELECT RAISE(ABORT, 'allocations are append-only'); END;
-- the same for DELETE, and for bank_transfers
```

## Tests

`tests/test_scenario.py`, run with `pytest`. Each test uses its own temporary
database and never touches `payments.db`.

| Test | What it proves |
|---|---|
| `test_full_scenario` | All three steps of the brief through `ledger.py`: balances after each step, the three ledger entries with who, when and why, the duplicate refused even as `" trx-1042 "`, and the final 100 000 / 250 000 / 200 000 |
| `test_scenario_through_the_web_interface` | The same scenario through Flask's test client, checking the messages and amounts on the page |
| `test_ledger_rows_cannot_be_edited_or_deleted` | Raw `UPDATE` and `DELETE` fail with "append-only" |
| `test_correction_requires_reason_and_a_different_villa` | A blank reason or a same-villa move is refused, and balances do not change |
| `test_parse_amount` | `"200 000,50"` is read correctly; empty, text, zero, negative and three-decimal amounts are refused |

To see the database protection by hand:

```powershell
.venv\Scripts\python -c "import sqlite3; sqlite3.connect('payments.db').execute('DELETE FROM allocations')"
```

It ends with `sqlite3.IntegrityError: allocations are append-only`. That error is
the expected result: nothing is deleted.

## Design questions

**Why not just update the villa on the payment row?**
Because the history is the evidence. An auditor, or the buyer, may ask why Buyer
B's balance showed 50 000 last week. With reversals, the answer is in the data.

**Why are balances calculated instead of stored?**
A stored balance has to be updated in step with every entry, and one missed
update makes it wrong for good. A calculated balance always matches the ledger.
At this scale the query is instant; at large scale, add a snapshot table rebuilt
from the ledger rather than replacing it.

**Why integers in centimes?**
Floating-point numbers cannot represent most decimal amounts exactly
(0.1 + 0.2 is not 0.3). Integers make every sum exact.

**What if two accountants enter TRX-1042 at the same moment?**
`BEGIN IMMEDIATE` makes the second writer wait for the first. When it runs, the
check finds the reference. If the check were bypassed, the `UNIQUE` constraint
would still refuse the insert.

**What if a bank genuinely reuses a reference?**
Then uniqueness should be on (bank account, reference) instead of the reference
alone: a one-line schema change once bank accounts exist.

**Where does "who" come from?**
For this exercise the accountant types their name. In production it must come
from the signed-in user, never from a form field.

## Out of scope

Login and roles, splitting one transfer across several villas, instalment
schedules and due dates, refunds and overpayments, bank imports and AI document
processing.

The ledger already supports split allocations: they are several allocation rows
for one transfer. Instalment calls, invoices and credit notes would be entries on
an "amount due" side, following the same rule: never edit, always reverse.

## Files

```
payments/
├── schema.sql            tables, UNIQUE constraint, triggers
├── ledger.py             every business rule
├── app.py                Flask routes (thin)
├── templates/
│   └── index.html        the single page
├── tests/
│   └── test_scenario.py  5 tests
├── docs/
│   └── DESIGN.md         this document
├── COMMANDS.md           setup, run, test and reset commands
├── requirements.txt      flask, pytest
├── pytest.ini
└── README.md
```
