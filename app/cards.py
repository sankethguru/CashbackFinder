"""Card profiles: display name, the names a card appears under in sheets, and its image."""
import colorsys
import hashlib
import io
import time
import uuid
from pathlib import Path

from . import db
from .util import compact

CARD_DIR = Path(db.DATA_DIR) / "cards"
MAX_IMAGE_BYTES = 6 * 1024 * 1024
BUILTIN = {
    "sbi-cashback": "static/cards/sbi-cashback.webp",
    "phonepe-black": "static/cards/phonepe-black.webp",
}


def defaults():
    return [
        {"id": "sbi-cashback", "name": "SBI Cashback", "aliases": ["SBI Cashback Card"],
         "image": "builtin:sbi-cashback", "color": "#5b3a97"},
        {"id": "phonepe-black", "name": "SBI Phonepe Black", "aliases": ["SBI PhonePe Black Card", "PhonePe Black"],
         "image": "builtin:phonepe-black", "color": "#2b2346"},
    ]


def color_for(name):
    h = int(hashlib.md5((name or "").encode()).hexdigest()[:6], 16) / 0xFFFFFF
    r, g, b = colorsys.hls_to_rgb(h, 0.32, 0.45)
    return "#%02x%02x%02x" % (int(r * 255), int(g * 255), int(b * 255))


# ---------------------------------------------------------------- colours
_palette_cache = {}


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(rgb)


def _hue_gap(a, b):
    d = abs(a - b)
    return min(d, 1 - d)


def extract_palette(im):
    """Two characteristic colours of a card image: the main (most present, favouring saturated) colour and a
    contrasting second one. Near-black/white areas count for little, so a 'black' card still yields its tint."""
    from PIL import Image
    im = im.convert("RGBA")
    im.thumbnail((80, 80))
    raw = im.tobytes()
    px = [(raw[i], raw[i + 1], raw[i + 2]) for i in range(0, len(raw), 4) if raw[i + 3] > 200]
    if not px:
        return []
    strip = Image.new("RGB", (len(px), 1))
    strip.putdata(px)
    q = strip.quantize(colors=10, method=Image.Quantize.MEDIANCUT)
    pal = q.getpalette()
    cands = []
    for cnt, idx in q.getcolors():
        rgb = pal[idx * 3:idx * 3 + 3]
        h, l, s = colorsys.rgb_to_hls(*(v / 255 for v in rgb))
        weight = 0.15 if (l < 0.08 or l > 0.92) else 0.35 + s
        cands.append((cnt / len(px) * weight, rgb, h, l))
    cands.sort(key=lambda c: -c[0])
    first = cands[0]
    second = next((c for c in cands[1:] if _hue_gap(c[2], first[2]) > 0.08 or abs(c[3] - first[3]) > 0.25),
                  cands[1] if len(cands) > 1 else first)
    return [_hex(first[1]), _hex(second[1])]


def _image_source(p):
    """Something PIL can open: the built-in file, or the uploaded image's bytes."""
    img = p.get("image") or ""
    if img.startswith("builtin:"):
        rel = BUILTIN.get(img.split(":", 1)[1])
        return Path(__file__).parent / rel if rel else None
    data = image_bytes(p)
    return io.BytesIO(data) if data else None


def palette_of(p):
    """Colours from the card's image (cached per image), or [] when it has none."""
    if p.get("palette"):
        return p["palette"]
    key = p.get("image")
    if not key:
        return []
    if key not in _palette_cache:
        path = _image_source(p)
        try:
            from PIL import Image
            with Image.open(path) as im:
                _palette_cache[key] = extract_palette(im)
        except Exception:
            _palette_cache[key] = []
    return _palette_cache[key]


def colours(p):
    """(main colour, palette). A colour picked in Settings wins over the image's colours."""
    pal = palette_of(p)
    if p.get("color_custom") or not pal:
        main = p.get("color") or color_for(p.get("name"))
        return main, [main] + pal[1:2] if pal else [main]
    return pal[0], pal


def new_profile(name, aliases=()):
    return {"id": "c_" + uuid.uuid4().hex[:8], "name": name.strip()[:60],
            "aliases": clean_aliases(aliases, name), "image": None, "color": color_for(name)}


def clean_aliases(aliases, name=""):
    seen, out = {compact(name)}, []
    for a in aliases or []:
        a = (a or "").strip()[:80]
        if a and compact(a) not in seen:
            seen.add(compact(a))
            out.append(a)
    return out[:20]


def resolver(profiles):
    """Function mapping a raw card label (tab name, CSV card, card-column value) to a profile name."""
    table = {}
    for p in profiles:
        for label in [p["name"], *p.get("aliases", [])]:
            table.setdefault(compact(label), p["name"])

    def resolve(raw):
        raw = (raw or "").strip()
        return table.get(compact(raw), raw)
    return resolve


def image_url(p):
    img = p.get("image")
    if not img:
        return None
    if img.startswith("builtin:"):
        return BUILTIN.get(img.split(":", 1)[1])
    if img.startswith("file:"):
        return f"card-image/{p['id']}?v={img.rsplit('@', 1)[-1]}"
    return None


def image_path(p):
    """Where 0.5 and earlier kept an uploaded image on disk."""
    img = p.get("image") or ""
    if img.startswith("file:"):
        return CARD_DIR / img[5:].rsplit("@", 1)[0]
    return None


def image_bytes(p):
    """WebP bytes of an uploaded card image (moved from disk into the database if needed), else None."""
    if not (p.get("image") or "").startswith("file:"):
        return None
    data = db.get_file("card:" + p["id"])
    if data is None:
        path = image_path(p)
        if path and path.exists():
            data = path.read_bytes()
            db.put_file("card:" + p["id"], data, "image/webp")
    return data


def save_image(p, data):
    """Normalise to a portrait .webp (landscape cards are turned upright) and return the image ref."""
    from PIL import Image, ImageOps
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("Image is larger than 6 MB")
    try:
        im = Image.open(io.BytesIO(data))
        im = ImageOps.exif_transpose(im)
        im.load()
    except Exception as exc:
        raise ValueError("That isn't an image Pillow can read (use PNG, JPG or WebP)") from exc
    im = im.convert("RGBA")
    palette = extract_palette(im)
    bbox = im.getchannel("A").getbbox()
    if bbox:
        im = im.crop(bbox)
    if im.width > im.height:
        im = im.rotate(90, expand=True)
    if im.height > 600:
        im = im.resize((round(im.width * 600 / im.height), 600), Image.LANCZOS)
    remove_image(p)
    buf = io.BytesIO()
    im.save(buf, "WEBP", quality=90)
    db.put_file("card:" + p["id"], buf.getvalue(), "image/webp")
    return f"file:{p['id']}.webp@{int(time.time())}", palette


def remove_image(p):
    if (p.get("image") or "").startswith("file:"):
        db.delete_file("card:" + p["id"])
    path = image_path(p)
    if path:
        path.unlink(missing_ok=True)


def public(p, usage=None):
    u = (usage or {}).get(p["name"], {})
    main, pal = colours(p)
    return {**{k: p.get(k) for k in ("id", "name", "aliases")},
            "color": main, "palette": pal, "image_palette": palette_of(p), "color_custom": bool(p.get("color_custom")),
            "image_url": image_url(p), "has_original": p["id"] in BUILTIN and not (p.get("image") or "").startswith("builtin:"),
            "rows": u.get("rows", 0), "merchants": u.get("merchants", 0)}
