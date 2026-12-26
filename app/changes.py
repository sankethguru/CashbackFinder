"""Work out what changed between two syncs, and query those changes."""
import datetime as dt
import json
from collections import defaultdict

from . import db
from .util import compact, merchant_key
from .verdict import pct_label, verdict

REPORT_FIELDS = ["card", "merchant", "statement_name", "cashback_raw", "cashback_pct", "outcome",
                 "contributor", "reported_on", "last_tried", "comments", "extra", "row_hash"]
KEEP_DAYS = 180


def _slim(e):
    return {k: e.get(k) for k in REPORT_FIELDS}


def _groups(entries):
    g = defaultdict(list)
    for e in entries:
        g[(e["card"], merchant_key(e))].append(e)
    return g


def _summary(items):
    v = verdict(items)
    counts = defaultdict(int)
    for e in items:
        counts[pct_label(e)] += 1
    return {"pct": v, "label": f"{v:g}%" if v is not None else None, "reports": len(items),
            "counts": sorted(counts.items(), key=lambda kv: -kv[1])}


def _display_name(items):
    names = defaultdict(int)
    for e in items:
        names[e.get("merchant") or e.get("statement_name")] += 1
    return max(names.items(), key=lambda kv: kv[1])[0]


def diff(old, new):
    """Return a list of change events (dicts) between two lists of report dicts."""
    old_by = {e["row_hash"]: e for e in old}
    new_by = {e["row_hash"]: e for e in new}
    added = [new_by[h] for h in new_by.keys() - old_by.keys()]
    removed = [old_by[h] for h in old_by.keys() - new_by.keys()]

    # An edited row shows up as one removed + one added with the same card/merchant/statement/contributor
    def pair_key(e):
        return (e["card"], merchant_key(e), compact(e.get("statement_name")), compact(e.get("contributor")))
    pool = defaultdict(list)
    for e in removed:
        pool[pair_key(e)].append(e)

    events = []
    for e in sorted(added, key=lambda e: e.get("row_num") or 0):
        match = pool.get(pair_key(e))
        if match:
            o = match.pop(0)
            events.append({"kind": "updated_report", "card": e["card"], "merchant": e["merchant"] or e["statement_name"],
                           "mkey": merchant_key(e), "old": _slim(o), "new": _slim(e)})
        else:
            events.append({"kind": "new_report", "card": e["card"], "merchant": e["merchant"] or e["statement_name"],
                           "mkey": merchant_key(e), "old": None, "new": _slim(e)})
    for left in pool.values():
        for o in left:
            events.append({"kind": "removed_report", "card": o["card"], "merchant": o["merchant"] or o["statement_name"],
                           "mkey": merchant_key(o), "old": _slim(o), "new": None})

    og, ng = _groups(old), _groups(new)
    for key, items in ng.items():
        card, mkey = key
        if key not in og:
            events.append({"kind": "new_merchant", "card": card, "merchant": _display_name(items), "mkey": mkey,
                           "old": None, "new": _summary(items)})
            continue
        before, after = _summary(og[key]), _summary(items)
        if before["pct"] != after["pct"]:
            events.append({"kind": "flip", "card": card, "merchant": _display_name(items), "mkey": mkey,
                           "old": before, "new": after})
    return events


def record(con, sync_id, at, events):
    con.executemany(
        "INSERT INTO changes(sync_id, at, kind, card, merchant, mkey, old, new) VALUES (?,?,?,?,?,?,?,?)",
        [(sync_id, at, ev["kind"], ev["card"], ev["merchant"], ev["mkey"],
          json.dumps(ev["old"], ensure_ascii=False) if ev["old"] is not None else None,
          json.dumps(ev["new"], ensure_ascii=False) if ev["new"] is not None else None) for ev in events])
    cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=KEEP_DAYS)).isoformat(timespec="seconds")
    con.execute("DELETE FROM changes WHERE at < ?", (cutoff,))


ORDER = {"flip": 0, "new_merchant": 1, "new_report": 2, "updated_report": 3, "removed_report": 4}


def since(ts, card=None, limit=2000):
    """All changes recorded after `ts` (ISO), newest first, plus the syncs they came from."""
    sql = "SELECT * FROM changes WHERE at > ?"
    params = [ts]
    if card:
        sql += " AND card = ?"
        params.append(card)
    sql += " ORDER BY at DESC, id LIMIT ?"
    params.append(limit)
    with db.session() as con:
        rows = [dict(r) for r in con.execute(sql, params)]
        syncs = [dict(r) for r in con.execute(
            "SELECT id, finished_at, changes, baseline FROM sync_log WHERE status='ok' AND finished_at > ? "
            "ORDER BY id DESC", (ts,))]
    for r in rows:
        r["old"] = json.loads(r["old"]) if r["old"] else None
        r["new"] = json.loads(r["new"]) if r["new"] else None
    counts = defaultdict(int)
    for r in rows:
        counts[r["kind"]] += 1
    rows.sort(key=lambda r: (ORDER.get(r["kind"], 9), -_ts(r["at"]), (r["merchant"] or "").lower()))
    return {"since": ts, "counts": counts, "total": len(rows), "syncs": syncs, "changes": rows}


def _ts(iso):
    try:
        return dt.datetime.fromisoformat(iso).timestamp()
    except (TypeError, ValueError):
        return 0
