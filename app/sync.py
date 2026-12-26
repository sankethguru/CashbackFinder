"""Read every enabled data source and rebuild the local database.

Run once from the command line with:  python -m app.sync
"""
import csv
import datetime as dt
import hashlib
import io
import json
import logging
import os
import re
import threading

import openpyxl

from . import cards as cardmod, changes, db, settings, sources
from .util import compact, norm, now_iso  # noqa: F401  (re-exported)

log = logging.getLogger("sync")
_lock = threading.Lock()

FIELDS = ["merchant", "statement_name", "cashback", "contributor", "reported_on", "last_tried", "comments",
          "card", "extra", "ignore"]
KEY_FIELDS = [f for f in FIELDS if f not in ("extra", "ignore")]


class LayoutError(ValueError):
    pass


# ---------------------------------------------------------------- cell / header helpers
def cell_text(cell):
    v = cell.value
    if v is None:
        return ""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, (int, float)):
        fmt = getattr(cell, "number_format", "") or ""
        if "%" in fmt:
            return f"{round(v * 100, 4):g}%"
        if isinstance(v, float) and v.is_integer():
            v = int(v)
        return str(v)
    return str(v).strip()


def classify(header):
    h = re.sub(r"\s+", " ", (header or "").lower()).strip()
    if not h:
        return None
    if "statement" in h or "sms" in h or "descriptor" in h:
        return "statement_name"
    if "last" in h and any(k in h for k in ("tri", "date", "check", "updat", "verif")):
        return "last_tried"
    if "mcc" in h:
        return None
    if h in ("card", "card name", "credit card", "cc", "card type"):
        return "card"
    if "merchant" in h or h in ("platform", "store", "shop", "website", "brand", "app", "vendor", "seller"):
        return "merchant"
    if any(k in h for k in ("cashback", "cash back", "reward", "points", "benefit")) or h in ("cb", "cb %", "cb%"):
        return "cashback"
    if "contribut" in h or "reported by" in h or h in ("user", "username", "by", "name of reporter"):
        return "contributor"
    if any(k in h for k in ("comment", "remark", "note")):
        return "comments"
    if "date" in h:
        return "reported_on"
    return None


def auto_fields(header_row):
    """Best guess per column: first column of each kind wins, other named columns are kept as extra info."""
    used, out = set(), []
    for h in header_row:
        f = classify(h)
        if f and f not in used:
            used.add(f)
            out.append(f)
        else:
            out.append("extra" if (h or "").strip() else "ignore")
    return out


def _usable(fields):
    return "cashback" in fields and ("merchant" in fields or "statement_name" in fields)


def find_auto_header(rows):
    for i, r in enumerate(rows[:25]):
        if _usable(auto_fields(r)):
            return i
    return None


def _match_saved(row, saved):
    """Place saved {index, header, field} columns onto this header row by header text. None if any is missing."""
    norm_row = [norm(h) for h in row]
    fields = [None] * len(row)
    for c in saved:
        if c["field"] in ("ignore", "extra"):
            continue
        want = norm(c["header"])
        hits = [j for j, h in enumerate(norm_row) if h == want and fields[j] is None]
        if not want and c["index"] < len(row) and not norm_row[c["index"]]:
            hits = [c["index"]]                       # a mapped column with a blank header: go by position
        if not hits:
            return None
        j = min(hits, key=lambda j: abs(j - c["index"]))
        fields[j] = c["field"]
    ignored = {norm(c["header"]) for c in saved if c["field"] == "ignore"}
    return [f or ("ignore" if norm(h) in ignored or not h.strip() else "extra") for f, h in zip(fields, row)]


