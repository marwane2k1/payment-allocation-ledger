# UML diagrams

GitHub renders these Mermaid diagrams directly.

## 1. Components (class diagram)

The web layer is thin: every business rule lives in `ledger.py`, which the tests call directly.

```mermaid
classDiagram
    direction LR
    class Browser {
        index.html
        GET /
        POST /payments
        POST /transfers/id/reallocate
    }
    class app_py {
        <<Flask>>
        create_app(db_path)
        index()
        record_payment()
        reallocate(transfer_id)
        _villa_id(form)
    }
    class ledger_py {
        <<business rules>>
        record_payment(conn, reference, amount_cents, villa, user) int
        reallocate(conn, transfer_id, to_villa, user, reason)
        balances(conn) list
        total_received(conn) int
        transfers_with_history(conn) list
        active_allocation(conn, transfer_id)
        parse_amount(text) int
        format_mad(cents) str
        normalize_reference(ref) str
        transaction(conn)
        init_db(conn)
    }
    class LedgerError {
        <<exception>>
        message
    }
    class DuplicateReference {
        <<exception>>
        existing
    }
    class SQLite {
        <<database>>
        schema.sql
        payments.db
    }
    class test_scenario_py {
        <<pytest>>
        test_full_scenario()
        test_ledger_rows_cannot_be_edited_or_deleted()
        test_correction_requires_reason_and_a_different_villa()
        test_scenario_through_the_web_interface()
        test_parse_amount()
    }
    Browser --> app_py : HTTP form posts
    app_py --> ledger_py : calls
    ledger_py --> SQLite : SQL in transactions
    ledger_py ..> LedgerError : raises
    LedgerError <|-- DuplicateReference
    test_scenario_py --> ledger_py : tests directly
    test_scenario_py --> app_py : tests via test client
```

## 2. Data model (entity-relationship)

```mermaid
erDiagram
    BUYERS ||--o{ VILLAS : buys
    VILLAS ||--o{ ALLOCATIONS : "is paid by"
    BANK_TRANSFERS ||--|{ ALLOCATIONS : "is allocated through"
    ALLOCATIONS |o--o| ALLOCATIONS : reverses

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
        int reverses_id FK,UK
        text reason
        text created_by
        text created_at
    }
```

`bank_transfers` and `allocations` are append-only: triggers reject every `UPDATE` and `DELETE`.

## 3. Correcting an allocation (sequence)

```mermaid
sequenceDiagram
    actor Acc as Accountant
    participant App as app.py
    participant L as ledger.py
    participant DB as SQLite

    Acc->>App: POST /transfers/1/reallocate (Villa A, reason, name)
    App->>L: reallocate(conn, 1, villa_a, user, reason)
    L->>L: require user and reason
    L->>DB: BEGIN IMMEDIATE
    L->>DB: find active allocation (not yet reversed)
    DB-->>L: entry 1, Villa B, 200 000
    alt same villa, unknown transfer or villa
        L->>DB: ROLLBACK
        L-->>App: LedgerError
    else valid
        L->>DB: INSERT reversal (Villa B, -200 000, reverses entry 1)
        L->>DB: INSERT allocation (Villa A, +200 000)
        L->>DB: COMMIT
    end
    App-->>Acc: redirect to / with a message
```

## 4. Recording a payment and blocking a duplicate (sequence)

```mermaid
sequenceDiagram
    actor Acc as Accountant
    participant App as app.py
    participant L as ledger.py
    participant DB as SQLite

    Acc->>App: POST /payments (TRX-1042, 200000, villa, name)
    App->>L: parse_amount("200000") gives 20 000 000 centimes
    App->>L: record_payment(...)
    L->>L: normalize reference to TRX-1042
    L->>DB: BEGIN IMMEDIATE
    L->>DB: SELECT transfer WHERE reference = TRX-1042
    alt reference already exists
        L->>DB: ROLLBACK
        L-->>App: DuplicateReference(existing)
        App-->>Acc: orange warning, nothing changed
    else new reference
        L->>DB: INSERT bank_transfers
        Note over L,DB: UNIQUE(reference) is the final guard
        L->>DB: INSERT allocations (kind = allocation)
        L->>DB: COMMIT
        App-->>Acc: Payment recorded
    end
```
