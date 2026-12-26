import datetime as dt
import re


def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def compact(s):
    return re.sub(r"[^a-z0-9]+", "", (s or "").lower())


def now_iso():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def merchant_key(e):
    """Groups reports of the same merchant: 'Agoda' / 'AGODA' / 'agoda.' are one merchant."""
    return compact(e.get("merchant")) or compact(e.get("statement_name"))
