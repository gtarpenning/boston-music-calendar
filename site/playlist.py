#!/usr/bin/env python3
"""Keep a Spotify playlist of the artists on this calendar.

One playlist per site, rewritten in place each week rather than a new one
each time, so it can sit in a Spotify folder and anyone who follows it gets
the update: one song by each artist playing in the next N days, biggest
artists first (by Deezer fan count, since Spotify stopped giving Development
Mode apps popularity numbers), then in show order.

    python site/playlist.py auth --client-id ID   # once: Spotify consent in the browser
    python site/playlist.py                       # refresh from site/dist/events.json
    python site/playlist.py --days 7 --dry-run    # list the artists, touch nothing

Settings live in site/playlist.json (name, place, site, days, id). The Spotify
login is one refresh token in ~/.config/live-music-playlists/spotify.json
($SPOTIFY_TOKEN_FILE), shared by every calendar on this Mac. Spotify's API
can't put playlists in folders; since the playlist id never changes, moving it
into a folder once in the app is enough.

Songs come from a track search per artist (Spotify retired the top-tracks
endpoint for Development Mode apps in 2026); a track counts only when one of
its artists has exactly the listed name, so event titles ("X Presents: Y")
and unknown local acts are skipped rather than guessed. Lookups are cached
in the data dir, so a weekly run only searches artists it hasn't seen.
"""

from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys
import time
import unicodedata
import webbrowser
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

import requests

SITE = Path(__file__).resolve().parent
sys.path.insert(0, str(SITE.parent))

# build.py points the data-dir env var at the site's own home before storage is
# imported; load it by path ("build" is also the name of a PyPA package).
_spec = importlib.util.spec_from_file_location("site_build", SITE / "build.py")
_spec.loader.exec_module(importlib.util.module_from_spec(_spec))

from storage.paths import default_db_path  # noqa: E402  (same in every calendar repo)

API = "https://api.spotify.com/v1"
AUTH_URL = "https://accounts.spotify.com/authorize"
TOKEN_URL = "https://accounts.spotify.com/api/token"
REDIRECT_URI = "http://127.0.0.1:8888/callback"
SCOPES = "playlist-modify-public playlist-modify-private playlist-read-private"
TOKEN_FILE = Path(
    os.environ.get("SPOTIFY_TOKEN_FILE")
    or Path.home() / ".config" / "live-music-playlists" / "spotify.json"
)
CONFIG_FILE = SITE / "playlist.json"
CHUNK = 100  # tracks per playlist write (the API maximum)
RECHECK_MISS_DAYS = 28  # an artist with no match is searched again after this
SEARCH_PAUSE = 0.25  # seconds between searches; Development Mode quotas are small
SKIP_NAMES = {"tba", "tbd", "specialguest", "specialguests", "more", "andmore"}
DEEZER = "https://api.deezer.com"
RECHECK_FANS_DAYS = 28  # fan counts move slowly; look them up again after this
DEEZER_PAUSE = 0.15  # seconds between Deezer calls (it allows 50 per 5 seconds)


class QuotaExceeded(RuntimeError):
    """Spotify's per-account quota (or a long rate-limit) ran out; stop searching."""


def log(msg: str) -> None:
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S} {msg}", flush=True)


# ── names and lineups ────────────────────────────────────────


def norm(name: str) -> str:
    """Comparable form of an artist name: no accents, case, "the", or punctuation."""
    s = unicodedata.normalize("NFKD", name)
    s = "".join(c for c in s if not unicodedata.combining(c)).casefold()
    s = s.replace("&", " and ")
    s = re.sub(r"^the\s+", "", s.strip())
    return re.sub(r"[\W_]+", "", s)


def clean_name(name: str) -> str:
    """The act's name without listing decorations: "(SF)", "*MOVED*", "presented by X",
    "SPECIAL GUEST X", "X – Live Hardware EDM". A plain hyphen is left alone, so album
    nights ("Radiohead - OK Computer : LISTEN") stay unmatched rather than becoming Radiohead.
    """
    s = re.sub(r"\([^)]*\)|\[[^\]]*\]|\*[^*]*\*", " ", name)
    s = re.sub(r"\s+(?:presented\s+by|hosted\s+by)\s+.*$", "", s, flags=re.I)
    s = re.sub(r"^\s*special\s+guests?\s*:?\s+", "", s, flags=re.I)
    s = re.sub(r"\s+[–—]\s+.*$", "", s)
    return re.sub(r"\s+", " ", s).strip(" -–—:,")