def resolve_layout(rows, tcfg):
    """(header_index, field per column, auto?) for a table, using the saved mapping when there is one."""
    tcfg = tcfg or {}
    saved, hr = tcfg.get("columns"), tcfg.get("header_row")
    if saved:
        order = ([hr - 1] if hr else []) + [i for i in range(min(25, len(rows))) if not hr or i != hr - 1]
        for i in order:
            if 0 <= i < len(rows):
                fields = _match_saved(rows[i], saved)
                if fields:
                    return i, fields, False
        names = ", ".join(c["header"] or f"column {c['index'] + 1}" for c in saved
                          if c["field"] in ("merchant", "statement_name", "cashback", "card"))
        raise LayoutError(f"The columns you mapped ({names}) weren't found any more; the sheet layout changed. "
                          "Review the columns in Settings.")
    if hr:
        if hr - 1 >= len(rows):
            raise LayoutError(f"Row {hr} doesn't exist")
        fields = auto_fields(rows[hr - 1])
        if not _usable(fields):
            raise LayoutError(f"Row {hr} has no recognisable Merchant and Cashback columns. Map them in Settings.")
        return hr - 1, fields, True
    i = find_auto_header(rows)
    if i is None:
        raise LayoutError("No header row with Merchant and Cashback columns found. Map the columns in Settings.")
    return i, auto_fields(rows[i]), True


DATE_FMTS = ["%Y-%m-%d", "%d-%b-%Y", "%d-%b-%y", "%d-%B-%Y", "%d-%B-%y", "%d-%m-%Y", "%d-%m-%y",
             "%b-%d-%Y", "%d-%b", "%Y-%b-%d"]
_DATE_TOKEN = re.compile(r"\d{4}-\d{1,2}-\d{1,2}|\d{1,2}(?:st|nd|rd|th)?[\s\-_./]+(?:[A-Za-z]{3,9}|\d{1,2})[\s\-_./,]+\d{2,4}")


def _parse_one(tok):
    t = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", tok.strip(), flags=re.I)
    t = re.sub(r"\bsept\b", "Sep", t, flags=re.I)
    t = re.sub(r"[\s_./,]+", "-", t).strip("-")
    for f in DATE_FMTS:
        try:
            d = dt.datetime.strptime(t, f).date()
        except ValueError:
            continue
        if 2015 <= d.year <= 2100:
            return d
    return None


def parse_dates(s):
    """Return (latest ISO date or raw text, list of all ISO dates found)."""
    s = (s or "").strip()
    if not s:
        return "", []
    if re.fullmatch(r"\d{5}(\.\d+)?", s):          # spreadsheet serial number
        n = float(s)
        if 35000 < n < 60000:
            d = (dt.date(1899, 12, 30) + dt.timedelta(days=int(n))).isoformat()
            return d, [d]
    d = _parse_one(s)
    if d:
        return d.isoformat(), [d.isoformat()]
    found = sorted({d.isoformat() for d in (_parse_one(m.group(0)) for m in _DATE_TOKEN.finditer(s)) if d})
    if found:
        return found[-1], found
    return s, []


def norm_date(s):
    return parse_dates(s)[0]


def parse_cashback(raw):
    s = (raw or "").strip()
    pct = None
    m = re.search(r"(\d+(?:\.\d+)?)\s*%", s)
    if m:
        pct = float(m.group(1))
    elif re.fullmatch(r"0?\.\d+", s):
        pct = round(float(s) * 100, 4)
    elif re.fullmatch(r"\d+(?:\.\d+)?", s) and float(s) <= 100:
        pct = float(s)
    if pct is not None:
        return pct, ("yes" if pct > 0 else "no")
    low = s.lower()
    if re.search(r"\b(no|not|nil|none|excluded|ineligible)\b", low):
        return None, "no"
    if re.search(r"\b(yes|received|credited|eligible)\b", low):
        return None, "yes"
    return None, "unknown"


# ---------------------------------------------------------------- reading files into tables
VOLATILE = re.compile(r"\b(TODAY|NOW|RAND|RANDBETWEEN)\s*\(", re.I)


