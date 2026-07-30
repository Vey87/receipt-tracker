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
                category   TEXT NOT NULL DEFAULT 'Other',
                raw_text   TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL
            )
            """
        )
        conn.execute("CREATE INDEX IF NOT EXISTS idx_receipts_session ON receipts(session)")
        # migration for databases created before the category column existed
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(receipts)")}
        if "category" not in cols:
            conn.execute("ALTER TABLE receipts ADD COLUMN category TEXT NOT NULL DEFAULT 'Other'")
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


def insert(session: str, vendor: str, date: str, total, category: str, raw_text: str) -> dict:
    created = datetime.now(timezone.utc).isoformat()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO receipts (session, vendor, date, total, category, raw_text, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (session, vendor, date, total, category, raw_text, created),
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


def update(session: str, row_id: int, vendor: str, date: str, total, category: str) -> dict | None:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE receipts SET vendor = ?, date = ?, total = ?, category = ?"
            " WHERE id = ? AND session = ?",
            (vendor, date, total, category, row_id, session),
        )
        if cur.rowcount == 0:
            return None
    return get(session, row_id)


def summary(session: str) -> dict:
    """Dashboard numbers: monthly totals, category totals, headline stats."""
    with connect() as conn:
        months = conn.execute(
            """
            SELECT substr(date, 1, 7) AS month, SUM(total) AS total, COUNT(*) AS n
            FROM receipts
            WHERE session = ? AND date != '' AND total IS NOT NULL
            GROUP BY month ORDER BY month DESC LIMIT 6
            """,
            (session,),
        ).fetchall()
        categories = conn.execute(
            """
            SELECT category, SUM(total) AS total, COUNT(*) AS n
            FROM receipts
            WHERE session = ? AND total IS NOT NULL
            GROUP BY category ORDER BY total DESC
            """,
            (session,),
        ).fetchall()
        stats = conn.execute(
            """
            SELECT COUNT(*) AS receipts, COALESCE(SUM(total), 0) AS all_time
            FROM receipts WHERE session = ?
            """,
            (session,),
        ).fetchone()
        top = conn.execute(
            """
            SELECT vendor, SUM(total) AS total FROM receipts
            WHERE session = ? AND vendor != '' AND total IS NOT NULL
            GROUP BY vendor ORDER BY total DESC LIMIT 1
            """,
            (session,),
        ).fetchone()
    return {
        "months": [dict(m) for m in reversed(months)],
        "categories": [dict(c) for c in categories],
        "receipts": stats["receipts"],
        "all_time": round(stats["all_time"], 2),
        "top_vendor": dict(top) if top else None,
    }


def delete(session: str, row_id: int) -> bool:
    with connect() as conn:
        cur = conn.execute(
            "DELETE FROM receipts WHERE id = ? AND session = ?", (row_id, session)
        )
        return cur.rowcount > 0