def searchable(name: str) -> bool:
    """Worth a search: short enough to be an act's name rather than an event title."""
    key = norm(name)
    return (
        bool(key)
        and key not in SKIP_NAMES
        and len(name) <= 60
        and len(name.split()) <= 6
    )


def lineup(data: dict, start: date, days: int) -> list[str]:
    """Artists playing from `start` for `days` days, first appearance only, in show order."""
    end = start + timedelta(days=days - 1)
    shows = sorted(
        (e for e in data["events"] if start <= date.fromisoformat(e["date"]) <= end),
        key=lambda e: (e["date"], e.get("time") or "99"),
    )
    seen, names = set(), []
    for e in shows:
        for artist in e.get("artists") or []:
            key = norm(artist)
            if key and key not in seen:
                seen.add(key)
                names.append(artist)
    return names


def pick_track(name: str, tracks: list) -> dict | None:
    """The first search hit by exactly this artist, preferring them as the lead artist."""
    want = norm(name)
    tracks = [
        t for t in tracks if t and str(t.get("uri", "")).startswith("spotify:track:")
    ]
    lead = [
        t for t in tracks if t.get("artists") and norm(t["artists"][0]["name"]) == want
    ]
    featured = [
        t
        for t in tracks
        if any(norm(a["name"]) == want for a in t.get("artists") or [])
    ]
    for t in lead or featured:
        return {
            "uri": t["uri"],
            "track": t.get("name", ""),
            "artist": t["artists"][0]["name"],
            "isrc": (t.get("external_ids") or {}).get("isrc"),  # links it to Deezer
        }
    return None


# ── Spotify ──────────────────────────────────────────────────


