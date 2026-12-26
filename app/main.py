import logging
import os
import re
import secrets
import threading
import time
from contextlib import asynccontextmanager
from pathlib import Path
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
import datetime as dt

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import cards as cardmod, changes, db, search, settings, sources, sync
from .util import compact

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"),
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")

DEFAULT_TZ = "Asia/Kolkata"


def _pick_tz():
    """First usable zone of APP_TZ, TZ. Serverless hosts set TZ to ":UTC", which isn't a zone name."""
    for var in ("APP_TZ", "TZ"):
        name = os.environ.get(var, "").strip()
        if not name:
            continue
        try:
            ZoneInfo(name)
            return name
        except Exception:       # unknown zone, bad path, unreadable data: never stop the app from loading
            log.warning("Ignoring %s=%r: not a valid time zone", var, name)
    return DEFAULT_TZ


TZ = _pick_tz()
MANUAL_COOLDOWN = int(os.environ.get("MANUAL_SYNC_COOLDOWN", "120"))
SETTINGS_PASSWORD = os.environ.get("SETTINGS_PASSWORD", "")
SITE_PASSWORD = os.environ.get("SITE_PASSWORD", "")
CRON_SECRET = os.environ.get("CRON_SECRET", "")
# Serverless (Vercel): no background threads or scheduler. Syncs run inside the request that asks for
# them, and the daily sync comes from Vercel Cron calling /api/cron/sync.
ON_VERCEL = os.environ.get("VERCEL") == "1"
SERVERLESS = ON_VERCEL or os.environ.get("SERVERLESS", "").lower() in ("1", "true", "yes")
VERCEL_CRON = os.environ.get("VERCEL_CRON", "30 0 * * *")    # keep in step with vercel.json (UTC)
STATIC = Path(__file__).parent / "static"
_vf = Path(__file__).parent.parent / "VERSION"
VERSION = _vf.read_text().strip() if _vf.exists() else "dev"

scheduler = None if SERVERLESS else BackgroundScheduler(timezone=TZ)
# Vercel's disk is read-only, so the SQLite fallback can't work there
NO_DATABASE = ON_VERCEL and not db.IS_PG
_last_manual = 0.0
_cfg_lock = threading.Lock()          # serialise settings edits


def _bg_sync(trigger, force=False):
    if SERVERLESS:
        return sync.run_sync(trigger=trigger, force=force)      # a frozen function can't finish a thread
    threading.Thread(target=sync.run_sync, kwargs={"trigger": trigger, "force": force}, daemon=True).start()


def next_sync_time():
    if SERVERLESS:
        if not settings.get()["sync_enabled"]:
            return None
        t = CronTrigger.from_crontab(VERCEL_CRON, timezone="UTC").get_next_fire_time(None, dt.datetime.now(dt.timezone.utc))
        return t.isoformat() if t else None
    job = scheduler.get_job("daily")
    return job.next_run_time.isoformat() if job and job.next_run_time else None


def apply_schedule():
    if SERVERLESS:
        return
    cron = settings.schedule_cron()
    if scheduler.get_job("daily"):
        scheduler.remove_job("daily")
    if cron:
        scheduler.add_job(sync.run_sync, CronTrigger.from_crontab(cron, timezone=TZ), id="daily",
                          kwargs={"trigger": "schedule"}, max_instances=1, coalesce=True,
                          misfire_grace_time=6 * 3600)
    log.info("Scheduled sync: %s", cron or "off")


@asynccontextmanager
async def lifespan(app):
    if not SERVERLESS:
        db.init()
        sync.mark_interrupted(only_stale=False)
        scheduler.start()
        apply_schedule()
        if sync.needs_initial_sync():
            _bg_sync("startup")
    yield
    if not SERVERLESS:
        scheduler.shutdown(wait=False)


