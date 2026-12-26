# Changelog

Versioning: `X.0.0` user-defined builds · `0.x.0` major features · `0.0.x` bug fixes and patches.
The current version lives in `VERSION`; bump it together with `pyproject.toml`, the image tag in `docker-compose.yml`, and the git tag.

## 0.6.1 — 2026-12-26
- Fixed: every page returned a 500 error on hosts that set `TZ` to `:UTC` (such as Vercel). An invalid `APP_TZ` or `TZ` is now ignored
  and the app falls back to `Asia/Kolkata`.
- The background scheduler is no longer created on serverless hosts, where it isn't used.
- On Vercel without a database, the app now says how to connect one instead of failing.

## 0.6.0 — 2026-12-26
- **Deploys on Vercel**: Postgres support (`DATABASE_URL` / `POSTGRES_URL`, e.g. Neon), daily sync through
  Vercel Cron (`/api/cron/sync` with `CRON_SECRET`), syncs that run inside the request on serverless hosts,
  4 MB upload limit there, `pyproject.toml` + `vercel.json` included. The first visit to a new deployment syncs by itself.
- Uploaded sheets and card images are stored in the database instead of on disk (moved automatically on upgrade).
- Generic repo layout: `docker-compose.yml` at the root with relative paths and `.env` settings (`.env.example`).
  The `/srv_files` homelab setup is documented in the README.
- `python -m app.migrate` copies an existing SQLite install (cards, images, sources, theme, history) into Postgres.
- New `SITE_PASSWORD` to password-protect the whole site. On Vercel, Settings stay locked until `SETTINGS_PASSWORD` is set.
- Sync lock works across instances (shared database). Syncs cut off for over 15 minutes are marked interrupted.

## 0.5.0 — 2026-10-26
- **Theme follows your cards**: background glows, accent colour (tabs, links, buttons, title) and the faint
  background card art now come from your cards instead of being fixed to the two SBI cards.
- Card colours are taken from each card image (main + contrasting colour, including the built-in SBI images)
  and shown on the card tiles. Pick your own main colour per card, or go back to the image's colours.
- Filtering by a card fades the page to that card's image and colours (can be turned off).
- New **Theme** section in Settings: background cards (auto / choose up to 3 / none), colours (follow the cards /
  one fixed colour), follow-filter switch, live preview including a card-filter preview.
- Fixed: the selected or hovered card jumped out of the fan when there were many cards.

## 0.4.0 — 2026-10-26
- **Any number of data sources** at once: Google Sheet links and uploaded Excel/CSV files, each with its
  own on/off switch, edit, replace-file and remove. Migrates the 0.3 link and uploads automatically.
- **Column mapping** per tab: confirm or override the automatic match (with sample values), pick the
  header row, set the tab's card, map a Card column so one file can hold several cards, skip tabs.
  Mappings follow column names. A missing mapped column stops the sync with a clear message instead of
  importing wrong data.
- **Card profiles**: add any credit card with a name, other names (aliases) and an uploaded image (landscape
  images turned upright). Cards without an image get a generated card. Unknown cards found in data get a
  "Set up" prompt. Renaming keeps the old name as an alias. The SBI images can be restored after removal.
- Main page supports any number of cards: the card fan adapts, plus filter chips when there are more than 3.
  Cards with no report for a merchant are listed on one line.
- What's new tracks changes per card: new cards, changed sources and new mappings start fresh baselines,
  and switched-off sources don't flood "removed".
- New dependency: Pillow (card images).

## 0.3.0 — 2026-10-26
- **What's new** tab: verdict changes, new merchants, and new, edited and removed reports. Ranges are
  "since you last looked", last sync, 7 or 30 days, with an unseen-changes badge and the card filter.
  Each sync is diffed against the previous one. Changes are kept 180 days.
- **Settings page** (`/settings`): choose the data source (a Google Sheet / published / CSV link with a
  "Test link" preview, or uploaded `.xlsx` / per-card `.csv` files with drag & drop), set the daily
  sync time or turn it off, view sync history, download a CSV template.
- Optional `SETTINGS_PASSWORD` protects the Settings page and its APIs.
- Switching data source starts a fresh baseline instead of flooding What's new.
- Fixed: a `=TODAY()` formula in the sheet's Date column made one row look "reported today" every
  day. Self-changing formulas (TODAY, NOW, RAND) are now ignored.
- Database migrates automatically from 0.2.x. New dependency: python-multipart.

## 0.2.0 — 2026-10-25
- New card-themed design: the SBI Cashback and PhonePe Black cards are the card filter (tap one to
  show only its reports, tap again for both), mini card icons on every result.
- Dark glass look: blurred panels over faint, blurred card artwork in the background.
- Fixed: search icon hidden behind the input.

## 0.1.1 — 2026-10-25
- Packaging matches the homelab layout: `apps/cashback-finder` (source), `stacks/cashback-finder`
  (compose), `appdata/cashback-finder` (database bind mount) instead of a Docker named volume; paths default to `/srv_files` on dev-apps.
- `PUID`/`PGID` settings: the container owns the appdata folder as your user, then drops root.

## 0.1.0 — 2026-10-25
- First release: daily sync of the community Google Sheet into SQLite, merchant search UI,
  per-card verdicts (SBI Cashback / SBI PhonePe Black), report details, manual sync, Docker packaging.
- Tested against the real workbook: 996 reports (752 SBI Cashback, 244 PhonePe Black).
- Handles multi-date cells, mixed date formats and banner/note rows in the sheet.
