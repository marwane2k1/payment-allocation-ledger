# Payment allocation: technical case

A small local application that lets an accountant record bank transfers against
villas, correct a wrong allocation without losing history, and see when a transfer
has already been recorded.

Stack: Python 3.11+, SQLite (built into Python), Flask for the web page, pytest for tests.

## Documentation

- [docs/DESIGN.md](docs/DESIGN.md): how it works and why, with architecture,
  data model and sequence diagrams, the two cases (correction and duplicate),
  what each test proves, and the design decisions. Start here before changing
  `ledger.py` or `schema.sql`.
- [COMMANDS.md](COMMANDS.md): setup, run, test and reset commands.

## Run it

```bash
python -m venv .venv
# Windows:      .venv\Scripts\activate
# macOS/Linux:  source .venv/bin/activate
pip install -r requirements.txt

python app.py
```

Open http://127.0.0.1:5000. Buyer A (Villa A, 300,000 MAD) and Buyer B
(Villa B, 250,000 MAD) are loaded on first start. Data is kept in `payments.db`;
delete that file to start over.

### Walking through the scenario

1. **Record the payment.** Reference `TRX-1042`, amount `200000`, villa
   *Villa B*, your name, then **Record payment**. Buyer B now owes 50,000 and the
   company has received 200,000.
2. **Correct it.** Under the transfer, open **Correct the allocation**, choose
   *Villa A*, give a reason and your name. The original entry stays visible
   (struck through), followed by a reversal and the new allocation, each with who,
   when (UTC) and why.
3. **Enter it again.** Record `TRX-1042` once more. The page says the
   reference was already recorded, by whom and when, and no balance changes.

End state: Buyer A owes 100,000 MAD, Buyer B owes 250,000 MAD, total received 200,000 MAD.

## Run the tests

```bash
pytest
```

`tests/test_scenario.py::test_full_scenario` covers the three steps of the brief
and checks the final balances. Other tests cover the same scenario through the
web interface, the immutability of the ledger, validation of corrections, and
amount parsing.

## Design

| File | Role |
|---|---|
| `schema.sql` | Tables, constraints and immutability triggers |
| `ledger.py` | All business rules; no web code, so it is tested directly |
| `app.py` | Flask routes: thin layer over `ledger.py` |
| `templates/index.html` | The single page |

**Two separate facts.** `bank_transfers` records money that arrived at the bank.
`allocations` records which villa it pays for. "Total received" comes only from
transfers, so a misallocation or correction can never change it.

**Append-only ledger.** A correction never updates a row. It adds a *reversal*
(negative amount, linked to the entry it cancels) and a new *allocation*. Both
carry `created_by`, `created_at` and `reason`. SQLite triggers reject any
`UPDATE` or `DELETE` on the ledger tables, so history is protected even outside
the application.

**Derived balances.** Outstanding = villa price − sum of its allocation entries.
Nothing is stored that could drift out of sync.

**Duplicate protection.** The bank reference is normalized (trimmed, upper-case)
and has a `UNIQUE` constraint. The application checks first to give a clear
message; the constraint guarantees it even with two people saving at the same
moment. Writes run in `BEGIN IMMEDIATE` transactions, so the checks and the
writes cannot interleave with another writer.

**Money as integers.** Amounts are stored in centimes, so no floating-point
rounding.

## Deliberately left out

- Authentication: the accountant types their name. In production `created_by`
  would come from the signed-in user.
- Partial or split allocations of one transfer across several villas.
- Payment schedules, instalments and due dates.
- Bank import and AI document processing, per the brief.
