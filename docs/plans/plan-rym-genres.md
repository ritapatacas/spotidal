# Plan: Rate Your Music genres

Collect the genre of each track from Rate Your Music (RYM), knowing in advance that
RYM answers automation with constant "I'm not a robot" tests.

> Status: phases 0–4 and 6 are implemented; the review queue and the `final_genre`
> mapping (phase 5) are deferred. See `docs/agents/status.md`.

## The central problem

- RYM **has no public API** and its ToS prohibit scraping.
- The anti-bot defense is aggressive and layered: Cloudflare (`cf_clearance` cookie)
  plus its own verification interstitial ("are you a robot"). Plain HTTP clients
  (`requests`/`httpx`) and unofficial libraries (`rymscraper` and the like) are blocked
  almost immediately. It is not worth trying that route.
- Consequence: unlike the Discogs harvest, this harvest **will never be unattended**.
  It is semi-assisted: it runs in a real, visible browser and relies on the user being
  nearby to solve the challenges when they appear.
- All the architecture below exists to minimize the number of requests — the only
  metric that matters against CAPTCHAs — and to guarantee that nothing already
  collected is lost or repeated.

## Design decisions

1. **Real, visible browser with a persistent profile.** Playwright with
   `channel="chrome"` and `headless=False`, user-data-dir in
   `~/.config/spotidal/rym-profile/`. Cookies (Cloudflare, RYM session) survive between
   runs: each run reuses the "reputation" of the previous one, and the first run lets
   the user log in to RYM by hand (optional, but a session with history looks more
   human).
2. **Resolve releases, not tracks.** On RYM the genre is assigned to the release
   (album/single/EP), not to the track. Deduplicate by `(artist, album)` before any
   request: a 12-track album costs 1 page, not 12. This typically cuts the number of
   requests 5–10×, and is what makes the approach viable. Singles without an album fall
   back to searching by track title, as `_search_queries` already does in the Discogs
   filler.
3. **Eternal cache.** Results (hits *and* misses) are stored forever in JSON, following
   the precedent of `discogs_cache.json` in `genre.py`. Never repeat a request that was
   already made; checkpoint every N calls.
4. **Human pacing.** Random delay of 10–25 s between pages, a long pause (60–120 s)
   every ~20 pages, zero concurrency. Session budget (`--max-pages`, default ~80) and
   automatic abort after 3 challenges in a run — at that point the site is in a bad
   mood and insisting only burns the IP's reputation.
5. **CAPTCHA = pause for a human, never bypass.** On detecting the interstitial:
   `Text.warning(...)` + notification sound (`view/sound.py`), polling every ~5 s until
   the user solves it in the visible window, timeout of ~10 min, and if it expires:
   checkpoint and clean exit with its own exit code. No attempt to solve the challenge
   programmatically.
6. **Mirror the Discogs harvest architecture.** New module `spotidal/model/rym.py` with
   `RymClient` + `RymTaxonomyFiller`, analogous to
   `DiscogsClient`/`DiscogsTaxonomyFiller`. Same conventions: write only to its own
   tables (never `tracks.genre`, never file tags), progress kept in the database so
   interrupting is safe, exit codes 0/2/3.

## Phases

### Phase 0 — manual spike (no production code)

Open Chrome through persistent Playwright and navigate by hand to 3–5 releases known
from the library:

- confirm the current markup of the release page: primary genres, secondary genres,
  descriptors (historically `span.release_pri_genres` / `span.release_sec_genres` —
  **verify, it changes**);
- confirm the markup of the release search (`/search?searchterm=...&searchtype=l`);
- observe the "robot" interstitial in practice: URL, text, and whether the page returns
  to normal by itself once solved (this defines the detection and the polling).

Outcome: confirmed selectors and documented challenge behavior. Without this the parser
is not written.

### Phase 1 — schema (additive migration in `library.py`)

Same style as the existing migrations (`CREATE TABLE IF NOT EXISTS` + versions in
`schema_migrations`):

- `rym_release(rym_release_id PK, track_id FK, rym_path TEXT, title, artist,
  year, confidence, match_method, is_selected, review_status, selection_method,
  created_at, updated_at)` — mirrors `discogs_release`; `rym_path`
  (e.g. `/release/album/artist/title/`) is the stable identity.
- `rym_release_genre(rym_release_id FK, name TEXT, kind TEXT CHECK(kind IN
  ('primary','secondary','descriptor')))` — vocabulary **separate** from the Discogs
  `genre`/`style` tables: they are different taxonomies and mixing them pollutes the
  existing bucketing.
