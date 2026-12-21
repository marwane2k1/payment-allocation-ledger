# Commands

Run from the project folder. On macOS/Linux, use `.venv/bin/python` instead of `.venv\Scripts\python`.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
```

## Run

```powershell
.venv\Scripts\python app.py
```

Then open http://127.0.0.1:5000.

## Test

```powershell
.venv\Scripts\python -m pytest -v
```

## Reset

Stop the app, then delete the database. It is recreated on the next start.

```powershell
Remove-Item payments.db
```

## Check that history is protected

```powershell
.venv\Scripts\python -c "import sqlite3; sqlite3.connect('payments.db').execute('DELETE FROM allocations')"
```

Expected: `IntegrityError: allocations are append-only`.
