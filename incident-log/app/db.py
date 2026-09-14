"""SQLite 存取。時間一律存 ISO-8601 UTC 字串。"""
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator, Optional

from .config import DB_PATH

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS incidents (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ref TEXT UNIQUE,                       -- INC-YYYYMMDD-NNN(對客戶顯示)
  fingerprint TEXT,                      -- Alertmanager fingerprint;手動事件為 manual:<uuid>
  source TEXT NOT NULL DEFAULT 'alertmanager',  -- alertmanager / telegram / line / email / manual
  client TEXT NOT NULL,
  project TEXT,
  service TEXT,
  tier TEXT NOT NULL,
  alertname TEXT,
  severity TEXT,
  instance TEXT,
  summary TEXT,
  fired_at TEXT NOT NULL,
  first_notified_at TEXT,
  acked_at TEXT,
  ack_actor TEXT,
  handling_at TEXT,
  handling_actor TEXT,
  escalated_at TEXT,
  resolved_at TEXT,
  ai_claimed_at TEXT,
  ai_first_reply_at TEXT,
  closed_message_sent_at TEXT,
  in_maintenance INTEGER NOT NULL DEFAULT 0,
  labels_json TEXT,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_incidents_fp_open ON incidents(fingerprint, resolved_at);
CREATE INDEX IF NOT EXISTS idx_incidents_client_fired ON incidents(client, fired_at);

CREATE TABLE IF NOT EXISTS incident_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  incident_id INTEGER NOT NULL REFERENCES incidents(id),
  at TEXT NOT NULL,
  kind TEXT NOT NULL,        -- fired / renotified / acked / handling / escalated / note / notified / resolved / ai_claimed
  actor TEXT,
  note TEXT
);
CREATE INDEX IF NOT EXISTS idx_events_incident ON incident_events(incident_id);

CREATE TABLE IF NOT EXISTS notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  incident_id INTEGER REFERENCES incidents(id),
  channel TEXT NOT NULL,     -- telegram / line / email / alertmanager
  target TEXT,
  sent_at TEXT NOT NULL,
  status TEXT NOT NULL,      -- sent / failed / skipped / dispatched_by_alertmanager
  error TEXT
);

CREATE TABLE IF NOT EXISTS maintenance_windows (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  client TEXT NOT NULL,
  starts_at TEXT NOT NULL,
  ends_at TEXT NOT NULL,
  comment TEXT,
  created_by TEXT,
  silence_id TEXT,
  ended_early_at TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def init() -> None:
    Path(DB_PATH).parent.mkdir(parents=True, exist_ok=True)
    with connect() as con:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(SCHEMA)


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    con = sqlite3.connect(DB_PATH, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    try:
        yield con
    finally:
        con.close()


@contextmanager
def tx() -> Iterator[sqlite3.Connection]:
    """序列化寫入交易(SQLite 單寫者)。"""
    with _lock:
        with connect() as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                yield con
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise


def next_ref(con: sqlite3.Connection, when: datetime) -> str:
    day = when.astimezone().strftime("%Y%m%d")
    prefix = f"INC-{day}-"
    row = con.execute("SELECT ref FROM incidents WHERE ref LIKE ? ORDER BY ref DESC LIMIT 1", (prefix + "%",)).fetchone()
    n = int(row["ref"].rsplit("-", 1)[1]) + 1 if row else 1
    return f"{prefix}{n:03d}"


def add_event(con: sqlite3.Connection, incident_id: int, kind: str, actor: Optional[str] = None,
              note: Optional[str] = None, at: Optional[str] = None) -> None:
    con.execute(
        "INSERT INTO incident_events(incident_id, at, kind, actor, note) VALUES (?,?,?,?,?)",
        (incident_id, at or now_iso(), kind, actor, note),
    )


def add_notification(con: sqlite3.Connection, incident_id: Optional[int], channel: str, target: Optional[str],
                     status: str, error: Optional[str] = None) -> None:
    con.execute(
        "INSERT INTO notifications(incident_id, channel, target, sent_at, status, error) VALUES (?,?,?,?,?,?)",
        (incident_id, channel, target, now_iso(), status, error),
    )


def row_to_dict(row: Optional[sqlite3.Row]) -> Optional[dict]:
    return dict(row) if row is not None else None


def find_incident(con: sqlite3.Connection, incident_id: Optional[int] = None, ref: Optional[str] = None,
                  fingerprint: Optional[str] = None) -> Optional[dict]:
    if incident_id is not None:
        return row_to_dict(con.execute("SELECT * FROM incidents WHERE id=?", (incident_id,)).fetchone())
    if ref:
        return row_to_dict(con.execute("SELECT * FROM incidents WHERE ref=?", (ref,)).fetchone())
    if fingerprint:
        return row_to_dict(con.execute(
            "SELECT * FROM incidents WHERE fingerprint=? ORDER BY resolved_at IS NULL DESC, fired_at DESC LIMIT 1",
            (fingerprint,)).fetchone())
    return None
