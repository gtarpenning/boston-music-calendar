"""A genre for each show on the calendar, for the tag on its row and the genre filter.

The first of these that applies:

1. The venue's `genre` in venues_config.py, for rooms that only book one kind
   of music (the symphony, jazz clubs).
2. 19hz.info's tags for the same show (it lists the area's club nights,
   tagged by hand: "House, Tech House"), matched the way prices are.
3. The headliner's Deezer genre (or the next act's, if the headliner isn't
   found): the most common genre across the albums of the Deezer artist with
   exactly the listed name. Deezer needs no key; Spotify stopped giving
   Development Mode apps genres in 2026.
4. A genre named in the billing itself, for theme nights no act was found
   for ("Salsa Crazy Mondays", "Reggae Sunday Dance Party").

Every genre, from any source, is reduced to one of a short list of
buckets (BUCKETS) so the filter stays a short list. Deezer lookups are cached
in the data dir (artist-genres.json), so a weekly build only looks up acts it
hasn't seen; misses are looked up again after a few weeks. A build spends at
most LOOKUP_BUDGET seconds on new lookups and finishes the rest next week.
"""

from __future__ import annotations

import json
import re
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import playlist as pl  # noqa: E402  (its name matching, so both agree on who an act is)

from scrapers.nineteenhz import (
    match_listings,
)  # noqa: E402  (callers put the repo on sys.path)

CACHE_NAME = "artist-genres.json"
LOOKUP_BUDGET = 240  # seconds of Deezer lookups per build
MAX_FAILURES = 3  # consecutive failed lookups before giving up until next build
RECHECK_MISS_DAYS = 28  # an act Deezer didn't know is looked up again after this

# genre -> bucket: the first rule whose pattern is found in the genre wins.
# Order matters: "afro house" is house, "trip-hop" isn't hip-hop, "dancehall" isn't dance.
RULES = [
    ("electronic", r"house|techno|trance|dubstep|drum ?(and|&|n) ?bass|\bdnb\b|\bedm\b"
                   r"|electro|\bdance\b|garage|break|jungle|bass|hardstyle|hardcore|gabber"
                   r"|disco|riddim|glitch|trip.?hop|downtempo|\brave\b"),
    ("goth", r"goth|darkwave|industrial|\bebm\b|post-punk|deathrock|coldwave"),
    ("latin", r"latin|reggaeton|perreo|guaracha|cumbia|salsa|bachata|dembow|baile|brazil|mexican"),
    ("reggae", r"reggae|dancehall|\bska\b|\bdub\b|ragga"),
    ("hip-hop", r"hip.?hop|\brap\b|trap"),
    ("r&b", r"r&b|\brnb\b|soul|funk"),
    ("jazz", r"jazz"),
    ("blues", r"blues"),
    ("classical", r"classical|opera|orchestra|symphon|chamber"),
    ("country", r"country|bluegrass|americana"),
    ("folk", r"folk|singer|acoustic"),
    ("world", r"afro|african|asian|indian|world"),
    ("metal", r"metal"),
    ("indie", r"alternative|indie|britpop|\bemo\b|shoegaze"),
    ("pop", r"pop|top 40"),
    ("rock", r"rock|punk"),
]  # fmt: skip
BUCKETS = [name for name, _ in RULES]
_RULES = [(name, re.compile(pattern, re.I)) for name, pattern in RULES]
# genre words that say what a theme night is when its billing names one: whole words,
# and only ones seldom part of an act's name ("soul", "house", "rock" are left out)
TITLE_WORDS = re.compile(
    r"\b(salsa|bachata|cumbia|reggaeton|reggae|dancehall|jazz|blues|bluegrass|punk|metal"
    r"|hip[- ]?hop|disco|funk|techno|edm|drum (?:and|&|n) bass|emo|goth|k-?pop|afrobeats?)\b",
    re.I,
)
# nights that aren't music ("Thunder Clap: Comedy Show"), so a namesake on Deezer
# doesn't give them a genre
NOT_MUSIC = re.compile(
    r"\b(comedy|comedian|stand-?up|podcast|trivia|karaoke|open mic|burlesque|bingo)\b",
    re.I,
)


def bucket(genre: str) -> str | None:
    """'Tech House' -> 'electronic', 'Soul & Funk' -> 'r&b'; None for 'Kids', 'Films/Games'."""
    return next((name for name, rx in _RULES if rx.search(genre)), None)


