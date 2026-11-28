# LLM Context - Boston Music Calendar

## Project Overview
Multi-venue music event scraper for Boston, Cambridge and Somerville. Scrapes 12 venues → SQLite → Rich terminal UI with date filtering, event pinning and venue starring, plus a static website rebuilt weekly. Package `boston-music-calendar` with a global `bosmusic` command.

Forked from gtarpenning/musiclist (the SF calendar, kept as the `upstream` remote). Everything that could collide is renamed so both installs coexist: CLI `bosmusic` (SF: `music`), data `~/.bosmusic` (SF: `~/.musiclist`), site data `~/.bosmusic-site`, Pages project `boston-music-calendar`, LaunchAgent `local.bosmusic-site`. The shared platform scrapers are the same code, so fixes can be cherry-picked either way.

## Architecture

### Core Components
- **venues_config.py**: `VENUES_CONFIG`, one dict per venue (name, base_url, calendar_path, scraper_class), plus star/lookup helpers (`fold()` makes matching accent- and case-insensitive)
- **cli.py**: argparse front end; `bosmusic <words>` that isn't a subcommand is treated as `bosmusic venue "<words>"`
- **models/**: `Event` and `Venue` dataclasses
- **scrapers/**: shared platform scrapers plus a few venue-specific ones, all on `BaseScraper`
- **storage/**: SQLite (`database.py`), page cache (`cache.py`), data dir (`paths.py`)
- **utils/parallel.py**: `refresh_venues()` scrapes venues concurrently and reports a `VenueResult` per venue
- **ui/**: `calendar.py` (views + canonical event numbering), `terminal.py` (Rich tables)
- **tests/**: offline parser/date/DB tests (`test_scrapers.py`), pin/star tests, 19hz matching, site export

### Data location
Everything lives in `~/.bosmusic` (`BOSMUSIC_HOME` overrides): `bosmusic.db` and `cache/`.

### Refresh semantics
- A venue is re-scraped when its `last_scraped` is older than 24h (or `--force-refresh`).
- A successful scrape upserts events and prunes that venue's *future, unpinned* events that disappeared from the listing (cancelled or renamed shows).
- A fetch failure or an empty parse keeps the existing rows and is flagged in the venue summary ("Fetch failed" / "Nothing parsed").
- Pins and stars always survive refreshes.

### Event numbering
`ui.calendar.numbered_calendar_events()` is the single numbered list behind `bosmusic pin <n>`: all configured venues, this month + next, in display order (reverse chronological, so the next show sits right above the prompt). Every view shows these same numbers.

## CLI Commands
```bash
bosmusic                    # Calendar view (this month + next)
bosmusic calendar --force-refresh
bosmusic sinclair           # Venue view (same as: bosmusic venue sinclair)
bosmusic scrape             # All upcoming events, force fetched
bosmusic doctor [venue]     # Live scrape, nothing saved; table of counts, time%/price% coverage; exit 1 on failure
bosmusic pin 5 | pin "Artist" | unpin 3 | pinned
bosmusic star sonia | unstar sonia | starred
bosmusic --list-venues
```

## Database Schema
```sql
venues: id, name, base_url, calendar_path, starred, last_scraped
events: id, venue_id, date, time, artists, url, cost, pinned, created_at
UNIQUE: (venue_id, date, artists, url)
```

## Scrapers

### Shared platform scrapers (most venues)
| Scraper | Platform | Notes |
| --- | --- | --- |
| `TicketWebScraper` | TicketWeb WP plugin (`div.tw-section`) | follows `a.next.page-numbers`; yearless dates resolved in listing order; `TicketWebScraper.for_room("Sonia")` keeps one room of a multi-room site (matched on `.tw-venue-name`, after dating) |
| `SeeTicketsScraper` | SeeTickets WP plugin | month grids are the full source; list cards add price/support; skips private and cancelled |
| `JsonLdScraper` | schema.org Event JSON-LD | skips parking/upgrades/cancelled; `location_filter` attribute available |
| `DiceScraper` | DICE event-list widget | reads the widget config embedded in the venue page, then pages the same partner API the widget calls |
| `RockhouseScraper` | Rockhouse Partners WP plugin | |
| `SquarespaceScraper` | Squarespace events collection | reads `?format=json` → `upcoming` (startDate in epoch ms); the whole title is one act |
| `AegPageScraper` | AEG venue sites' server-rendered event list | The Sinclair |
| `AegJsonScraper` | AEG venue sites' `events.json` feed | Roadrunner; links go to AXS, else the venue's own event page |

Options a venue needs are class attributes, set with a small subclass (see `TicketWebScraper.for_room`), so `scraper_class` stays a plain class.

`nineteenhz.py` reads 19hz.info's Massachusetts listing (`LISTING_PATH`) (one volunteer-run page; `NineteenHzScraper.fetch_page` fetches it once per process, shared by every caller). `NineteenHzScraper` gives Royale, Big Night Live, The Grand and Bijou their dated shows (config `home_url` is what the site links to). `fill_prices()` prices shows our scrapers found without one: same venue (named rooms count), same night (a listing starting before 6am also covers the night before), then a unique best match on distinctive title words, or each side having exactly one show that night. Weekly nights need the title match. `ALIASES` maps 19hz's venue spellings ("Citizens House of Blues", "ZuZu", "ONCE Ballroom") to ours; a cell that is only an age limit ("21+") is not a price.

### BaseScraper helpers
- `scrape()` raises `ScrapeError` on fetch failure; `get_events()` swallows it and returns `[]`
- `_get()` walks `HEADER_PROFILES` for `FETCH_ROUNDS` rounds with backoff (Cloudflare scores some UAs as bots, intermittently)
- `fetch_page()` / `fetch_json()` go through the page cache unless `force_refresh`
- `make_event()` drops incomplete listings and dedupes artists (`dedupe_artists()` also strips "Supporting Talent:" labels and drops a support entry that just restates the headliner)
- Dates: `parse_month_day()` (no year), `parse_date_text()`, `parse_iso_datetime()` (converts to `LOCAL_TZ` = America/New_York; midnight = no time)
- **Yearless dates**: use `assign_years_in_order()` for any listing in date order. The first entry is anchored at most 90 days back; later entries only move forward (a step back of more than 45 days is a year wrap). `infer_year()` (7-day grace) is only for isolated dates.
- Text: `split_lineup()` (keeps "Simon & Garfunkel" and "AC/DC" intact), `parse_time_ampm()`, `extract_price_from_text()`

## Adding New Venues
1. Check the venue's calendar page source for a known platform: `tw-section` (TicketWeb), `seetickets-calendar` (SeeTickets), `application/ld+json` with Events, `DiceEventListWidget`, `rhpSingleEvent` (Rockhouse), a Squarespace `eventlist`, or an AEG site (`events.json` / `axs.com` links).
2. If it matches, add a `VENUES_CONFIG` entry pointing at the shared scraper, with a `kind` (`VENUE_KINDS`: bar, club, small ≤~500, mid ~500–1,500, large, arena, other) and a `city` (`CITIES`: Boston, Cambridge, Somerville; missing = Boston). `tests/test_site_build.py` fails on a missing or unknown kind/city. Done.
3. Otherwise write a scraper with `parse_events(html) -> List[Event]` using the base helpers, and add a fixture test in `tests/test_scrapers.py`.
4. Run `bosmusic doctor <venue>`: shows, last date, and time/price coverage should look right.

## Website (`site/`)
- `site/build.py`: scrapes all venues (parallel, then one sequential retry pass for failures) into its own `BOSMUSIC_HOME` (default `~/.bosmusic-site`, separate from the CLI's pins and stars), fills missing prices from 19hz.info (skipped if it's down), exports `dist/events.json` (venues with `area`/`stale`, events pointing at venues by index, prices tidied), copies `site/public/` and stamps a content hash on asset URLs. `--deploy` publishes to the Cloudflare Pages project `boston-music-calendar` with `npx wrangler@4 pages deploy`, but only when ≥60% of venues refreshed and ≥100 shows exist; otherwise the live site keeps last week's build.
- `site/public/`: static page with its own editorial look in one stylesheet (`site.css`: tokens on `:root`, crimson `#a51c30` accents, Libre Franklin + Roboto Slab from Google Fonts, square 2px-bordered controls). It deliberately carries no institution's name or marks. `app.js` does all filtering client-side in America/New_York dates; filters are mirrored into the URL (`q`, `when`, `date`, `city`, `kinds`, `venues`), and the city/kind/venue choices are remembered in localStorage. The city scopes everything (all three by default; status counts are within it, and "Clear filters" resets it too); unticking a kind or city drops any picked venue it hides. `KINDS` in app.js must list the same keys as `VENUE_KINDS` (a test checks).
- `site/weekly.sh` + `site/install-weekly.sh`: LaunchAgent `local.bosmusic-site` (Sundays 10:00, an hour after the SF job) keeps a managed clone in `~/.bosmusic-site/repo`, a venv from pyenv 3.13.2 (OpenSSL 3, needed by Cloudflare-fronted sites), and logs to `~/.bosmusic-site/weekly.log`. A failed run posts a macOS notification.
- A venue that fails keeps its previous rows (the DB only prunes on success) and is listed as "not refreshed" on the page.

## Testing
```bash
make test                       # everything, offline
python -m unittest tests.test_scrapers
bosmusic doctor                 # live: catches site drift the offline tests can't
```

## Dependencies
requests, beautifulsoup4, lxml, rich, python-dateutil (pyproject.toml). Python ≥ 3.9.