- `harvest_log`: today the PK is only `track_id`; unchanged, the RYM harvest would
  inherit Discogs' `unmatched` rows and skip tracks for no reason. Add a column
  `source TEXT NOT NULL DEFAULT 'discogs'` and recreate the table with PK
  `(track_id, source)`, preserving existing rows.

### Phase 2 — `RymClient` (`spotidal/model/rym.py`)

- Wrapper over the Playwright sync API; lazy start; persistent context.
- `search_release(artist, album)` → list of candidates (rym_path, title, artist, year).
- `release_detail(rym_path)` → `{title, artist, year, primary_genres,
  secondary_genres, descriptors}`.
- `_goto(url)`: pacing (see "Design decisions" above), challenge detection, waiting for
  the human, per-session challenge count.
- JSON cache with hits and misses, periodic flush, analogous to Discogs'.
- `SiteBlocked` / `BudgetExhausted` exceptions, analogous to `ApiUnavailable` /
  `BudgetExhausted` in `genre.py`, so the loop can stop with a checkpoint instead of
  hammering the site.

### Phase 3 — `RymTaxonomyFiller` (harvest loop)

- `selection_tracks()` / `all_tracks()` copied from the Discogs filler (the user's
  selection first, the rest of the library afterwards).
- Deduplication by release: `(normalized first artist, normalized album)` via
  `_normalize_match_text`; a resolved release fans out to all tracks of that pair in
  the library.
- `resolve()`: search → accept a candidate whose normalized title/artist are equal (or a
  token subset) and year ±5, in the spirit of the `_weak_release` checks.
- `store()`: writes **only** `rym_release` + `rym_release_genre`. Never `tracks.genre`,
  never tags — the same discipline as the Discogs harvest.
- Bookkeeping in `harvest_log` with `source='rym'`: `MAX_UNMATCHED_ATTEMPTS`,
  `--retry-unmatched`, site failures do not increment attempts.

### Phase 4 — CLI + menu

- `spotidal harvest rym [selection|all|<playlist>] [--retry-unmatched]
  [--max-pages N]`. `harvest` without a source stays Discogs — existing cron/launchd
  jobs do not break.
- Exit codes consistent with the current harvest: `0` finished, `2` site blocked or
  challenge unresolved, `3` page budget exhausted.
- Entry in the Utils menu (`GENRES_OPT` group) that launches the same path, with an
  explicit warning: "keep the browser window visible; you may have to solve a
  challenge".
- Settings in `DEFAULTS` (`settings.py`): `rymMinDelay`, `rymMaxDelay`, `rymMaxPages`.

### Phase 5 — review and integration with the final genres

- Review queue analogous to `review_playlist` in `discogs.py`: matches with confidence
  < 0.9 or weak releases enter it; the user approves, swaps for another candidate,
  searches by hand, or classifies manually.
- **Deliberately deferred decision:** how the RYM vocabulary feeds
  `final_genre`/`track_genre_style` (probably a `bucket_for()`-style mapping). Only after
  seeing the real distribution of RYM genres in the library does it make sense to design
  that map.

### Phase 6 — dependencies and docs

- `pyproject.toml`: add `playwright`; install the browser with
  `poetry run playwright install chrome`.
- `AGENTS.md`: new item under "Hard requirements not declared in pyproject.toml" (real
  browser + persistent profile).
- `docs/agents/`: `architecture.md` (new module + external boundary), `workflows.md`
  (semi-assisted RYM harvest), `data-model.md` (new tables + `source` column on
  `harvest_log`), `status.md` (record of the addition).

## Verification

`poetry run python -m compileall -q spotidal` for syntax, and a real run of
`spotidal harvest rym selection --max-pages 10` against the actual library as the
acceptance test — with the browser window in front of you and at least one challenge
solved by hand to validate the pause/resume cycle.

## Accepted risks

- It depends on markup and protection that RYM can change at any time; phase 0
  mitigates but does not eliminate this. If RYM hardens to the point of making it
  unviable, what is already in `rym_release`/`rym_release_genre` and in the cache stays
  valid.
- Realistic volume: a few hundred unique releases for a typical library, i.e. a few
  30–60 minute sessions with the user nearby — not a night of cron.
- RYM ToS: we accept the inherent risk of personal, low-volume automated access; the
  pacing and the cache exist precisely to keep it low.