def volatile_cells(data):
    """Cells whose formula changes by itself (e.g. =TODAY() typed into a Date cell) — read as blank,
    otherwise that row would look 'reported today' on every sync."""
    out = {}
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    for ws in wb.worksheets:
        if hasattr(ws, "reset_dimensions"):
            ws.reset_dimensions()
        cells = set()
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            for j, v in enumerate(row):
                if isinstance(v, str) and v.startswith("=") and VOLATILE.search(v):
                    cells.add((i, j))
        if cells:
            out[ws.title.strip()] = cells
    wb.close()
    return out


def workbook_tables(data):
    """[(tab name, rows of strings)] for every tab."""
    volatile = volatile_cells(data)
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    out = []
    for ws in wb.worksheets:
        name = ws.title.strip()
        if hasattr(ws, "reset_dimensions"):
            ws.reset_dimensions()
        rows = [[cell_text(c) for c in r] for r in ws.iter_rows()]
        for i, j in volatile.get(name, ()):
            if i < len(rows) and j < len(rows[i]):
                rows[i][j] = ""
        out.append((name, rows))
    wb.close()
    return out


def decode_text(data):
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def csv_rows(data):
    text = decode_text(data)
    try:
        dialect = csv.Sniffer().sniff(text[:5000], delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    return [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect)]


def source_tables(src, data, fmt):
    """[(table name, rows, skipped_reason)] respecting the source's tab filter and per-tab skip."""
    if fmt == "csv":
        return [("", csv_rows(data), None)]
    wanted = {t.strip().lower() for t in (src.get("tabs") or "").split(",") if t.strip()}
    out = []
    for name, rows in workbook_tables(data):
        tcfg = (src.get("tables") or {}).get(name) or {}
        reason = None
        if tcfg.get("skip"):
            reason = "Skipped in Settings"
        elif wanted and name.lower() not in wanted:
            reason = "Not in the tab list"
        out.append((name, rows, reason))
    return out


# ---------------------------------------------------------------- parsing a table
def table_card(src, table, tcfg):
    return (tcfg or {}).get("card") or (table if table else src.get("default_card", ""))


def parse_table(rows, tcfg, default_card, resolve, source_id=""):
    """Turn one tab / CSV into report dicts. Returns (entries, info). Raises LayoutError."""
    hdr, fields, auto = resolve_layout(rows, tcfg)
    if "card" not in fields and not default_card:
        raise LayoutError("Choose which card this data is for (or map a Card column).")
    idx = {f: fields.index(f) for f in KEY_FIELDS if f in fields}
    header = rows[hdr]
    extras = {j: (header[j].strip() or f"Column {j + 1}") for j, f in enumerate(fields) if f == "extra"}
    entries = []
    for i in range(hdr + 1, len(rows)):
        r = rows[i]

        def get(field):
            j = idx.get(field)
            return r[j].strip() if j is not None and j < len(r) else ""

        merchant, stmt = get("merchant"), get("statement_name")
        if not merchant and not stmt:
            continue
        if norm(merchant) == norm(header[idx["merchant"]]) if "merchant" in idx else False:
            continue                                      # a repeated header row
        cb_raw = get("cashback")
        if not cb_raw and not stmt:                       # banner / note rows, not merchant reports
            continue
        card = resolve(get("card") or default_card)
        if not card:
            continue
        pct, outcome = parse_cashback(cb_raw)
        extra = {h: r[j].strip() for j, h in extras.items() if j < len(r) and r[j].strip()}
        rep, rep_all = parse_dates(get("reported_on"))
        last, last_all = parse_dates(get("last_tried"))
        if len(last_all) > 1:
            extra["Tried on"] = ", ".join(last_all)
        if len(rep_all) > 1:
            extra["Reported on"] = ", ".join(rep_all)
        e = {
            "card": card,
            "row_num": i + 1,
            "merchant": merchant,
            "statement_name": stmt,
            "cashback_raw": cb_raw,
            "cashback_pct": pct,
            "outcome": outcome,
            "contributor": get("contributor"),
            "reported_on": rep,
            "last_tried": last,
            "comments": get("comments"),
            "extra": json.dumps(extra, ensure_ascii=False) if extra else "",
            "source_id": source_id,
        }
        e["search_text"] = norm(" ".join([merchant, stmt, e["comments"], e["contributor"]]))
        e["compact_text"] = compact(merchant) + "|" + compact(stmt)
        key = "\x1f".join(str(e[k]) for k in ("card", "merchant", "statement_name", "cashback_raw",
                                              "contributor", "reported_on", "comments"))
        e["row_hash"] = hashlib.sha1(key.encode()).hexdigest()
        entries.append(e)
    by_card = {}
    for e in entries:
        by_card[e["card"]] = by_card.get(e["card"], 0) + 1
    info = {"header_row": hdr + 1, "auto": auto, "rows": len(entries), "cards": by_card,
            "columns": [{"index": j, "header": header[j], "field": f} for j, f in enumerate(fields)]}
    return entries, info


