# Boston Music Calendar

Upcoming shows at music venues in Boston, Cambridge and Somerville: a terminal
calendar (`bosmusic`) and a static website rebuilt every week.

This is a fork of [musiclist](https://github.com/gtarpenning/musiclist), the San
Francisco version. It keeps that project's shared platform scrapers and is otherwise
separate, with its own command, data directory, website and weekly job, so both can run
on one machine. The SF repo is the `upstream` remote; scraper fixes can be pulled
across with `git fetch upstream`.

## Install
```bash
pip install git+https://github.com/gtarpenning/boston-music-calendar
```

Use Python 3.12 or newer: some venue sites sit behind Cloudflare, which rejects the
OpenSSL 1.1 TLS stack older Pythons ship with (`bosmusic doctor` says so when it happens).

## Usage
```bash
bosmusic                  # Events for this month + next
bosmusic sinclair         # One venue (fuzzy: "bosmusic middle east", "bosmusic lilypad")
bosmusic pin 5            # Pin event #5 (or: bosmusic pin "Artist Name")
bosmusic star sonia       # Star a venue; "bosmusic starred" shows only starred venues
bosmusic scrape           # Every upcoming show, freshly fetched
bosmusic doctor           # Live-check every scraper, exits 1 if one broke
bosmusic --help           # Full options
```

Data (events, pins, stars, page cache) lives in `~/.bosmusic`; set `BOSMUSIC_HOME` to
put it elsewhere. Venues refresh at most once a day.

## Venues

14 venues, read through the ticketing platform each venue's own site uses:

| Platform | Venues |
| --- | --- |
| TicketWeb plugin | The Middle East, Sonia (one site, split by room) |
| AEG venue page / event feed | The Sinclair, Roadrunner |
| schema.org JSON-LD | House of Blues Boston, Lizard Lounge |
| DICE widget | ONCE Somerville |
| Squarespace events | The Lilypad |
| TicketWeb venue page (JSON-LD) | Scullers Jazz Club, Regattabar |
| [19hz.info](https://19hz.info/eventlisting_Massachusetts.php) | Royale, Big Night Live, The Grand, Bijou (no scrapable calendar of their own) |

The website also takes prices from 19hz.info for shows whose venue page lists none.
Most AXS and Ticketmaster shows still have no price, since neither source publishes one.

Not covered yet (see `todo.txt`): the Live Nation rooms (Paradise, Brighton Music Hall,
Orpheum, MGM Music Hall, TD Garden) and Club Passim's Ticketmaster calendar, which need a
Ticketmaster Discovery API key, plus Crystal Ballroom. Wally's Café, NEC and the Boch Center
turn away scripted requests. The BSO's site publishes no dates a script can read (its
calendar comes from a search service that needs the site's own key).

## Website

The same listings as a static page: **https://boston-music-calendar.pages.dev**. It has
search, a when filter (tonight, this weekend, or a day picked from a calendar), a city
picker (all three by default), a venue-type filter, a genre filter and a venue picker. The filters live
in the URL, so a view can be bookmarked or shared.

The page has an editorial look: white page, crimson accents, Libre Franklin and
Roboto Slab, square controls. It isn't affiliated with any institution.

A LaunchAgent on the Mac rebuilds and redeploys it every Sunday at 10:00:

```bash
site/install-weekly.sh                                   # install or update (tracks main)
launchctl kickstart gui/$(id -u)/local.bosmusic-site     # run it now
tail -f ~/.bosmusic-site/weekly.log
site/install-weekly.sh --uninstall
```

Working on the page itself:

```bash
python site/build.py              # scrape every venue into ~/.bosmusic-site, write site/dist/
python site/build.py --no-scrape  # rebuild from the last scrape
python -m http.server -d site/dist 8791
python site/build.py --deploy     # publish (refuses if the scrape looks broken)
```

## Development
```bash
pip install -e .

make test         # Offline tests (parsers run on fixtures, no network)
bosmusic doctor   # The live check: did any venue's site change?
make format       # Format code
```

Adding a venue on a platform above is a single entry in `venues_config.py`
pointing at the shared scraper; see `LLM_CONTEXT.md`.
