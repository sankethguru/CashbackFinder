"""Copy an existing Cashback Finder SQLite database (Docker install) into Postgres (e.g. for Vercel).

    DATABASE_URL=postgresql://... python -m app.migrate /path/to/cashback.db

Copies settings (sources, column mappings, cards, theme), reports, What's new history, sync history,
uploaded files and card images. Files that older versions kept on disk next to the database
(uploads/, cards/) are picked up too. The target must be empty unless --replace is given.
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

from . import db

TABLES = ["settings", "entries", "seen", "sync_log", "changes", "files"]


def _src_columns(con, table):
    return [r[1] for r in con.execute(f"PRAGMA table_info({table})")]


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("sqlite_path", help="path to the old cashback.db")
    ap.add_argument("--replace", action="store_true", help="wipe the target's data first")
    args = ap.parse_args(argv)

    if not db.IS_PG:
        sys.exit("Set DATABASE_URL (or POSTGRES_URL) to the Postgres database to copy into.")
    path = Path(args.sqlite_path)
    if not path.exists():
        sys.exit(f"No such file: {path}")
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    src.row_factory = sqlite3.Row
    have = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type='table'")}

    db.init()
    with db.session() as con:
        existing = con.execute("SELECT COUNT(*) FROM entries").fetchone()[0] + \
            con.execute("SELECT COUNT(*) FROM settings").fetchone()[0]
        if existing and not args.replace:
            sys.exit("The target database already has data. Re-run with --replace to overwrite it.")
        for t in reversed(TABLES):
            con.execute(f"DELETE FROM {t}")

        for t in TABLES:
            if t not in have:
                continue
            target_cols = db._columns(con, t)
            cols = [c for c in _src_columns(src, t) if c in target_cols]
            rows = [tuple(r[c] for c in cols) for r in src.execute(f"SELECT {', '.join(cols)} FROM {t}")]
            if rows:
                con.executemany(f"INSERT INTO {t}({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", rows)
            print(f"  {t}: {len(rows)} rows")
            if "id" in cols and rows:        # keep SERIAL counters ahead of the copied ids
                con.execute(f"SELECT setval(pg_get_serial_sequence('{t}', 'id'), (SELECT MAX(id) FROM {t}))")

        # Files from versions that stored them on disk beside the database
        folder = path.parent
        stored = {r[0] for r in con.execute("SELECT key FROM files")}
        settings = {r["key"]: json.loads(r["value"]) for r in src.execute("SELECT key, value FROM settings")} \
            if "settings" in have else {}
        moved = 0
        for s in settings.get("sources", []):
            f = s.get("file") or {}
            key = "upload:" + f.get("stored", "")
            p = folder / "uploads" / f.get("stored", "")
            if f.get("stored") and key not in stored and p.exists():
                con.execute("INSERT INTO files(key, content_type, data, updated_at) VALUES (?, ?, ?, ?)",
                            (key, "application/octet-stream", p.read_bytes(), f.get("uploaded_at")))
                moved += 1
        for c in settings.get("cards", []):
            img = c.get("image") or ""
            key = "card:" + c["id"]
            p = folder / "cards" / img[5:].rsplit("@", 1)[0] if img.startswith("file:") else None
            if p and key not in stored and p.exists():
                con.execute("INSERT INTO files(key, content_type, data, updated_at) VALUES (?, ?, ?, ?)",
                            (key, "image/webp", p.read_bytes(), None))
                moved += 1
        if moved:
            print(f"  files from disk: {moved}")
        # A sync left 'running' in the copy would block syncs on the new host
        con.execute("UPDATE sync_log SET status='error', message='Interrupted (migrated)' WHERE status='running'")
    print("Done.")


if __name__ == "__main__":
    main()