def _trim(v, n=60):
    return v if len(v) <= n else v[:n - 1] + "…"


def inspect_rows(rows, max_rows=15, max_cols=30):
    """What the column mapper needs: the top rows, and the automatic guess if each row were the header."""
    top = [[_trim(c) for c in r[:max_cols]] for r in rows[:max_rows]]
    width = max((len(r) for r in top), default=0)
    top = [r + [""] * (width - len(r)) for r in top]
    samples = {}
    for i in range(len(top)):
        cols = []
        for j in range(width):
            vals = []
            for r in rows[i + 1:i + 60]:
                if j < len(r) and r[j].strip():
                    vals.append(_trim(r[j].strip(), 40))
                if len(vals) == 3:
                    break
            cols.append(vals)
        samples[i] = cols
    return {"top": top, "auto_by_row": [auto_fields(r) for r in top],
            "samples_by_row": [samples[i] for i in range(len(top))]}


def inspect_source(src, cfg, data=None, fmt=None):
    """Parse a source without storing, for the Settings page."""
    if data is None:
        data, fmt = sources.load(src)
    resolve = cardmod.resolver(cfg["cards"])
    out = []
    for name, rows, skipped in source_tables(src, data, fmt):
        tcfg = (src.get("tables") or {}).get(name) or {}
        t = {"table": name, "skipped": skipped, "saved": bool(tcfg.get("columns") or tcfg.get("header_row")),
             "card_setting": tcfg.get("card", ""), "default_card": table_card(src, name, tcfg),
             "resolved_card": resolve(table_card(src, name, tcfg)), "error": None, **inspect_rows(rows)}
        try:
            _, info = parse_table(rows, tcfg, table_card(src, name, tcfg), resolve)
            t.update(info)
        except LayoutError as exc:
            t["error"] = str(exc)
            t.update({"rows": 0, "cards": {}, "columns": None, "auto": not t["saved"],
                      "header_row": tcfg.get("header_row") or ((find_auto_header(rows) or 0) + 1)})
        out.append(t)
    return {"format": fmt, "tables": out, "rows": sum(t["rows"] for t in out if not t["skipped"])}


def parse_source(src, cfg, data, fmt):
    resolve = cardmod.resolver(cfg["cards"])
    entries, used = [], []
    for name, rows, skipped in source_tables(src, data, fmt):
        if skipped:
            continue
        tcfg = (src.get("tables") or {}).get(name) or {}
        try:
            e, info = parse_table(rows, tcfg, table_card(src, name, tcfg), resolve, src["id"])
        except LayoutError as exc:
            if fmt == "xlsx" and not tcfg and not src.get("tabs"):
                continue                                  # an unrelated tab (e.g. an MCC list) — ignore quietly
            raise sources.SourceError(f"{src['name']}{' › ' + name if name else ''}: {exc}")
        entries += e
        used.append(f"{name or src['name']} ({info['rows']})")
    if not entries:
        raise sources.SourceError(f"{src['name']}: no merchant rows found. Map the columns in Settings.")
    return entries, used