def tags_bucket(tags) -> str:
    """A 19hz show's bucket: the most common among its tags, ties to the earlier tag.
    19hz is an electronic listing, so tags no rule knows ("open decks") count as electronic.
    """
    votes = [bucket(t) or "electronic" for t in tags]
    counts = Counter(votes)
    return max(votes, key=lambda b: (counts[b], -votes.index(b)))


def counts_bucket(counts: dict) -> str | None:
    """The bucket most of an artist's albums fall in (Deezer genre name -> album count)."""
    votes = Counter()
    for genre, n in counts.items():
        b = bucket(genre)
        if b:
            votes[b] += n
    return votes.most_common(1)[0][0] if votes else None


def title_bucket(billing: str) -> str | None:
    """'Salsa Crazy Mondays' -> 'latin'; None when the billing names no genre."""
    m = TITLE_WORDS.search(billing)
    return bucket(m.group(1)) if m else None


LINEUP = r"\s*/\s+|\s+/\s*|\s+(?:\+|w/|feat\.?|ft\.?|featuring|b2b)\s+"


def act_name(listed: str) -> str | None:
    """The one act to look up for a billing, or None if it reads like an event title.

    "An Evening With X" -> X, "Promoter presents: X" -> X, "X: The Big Tour" -> X,
    "Matinee Show : X + Y" -> X, "X / Y", "X + Y", "X w/ Y", "X feat. Y" -> X,
    "X with Special Guest Y" -> X. "&", "and" and other "with"s are left alone,
    since they're usually part of the name ("Simon & Garfunkel", "The Girl with
    the Red Balloon").
    """
    s = pl.clean_name(listed) or listed
    s = re.sub(r"^.*?\bpresents?\s*:?\s+", "", s, flags=re.I)
    s = re.sub(r"^an?\s+(evening|night)\s+with\s+", "", s, flags=re.I)
    # "Title : A + B" has its lineup after the colon; "A: The Tour", its act before
    m = re.match(r"(.*?)\s*:\s+(.*)", s)
    if m:
        s = m[2] if re.search(LINEUP + "|,", m[2], flags=re.I) else m[1]
    s = re.split(LINEUP, s, flags=re.I)[0]
    s = re.sub(r"\s+with\s+(?:special\s+guests?|guests?|host)\b.*$", "", s, flags=re.I)
    s = re.sub(r"\s+(?:live|dj set|in concert|residency)$", "", s, flags=re.I)
    s = s.strip(" -–—:,")
    return s if pl.searchable(s) else None


# what a jazz room adds to a leader's name ("Mike Stern Band", "Steve Turre Quartet",
# "DJ Quik with Band", "Jack Kays and his Band")
ENSEMBLE = re.compile(
    r"\s+(?:(?:with|and)\s+(?:(?:his|her|their)\s+)?)?"
    r"(?:band|trio|quartet|quintet|sextet|septet|octet|nonet|group|ensemble|all[- ]?stars)$",
    re.I,
)


class LookupFailed(RuntimeError):
    """Deezer didn't answer properly (network, quota); try this act again next build."""


class Deezer:
    def __init__(self, session=None):
        self.session = session or requests.Session()

    def _get(self, path: str) -> dict:
        time.sleep(pl.DEEZER_PAUSE)
        try:
            body = self.session.get(pl.DEEZER + path, timeout=20).json()
        except (requests.RequestException, ValueError) as e:
            raise LookupFailed(str(e)) from e
        if not isinstance(body, dict) or "error" in body:
            raise LookupFailed(str(body)[:200])
        return body

    def genres(self, name: str) -> dict:
        """Deezer genre name -> how many of the artist's albums have it; {} when no
        Deezer artist has exactly this name (or theirs carry no genre). A name
        ending in "Band", "Trio" and the like is tried without it when Deezer has
        no artist by the full name ("Mike Stern Band" finds Mike Stern)."""
        short = ENSEMBLE.sub("", name)
        for query in [name] + (
            [short] if short != name and pl.searchable(short) else []
        ):
            found = self._get(
                f"/search/artist?q={requests.utils.quote(query)}&limit=10"
            )
            exact = [
                a for a in found.get("data", []) if pl.norm(a["name"]) == pl.norm(query)
            ]
            if exact:
                break
        else:
            return {}
        artist = max(
            exact, key=lambda a: a.get("nb_fan") or 0
        )  # namesakes: the known one
        albums = self._get(f"/artist/{artist['id']}/albums?limit=100").get("data", [])
        counts = Counter(GENRE_NAMES.get(a.get("genre_id")) for a in albums)
        counts.pop(None, None)
        return dict(counts.most_common())