def load_login(path: Path = TOKEN_FILE) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def save_login(login: dict, path: Path = TOKEN_FILE) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(login, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


@contextmanager
def token_lock(path: Path = TOKEN_FILE):
    """Hold the shared login while refreshing it. Both calendars use it, and a Mac
    that slept through Sunday morning starts both jobs at once when it wakes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path.with_suffix(".lock"), "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)  # released when the file closes
        yield


class Spotify:
    def __init__(self, login: dict, session=None, token_file: Path = TOKEN_FILE):
        self.login = login
        self.session = session or requests.Session()
        self.token_file = token_file
        self.access = None

    def refresh(self) -> None:
        with token_lock(self.token_file):
            # The other calendar's run may have rotated the token since we loaded it.
            self.login = load_login(self.token_file) or self.login
            r = self.session.post(
                TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": self.login["refresh_token"],
                    "client_id": self.login["client_id"],
                },
                timeout=30,
            )
            if r.status_code != 200:
                raise RuntimeError(
                    f"Spotify refused the saved login ({r.status_code} "
                    f"{r.text[:200]}); run `python site/playlist.py auth "
                    "--client-id ...` again"
                )
            body = r.json()
            self.access = body["access_token"]
            # PKCE logins rotate the refresh token: keep the new one or the next
            # run fails
            if (
                body.get("refresh_token")
                and body["refresh_token"] != self.login["refresh_token"]
            ):
                self.login["refresh_token"] = body["refresh_token"]
                save_login(self.login, self.token_file)

    def call(self, method: str, path: str, **kw):
        if not self.access:
            self.refresh()
        for attempt in range(6):
            r = self.session.request(
                method,
                API + path,
                headers={"Authorization": f"Bearer {self.access}"},
                timeout=30,
                **kw,
            )
            if r.status_code == 401 and attempt == 0:
                self.refresh()
                continue
            if r.status_code == 429:
                try:
                    body = r.json()
                except ValueError:
                    body = {}
                err = body.get("error") if isinstance(body.get("error"), dict) else {}
                if "QUOTA_EXCEEDED" in (body.get("reason"), err.get("reason")):
                    raise QuotaExceeded("Spotify API quota exceeded")
                wait = int(r.headers.get("Retry-After", "5") or 5)
                if wait > 120:
                    raise QuotaExceeded(f"Spotify asked to wait {wait}s")
                time.sleep(wait + 1)
                continue
            if r.status_code >= 500:
                time.sleep(2**attempt)
                continue
            if r.status_code >= 400:
                raise RuntimeError(
                    f"Spotify {method} {path}: {r.status_code} {r.text[:300]}"
                )
            return r.json() if r.content else {}
        raise RuntimeError(f"Spotify {method} {path}: gave up after retries")

    def search_tracks(self, artist: str) -> list:
        q = 'artist:"%s"' % artist.replace('"', " ")
        body = self.call(
            "GET", "/search", params={"q": q, "type": "track", "limit": 10}
        )
        return (body.get("tracks") or {}).get("items") or []


# ── the playlist ─────────────────────────────────────────────


class Deezer:
    """Artist fan counts from Deezer's public API (no key). Spotify dropped
    popularity and follower counts for Development Mode apps in 2026; the ISRC
    of the chosen Spotify track finds the same recording on Deezer."""

    def __init__(self, session=None):
        self.session = session or requests.Session()

    def _get(self, path: str) -> dict | None:
        time.sleep(DEEZER_PAUSE)
        body = self.session.get(DEEZER + path, timeout=20).json()
        return body if isinstance(body, dict) and "error" not in body else None

    def fans(self, isrc: str, name: str) -> int | None:
        """Fans of the artist called `name` on that recording; None if Deezer
        doesn't have it. Network errors raise (requests.RequestException)."""
        track = self._get(f"/track/isrc:{isrc}")
        if not track:
            return None
        people = track.get("contributors") or [track.get("artist") or {}]
        artist = next(
            (a for a in people if norm(a.get("name", "")) == norm(name)), None
        )
        if not artist or not artist.get("id"):
            return None  # only someone else is credited: don't rank by their fans
        info = self._get(f"/artist/{artist['id']}")
        return int(info["nb_fan"]) if info and info.get("nb_fan") is not None else None


class TrackCache:
    """artist key -> {"uri", "track", "artist", "isrc", "fans", "checked"};
    uri None = nothing matched."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            self.data = {}

    def get(self, name: str, today: date):
        hit = self.data.get(norm(name))
        if not hit:
            return None
        if hit.get("uri") is None:
            age = today - date.fromisoformat(hit["checked"])
            if age.days >= RECHECK_MISS_DAYS:
                return None
        return hit

    def put(self, name: str, found: dict | None, today: date) -> dict:
        entry = self.data[norm(name)] = {
            **(found or {"uri": None}),
            "name": name,
            "checked": today.isoformat(),
        }
        return entry

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, ensure_ascii=False))
        tmp.replace(self.path)


def resolve(
    sp: Spotify, names: list[str], cache: TrackCache, today: date
) -> tuple[list[dict], int]:
    """One track per artist (None where nothing matched), and how many were searched.

    If Spotify's quota runs out, searching stops but cached artists still count."""
    picks, searched, can_search = [], 0, True
    try:
        for listed in names:
            name = clean_name(listed) or listed
            hit = cache.get(name, today)
            if hit is None and can_search and searchable(name):
                if searched:
                    time.sleep(SEARCH_PAUSE)
                try:
                    found = pick_track(name, sp.search_tracks(name))
                    hit = cache.put(name, found, today)
                    searched += 1
                except QuotaExceeded as e:
                    log(
                        f"{e}: stopping after {searched} searches; artists not searched yet are left out this week"
                    )
                    can_search = False
            picks.append(hit if hit and hit.get("uri") else None)
    finally:
        cache.save()
    return picks, searched


def rank(
    sp: Spotify, picks: list[dict], cache: TrackCache, deezer: Deezer, today: date
) -> list[dict]:
    """Picks ordered by their artist's Deezer fans, most first. Ties and artists
    Deezer doesn't know keep show order, after everyone it does know."""
    backfill, misses = True, 0
    for p in picks:
        if "isrc" not in p and backfill:  # cached before ISRCs were kept: look up once
            try:
                t = sp.call("GET", f"/tracks/{p['uri'].rsplit(':', 1)[-1]}")
                p["isrc"] = (t.get("external_ids") or {}).get("isrc")
            except QuotaExceeded as e:
                log(f"{e}: not looking up more ISRCs this week")
                backfill = False
            except RuntimeError:
                p["isrc"] = None
        checked = p.get("fans_checked")
        due = (
            not checked
            or (today - date.fromisoformat(checked)).days >= RECHECK_FANS_DAYS
        )
        if p.get("isrc") and due and misses < 3:
            try:
                p["fans"] = deezer.fans(p["isrc"], p.get("name") or p["artist"])
                p["fans_checked"] = today.isoformat()
                misses = 0
            except (requests.RequestException, ValueError) as e:
                misses += 1  # three in a row: Deezer is down, rank by what's cached
                log(f"Deezer lookup failed for {p.get('name')}: {e}")
    cache.save()
    order = sorted(
        range(len(picks)),
        key=lambda i: (picks[i].get("fans") is None, -(picks[i].get("fans") or 0), i),
    )
    return [picks[i] for i in order]


def find_playlist(sp: Spotify, cfg: dict, saved_id: str | None) -> str | None:
    """The playlist from config or the last run, else one of mine with the same name."""
    for pid in (cfg.get("id"), saved_id):
        if pid:
            try:
                sp.call("GET", f"/playlists/{pid}", params={"fields": "id"})
                return pid
            except RuntimeError as e:
                log(f"saved playlist {pid} unusable ({e}); looking it up by name")
    me = sp.call("GET", "/me")["id"]
    offset = 0
    while True:
        page = sp.call("GET", "/me/playlists", params={"limit": 50, "offset": offset})
        for p in page.get("items") or []:
            if (
                p
                and p.get("name") == cfg["name"]
                and (p.get("owner") or {}).get("id") == me
            ):
                return p["id"]
        if not page.get("next"):
            return None
        offset += 50


def describe(cfg: dict, start: date, days: int, artists: int) -> str:
    end = start + timedelta(days=days - 1)
    span = (
        f"{start:%b} {start.day}–{end:%b} {end.day}"
        if start.month != end.month
        else f"{start:%b} {start.day}–{end.day}"
    )
    text = (
        f"{artists} artists playing {cfg['place']} venues, {span}: one song each, "
        f"biggest artists first. Refreshed every Sunday from {cfg['site']}"
    )
    return text[:300]


def write_playlist(sp: Spotify, pid: str, uris: list[str]) -> None:
    sp.call("PUT", f"/playlists/{pid}/items", json={"uris": uris[:CHUNK]})
    for i in range(CHUNK, len(uris), CHUNK):
        sp.call("POST", f"/playlists/{pid}/items", json={"uris": uris[i : i + CHUNK]})


def refresh(
    cfg: dict,
    data: dict,
    days: int,
    today: date,
    sp: Spotify,
    home: Path,
    deezer: Deezer | None = None,
) -> dict:
    names = lineup(data, today, days)
    cache = TrackCache(home / "spotify-tracks.json")
    picks, searched = resolve(sp, names, cache, today)
    picks = rank(sp, [p for p in picks if p], cache, deezer or Deezer(), today)
    uris = list(dict.fromkeys(p["uri"] for p in picks))  # an artist can share a track
    state_path = home / "spotify-playlist.json"
    try:
        saved = json.loads(state_path.read_text())
    except (FileNotFoundError, ValueError):
        saved = {}

    desc = describe(cfg, today, days, len(uris))
    pid = find_playlist(sp, cfg, saved.get("id"))
    if not pid:
        pid = sp.call(
            "POST",
            "/me/playlists",
            json={"name": cfg["name"], "description": desc, "public": True},
        )["id"]
        log(f"created playlist {cfg['name']!r} ({pid})")
    write_playlist(sp, pid, uris)
    sp.call("PUT", f"/playlists/{pid}", json={"name": cfg["name"], "description": desc})

    result = {
        "id": pid,
        "url": f"https://open.spotify.com/playlist/{pid}",
        "updated": today.isoformat(),
        "days": days,
        "artists": len(names),
        "tracks": len(uris),
        "ranked": sum(p.get("fans") is not None for p in picks),
        "searched": searched,
    }
    state_path.write_text(json.dumps(result, indent=2))
    return result


# ── one-time login ───────────────────────────────────────────


def authorize(client_id: str) -> None:
    """PKCE login: opens Spotify's consent page and catches the redirect on 127.0.0.1:8888."""
    verifier = secrets.token_urlsafe(96)[:128]
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        .rstrip(b"=")
        .decode()
    )
    state = secrets.token_urlsafe(16)
    url = (
        AUTH_URL
        + "?"
        + urlencode(
            {
                "client_id": client_id,
                "response_type": "code",
                "redirect_uri": REDIRECT_URI,
                "code_challenge_method": "S256",
                "code_challenge": challenge,
                "scope": SCOPES,
                "state": state,
            }
        )
    )
    got: dict = {}

    class Callback(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if urlparse(self.path).path == "/callback":
                got.update({k: v[0] for k, v in q.items()})
            ok = "code" in got and got.get("state") == state
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(
                b"Spotify is connected. You can close this tab."
                if ok
                else b"Spotify login failed; see the terminal."
            )

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 8888), Callback)
    server.timeout = 5
    print(
        f"Opening Spotify's consent page. If no browser opens, visit:\n{url}\n",
        flush=True,
    )
    # webbrowser can fail silently when run from a background process; macOS `open` doesn't
    if sys.platform == "darwin":
        subprocess.run(["open", url], check=False)
    else:
        webbrowser.open(url)
    deadline = time.monotonic() + 600
    while not got and time.monotonic() < deadline:
        server.handle_request()
    server.server_close()
    if not got:
        raise SystemExit("no answer from Spotify's consent page within 10 minutes")
    if got.get("state") != state or "code" not in got:
        raise SystemExit(f"login failed: {got.get('error') or 'state mismatch'}")

    r = requests.post(
        TOKEN_URL,
        data={
            "grant_type": "authorization_code",
            "code": got["code"],
            "redirect_uri": REDIRECT_URI,
            "client_id": client_id,
            "code_verifier": verifier,
        },
        timeout=30,
    )
    if r.status_code != 200:
        raise SystemExit(f"token exchange failed: {r.status_code} {r.text[:300]}")
    body = r.json()
    login = {
        "client_id": client_id,
        "refresh_token": body["refresh_token"],
        "scope": body.get("scope", SCOPES),
        "created": datetime.now().isoformat(timespec="seconds"),
    }
    save_login(login)
    me = Spotify(login).call("GET", "/me")
    print(
        f"saved login for Spotify user {me.get('display_name') or me['id']} ({me['id']}) to {TOKEN_FILE}"
    )


