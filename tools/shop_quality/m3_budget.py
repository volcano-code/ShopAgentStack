"""One local, process-safe spending ledger. Never stores model or customer data."""
from contextlib import contextmanager
import os
from pathlib import Path
import sqlite3
from uuid import uuid4

from .m21_real_service import require

# Integer micro-yuan. A conservative accounting convention, not a provider tariff.
YUAN = 1_000_000
PER_TOKEN = 8
PHASES = {"probe": 5, "baseline": 20, "dev": 30, "final": 30, "exceptions": 15}
STOP_NEW = 80 * YUAN
CEILING = 100 * YUAN
RESERVE_PER_TURN = 100_000 * PER_TOKEN


@contextmanager
def _locked(path: Path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(not path.is_symlink(), "invalid_ledger")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.close(fd)
    db = sqlite3.connect(path, timeout=5)
    try:
        with db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("""CREATE TABLE IF NOT EXISTS batches(
                id TEXT PRIMARY KEY, phase TEXT NOT NULL, state TEXT NOT NULL,
                amount INTEGER NOT NULL CHECK(amount >= 0), started TEXT DEFAULT CURRENT_TIMESTAMP
            )""")
            yield db
    finally:
        db.close()


def reserve(path, phase, turns):
    require(phase in PHASES and type(turns) is int and 1 <= turns <= 6, "invalid_reservation")
    with _locked(path) as db:
        # An interrupted process leaves a pending entry. Never automatically
        # reissue requests, discount a missing receipt or unlock via timeout.
        require(not db.execute("SELECT 1 FROM batches WHERE state!='known'").fetchone(),
                "ledger_needs_reconciliation")
        total, subtotal = db.execute(
            "SELECT COALESCE(SUM(amount),0),COALESCE(SUM(CASE WHEN phase=? THEN amount END),0) FROM batches",
            (phase,)).fetchone()
        amount = RESERVE_PER_TURN * turns
        require(total < STOP_NEW and total + amount <= CEILING, "global_budget_stop")
        require(subtotal + amount <= PHASES[phase] * YUAN, "phase_budget_stop")
        ticket = uuid4().hex
        db.execute("INSERT INTO batches(id,phase,state,amount) VALUES(?,?,'pending',?)",
                   (ticket, phase, amount))
        return ticket


def settle(path, ticket, tokens):
    require(tokens is None or type(tokens) is int and tokens >= 0, "invalid_charge")
    with _locked(path) as db:
        row = db.execute("SELECT amount FROM batches WHERE id=? AND state='pending'", (ticket,)).fetchone()
        require(row is not None, "missing_budget_reservation")
        amount = row[0] if tokens is None else tokens * PER_TOKEN
        state = "unknown" if tokens is None else "overrun" if amount > row[0] else "known"
        db.execute("UPDATE batches SET amount=?,state=? WHERE id=?", (amount, state, ticket))
        total = db.execute("SELECT SUM(amount) FROM batches").fetchone()[0]
        return {"state": state, "total_including_reservations_cny": total / YUAN,
                "new_batches_stopped": state != "known" or total >= STOP_NEW}
