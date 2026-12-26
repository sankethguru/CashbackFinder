"""User-editable settings, stored in the database. Environment variables act as defaults.

Data model (all stored as JSON under one key each):
  sources: [ {id, kind: link|file, name, enabled, url (link), file {stored, filename, format, size,
             uploaded_at} (file), default_card, tabs, tables: {table_name: TableCfg}} ]
  TableCfg: {card, header_row (1-based or None = auto), columns ([{index, header, field}] or None = auto), skip}
  cards: [ {id, name, aliases, image, color} ]
"""
import json
import os
import re
import uuid

from . import cards as cardmod, db

DEFAULT_SHEET_URL = "https://docs.google.com/spreadsheets/d/1LEw12SuubMCJ-6u_4PZtRSD8FI1B5uecbeyCvCApQtk/edit"
# Background art: auto (first cards with data) | chosen (art_cards ids) | none.
# Colours: follow the cards, or one fixed colour. follow_filter: re-theme to the card you filter by.
THEME_DEFAULT = {"art": "auto", "art_cards": [], "color_mode": "cards", "fixed_color": "#8b5cf6", "follow_filter": True}


def _env_time():
    """Turn a simple daily SYNC_CRON ('M H * * *') into HH:MM, else None."""
    m = re.fullmatch(r"\s*(\d{1,2})\s+(\d{1,2})\s+\*\s+\*\s+\*\s*", os.environ.get("SYNC_CRON", "0 6 * * *"))
    return f"{int(m.group(2)):02d}:{int(m.group(1)):02d}" if m else None


def new_id(prefix):
    return f"{prefix}_{uuid.uuid4().hex[:8]}"


def link_source(url, name=None, enabled=True, default_card="", tabs="", sid=None):
    url = url.strip()
    return {"id": sid or new_id("s"), "kind": "link",
            "name": name or ("Community sheet" if url == DEFAULT_SHEET_URL else "Google Sheet"),
            "enabled": enabled, "url": url, "default_card": default_card, "tabs": tabs, "tables": {}}


def file_source(meta, name=None, enabled=True, default_card="", sid=None):
    return {"id": sid or new_id("s"), "kind": "file", "name": name or meta["filename"], "enabled": enabled,
            "file": meta, "default_card": default_card, "tabs": "", "tables": {}}


def _default_sources(stored):
    """Fresh install → the community sheet. Upgrade from 0.3 → its link + uploaded files."""
    env_url = os.environ.get("SHEET_URL", DEFAULT_SHEET_URL).strip()
    env_tabs = os.environ.get("SHEET_TABS", "").strip()
    old_mode = stored.get("source", "link")
    out = [link_source(stored.get("link_url", env_url), enabled=old_mode == "link",
                       default_card=stored.get("link_card", ""), tabs=stored.get("tabs", env_tabs), sid="community")]
    for u in stored.get("uploads", []):
        meta = {"stored": u["stored"], "filename": u["filename"], "format": u["kind"], "size": u["size"],
                "uploaded_at": u["uploaded_at"]}
        out.append(file_source(meta, enabled=old_mode == "upload", default_card=u.get("card", ""), sid="f_" + u["id"]))
    return out


def _stored():
    with db.session() as con:
        return {k: json.loads(v) for k, v in con.execute("SELECT key, value FROM settings")}


def get():
    stored = _stored()
    return {
        "sources": stored["sources"] if "sources" in stored else _default_sources(stored),
        "cards": stored["cards"] if "cards" in stored else cardmod.defaults(),
        "theme": {**THEME_DEFAULT, **stored.get("theme", {})},
        "sync_enabled": stored.get("sync_enabled", True),
        "sync_time": stored.get("sync_time", _env_time() or "06:00"),
        "_time_custom": "sync_time" in stored,
    }


def save(changes):
    with db.session() as con:
        for k, v in changes.items():
            if k in ("sources", "cards", "sync_enabled", "sync_time", "theme"):
                con.execute("INSERT INTO settings(key, value) VALUES (?, ?) "
                            "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (k, json.dumps(v)))
    return get()


def schedule_cron(cfg=None):
    """Cron string for the scheduled sync, or None when disabled."""
    cfg = cfg or get()
    if not cfg["sync_enabled"]:
        return None
    if not cfg["_time_custom"] and not _env_time():
        return os.environ.get("SYNC_CRON", "0 6 * * *")     # a non-daily cron given via env
    h, m = cfg["sync_time"].split(":")
    return f"{int(m)} {int(h)} * * *"


def find_source(cfg, sid):
    return next((s for s in cfg["sources"] if s["id"] == sid), None)


def find_card(cfg, cid):
    return next((c for c in cfg["cards"] if c["id"] == cid), None)