# ── CLI ──────────────────────────────────────────────────────


def main(argv=None) -> int:
    cfg = json.loads(CONFIG_FILE.read_text())
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd")
    a = sub.add_parser("auth", help="log in to Spotify once (opens a browser)")
    a.add_argument(
        "--client-id", required=True, help="from developer.spotify.com/dashboard"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=cfg.get("days", 28),
        help="window length (default: %(default)s)",
    )
    parser.add_argument("--events", type=Path, default=SITE / "dist" / "events.json")
    parser.add_argument(
        "--dry-run", action="store_true", help="print the artists; no Spotify calls"
    )
    args = parser.parse_args(argv)

    if args.cmd == "auth":
        authorize(args.client_id)
        return 0

    data = json.loads(args.events.read_text())
    today = date.today()
    if args.dry_run:
        names = lineup(data, today, args.days)
        print("\n".join(names))
        log(
            f"{len(names)} artists in the next {args.days} days ({sum(map(searchable, names))} searchable)"
        )
        return 0

    login = load_login()
    if not login:
        log(
            f"no Spotify login at {TOKEN_FILE}; skipping (run: python site/playlist.py auth --client-id ...)"
        )
        return 0
    result = refresh(
        cfg, data, args.days, today, Spotify(login), default_db_path().parent
    )
    log(
        f"playlist {cfg['name']!r}: {result['tracks']} songs for {result['artists']} artists "
        f"over {args.days} days ({result['searched']} new searches, "
        f"{result['ranked']} ranked by Deezer fans) -> {result['url']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
