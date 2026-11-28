#!/usr/bin/env python3
"""Build the Boston Music Calendar website from a fresh scrape, and optionally deploy it.

    python site/build.py                 # scrape every venue, write site/dist/
    python site/build.py --no-scrape     # rebuild from the last scrape (styling work)
    python site/build.py --deploy        # ... then publish to Cloudflare Pages
    python site/build.py --hydrate DB    # fill unreachable venues from another scrape

Data lives in its own BOSMUSIC_HOME (default ~/.bosmusic-site) so the
weekly job never touches your personal pins and stars. A venue that fails
to load keeps last week's listings (the DB only prunes on a successful
scrape) and is marked stale on the page. If too much of the scrape fails,
nothing is deployed and the live site keeps the previous build.

Some venues block cloud IPs, so the Mac also scrapes every venue when it's
awake (musiclist's site/mac_hydrate.sh) and the cloud run passes that
database as --hydrate: a venue this run couldn't reach takes the Mac's
listings if they are newer than its own last good ones.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from pathlib import Path

SITE = Path(__file__).resolve().parent
ROOT = SITE.parent
sys.path.insert(0, str(ROOT))
os.environ.setdefault("BOSMUSIC_HOME", str(Path.home() / ".bosmusic-site"))

from scrapers.nineteenhz import fetch_listings, fill_prices  # noqa: E402
from storage import Cache, Database  # noqa: E402
from utils.parallel import VenueResult, refresh_venue  # noqa: E402
from venues_config import (
    DEFAULT_CITY,
    DEFAULT_MAX_WORKERS,
    get_venues_config,
)  # noqa: E402

PROJECT = "boston-music-calendar"  # Cloudflare Pages project -> https://boston-music-calendar.pages.dev
MIN_OK_SHARE = 0.6  # deploy only if at least this share of venues scraped fine...
MIN_EVENTS = (
    100  # ...and at least this many upcoming shows exist (a normal week has ~400)
)
RETRY_PAUSE = 15  # seconds to let rate limits cool before retrying failed venues
HYDRATE_MAX_DAYS = (
    8  # another machine's listings count as current (not stale) this long
)


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


def scrape(configs, db: Database) -> dict:
    """Refresh every venue in parallel, logging each one as it finishes."""
    started = time.time()
    results = {}
    with ThreadPoolExecutor(max_workers=DEFAULT_MAX_WORKERS) as pool:
        futures = {
            pool.submit(refresh_venue, cfg, db, Cache(), True): cfg["name"]
            for cfg in configs
        }
        for done, future in enumerate(as_completed(futures), 1):
            name = futures[future]
            r = future.result()
            results[name] = r
            elapsed = time.time() - started
            eta = elapsed / done * (len(configs) - done)
            log(
                f"[{done}/{len(configs)}] {name}: {describe(r)} ({r.elapsed:.1f}s) elapsed {elapsed:.0f}s eta {eta:.0f}s"
            )

    # Cloudflare-fronted venues sometimes 403 a burst of parallel requests but
    # pass a lone one, so give failures a second, sequential try.
    failed = [
        cfg for cfg in configs if results[cfg["name"]].status not in ("fresh", "cached")
    ]
    if failed:
        time.sleep(RETRY_PAUSE)
    for n, cfg in enumerate(failed, 1):
        r = refresh_venue(cfg, db, Cache(), True)
        results[cfg["name"]] = r
        log(
            f"[retry {n}/{len(failed)}] {cfg['name']}: {describe(r)} ({r.elapsed:.1f}s)"
        )
    return results


def hydrate(configs, db: Database, results, path: Path) -> list:
    """Fill venues this run couldn't reach from a newer scrape in another database.

    The venue gets that scrape's listings and its time as "checked", and counts
    as refreshed if the scrape is under HYDRATE_MAX_DAYS old. Returns the names.
    """
    try:
        other = Database(str(path))
    except (
        sqlite3.DatabaseError
    ) as e:  # an optional extra: never fail the build over it
        log(f"couldn't read the other scrape {path.name} ({e}); building without it")
        return []
    filled = []
    for cfg in configs:
        name = cfg["name"]
        if name not in results or results[name].ok:
            continue
        theirs, ours = other.get_last_scraped(name), db.get_last_scraped(name)
        if not theirs or (ours and theirs <= ours):
            continue
        events = other.get_cached_events_for_venue(name)
        if not events:
            continue
        db.save_events(events, prune_missing=True)
        with db.connect() as conn:  # save_events stamps "now"; keep when it was scraped
            conn.execute(
                "UPDATE venues SET last_scraped = ? WHERE name = ?",
                (theirs.isoformat(), name),
            )
        if datetime.now() - theirs < timedelta(days=HYDRATE_MAX_DAYS):
            results[name] = VenueResult(name, "cached", len(events), events=events)
        filled.append(name)
        log(
            f"[hydrate] {name}: {len(events)} shows from the {theirs:%a %b %-d %H:%M} scrape"
        )
    if filled:
        log(
            f"filled in {len(filled)} venues from the other scrape: {', '.join(filled)}"
        )
    return filled


def describe(r) -> str:
    return (
        f"{r.count} shows"
        if r.status == "fresh"
        else f"{r.status.upper()} {r.error or 'nothing parsed'}"
    )


def price(cost):
    """Tidy a scraped price for display: "$25.00 - $30.00" -> "$25–$30", "$0.00" -> "free"."""
    if not cost or not cost.strip():
        return None
    c = re.sub(r"(\d)\.00\b", r"\1", cost.strip())
    c = re.sub(r"(?<=\d)\s*-\s*(?=\$?\d)", "–", c)
    if re.fullmatch(r"(\$0(–\$?0)?|free)", c, re.I):
        return "free"
    return c


def prices_from_19hz():
    """19hz.info's listings, to price shows our scrapers found without one ([] if it's down)."""
    try:
        return fetch_listings()
    except Exception as e:  # prices are a nice-to-have; never fail the build over them
        log(f"19hz.info unavailable, prices not filled: {e}")
        return []


def playlist_link():
    """The weekly Spotify playlist (site/playlist.py), once its id is in playlist.json."""
    try:
        cfg = json.loads((SITE / "playlist.json").read_text())
    except FileNotFoundError:
        return None
    if not cfg.get("id"):
        return None
    return {
        "name": cfg["name"],
        "url": f"https://open.spotify.com/playlist/{cfg['id']}",
    }


def site_module(name: str):
    """site/<name>.py. "site" is also a stdlib module name, so these load by path."""
    spec = importlib.util.spec_from_file_location(f"site_{name}", SITE / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def track_links(events, path: Path) -> dict:
    """Headliner -> [Spotify track id, ISRC] for acts the weekly playlist matched, so
    the page can play a short preview. Read from site/playlist.py's search cache; the
    playlist runs after the deploy, so an act it first finds this week shows up next week.
    """
    try:
        cache = json.loads(path.read_text())
    except (FileNotFoundError, ValueError):
        return {}
    pl = site_module("playlist")  # its name matching finds the entry its search made
    tracks = {}
    for e in events:
        head = e.artists[0] if e.artists else None
        if not head or head in tracks:
            continue
        hit = cache.get(pl.norm(pl.clean_name(head) or head)) or {}
        uri = hit.get("uri") or ""
        if uri.startswith("spotify:track:"):
            tracks[head] = [uri.rsplit(":", 1)[1], hit.get("isrc")]
    return tracks


def export(configs, db: Database, results, listings=(), look_up_genres=False) -> dict:
    names = [c["name"] for c in configs]
    index = {name: i for i, name in enumerate(names)}
    events = db.get_events(venues=names)  # upcoming only, ordered by date, time
    if listings:
        missing = sum(1 for e in events if not e.cost)
        log(
            f"19hz.info priced {fill_prices(events, listings)} of {missing} unpriced shows"
        )

    counts = {}
    for e in events:
        counts[e.venue] = counts.get(e.venue, 0) + 1

    venues = []
    for cfg in configs:
        r = results.get(cfg["name"]) if results else None
        last = db.get_last_scraped(cfg["name"])
        venues.append(
            {
                "name": cfg["name"],
                "area": cfg.get("area", ""),
                "city": cfg.get("city", DEFAULT_CITY),
                "kind": cfg.get("kind", "other"),
                # home_url: venues read from a listing site link to their own site instead
                "url": cfg.get("home_url")
                or cfg["base_url"].rstrip("/") + cfg.get("calendar_path", "/"),
                "shows": counts.get(cfg["name"], 0),
                # stale: this run couldn't refresh it, so its rows are from an earlier scrape
                "stale": bool(r and r.status not in ("fresh", "cached")),
                "checked": last.isoformat(timespec="minutes") if last else None,
            }
        )

    events = [e for e in events if e.venue in index]
    gn = site_module("genres")
    genres = gn.tag(
        events,
        configs,
        listings,
        db.db_path.parent / gn.CACHE_NAME,
        gn.Deezer() if look_up_genres else None,
        log=log,
    )
    return {
        "generated": datetime.now().astimezone().isoformat(timespec="minutes"),
        "playlist": playlist_link(),
        "tracks": track_links(events, db.db_path.parent / "spotify-tracks.json"),
        "venues": venues,
        "events": [
            {
                "date": e.date.isoformat(),
                "time": e.time.strftime("%H:%M") if e.time else None,
                "artists": e.artists,
                "venue": index[e.venue],
                "url": e.url,
                "price": price(e.cost),
                "genre": genre,
            }
            for e, genre in zip(events, genres)
        ],
    }


def write_dist(data: dict) -> Path:
    dist = SITE / "dist"
    if dist.exists():
        shutil.rmtree(dist)
    shutil.copytree(SITE / "public", dist)
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    (dist / "events.json").write_text(payload, encoding="utf-8")

    # Cache-bust assets and listings by content, so a deploy is never half-cached.
    # app.js reads the version back off its own <script src> to fetch events.json.
    version = hashlib.sha1(
        b"".join((dist / f).read_bytes() for f in ("app.js", "site.css", "events.json"))
    ).hexdigest()[:10]
    index = dist / "index.html"
    index.write_text(
        index.read_text(encoding="utf-8").replace("__VERSION__", version),
        encoding="utf-8",
    )
    return dist


def deploy(dist: Path) -> None:
    npx = shutil.which("npx") or "/opt/homebrew/bin/npx"
    cmd = [
        npx, "--yes", "wrangler@4", "pages", "deploy", str(dist),
        "--project-name", PROJECT, "--branch", "main",
        "--commit-dirty=true", "--commit-message", f"weekly build {datetime.now():%Y-%m-%d}",
    ]  # fmt: skip
    log("deploying: " + " ".join(cmd[1:5]) + f" --project-name {PROJECT}")
    # wrangler keeps a .wrangler/ cache in its cwd; launchd jobs start in "/", which isn't writable
    subprocess.run(cmd, check=True, cwd=SITE)


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--no-scrape", action="store_true", help="reuse the last scrape"
    )
    parser.add_argument(
        "--deploy",
        action="store_true",
        help="publish to Cloudflare Pages after building",
    )
    parser.add_argument(
        "--hydrate",
        type=Path,
        metavar="DB",
        help="another scrape's database to fill unreachable venues from",
    )
    args = parser.parse_args()

    configs = get_venues_config()
    db = Database()
    log(f"data dir {os.environ['BOSMUSIC_HOME']}, {len(configs)} venues")

    results = {}
    if not args.no_scrape:
        results = scrape(configs, db)
    if args.hydrate and args.hydrate.exists():
        hydrate(configs, db, results, args.hydrate)
    data = export(configs, db, results, prices_from_19hz(), look_up_genres=True)

    ok = sum(1 for v in data["venues"] if not v["stale"])
    log(f"{len(data['events'])} upcoming shows, {ok}/{len(configs)} venues refreshed")
    dist = write_dist(data)
    log(
        f"wrote {dist} ({(dist / 'events.json').stat().st_size // 1024} KB of listings)"
    )

    if args.deploy:
        if ok < MIN_OK_SHARE * len(configs) or len(data["events"]) < MIN_EVENTS:
            log(
                "NOT deploying: scrape looks broken, the live site keeps last week's build"
            )
            return 1
        deploy(dist)
        log(f"live at https://{PROJECT}.pages.dev")
    return 0


if __name__ == "__main__":
    sys.exit(main())