app = FastAPI(title="Cashback Finder", version=VERSION, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")

REALM = 'Basic realm="Cashback Finder"'
_basic = HTTPBasic(auto_error=False, realm="Cashback Finder")


def _pw_ok(given, *expected):
    return any(e and secrets.compare_digest(given.encode(), e.encode()) for e in expected)


def _basic_password(request):
    import base64
    h = request.headers.get("authorization", "")
    if not h.lower().startswith("basic "):
        return None
    try:
        return base64.b64decode(h[6:]).decode("utf-8", "replace").split(":", 1)[1]
    except Exception:
        return None


@app.middleware("http")
async def site_password(request: Request, call_next):
    """SITE_PASSWORD protects every page and API (the settings password also unlocks it)."""
    path = request.url.path
    if SITE_PASSWORD and path not in ("/health", "/api/cron/sync"):
        given = _basic_password(request)
        if given is None or not _pw_ok(given, SITE_PASSWORD, SETTINGS_PASSWORD):
            return JSONResponse({"detail": "Password required"}, status_code=401, headers={"WWW-Authenticate": REALM})
    if NO_DATABASE and path != "/health" and not path.startswith("/static/"):
        if path in ("/", "/settings"):
            return Response(NO_DB_PAGE, media_type="text/html", status_code=503)
        return JSONResponse({"detail": NO_DB_MESSAGE}, status_code=503)
    return await call_next(request)


def require_admin(creds: HTTPBasicCredentials | None = Depends(_basic)):
    if not SETTINGS_PASSWORD:
        if SERVERLESS:
            raise HTTPException(403, "Settings are locked on a public deployment until SETTINGS_PASSWORD is set "
                                     "(Vercel → Project → Settings → Environment Variables), then redeploy.")
        return
    if creds and _pw_ok(creds.password, SETTINGS_PASSWORD):
        return
    raise HTTPException(401, "Settings password required", headers={"WWW-Authenticate": REALM})


def _usage():
    return {c["card"]: c for c in search.status()["cards"]}


def _card_view(name, profiles_by_name, usage):
    p = profiles_by_name.get(name)
    u = usage.get(name, {})
    return {"card": name, "rows": u.get("rows", 0), "merchants": u.get("merchants", 0),
            "id": p["id"] if p else None, "image": cardmod.image_url(p) if p else None,
            "color": cardmod.colours(p)[0] if p else cardmod.color_for(name),
            "palette": cardmod.colours(p)[1] if p else [cardmod.color_for(name)], "configured": bool(p)}


# ---------------------------------------------------------------- public
@app.get("/api/search")
def api_search(q: str = Query("", max_length=100), card: str | None = None,
               outcome: str | None = None, limit: int = Query(40, ge=1, le=200)):
    return search.search(q, card or None, outcome or None, limit)


@app.get("/api/recent")
def api_recent(card: str | None = None, limit: int = Query(30, ge=1, le=200)):
    return search.recent(limit, card or None)


@app.get("/api/changes")
def api_changes(since: str = Query(..., max_length=40), card: str | None = None):
    if not re.fullmatch(r"[0-9T:+\-. Z]+", since):
        raise HTTPException(400, "since must be an ISO timestamp")
    return changes.since(since.replace("Z", "+00:00"), card or None)


@app.get("/api/status")
def api_status():
    s = search.status()
    cfg = settings.get()
    by_name = {p["name"]: p for p in cfg["cards"]}
    usage = {c["card"]: c for c in s["cards"]}
    order = {p["name"]: i for i, p in enumerate(cfg["cards"])}
    s["cards"] = sorted((_card_view(n, by_name, usage) for n in usage), key=lambda c: (order.get(c["card"], 999), c["card"]))
    s["all_cards"] = [_card_view(p["name"], by_name, usage) for p in cfg["cards"]]
    s["next_sync"] = next_sync_time()
    s["syncing"] = sync.is_running()
    s["version"] = VERSION
    s["theme"] = cfg["theme"]
    return s


@app.get("/card-image/{cid}")
def card_image(cid: str):
    p = settings.find_card(settings.get(), cid)
    data = cardmod.image_bytes(p) if p else None
    if not data:
        raise HTTPException(404)
    return Response(data, media_type="image/webp", headers={"Cache-Control": "public, max-age=31536000"})


@app.get("/api/cron/sync")
def cron_sync(authorization: str = Header("")):
    """Daily sync for hosts without a scheduler (Vercel Cron sends 'Authorization: Bearer $CRON_SECRET')."""
    if not CRON_SECRET:
        raise HTTPException(503, "Set CRON_SECRET to enable scheduled syncs")
    if not secrets.compare_digest(authorization.encode(), f"Bearer {CRON_SECRET}".encode()):
        raise HTTPException(401, "Bad cron secret")
    if not settings.get()["sync_enabled"]:
        return {"status": "skipped", "message": "Automatic sync is turned off in Settings"}
    return sync.run_sync(trigger="schedule")


@app.post("/api/sync")
def api_sync():
    global _last_manual
    if sync.is_running():
        return {"status": "busy"}
    wait = MANUAL_COOLDOWN - (time.time() - _last_manual)
    if wait > 0:
        raise HTTPException(429, f"Please wait {int(wait)}s before syncing again")
    _last_manual = time.time()
    _bg_sync("manual")
    return {"status": "started"}


@app.get("/health")
def health():
    return {"ok": True, "version": VERSION}


# ---------------------------------------------------------------- settings: overview
def _public_source(s, rows_by_source):
    out = {k: s.get(k) for k in ("id", "kind", "name", "enabled", "url", "default_card", "tabs")}
    out["file"] = s.get("file")
    out["rows"] = rows_by_source.get(s["id"], 0)
    out["mapped_tables"] = sorted(t or "(file)" for t, c in (s.get("tables") or {}).items()
                                  if c.get("columns") or c.get("header_row") or c.get("card") or c.get("skip"))
    out["is_default_link"] = s.get("kind") == "link" and s.get("url") == settings.DEFAULT_SHEET_URL
    return out


def _overview():
    cfg = settings.get()
    with db.session() as con:
        history = [dict(r) for r in con.execute(
            "SELECT id, trigger, started_at, finished_at, status, message, rows, changes, baseline "
            "FROM sync_log ORDER BY id DESC LIMIT 15")]
        rows_by_source = dict(con.execute("SELECT source_id, COUNT(*) FROM entries GROUP BY source_id").fetchall())
    usage = _usage()
    names = {p["name"] for p in cfg["cards"]}
    return {
        "sources": [_public_source(s, rows_by_source) for s in cfg["sources"]],
        "cards": [cardmod.public(p, usage) for p in cfg["cards"]],
        "unknown_cards": sorted(c for c in usage if c not in names),
        "sync_enabled": cfg["sync_enabled"], "sync_time": cfg["sync_time"],
        "cron": VERCEL_CRON if SERVERLESS else settings.schedule_cron(cfg), "timezone": "UTC" if SERVERLESS else TZ,
        "next_sync": next_sync_time(), "serverless": SERVERLESS, "storage": db.backend(),
        "max_upload_mb": sources.MAX_BYTES // (1024 * 1024),
        "syncing": sync.is_running(), "password_protected": bool(SETTINGS_PASSWORD),
        "history": history, "version": VERSION, "default_link": settings.DEFAULT_SHEET_URL,
        "theme": cfg["theme"],
    }


@app.get("/api/settings", dependencies=[Depends(require_admin)])
def get_settings():
    return _overview()


class ScheduleIn(BaseModel):
    sync_enabled: bool
    sync_time: str


@app.put("/api/schedule", dependencies=[Depends(require_admin)])
def put_schedule(body: ScheduleIn):
    if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", body.sync_time):
        raise HTTPException(400, "Sync time must be HH:MM (24-hour)")
    settings.save({"sync_enabled": body.sync_enabled, "sync_time": body.sync_time})
    apply_schedule()
    return _overview()


# ---------------------------------------------------------------- settings: sources
def _inspect_or_400(src, cfg, data=None, fmt=None):
    try:
        return sync.inspect_source(src, cfg, data, fmt)
    except sources.SourceError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(400, f"Couldn't read it: {exc}")


def _save_sources(cfg, resync=True):
    settings.save({"sources": cfg["sources"]})
    if resync:
        _bg_sync("settings", force=True)


class LinkIn(BaseModel):
    url: str
    name: str = ""
    default_card: str = ""


@app.post("/api/sources/inspect-link", dependencies=[Depends(require_admin)])
def inspect_link(body: LinkIn):
    cfg = settings.get()
    src = settings.link_source(body.url, default_card=body.default_card.strip(), sid="preview")
    return _inspect_or_400(src, cfg)


@app.post("/api/sources/link", dependencies=[Depends(require_admin)])
def add_link(body: LinkIn):
    if not body.url.strip():
        raise HTTPException(400, "Paste a link first")
    with _cfg_lock:
        cfg = settings.get()
        src = settings.link_source(body.url, name=body.name.strip()[:80] or None, default_card=body.default_card.strip()[:80])
        ins = _inspect_or_400(src, cfg)
        src["enabled"] = ins["rows"] > 0
        cfg["sources"].append(src)
        _save_sources(cfg, resync=src["enabled"])
    return {**_overview(), "source_id": src["id"], "inspect": ins}


@app.post("/api/sources/upload", dependencies=[Depends(require_admin)])
async def upload_source(file: UploadFile = File(...), name: str = Form(""), default_card: str = Form(""),
                        source_id: str = Form("")):
    data = await file.read(sources.MAX_BYTES + 1)
    if len(data) > sources.MAX_BYTES:
        raise HTTPException(413, f"File is larger than {sources.MAX_BYTES // (1024 * 1024)} MB")
    if not data:
        raise HTTPException(400, "The file is empty")
    try:
        fmt = sources.detect(data, file.filename or "")
    except sources.SourceError as exc:
        raise HTTPException(400, str(exc))
    with _cfg_lock:
        cfg = settings.get()
        existing = settings.find_source(cfg, source_id) if source_id else None
        if source_id and not existing:
            raise HTTPException(404, "Source not found")
        meta_preview = {"stored": "", "filename": file.filename or f"upload.{fmt}", "format": fmt, "size": len(data)}
        if existing:
            src = {**existing, "file": meta_preview}
            if default_card:
                src["default_card"] = default_card.strip()[:80]
        else:
            src = settings.file_source(meta_preview, name=name.strip()[:80] or None,
                                       default_card=default_card.strip()[:80])
        ins = _inspect_or_400(src, cfg, data, fmt)
        meta = sources.store_file(data, file.filename, fmt)
        if existing:
            sources.delete_file(existing.get("file"))
            existing.update({"file": meta, "default_card": src["default_card"]})
            if ins["rows"] == 0:
                existing["enabled"] = False
            enabled = existing["enabled"]
            sid = existing["id"]
        else:
            src["file"] = meta
            src["enabled"] = ins["rows"] > 0
            cfg["sources"].append(src)
            enabled = src["enabled"]
            sid = src["id"]
        _save_sources(cfg, resync=enabled or bool(existing))
    return {**_overview(), "source_id": sid, "inspect": ins}


class SourceIn(BaseModel):
    name: str | None = None
    url: str | None = None
    enabled: bool | None = None
    default_card: str | None = None
    tabs: str | None = None


@app.put("/api/sources/{sid}", dependencies=[Depends(require_admin)])
def update_source(sid: str, body: SourceIn):
    with _cfg_lock:
        cfg = settings.get()
        src = settings.find_source(cfg, sid)
        if not src:
            raise HTTPException(404, "Source not found")
        before = dict(src)
        upd = {k: v for k, v in body.model_dump().items() if v is not None}
        if "url" in upd:
            if src["kind"] != "link":
                raise HTTPException(400, "Only link sources have a URL")
            if not upd["url"].strip():
                raise HTTPException(400, "The link can't be empty")
            upd["url"] = upd["url"].strip()
        for k in ("name", "default_card", "tabs"):
            if k in upd:
                upd[k] = upd[k].strip()[:100]
        if "name" in upd and not upd["name"]:
            upd.pop("name")
        src.update(upd)
        if src.get("enabled") and (not before.get("enabled") or any(before.get(k) != src.get(k) for k in ("url", "default_card", "tabs"))):
            ins = _inspect_or_400(src, cfg)
            if not ins["rows"]:
                bad = next((t["error"] for t in ins["tables"] if t["error"]), "no merchant rows found")
                raise HTTPException(400, f"Can't turn this source on yet: {bad}")
        changed = any(before.get(k) != src.get(k) for k in ("url", "enabled", "default_card", "tabs"))
        _save_sources(cfg, resync=changed)
    return _overview()


@app.delete("/api/sources/{sid}", dependencies=[Depends(require_admin)])
def delete_source(sid: str):
    with _cfg_lock:
        cfg = settings.get()
        src = settings.find_source(cfg, sid)
        if not src:
            raise HTTPException(404, "Source not found")
        cfg["sources"] = [s for s in cfg["sources"] if s["id"] != sid]
        if src["kind"] == "file":
            sources.delete_file(src.get("file"))
        _save_sources(cfg, resync=bool(src.get("enabled")))
    return _overview()


@app.get("/api/sources/{sid}/inspect", dependencies=[Depends(require_admin)])
def inspect_source(sid: str):
    cfg = settings.get()
    src = settings.find_source(cfg, sid)
    if not src:
        raise HTTPException(404, "Source not found")
    return {"source": _public_source(src, {}), **_inspect_or_400(src, cfg)}


class ColumnIn(BaseModel):
    index: int
    header: str = ""
    field: str


class TableIn(BaseModel):
    table: str = ""
    card: str = ""
    header_row: int | None = None
    columns: list[ColumnIn] | None = None
    skip: bool = False
    reset: bool = False


@app.put("/api/sources/{sid}/tables", dependencies=[Depends(require_admin)])
def save_table(sid: str, body: TableIn):
    with _cfg_lock:
        cfg = settings.get()
        src = settings.find_source(cfg, sid)
        if not src:
            raise HTTPException(404, "Source not found")
        tables = dict(src.get("tables") or {})
        if body.reset:
            tables.pop(body.table, None)
        else:
            tcfg = {"card": body.card.strip()[:80], "skip": body.skip,
                    "header_row": body.header_row if body.header_row and body.header_row > 0 else None,
                    "columns": None}
            if body.columns:
                bad = [c.field for c in body.columns if c.field not in sync.FIELDS]
                if bad:
                    raise HTTPException(400, f"Unknown field: {bad[0]}")
                key = [c.field for c in body.columns if c.field not in ("extra", "ignore")]
                dupes = {f for f in key if key.count(f) > 1}
                if dupes:
                    raise HTTPException(400, f"Each field can be used once: {', '.join(sorted(dupes))} is picked twice")
                if not body.skip and ("cashback" not in key or not {"merchant", "statement_name"} & set(key)):
                    raise HTTPException(400, "Map at least a Merchant (or Statement name) column and a Cashback column")
                tcfg["columns"] = [{"index": c.index, "header": c.header[:120], "field": c.field} for c in body.columns]
            tables[body.table] = tcfg
        trial = {**src, "tables": tables}
        ins = _inspect_or_400(trial, cfg)
        t = next((x for x in ins["tables"] if x["table"] == body.table), None)
        if t and t["error"] and not body.skip and not body.reset:
            raise HTTPException(400, t["error"])
        src["tables"] = tables
        _save_sources(cfg, resync=bool(src.get("enabled")))
    return {**_overview(), "inspect": ins}


# ---------------------------------------------------------------- settings: cards
class CardIn(BaseModel):
    name: str | None = None
    aliases: list[str] | None = None
    color: str | None = None
    color_reset: bool = False


def _check_name(cfg, name, own_id=None):
    name = (name or "").strip()
    if not name:
        raise HTTPException(400, "Give the card a name")
    for p in cfg["cards"]:
        if p["id"] != own_id and compact(p["name"]) == compact(name):
            raise HTTPException(400, f"There's already a card called {p['name']}")
    return name[:60]


@app.post("/api/cards", dependencies=[Depends(require_admin)])
def add_card(body: CardIn):
    with _cfg_lock:
        cfg = settings.get()
        name = _check_name(cfg, body.name)
        p = cardmod.new_profile(name, body.aliases or [])
        cfg["cards"].append(p)
        settings.save({"cards": cfg["cards"]})
        resync = name in _usage() or any(a in _usage() for a in p["aliases"])
    if resync:
        _bg_sync("settings", force=True)
    return {**_overview(), "card_id": p["id"]}


@app.put("/api/cards/{cid}", dependencies=[Depends(require_admin)])
def update_card(cid: str, body: CardIn):
    with _cfg_lock:
        cfg = settings.get()
        p = settings.find_card(cfg, cid)
        if not p:
            raise HTTPException(404, "Card not found")
        before = (p["name"], list(p["aliases"]))
        old_name = p["name"]
        if body.name is not None:
            p["name"] = _check_name(cfg, body.name, cid)
        if body.aliases is not None:
            p["aliases"] = body.aliases
        if p["name"] != old_name:
            p["aliases"] = [old_name, *p["aliases"]]      # sheets still use the old name: keep it matching
        p["aliases"] = cardmod.clean_aliases(p["aliases"], p["name"])
        if body.color_reset:
            p["color_custom"] = False
        elif body.color and re.fullmatch(r"#[0-9a-fA-F]{6}", body.color) and body.color.lower() != cardmod.colours(p)[0]:
            p["color"], p["color_custom"] = body.color.lower(), True
        settings.save({"cards": cfg["cards"]})
        changed = before != (p["name"], p["aliases"])
    if changed:
        _bg_sync("settings", force=True)
    return _overview()


@app.delete("/api/cards/{cid}", dependencies=[Depends(require_admin)])
def delete_card(cid: str):
    with _cfg_lock:
        cfg = settings.get()
        p = settings.find_card(cfg, cid)
        if not p:
            raise HTTPException(404, "Card not found")
        cardmod.remove_image(p)
        cfg["cards"] = [c for c in cfg["cards"] if c["id"] != cid]
        settings.save({"cards": cfg["cards"]})
    _bg_sync("settings", force=True)
    return _overview()


@app.post("/api/cards/{cid}/image", dependencies=[Depends(require_admin)])
async def card_image_upload(cid: str, file: UploadFile = File(...)):
    data = await file.read(cardmod.MAX_IMAGE_BYTES + 1)
    with _cfg_lock:
        cfg = settings.get()
        p = settings.find_card(cfg, cid)
        if not p:
            raise HTTPException(404, "Card not found")
        try:
            p["image"], p["palette"] = cardmod.save_image(p, data)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        settings.save({"cards": cfg["cards"]})
    return _overview()


@app.delete("/api/cards/{cid}/image", dependencies=[Depends(require_admin)])
def card_image_delete(cid: str):
    with _cfg_lock:
        cfg = settings.get()
        p = settings.find_card(cfg, cid)
        if not p:
            raise HTTPException(404, "Card not found")
        cardmod.remove_image(p)
        p["image"] = None
        p.pop("palette", None)
        settings.save({"cards": cfg["cards"]})
    return _overview()


@app.post("/api/cards/{cid}/image/restore", dependencies=[Depends(require_admin)])
def card_image_restore(cid: str):
    with _cfg_lock:
        cfg = settings.get()
        p = settings.find_card(cfg, cid)
        if not p or cid not in cardmod.BUILTIN:
            raise HTTPException(404, "This card has no original image")
        cardmod.remove_image(p)
        p.pop("palette", None)
        p["image"] = f"builtin:{cid}"
        settings.save({"cards": cfg["cards"]})
    return _overview()


# ---------------------------------------------------------------- settings: theme
class ThemeIn(BaseModel):
    art: str = "auto"
    art_cards: list[str] = []
    color_mode: str = "cards"
    fixed_color: str = "#8b5cf6"
    follow_filter: bool = True


@app.put("/api/theme", dependencies=[Depends(require_admin)])
def put_theme(body: ThemeIn):
    if body.art not in ("auto", "chosen", "none") or body.color_mode not in ("cards", "fixed"):
        raise HTTPException(400, "Unknown theme option")
    if not re.fullmatch(r"#[0-9a-fA-F]{6}", body.fixed_color):
        raise HTTPException(400, "Pick a colour like #8b5cf6")
    cfg = settings.get()
    ids = {c["id"] for c in cfg["cards"]}
    theme = {**body.model_dump(), "art_cards": [i for i in body.art_cards if i in ids][:3],
             "fixed_color": body.fixed_color.lower()}
    if theme["art"] == "chosen" and not theme["art_cards"]:
        raise HTTPException(400, "Choose at least one card for the background, or pick Auto / None")
    settings.save({"theme": theme})
    return _overview()


# ---------------------------------------------------------------- pages
@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


NO_DB_MESSAGE = ("No database connected. In Vercel, connect Neon (Postgres) under Storage so DATABASE_URL is set, "
                 "then redeploy.")
NO_DB_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Connect a database · Cashback Finder</title>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0f0d17;color:#eeecf5;font:15px/1.5 system-ui,sans-serif">
<div style="max-width:480px;padding:28px;border:1px solid rgba(255,255,255,.12);border-radius:16px;background:rgba(255,255,255,.04)">
<h2 style="margin-top:0">Connect a database</h2>
<p>The app is running, but it has no Postgres database to keep its data in.</p>
<ol><li>In Vercel, open the project → <b>Storage → Create → Neon (Postgres)</b> and connect it to this project.</li>
<li>Check that <code>DATABASE_URL</code> now appears under <b>Settings → Environment Variables</b>. It should start with <code>postgres://</code> or <code>postgresql://</code>.</li>
<li>Redeploy, then open this page again.</li></ol></div></body>"""

LOCKED_PAGE = """<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Settings locked · Cashback Finder</title>
<body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#0f0d17;color:#eeecf5;font:15px/1.5 system-ui,sans-serif">
<div style="max-width:480px;padding:28px;border:1px solid rgba(255,255,255,.12);border-radius:16px;background:rgba(255,255,255,.04)">
<h2 style="margin-top:0">Settings are locked</h2>
<p>This deployment is on the public internet, so Settings stay locked until a password is set.</p>
<ol><li>In Vercel, open the project → <b>Settings → Environment Variables</b>.</li>
<li>Add <code>SETTINGS_PASSWORD</code> with a password of your choice.</li>
<li>Redeploy, then open this page again and sign in with any username and that password.</li></ol>
<p><a href="./" style="color:#a684ff">← Back to search</a></p></div></body>"""


@app.get("/settings")
def settings_page(creds: HTTPBasicCredentials | None = Depends(_basic)):
    if SERVERLESS and not SETTINGS_PASSWORD:
        return Response(LOCKED_PAGE, media_type="text/html", status_code=403)
    require_admin(creds)
    return FileResponse(STATIC / "settings.html")
