"""The scenario from the brief: a misallocated transfer, its correction, and a duplicate entry."""

import sqlite3

import pytest

import ledger
from app import create_app

MAD = 100  # centimes


@pytest.fixture
def conn(tmp_path):
    c = ledger.connect(tmp_path / "test.db")
    ledger.init_db(c)
    yield c
    c.close()


def outstanding(conn):
    return {b["buyer"]: b["outstanding_cents"] // MAD for b in ledger.balances(conn)}


def test_full_scenario(conn):
    villa_a = ledger.villa_id(conn, "Villa A")
    villa_b = ledger.villa_id(conn, "Villa B")

    # Starting point: both buyers loaded, nothing received.
    assert outstanding(conn) == {"Buyer A": 300_000, "Buyer B": 250_000}
    assert ledger.total_received(conn) == 0

    # 1. The accountant records Buyer A's transfer against Villa B by mistake.
    transfer_id = ledger.record_payment(
        conn, "TRX-1042", 200_000 * MAD, villa_b, user="Accountant"
    )
    assert outstanding(conn) == {"Buyer A": 300_000, "Buyer B": 50_000}
    assert ledger.total_received(conn) == 200_000 * MAD

    # 2. The allocation is corrected to Villa A.
    ledger.reallocate(
        conn, transfer_id, villa_a, user="Head accountant",
        reason="Transfer was sent by Buyer A",
    )
    assert outstanding(conn) == {"Buyer A": 100_000, "Buyer B": 250_000}
    assert ledger.total_received(conn) == 200_000 * MAD

    # The original booking is still there, plus a reversal and the new allocation.
    [transfer] = ledger.transfers_with_history(conn)
    entries = [(e["kind"], e["villa_label"], e["amount_cents"] // MAD) for e in transfer["entries"]]
    assert entries == [
        ("allocation", "Villa B", 200_000),
        ("reversal", "Villa B", -200_000),
        ("allocation", "Villa A", 200_000),
    ]
    original, reversal, _ = transfer["entries"]
    assert original["created_by"] == "Accountant"
    assert reversal["reverses_id"] == original["id"]
    assert reversal["created_by"] == "Head accountant"
    assert reversal["reason"] == "Transfer was sent by Buyer A"
    assert reversal["created_at"]  # timestamped
    assert transfer["current_villa"] == "Villa A"

    # 3. The same transfer is entered again: rejected, nothing changes.
    with pytest.raises(ledger.DuplicateReference) as err:
        ledger.record_payment(conn, " trx-1042 ", 200_000 * MAD, villa_a, user="Accountant")
    assert "TRX-1042 was already recorded" in str(err.value)

    # Final state required by the brief.
    assert outstanding(conn) == {"Buyer A": 100_000, "Buyer B": 250_000}
    assert ledger.total_received(conn) == 200_000 * MAD
    assert len(ledger.transfers_with_history(conn)) == 1


def test_ledger_rows_cannot_be_edited_or_deleted(conn):
    villa_b = ledger.villa_id(conn, "Villa B")
    ledger.record_payment(conn, "TRX-1042", 200_000 * MAD, villa_b, user="Accountant")

    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("UPDATE allocations SET villa_id = 1")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        conn.execute("DELETE FROM bank_transfers")


def test_correction_requires_reason_and_a_different_villa(conn):
    villa_a = ledger.villa_id(conn, "Villa A")
    villa_b = ledger.villa_id(conn, "Villa B")
    transfer_id = ledger.record_payment(conn, "TRX-1042", 200_000 * MAD, villa_b, user="Accountant")

    with pytest.raises(ledger.LedgerError, match="reason"):
        ledger.reallocate(conn, transfer_id, villa_a, user="Accountant", reason="  ")
    with pytest.raises(ledger.LedgerError, match="already allocated"):
        ledger.reallocate(conn, transfer_id, villa_b, user="Accountant", reason="oops")
    assert outstanding(conn) == {"Buyer A": 300_000, "Buyer B": 50_000}


def test_scenario_through_the_web_interface(tmp_path):
    app = create_app(tmp_path / "web.db")
    client = app.test_client()
    with app.app_context():
        c = ledger.connect(app.config["DB_PATH"])
        villa_a, villa_b = ledger.villa_id(c, "Villa A"), ledger.villa_id(c, "Villa B")
        c.close()

    payment = {"reference": "TRX-1042", "amount": "200 000", "villa_id": villa_b, "user": "Accountant"}
    page = client.post("/payments", data=payment, follow_redirects=True).get_data(as_text=True)
    assert "Payment TRX-1042 recorded." in page

    page = client.post(
        "/transfers/1/reallocate",
        data={"villa_id": villa_a, "reason": "Transfer was sent by Buyer A", "user": "Head accountant"},
        follow_redirects=True,
    ).get_data(as_text=True)
    assert "Allocation corrected" in page

    page = client.post("/payments", data=payment, follow_redirects=True).get_data(as_text=True)
    assert "TRX-1042 was already recorded" in page
    assert '<strong id="total-received">200 000.00 MAD</strong>' in page
    assert "<strong>100 000.00 MAD</strong>" in page  # Buyer A
    assert "<strong>250 000.00 MAD</strong>" in page  # Buyer B


def test_parse_amount():
    assert ledger.parse_amount("200000") == 20_000_000
    assert ledger.parse_amount("200 000,50") == 20_000_050
    for bad in ["", "abc", "0", "-5", "1.234"]:
        with pytest.raises(ledger.LedgerError):
            ledger.parse_amount(bad)
