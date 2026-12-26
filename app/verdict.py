"""Shared logic for 'what does the community say about this merchant on this card'."""
from collections import Counter


def _is_iso(s):
    return bool(s) and len(s) == 10 and s[4] == "-" and s[7] == "-"


def date_key(e):
    return max([d for d in (e.get("reported_on"), e.get("last_tried")) if _is_iso(d)], default="")


def pct_label(e):
    if e.get("cashback_pct") is not None:
        return f"{e['cashback_pct']:g}%"
    return e.get("cashback_raw") or "—"


def verdict(entries):
    """Most commonly reported % (newest report wins ties). None if no report has a %."""
    entries = sorted(entries, key=date_key, reverse=True)
    known = [e for e in entries if e.get("cashback_pct") is not None]
    if not known:
        return None
    pc = Counter(e["cashback_pct"] for e in known)
    top = max(pc.values())
    cands = {p for p, c in pc.items() if c == top}
    return next(e["cashback_pct"] for e in known if e["cashback_pct"] in cands)
