"""Database access: SQLite (default, a file in DB_PATH) or Postgres (when DATABASE_URL / POSTGRES_URL is set).

The rest of the app writes SQLite-style SQL with ? placeholders; the Postgres connection translates it.
Rows work both as tuples (r[0]) and as mappings (r["col"], dict(r)).
"""
import os
import re
import sqlite3
import threading
from contextlib import contextmanager

DB_PATH = os.environ.get("DB_PATH", "/data/cashback.db")
DATA_DIR = os.path.dirname(DB_PATH) or "."
DATABASE_URL = (os.environ.get("DATABASE_URL") or os.environ.get("POSTGRES_URL") or "").strip()
IS_PG = DATABASE_URL.startswith(("postgres://", "postgresql://"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id              {pk},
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
    id          {pk},
    trigger     TEXT,
    started_at  TEXT,
    finished_at TEXT,
    status      TEXT,
    message     TEXT,
    rows        INTEGER,
    added       INTEGER,
    removed     INTEGER,
    source      TEXT,
    baseline    INTEGER DEFAULT 0,
    changes     INTEGER DEFAULT 0
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);

-- One row per thing that changed in a sync: new_report, updated_report, removed_report,
-- new_merchant, flip (verdict changed)
CREATE TABLE IF NOT EXISTS changes (
    id        {pk},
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

-- Uploaded spreadsheets and card images (kept in the database so a serverless host needs no disk)
CREATE TABLE IF NOT EXISTS files (
    key          TEXT PRIMARY KEY,
    content_type TEXT,
    data         {blob} NOT NULL,
    updated_at   TEXT
);
"""

# Columns added after the first release (older SQLite databases get them on start)
MIGRATIONS = {
    "entries": {"source_id": "TEXT"},
    "sync_log": {"source": "TEXT", "baseline": "INTEGER DEFAULT 0", "changes": "INTEGER DEFAULT 0"},
}


# ---------------------------------------------------------------- rows
class Row(tuple):
    """A result row usable as a tuple and as a mapping (like sqlite3.Row)."""
    __slots__ = ()
    _cols: tuple = ()

    def __getitem__(self, k):
        if isinstance(k, str):
            return tuple.__getitem__(self, self._cols.index(k))
        return tuple.__getitem__(self, k)

    def keys(self):
        return list(self._cols)


def _row_factory(cursor):
    cols = tuple(d.name for d in (cursor.description or ()))
    cls = type("PgRow", (Row,), {"_cols": cols, "__slots__": ()})
    return lambda values: cls(values)


# ---------------------------------------------------------------- Postgres connection with SQLite-style SQL
_QMARK = re.compile(r"\?")


def to_pg(sql):
    sql = sql.replace("%", "%%")
    sql = _QMARK.sub("%s", sql)
    if re.match(r"\s*INSERT\s+OR\s+IGNORE\s+INTO", sql, re.I):
        sql = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", sql, count=1, flags=re.I) + " ON CONFLICT DO NOTHING"
    return sql


class _PgCursor:
    def __init__(self, cur):
        self._cur = cur
        self.lastrowid = None

    def fetchone(self):
        return self._cur.fetchone()

    def fetchall(self):
        return self._cur.fetchall()

    def __iter__(self):
        return iter(self._cur.fetchall() if self._cur.description else [])


class _PgConnection:
    def __init__(self, con):
        self._con = con

    def execute(self, sql, params=()):
        cur = self._con.cursor(row_factory=_row_factory)
        q = to_pg(sql)
        wants_id = bool(re.match(r"\s*INSERT\s", q, re.I)) and "RETURNING" not in q.upper() and \
            re.match(r"\s*INSERT\s+INTO\s+(sync_log|changes|entries)\b", q, re.I)
        if wants_id:
            q += " RETURNING id"
        cur.execute(q, tuple(params))
        out = _PgCursor(cur)
        if wants_id:
            r = cur.fetchone()
            out.lastrowid = r[0] if r else None
        return out

    def executemany(self, sql, seq):
        cur = self._con.cursor()
        cur.executemany(to_pg(sql), [tuple(p) for p in seq])
        return _PgCursor(cur)

    def executescript(self, script):
        with self._con.cursor() as cur:
            cur.execute(script)

    def commit(self):
        self._con.commit()

    def rollback(self):
        self._con.rollback()

    def close(self):
        self._con.close()


def _connect():
    if IS_PG:
        import psycopg
        # prepare_threshold=None: works with pooled connection URLs (Neon / Vercel Postgres pgbouncer)
        return _PgConnection(psycopg.connect(DATABASE_URL, prepare_threshold=None, connect_timeout=15))
    if DATA_DIR:
        os.makedirs(DATA_DIR, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    return con


_ready = False
_init_lock = threading.Lock()


@contextmanager
def session():
    if not _ready:
        init()
    con = _connect()
    try:
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def _columns(con, table):
    if IS_PG:
        return {r[0] for r in con.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = ?", (table,))}
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def init():
    """Create tables / add missing columns. Safe to call many times; runs once per process."""
    global _ready
    with _init_lock:
        if _ready:
            return
        con = _connect()
        try:
            ddl = SCHEMA.format(pk="SERIAL PRIMARY KEY" if IS_PG else "INTEGER PRIMARY KEY",
                                blob="BYTEA" if IS_PG else "BLOB")
            if IS_PG:
                con.executescript("SELECT pg_advisory_xact_lock(4172);" + ddl)   # one instance at a time
            else:
                con.executescript(ddl)
            for table, cols in MIGRATIONS.items():
                have = _columns(con, table)
                for col, typ in cols.items():
                    if col not in have:
                        con.execute(f"ALTER TABLE {table} ADD COLUMN {col} {typ}")
            con.commit()
        finally:
            con.close()
        _ready = True


def backend():
    return "postgres" if IS_PG else "sqlite"


# ---------------------------------------------------------------- stored files
def put_file(key, data, content_type="application/octet-stream"):
    from .util import now_iso
    with session() as con:
        con.execute("INSERT INTO files(key, content_type, data, updated_at) VALUES (?, ?, ?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET content_type = excluded.content_type, data = excluded.data, "
                    "updated_at = excluded.updated_at", (key, content_type, bytes(data), now_iso()))


def get_file(key):
    with session() as con:
        r = con.execute("SELECT data FROM files WHERE key = ?", (key,)).fetchone()
    return bytes(r[0]) if r else None


def delete_file(key):
    with session() as con:
        con.execute("DELETE FROM files WHERE key = ?", (key,))
