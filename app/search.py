import datetime as dt
from collections import Counter

from . import db
from .util import compact, norm
from .verdict import date_key, pct_label as _pct_label, verdict as _verdict

PUBLIC = ["card", "merchant", "statement_name", "cashback_raw", "cashback_pct", "outcome",
          "contributor", "reported_on", "last_tried", "comments", "extra", "first_seen", "row_num"]


def _score(e, qn, cq):
    m, mc = norm(e["merchant"]), compact(e["merchant"])
    if m == qn or mc == cq:
        return 100
    if m.startswith(qn) or mc.startswith(cq):
        return 80
    if qn in m or cq in mc:
        return 60
    if cq and cq in compact(e["statement_name"]):
        return 40
    return 10


def summarize(entries):
    entries = sorted(entries, key=date_key, reverse=True)
    counts = Counter(_pct_label(e) for e in entries)
    verdict = _verdict(entries)
    outcomes = {e["outcome"] for e in entries}
    latest = next((e for e in entries if date_key(e)), entries[0])
    return {
        "verdict_pct": verdict,
        "verdict_outcome": None if verdict is None else ("yes" if verdict > 0 else "no"),
        "mixed": "yes" in outcomes and "no" in outcomes,
        "counts": counts.most_common(),
        "latest": {"label": _pct_label(latest), "date": date_key(latest), "outcome": latest["outcome"]},
        "entries": [{k: e[k] for k in PUBLIC} for e in entries],
    }


def search(q, card=None, outcome=None, limit=40):
    qn, cq = norm(q), compact(q)
    tokens = qn.split()
    if not tokens:
        return {"query": q, "groups": [], "total": 0}
    sql = ("SELECT * FROM entries WHERE ((" + " AND ".join(["search_text LIKE ?"] * len(tokens))
           + ") OR compact_text LIKE ?)")
    params = [f"%{t}%" for t in tokens] + [f"%{cq}%"]
    if card:
        sql += " AND card = ?"
        params.append(card)
    if outcome in ("yes", "no", "unknown"):
        sql += " AND outcome = ?"
        params.append(outcome)
    with db.session() as con:
        rows = [dict(r) for r in con.execute(sql, params)]

    groups = {}
    for r in rows:
        key = compact(r["merchant"]) or compact(r["statement_name"])
        g = groups.setdefault(key, {"names": Counter(), "score": 0, "by_card": {}})
        g["names"][r["merchant"] or r["statement_name"]] += 1
        g["score"] = max(g["score"], _score(r, qn, cq))
        g["by_card"].setdefault(r["card"], []).append(r)

    out = []
    for key, g in groups.items():
        out.append({
            "merchant": g["names"].most_common(1)[0][0],
            "score": g["score"],
            "reports": sum(len(v) for v in g["by_card"].values()),
            "cards": [{"card": c, **summarize(v)} for c, v in sorted(g["by_card"].items())],
        })
    out.sort(key=lambda g: (-g["score"], -g["reports"], g["merchant"].lower()))
    return {"query": q, "total": len(rows), "groups": out[:limit], "more": max(0, len(out) - limit)}


def recent(limit=30, card=None):
    today = dt.date.today().isoformat()
    sql = "SELECT * FROM entries WHERE reported_on <= ? AND reported_on LIKE '____-__-__'"
    params = [today]
    if card:
        sql += " AND card = ?"
        params.append(card)
    sql += " ORDER BY reported_on DESC, row_num DESC LIMIT ?"
    params.append(limit)
    with db.session() as con:
        return [{k: dict(r)[k] for k in PUBLIC} for r in con.execute(sql, params)]


def status():
    with db.session() as con:
        cards = [dict(r) for r in con.execute(
            "SELECT card, COUNT(*) AS rows, COUNT(DISTINCT lower(merchant)) AS merchants "
            "FROM entries GROUP BY card ORDER BY card")]
        last = con.execute("SELECT * FROM sync_log ORDER BY id DESC LIMIT 1").fetchone()
        last_ok = con.execute("SELECT * FROM sync_log WHERE status='ok' ORDER BY id DESC LIMIT 1").fetchone()
    return {"cards": cards, "last_sync": dict(last) if last else None,
            "last_ok_sync": dict(last_ok) if last_ok else None}
