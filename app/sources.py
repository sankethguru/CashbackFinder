"""Fetching data: Google Sheet / web links and uploaded files."""
import datetime as dt
import os
import re
import uuid
from pathlib import Path

import httpx

from . import db

UPLOAD_DIR = Path(db.DATA_DIR) / "uploads"
# Vercel functions accept request bodies up to 4.5 MB, so uploads are capped at 4 MB there
_SERVERLESS = os.environ.get("VERCEL") == "1" or os.environ.get("SERVERLESS", "").lower() in ("1", "true", "yes")
MAX_BYTES = int(os.environ.get("MAX_UPLOAD_MB", "4" if _SERVERLESS else "25")) * 1024 * 1024


class SourceError(RuntimeError):
    pass


def link_to_download(url):
    """Return (download_url, expected_kind) for anything the user might paste."""
    u = (url or "").strip()
    if not u:
        raise SourceError("No link set")
    m = re.search(r"docs\.google\.com/spreadsheets/d/e/([A-Za-z0-9_-]+)", u)     # 'Publish to web' links
    if m:
        if "output=csv" in u:
            return u, "csv"
        return f"https://docs.google.com/spreadsheets/d/e/{m.group(1)}/pub?output=xlsx", "xlsx"
    m = re.search(r"docs\.google\.com/spreadsheets/d/([A-Za-z0-9_-]+)", u)
    if m:
        if "format=csv" in u or "tqx=out:csv" in u:
            return u, "csv"
        return f"https://docs.google.com/spreadsheets/d/{m.group(1)}/export?format=xlsx", "xlsx"
    if re.fullmatch(r"[A-Za-z0-9_-]{30,}", u):                                     # bare sheet id
        return f"https://docs.google.com/spreadsheets/d/{u}/export?format=xlsx", "xlsx"
    return u, None


def detect(data, name=""):
    """'xlsx' or 'csv' from the bytes themselves; raise if it's a web page or something else."""
    if data.startswith(b"PK"):
        return "xlsx"
    head = data[:600].lstrip().lower()
    if head.startswith((b"<!doctype", b"<html")) or b"<html" in head:
        raise SourceError("Got a web page instead of a spreadsheet. Make sure the sheet is shared as "
                          "'Anyone with the link can view' (or published to the web).")
    if data.startswith(b"\xd0\xcf\x11\xe0"):
        raise SourceError("Old .xls files aren't supported. Save it as .xlsx or .csv and try again.")
    try:
        data[:4096].decode("utf-8")
        return "csv"
    except UnicodeDecodeError:
        if name.lower().endswith(".csv"):
            return "csv"
    raise SourceError("That isn't an .xlsx or .csv spreadsheet.")


def fetch(url):
    target, _ = link_to_download(url)
    if re.match(r"https?://", target):
        try:
            with httpx.Client(follow_redirects=True, timeout=180,
                              headers={"User-Agent": "Mozilla/5.0 (cashback-finder)"}) as c:
                r = c.get(target)
        except httpx.HTTPError as exc:
            raise SourceError(f"Couldn't reach the link: {exc}") from exc
        if r.status_code in (401, 403, 404):
            raise SourceError(f"The link returned {r.status_code}. Check it's correct and shared publicly.")
        r.raise_for_status()
        data = r.content
    else:
        p = Path(target)
        if not p.exists():
            raise SourceError("Not a web link, and no such file on the server.")
        data = p.read_bytes()
    return data, detect(data, target)


def _key(stored):
    return "upload:" + stored


def read_file(meta):
    """Bytes of an uploaded file. Files from 0.5 and earlier live on disk: they're moved into the database."""
    data = db.get_file(_key(meta["stored"]))
    if data is None:
        p = UPLOAD_DIR / meta["stored"]
        if p.exists():
            data = p.read_bytes()
            db.put_file(_key(meta["stored"]), data)
    return data


def store_file(data, filename, fmt):
    stored = f"{uuid.uuid4().hex[:12]}.{fmt}"
    db.put_file(_key(stored), data, "text/csv" if fmt == "csv" else
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    return {"stored": stored, "filename": (filename or f"upload.{fmt}")[:200], "format": fmt, "size": len(data),
            "uploaded_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")}


def delete_file(meta):
    if meta and meta.get("stored"):
        db.delete_file(_key(meta["stored"]))
        (UPLOAD_DIR / meta["stored"]).unlink(missing_ok=True)


def load(src):
    """(data, format) for one source."""
    if src["kind"] == "file":
        data = read_file(src["file"])
        if data is None:
            raise SourceError(f"The uploaded file {src['file']['filename']} is missing. Upload it again.")
        return data, src["file"]["format"]
    return fetch(src["url"])