# Deezer's top-level genres (GET /genre); an album's genre_id is one of these.
GENRE_NAMES = {
    132: "Pop", 116: "Rap/Hip Hop", 122: "Reggaeton", 152: "Rock", 113: "Dance",
    165: "R&B", 85: "Alternative", 186: "Christian", 106: "Electro", 466: "Folk",
    144: "Reggae", 129: "Jazz", 84: "Country", 67: "Salsa", 65: "Traditional Mexicano",
    98: "Classical", 173: "Films/Games", 464: "Metal", 169: "Soul & Funk",
    2: "African Music", 16: "Asian Music", 153: "Blues", 75: "Brazilian Music",
    71: "Cumbia", 81: "Indian Music", 95: "Kids", 197: "Latin Music",
}  # fmt: skip


class GenreCache:
    """act key -> {"name", "deezer": {genre: album count}, "checked"}; {} = Deezer didn't know them."""

    def __init__(self, path: Path):
        self.path = path
        try:
            self.data = json.loads(path.read_text())
        except (FileNotFoundError, ValueError):
            self.data = {}

    def bucket(self, name: str) -> str | None:
        hit = self.data.get(pl.norm(name))
        return counts_bucket(hit["deezer"]) if hit else None

    def due(self, name: str, today: date) -> bool:
        hit = self.data.get(pl.norm(name))
        if not hit:
            return True
        age = today - date.fromisoformat(hit["checked"])
        return not hit["deezer"] and age.days >= RECHECK_MISS_DAYS

    def put(self, name: str, counts: dict, today: date) -> None:
        self.data[pl.norm(name)] = {
            "name": name,
            "deezer": counts,
            "checked": today.isoformat(),
        }

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=1, sort_keys=True))
        tmp.replace(self.path)


def tag(
    events,
    configs,
    listings,
    cache_path: Path,
    deezer=None,
    budget=LOOKUP_BUDGET,
    log=print,
):
    """Each event's bucket (or None), in order. Looks acts up on Deezer only when
    given a client, so offline builds and tests use the cache alone."""
    events = list(events)
    by_venue = {c["name"]: c["genre"] for c in configs if c.get("genre")}
    by_listing = {
        id(e): tags_bucket(l.tags)
        for e, l in match_listings(events, [l for l in listings if l.tags])
    }
    cache = GenreCache(cache_path)
    billing = [" ".join(e.artists) for e in events]
    guess = [  # shows left to the act lookup and the billing's own words
        e.venue not in by_venue and id(e) not in by_listing and not NOT_MUSIC.search(b)
        for e, b in zip(events, billing)
    ]
    acts = [  # the first two billed acts worth a search
        [n for n in map(act_name, e.artists[:2]) if n] if g else []
        for e, g in zip(events, guess)
    ]

    if deezer is not None:
        today, deadline = date.today(), time.monotonic() + budget
        due = found = failures = 0
        for rank in (
            0,
            1,
        ):  # headliners (soonest first), then the next act where they weren't found
            names = [
                billed[rank]
                for billed in acts
                if len(billed) > rank and (rank == 0 or not cache.bucket(billed[0]))
            ]
            names = [n for n in dict.fromkeys(names) if cache.due(n, today)]
            due += len(names)
            for name in names:
                if time.monotonic() > deadline or failures >= MAX_FAILURES:
                    break
                try:
                    cache.put(name, deezer.genres(name), today)
                except LookupFailed as e:
                    failures += 1
                    error = e
                    continue
                found += 1
                failures = 0
        if failures >= MAX_FAILURES:
            log(f"genres: Deezer failing ({error}), stopped looking acts up")
        if due:
            cache.save()
            rest = "" if found == due else f", {due - found} left for next build"
            log(f"genres: looked up {found} of {due} new acts on Deezer{rest}")

    return [
        by_venue.get(e.venue)
        or by_listing.get(id(e))
        or next((b for b in map(cache.bucket, names) if b), None)
        or (title_bucket(b) if g else None)
        for e, names, b, g in zip(events, acts, billing, guess)
    ]