def source_signature(src):
    """Changes when the meaning of a source's rows changes (different link, new mapping, other cards)."""
    basis = {"url": src.get("url"), "tables": src.get("tables"), "default_card": src.get("default_card"),
             "tabs": src.get("tabs")}
    return src["id"] + ":" + hashlib.sha1(json.dumps(basis, sort_keys=True).encode()).hexdigest()[:10]


# ---------------------------------------------------------------- storage
COLS = ["card", "row_num", "merchant", "statement_name", "cashback_raw", "cashback_pct", "outcome",
        "contributor", "reported_on", "last_tried", "comments", "extra", "search_text",
        "compact_text", "row_hash", "first_seen", "source_id"]


def store(con, entries, ts):
    con.executemany("INSERT OR IGNORE INTO seen(row_hash, first_seen) VALUES (?, ?)",
                    [(e["row_hash"], ts) for e in entries])
    first = dict(con.execute("SELECT row_hash, first_seen FROM seen").fetchall())
    con.execute("DELETE FROM entries")
    con.executemany(
        f"INSERT INTO entries({','.join(COLS)}) VALUES ({','.join('?' * len(COLS))})",
        [tuple({**e, "first_seen": first.get(e["row_hash"], ts)}[c] for c in COLS) for e in entries])


def needs_initial_sync(max_age_hours=20):
    with db.session() as con:
        r = con.execute("SELECT finished_at FROM sync_log WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    if not r:
        return True
    last = dt.datetime.fromisoformat(r[0])
    return dt.datetime.now(dt.timezone.utc) - last > dt.timedelta(hours=max_age_hours)


STALE_MINUTES = 15          # a 'running' sync older than this was cut off (restart, serverless timeout)


def _stale_cutoff():
    return (dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=STALE_MINUTES)).isoformat(timespec="seconds")


def mark_interrupted(only_stale=True):
    """Close syncs that never finished. At a Docker start every running one is dead; elsewhere only stale ones."""
    sql = "UPDATE sync_log SET status='error', message='Interrupted (app restarted or timed out)', finished_at=? " \
          "WHERE status='running'"
    params = [now_iso()]
    if only_stale:
        sql += " AND started_at < ?"
        params.append(_stale_cutoff())
    with db.session() as con:
        con.execute(sql, params)


def is_running():
    """True while a sync runs here or in any other instance sharing the database."""
    if _lock.locked():
        return True
    with db.session() as con:
        r = con.execute("SELECT 1 FROM sync_log WHERE status='running' AND started_at >= ? LIMIT 1",
                        (_stale_cutoff(),)).fetchone()
    return bool(r)


def _prev_card_sigs(raw):
    """Per-card source signatures saved by the last good sync. None = unknown (pre-0.4 database)."""
    if not raw:
        return None
    try:
        v = json.loads(raw)
        return v if isinstance(v, dict) else None
    except ValueError:
        return None


