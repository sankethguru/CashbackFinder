import os
import sqlite3
from contextlib import contextmanager

DB_PATH = os.environ.get("DB_PATH", "/data/cashback.db")
DATA_DIR = os.path.dirname(DB_PATH) or "."

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id              INTEGER PRIMARY KEY,
    card            TEXT NOT NULL,
    row_num         INTEGER,
    merchant        TEXT,
    statement_name  TEXT,
    cashback_raw    TEXT,
    cashback_pct    REAL,
    outcome         TEXT,          -- yes / no / unknown
    contributor     TEXT,
    reported_on     TEXT,          -- ISO date when parseable, raw text otherwise
    last_tried      TEXT,
    comments        TEXT,
    extra           TEXT,          -- JSON of any other columns (e.g. MCC)
    search_text     TEXT,
    compact_text    TEXT,
    row_hash        TEXT,
    first_seen      TEXT,
    source_id       TEXT
);
CREATE INDEX IF NOT EXISTS ix_entries_card ON entries(card);

CREATE TABLE IF NOT EXISTS seen (
    row_hash   TEXT PRIMARY KEY,
    first_seen TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_log (
    id          INTEGER PRIMARY KEY,
    trigger     TEXT,
    started_at  TEXT,
    finished_at TEXT,
    status      TEXT,
    message     TEXT,
    rows        INTEGER,
    added       INTEGER,
    removed     INTEGER
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- One row per thing that changed in a sync: new_report, updated_report, removed_report,
-- new_merchant, flip (verdict changed)
CREATE TABLE IF NOT EXISTS changes (
    id        INTEGER PRIMARY KEY,
    sync_id   INTEGER NOT NULL,
    at        TEXT NOT NULL,
    kind      TEXT NOT NULL,
    card      TEXT,
    merchant  TEXT,
    mkey      TEXT,
    old       TEXT,          -- JSON
    new       TEXT           -- JSON
);
CREATE INDEX IF NOT EXISTS ix_changes_at ON changes(at);
"""

MIGRATIONS = {
    "entries": {"source_id": "TEXT"},
    "sync_log": {"source": "TEXT", "baseline": "INTEGER DEFAULT 0", "changes": "INTEGER DEFAULT 0"},
}


@contextmanager
def session():
    if DATA_DIR:
        os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init():
    with session() as con:
        con.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r[1] for r in con.execute(f"PRAGMA table_info({table})")}
            for col, typ in cols.items():
                if col not in have:
                    con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
