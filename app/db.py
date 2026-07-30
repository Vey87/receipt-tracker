"""SQLite storage for receipt rows.

Each row belongs to a browser session (anonymous cookie), so visitors only
ever see their own receipts. Rows older than RETENTION_DAYS are purged on
startup and once per day — this is a demo app, not a system of record.
"""
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "receipts.db"
RETENTION_DAYS = 14

_last_purge = 0.0


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS receipts (
                id         INTEGER PRIMARY KEY AUTOINCREMENT,
                session    TEXT NOT NULL,
                vendor     TEXT NOT NULL DEFAULT '',
                date       TEXT NOT NULL DEFAULT '',   -- ISO yyyy-mm-dd, may be ''
                total      REAL,
                raw_text   TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_session ON receipts(session)")
    purge_old()


def purge_old() -> None:
    """Delete rows past the retention window (at most once per day)."""
    global _last_purge
    if time.time() - _last_purge < 86400 and _last_purge != 0.0:
        return
    cutoff = (datetime.now(timezone.utc) - timedelta(days=RETENTION_DAYS)).isoformat()
    with connect() as conn:
        conn.execute("DELETE FROM receipts WHERE created_at < ?", (cutoff,))
    _last_purge = time.time()


def insert(session: str, vendor: str, date: str, total, raw_text: str) -> dict:
    created = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO receipts (session, vendor, date, total, raw_text, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (session, vendor, date, total, raw_text, created),
        )
        row_id = cur.lastrowid
    return get(session, row_id)


def _public(row: sqlite3.Row) -> dict:
    """Row as returned by the API — internal session id stays internal."""
    data = dict(row)
    data.pop("session", None)
    return data


def get(session: str, row_id: int) -> dict | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT * FROM receipts WHERE id = ? AND session = ?", (row_id, session)
        ).fetchone()
    return _public(row) if row else None


def list_rows(session: str, vendor: str = "", date_from: str = "", date_to: str = "") -> list[dict]:
    query = "SELECT * FROM receipts WHERE session = ?"
    params: list = [session]
    if vendor:
        query += " AND vendor LIKE ?"
        params.append(f"%{vendor}%")
    if date_from:
        query += " AND date >= ?"
        params.append(date_from)
    if date_to:
        query += " AND date <= ?"
        params.append(date_to)
    query += " ORDER BY date DESC, id DESC"
    with connect() as conn:
        rows = conn.execute(query, params).fetchall()
    return [_public(r) for r in rows]


def update(session: str, row_id: int, vendor: str, date: str, total) -> dict | None:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE receipts SET vendor = ?, date = ?, total = ? WHERE id = ? AND session = ?",
            (vendor, date, total, row_id, session),
        )
        if cur.rowcount == 0:
            return None
    return get(session, row_id)


def delete(session: str, row_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM receipts WHERE id = ? AND session = ?", (row_id, session)
        )
        return cur.rowcount > 0