def run_sync(trigger="manual", force=False):
    """force=True skips the 'refusing to wipe half the data' guard (used after a deliberate settings change)."""
    if not _lock.acquire(blocking=False):
        return {"status": "busy", "message": "A sync is already running"}
    try:
        mark_interrupted(only_stale=True)
        with db.session() as con:
            busy = con.execute("SELECT 1 FROM sync_log WHERE status='running' AND started_at >= ? LIMIT 1",
                               (_stale_cutoff(),)).fetchone()
            if busy:
                _lock.release()
                return {"status": "busy", "message": "A sync is already running"}
            sync_id = con.execute("INSERT INTO sync_log(trigger, started_at, status) VALUES (?,?,?)",
                                  (trigger, now_iso(), "running")).lastrowid
            con.execute("DELETE FROM sync_log WHERE id NOT IN (SELECT id FROM sync_log ORDER BY id DESC LIMIT 300)")
    except Exception:
        if _lock.locked():
            _lock.release()
        raise
    cfg = settings.get()
    enabled = [s for s in cfg["sources"] if s.get("enabled")]
    try:
        if not enabled:
            raise sources.SourceError("No data source is turned on. Add or enable one in Settings.")
        log.info("Sync #%s (%s) starting: %s", sync_id, trigger, ", ".join(s["name"] for s in enabled))
        entries, used, card_sigs = [], [], {}
        for src in enabled:
            data, fmt = sources.load(src)
            e, u = parse_source(src, cfg, data, fmt)
            entries += e
            used += u
            sig = source_signature(src)
            for card in {x["card"] for x in e}:
                card_sigs.setdefault(card, [])
                if sig not in card_sigs[card]:
                    card_sigs[card].append(sig)
        card_sigs = {k: sorted(v) for k, v in card_sigs.items()}

        with db.session() as con:
            old = [dict(r) for r in con.execute("SELECT * FROM entries")]
            prev = con.execute("SELECT source FROM sync_log WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
            prev_sigs = _prev_card_sigs(prev[0] if prev else None)
            old_cards = {e["card"] for e in old}
            if prev_sigs is None:       # first sync after upgrading: trust cards that already had data
                fresh = {c for c in card_sigs if c not in old_cards}
            else:
                fresh = {c for c in card_sigs if prev_sigs.get(c) != card_sigs[c]}
            baseline = not old or fresh >= set(card_sigs)
            if (not force and old_cards and not fresh and len(old) > 100 and len(entries) < len(old) * 0.5
                    and os.environ.get("ALLOW_SHRINK", "").lower() not in ("1", "true", "yes")):
                raise RuntimeError(f"Sources now have {len(entries)} rows vs {len(old)} stored — refusing to wipe "
                                   "more than half the data. Set ALLOW_SHRINK=true to accept.")
            events = [] if baseline else changes.diff(old, entries)
            # Cards that are new, or whose source/mapping changed, start a fresh baseline.
            # Cards that disappeared (source removed/disabled) aren't reported as hundreds of removals.
            gone = old_cards - set(card_sigs)
            events = [ev for ev in events if ev["card"] not in fresh and ev["card"] not in gone]
            ts = now_iso()
            store(con, entries, ts)
            changes.record(con, sync_id, ts, events)
            n_new = sum(1 for ev in events if ev["kind"] == "new_report")
            n_gone = sum(1 for ev in events if ev["kind"] == "removed_report")
            n_flip = sum(1 for ev in events if ev["kind"] == "flip")
            msg = f"Imported {len(entries)} rows from {', '.join(used)}"
            if baseline:
                msg += " (first import or new sources, changes start from here)"
            else:
                msg += f"; {n_new} new, {n_gone} removed, {n_flip} verdict change{'s' if n_flip != 1 else ''}"
                if fresh:
                    msg += f"; tracking starts now for {', '.join(sorted(fresh))}"
            con.execute("UPDATE sync_log SET finished_at=?, status='ok', message=?, rows=?, added=?, removed=?, "
                        "baseline=?, changes=?, source=? WHERE id=?",
                        (ts, msg, len(entries), n_new, n_gone, int(baseline), len(events),
                         json.dumps(card_sigs), sync_id))
        log.info(msg)
        return {"status": "ok", "message": msg, "rows": len(entries), "changes": len(events)}
    except Exception as exc:
        log.exception("Sync failed")
        with db.session() as con:
            con.execute("UPDATE sync_log SET finished_at=?, status='error', message=? WHERE id=?",
                        (now_iso(), str(exc), sync_id))
        return {"status": "error", "message": str(exc)}
    finally:
        _lock.release()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db.init()
    print(json.dumps(run_sync("cli"), indent=2))
