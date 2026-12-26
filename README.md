# Cashback Finder

Self-hosted cashback search. Out of the box it reads the community "SBI Cashback Card & PhonePe
Purple/Black" Google Sheet. You can add your own sheets and files for any other credit card. Every
source is re-read daily into a local SQLite database, and you get:

- **Search**: type a merchant (or the name on your statement) and see what cashback was reported on
  each card, side by side.
- **What's new**: verdict changes, new merchants, and new, edited and removed reports since you last looked.
- **Settings**: data sources, column mapping, cards (with images and colours), theme and the daily sync time.

## Deploy

Pick one. Both use the same code; the environment decides where data lives.

| | Docker (self-hosted) | Vercel |
|---|---|---|
| Database | SQLite file in `./data` | Postgres (Neon / Vercel Postgres) |
| Uploads and card images | in the database | in the database |
| Daily sync | built-in scheduler, time set in Settings | Vercel Cron (`vercel.json`), 06:00 IST by default |
| Upload size | 25 MB | 4 MB (Vercel's request limit) |
| Settings password | optional | required |

### Docker

```bash
git clone https://github.com/sankethguru/CashbackFinder.git
cd CashbackFinder
cp .env.example .env          # optional: set SETTINGS_PASSWORD, PORT, PUID/PGID…
docker compose up -d --build
```

Open `http://<host>:8085`. The first sync runs on startup. Data is kept in `./data` (change it with
`DATA_DIR` in `.env`). To upgrade, run `git pull && docker compose up -d --build`; the database upgrades itself.

**Homelab layout** (`/srv_files` with `apps/`, `stacks/`, `appdata/`): clone into
`/srv_files/apps/cashback-finder` and put this in `/srv_files/stacks/cashback-finder/docker-compose.yml`:

```yaml
services:
  cashback-finder:
    build: /srv_files/apps/cashback-finder
    image: cashback-finder:latest
    container_name: cashback-finder
    restart: unless-stopped
    ports: ["8085:8080"]
    environment: { TZ: Asia/Kolkata, PUID: "1000", PGID: "1000" }
    volumes: ["/srv_files/appdata/cashback-finder:/data"]
```

### Vercel

1. **Import the repo:** in Vercel, choose *Add New → Project* and pick the GitHub repo. No build settings are
   needed: `pyproject.toml` points Vercel at the FastAPI app, and `vercel.json` adds the daily cron.
2. **Add a database:** in the project, choose *Storage → Create → Neon (Postgres)* and connect it. This sets `DATABASE_URL`.
3. **Set environment variables** under *Settings → Environment Variables*:
   - `SETTINGS_PASSWORD`: required. Settings stay locked until it's set.
   - `CRON_SECRET`: any long random string. Vercel sends it with the daily cron call.
   - `SITE_PASSWORD`: optional. Asks for a password on every page, search included.
4. **Deploy.** The first visit fetches the community sheet, which takes a few seconds.

On the free (Hobby) plan the cron runs once a day, sometime within the scheduled hour. Change the time in
`vercel.json` (it's UTC: `30 0 * * *` is 06:00 IST). "Sync now" in the app works any time.

**Moving an existing Docker install to Vercel** (cards, images, sources, mappings, theme and history):

```bash
DATABASE_URL="postgresql://…" python -m app.migrate /path/to/data/cashback.db
```

Copy `DATABASE_URL` from Vercel → Storage. Run it once, before the first visit to the new deployment, or
add `--replace`.

**Behind a path-based proxy** (e.g. `https://host/cashback/`): keep the trailing slash; all links are relative.

## Search

- **Per-merchant verdict per card**: the most commonly reported cashback %, a tally (e.g. `5% ×6 · 0% ×1`),
  a "mixed reports" flag when people disagree, and the latest report's date.
- **All individual reports**: statement name, contributor, dates, comments, and extra columns such as MCC.
- **Forgiving search**: matches merchant name, statement descriptor, comments and contributor.
  `airindia` finds "AIRINDIAWEB", and `amazon pay` finds "AMAZON PAY INDIA PRIVA".
- Tap a card in the header to filter to that card. Results can be filtered to "got / didn't get cashback".
  Searches are shareable URLs (`/?q=swiggy`).

## What's new

Each sync is compared with the previous one and these changes are recorded (kept 180 days):

| Change | Meaning |
|---|---|
| Verdict changed | A merchant's most-reported % on a card moved, e.g. Swiggy 5% → 0% |
| New merchant | First report for a merchant on that card |
| New report | A row added to the sheet |
| Edited report | Same merchant/statement/contributor, but the cashback, dates or comment changed |
| Removed | A row deleted from the sheet |

The tab shows a count of changes you haven't seen yet (remembered per browser). Pick "Since you last
looked", "Last sync", "7 days" or "30 days". Click a merchant name to search it.

Tracking is per card. A card that's new, or whose source, link or column mapping changed, starts a fresh baseline
on that sync, so adding or switching sources doesn't show up as hundreds of "new" reports. Cards from sources
you switch off simply disappear (no flood of "removed").

## Settings (`/settings`)

### Data sources

Every source that's switched on is read on each sync and combined. Add as many as you like:

- **Google Sheet link**: a normal share link ("Anyone with the link can view") imports every tab.
  "Publish to web" links and single-tab CSV links (`…output=csv`) work too. *Check link* previews what
  would be imported before you add it.
- **Excel / CSV upload**: drag and drop. *Replace file* swaps in a newer version and keeps your column
  mapping and What's new tracking. Files are stored in the database.

Each source can be switched off, renamed, edited or removed. Upgrading from 0.3 keeps your link and
uploads as sources.

### Columns (mapping)

Columns are matched automatically by name: Merchant, Merchant name on statement, Cashback received,
Contributor, Date, Comments, Last Tried Date, plus common variants like Shop, Descriptor and CB %.
**Columns** on a source shows every tab with sample values and the guess for each column. You can:

- change what any column is used as (Merchant, Statement name, Cashback %, Card, Contributor, Date
  reported, Last tried, Comments, *Show as extra info*, *Ignore*), e.g. set a "Points" column to Ignore so
  it isn't read as a percentage
- pick which row holds the column names (for sheets with title rows above them)
- set the card for the tab's rows, or map a **Card** column so one sheet or CSV can hold several cards
- skip a tab

Saved mappings follow the column names, so reordering columns is fine. If a mapped column disappears,
the sync stops with a message (keeping the existing data) instead of importing wrong numbers. A source
needs at least a Merchant (or Statement name) column and a Cashback column. One that can't be read yet is
added switched off until it's mapped.

### Cards

Each card has a display name, an image, and **other names**: the ways it's written in sheets (tab names,
a CSV's card, Card-column values), matched ignoring case and punctuation. Renaming a card keeps the old name
as an alias, so sheets keep matching. Click a card to upload an image (PNG/JPG/WebP, up to 6 MB).
Landscape images are turned upright and stored in the database. Cards without an
image get a generated card in their own colour. Cards that appear in your data but have no profile are
listed with a **Set up** button.

### Theme

The page follows your cards:

- **Card colours** are taken from each card image when it's uploaded (two colours: the main one and a
  contrasting one; the SBI cards give purple + yellow and purple + navy). Each card tile shows them. Pick
  a different main colour with the colour box, and "use image colours" goes back.
- **Background cards**: *Auto* shows your first two cards that have images, *Choose cards* shows up to three
  you pick, *None* turns them off.
- **Colours**: *Follow the cards* takes the glows and the accent (selected items, links, buttons, title)
  from those cards, or *One fixed colour* uses a colour you pick. Accents are lightened for readability on the dark page,
  and near-black cards fall back to a soft violet tint.
- **Switch to the card you filter by**: when on, tapping a card on the search page fades the background and
  colours to that card. Tap again to go back.

Changes preview live in Settings (including "Preview a card filter"). Press *Save theme* to keep them.

### Schedule and password

Daily sync on/off and time (in `TZ`). Manual "Sync now" is always available. Set `SETTINGS_PASSWORD` in the
compose file to protect the Settings page and its APIs (browser login prompt, any username). Search and
What's new stay open.

## Configuration (environment variables)

Settings saved on the Settings page take priority over these defaults.

| Variable | Default | Meaning |
|---|---|---|
| `DATABASE_URL` / `POSTGRES_URL` | *(none)* | Use Postgres instead of SQLite (set by Vercel's Neon integration) |
| `SITE_PASSWORD` | *(none)* | Password for the whole site (the settings password also works) |
| `CRON_SECRET` | *(none)* | Required for `/api/cron/sync`, which Vercel Cron calls |
| `SHEET_URL` | the community sheet | The starting link source on a fresh install (edit link, sheet id, `.xlsx`/`.csv` URL) |
| `SYNC_CRON` | `0 6 * * *` | Default schedule (5-field cron, in `TZ`) until a time is saved in Settings |
| `TZ` / `APP_TZ` | `Asia/Kolkata` | Time zone for the schedule (Vercel reserves `TZ`; use `APP_TZ` there) |
| `SHEET_TABS` | *(auto)* | Tab filter for that starting source. Auto = every tab with usable columns |
| `SETTINGS_PASSWORD` | *(none)* | Protects the Settings page |
| `ALLOW_SHRINK` | `false` | Safety: a sync from the same source that would drop >50% of rows is refused unless `true` |
| `MANUAL_SYNC_COOLDOWN` | `120` | Seconds between manual syncs |
| `MAX_UPLOAD_MB` | `25` (`4` on Vercel) | Largest file accepted by the upload |
| `PUID` / `PGID` | `1000` | User/group the app runs as and owns the data folder |
| `DB_PATH` | `/data/cashback.db` | SQLite database location |

## How syncing works

A Google Sheet is downloaded as `.xlsx` (one request, all tabs, real cell types). Each tab is read with its
saved column mapping, or by auto-detection. Tabs with nothing recognisable (like an MCC list) are skipped
quietly unless you've mapped them. If any source fails, the whole sync stops and the previous data is kept. Cells with self-changing formulas
like `=TODAY()` are ignored, so they don't look "reported today" on every sync. The database is rebuilt
in one transaction. If a download fails or the data comes back empty or much smaller, the existing
data is kept and the error shows on the page and in Settings → Sync history.

Run a sync by hand: `docker exec cashback-finder python -m app.sync` (Docker), or "Sync now" in the app.

## API

- `GET /api/search?q=agoda&card=SBI%20Cashback&outcome=yes`
- `GET /api/recent?limit=30`
- `GET /api/changes?since=2026-10-01T00:00:00Z&card=…`
- `GET /api/status` · `POST /api/sync` · `GET /health`
- `GET /api/cron/sync`: the daily sync for Vercel Cron (needs `Authorization: Bearer $CRON_SECRET`)
- `GET /card-image/{card_id}`: uploaded card images
- Settings (password-protected when set): `GET /api/settings`, `PUT /api/schedule`,
  `POST /api/sources/inspect-link`, `POST /api/sources/link`, `POST /api/sources/upload` (multipart `file`,
  `name`, `default_card`, `source_id` to replace), `PUT/DELETE /api/sources/{id}`, `GET /api/sources/{id}/inspect`,
  `PUT /api/sources/{id}/tables` (column mapping), `POST /api/cards`, `PUT/DELETE /api/cards/{id}`,
  `POST/DELETE /api/cards/{id}/image`, `POST /api/cards/{id}/image/restore`, `PUT /api/theme`

## Notes

- Local run without Docker: `pip install -r requirements.txt && DB_PATH=./data/cashback.db uvicorn app.main:app --port 8085`
- `tests/make_fixture.py` builds a mock workbook for testing: `SHEET_URL=/path/fx.xlsx DB_PATH=./t.db uvicorn app.main:app`
