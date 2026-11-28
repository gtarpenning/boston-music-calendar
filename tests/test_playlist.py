"""Offline tests for site/playlist.py: lineups, track matching, caching and the
Spotify calls (against a fake session; nothing touches the network)."""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Tests must never read or rotate the real Spotify login (read once at import).
os.environ["SPOTIFY_TOKEN_FILE"] = str(Path(tempfile.mkdtemp()) / "spotify.json")


def load_playlist():
    # "site" is also a stdlib module name, so load the script by path.
    spec = importlib.util.spec_from_file_location(
        "site_playlist", ROOT / "site" / "playlist.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


pl = load_playlist()


def track(uri, title, *artists):
    return {
        "uri": f"spotify:track:{uri}",
        "name": title,
        "artists": [{"name": a} for a in artists],
    }


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body
        self.headers = headers or {}
        self.content = b"" if body is None else json.dumps(body).encode()
        self.text = self.content.decode()

    def json(self):
        if self._body is None:
            raise ValueError("no body")
        return self._body


class FakeSession:
    """Answers Spotify calls from a handler; records every request."""

    def __init__(self, handler, token_body=None):
        self.handler = handler
        self.calls = []
        self.token_body = token_body or {"access_token": "A1"}

    def post(self, url, data=None, timeout=None):
        self.calls.append(("TOKEN", url, data))
        return Response(200, self.token_body)

    def request(self, method, url, headers=None, timeout=None, params=None, json=None):
        path = url.replace(pl.API, "")
        self.calls.append((method, path, params, json))
        return self.handler(method, path, params, json)


class NamesTest(unittest.TestCase):
    def test_norm(self):
        self.assertEqual(pl.norm("The Beths"), pl.norm("beths"))
        self.assertEqual(pl.norm("Beyoncé"), pl.norm("BEYONCE"))
        self.assertEqual(pl.norm("Simon & Garfunkel"), pl.norm("Simon and Garfunkel"))
        self.assertEqual(pl.norm("AC/DC"), "acdc")
        self.assertNotEqual(pl.norm("The The"), "")

    def test_clean_name(self):
        cases = {
            "Skream presented by Goldenvoice": "Skream",
            "AMTRAC *MOVED TO GREAT NORTHERN*": "AMTRAC",
            "SEB EL ZIN (Paris | France)": "SEB EL ZIN",
            "SPECIAL GUEST SEB WILDBLOOD": "SEB WILDBLOOD",
            "CAMILLIONAIRE (Oakland) – Live Hardware EDM": "CAMILLIONAIRE",
            "Radiohead - OK Computer : LISTEN": "Radiohead - OK Computer : LISTEN",
            "Simon & Garfunkel": "Simon & Garfunkel",
        }
        for raw, want in cases.items():
            self.assertEqual(pl.clean_name(raw), want, raw)

    def test_searchable(self):
        self.assertTrue(pl.searchable("Streetlight Manifesto"))
        self.assertFalse(pl.searchable("TBA"))
        self.assertFalse(pl.searchable("Special Guests"))
        self.assertFalse(
            pl.searchable(
                "The Vibe Syndicate Presents: An Evening Of Soul Champions Live"
            )
        )


class LineupTest(unittest.TestCase):
    DATA = {
        "events": [
            {"date": "2026-12-01", "time": "21:00", "artists": ["Late Band"]},
            {"date": "2026-11-28", "time": None, "artists": ["Untimed"]},
            {"date": "2026-11-28", "time": "20:00", "artists": ["Headliner", "Opener"]},
            {
                "date": "2026-11-29",
                "time": "19:00",
                "artists": ["the headliner", "New Act"],
            },
            {"date": "2026-11-27", "time": "20:00", "artists": ["Yesterday"]},
            {"date": "2026-12-05", "time": "20:00", "artists": ["Too Late"]},
        ]
    }

    def test_window_order_and_dedupe(self):
        names = pl.lineup(self.DATA, date(2026, 11, 28), 7)  # Nov 28 – Dec 4
        self.assertEqual(
            names, ["Headliner", "Opener", "Untimed", "New Act", "Late Band"]
        )


class PickTrackTest(unittest.TestCase):
    def test_prefers_lead_artist_then_featured(self):
        tracks = [
            track("1", "Collab", "Someone Else", "Hell Beach"),
            track("2", "Own Song", "Hell Beach"),
        ]
        self.assertEqual(pl.pick_track("Hell Beach", tracks)["uri"], "spotify:track:2")
        self.assertEqual(
            pl.pick_track("hell beach", tracks[:1])["uri"], "spotify:track:1"
        )

    def test_no_exact_name_no_track(self):
        tracks = [track("1", "x", "Hell Beach Boys")]
        self.assertIsNone(pl.pick_track("Hell Beach", tracks))
        self.assertIsNone(
            pl.pick_track("Hell Beach", [None, {"uri": "spotify:episode:1"}])
        )


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache_path = Path(self.tmp.name) / "tracks.json"
        self.searches = []

        def handler(method, path, params, body):
            name = params["q"][len('artist:"') : -1]
            self.searches.append(name)
            return Response(
                200,
                {
                    "tracks": (
                        {"items": [track(name.replace(" ", ""), "song", name)]}
                        if name != "Nobody"
                        else {"items": []}
                    )
                },
            )

        self.sp = pl.Spotify(
            {"client_id": "c", "refresh_token": "r"}, FakeSession(handler)
        )

    def tearDown(self):
        self.tmp.cleanup()

    @patch.object(pl, "SEARCH_PAUSE", 0)
    def test_cache_hits_misses_and_recheck(self):
        today = date(2026, 11, 28)
        cache = pl.TrackCache(self.cache_path)
        picks, searched = pl.resolve(self.sp, ["Alpha", "Nobody", "TBA"], cache, today)
        self.assertEqual(
            [p and p["uri"] for p in picks], ["spotify:track:Alpha", None, None]
        )
        self.assertEqual((searched, self.searches), (2, ["Alpha", "Nobody"]))

        # next week: both cached (the miss is too recent to retry)
        cache = pl.TrackCache(self.cache_path)
        picks, searched = pl.resolve(
            self.sp, ["Alpha", "Nobody"], cache, date(2026, 12, 6)
        )
        self.assertEqual(searched, 0)
        self.assertEqual(picks[0]["uri"], "spotify:track:Alpha")

        # a month on, the miss is searched again; the hit still isn't
        cache = pl.TrackCache(self.cache_path)
        pl.resolve(self.sp, ["Alpha", "Nobody"], cache, date(2026, 12, 27))
        self.assertEqual(self.searches, ["Alpha", "Nobody", "Nobody"])

    @patch.object(pl, "SEARCH_PAUSE", 0)
    def test_quota_stops_searching_but_keeps_results(self):
        calls = {"n": 0}

        def handler(method, path, params, body):
            calls["n"] += 1
            if calls["n"] > 1:
                return Response(
                    429, {"error": {"status": 429, "reason": "QUOTA_EXCEEDED"}}
                )
            return Response(200, {"tracks": {"items": [track("a", "song", "Alpha")]}})

        sp = pl.Spotify({"client_id": "c", "refresh_token": "r"}, FakeSession(handler))
        cache = pl.TrackCache(self.cache_path)
        cache.put("Gamma", {"uri": "spotify:track:g"}, date(2026, 11, 21))
        picks, searched = pl.resolve(
            sp, ["Alpha", "Beta", "Gamma", "Delta"], cache, date(2026, 11, 28)
        )
        self.assertEqual(searched, 1)
        # quota ran out at Beta: Gamma is still used from the cache, Delta isn't tried
        self.assertEqual(
            [p and p["uri"] for p in picks],
            ["spotify:track:a", None, "spotify:track:g", None],
        )
        self.assertEqual(calls["n"], 2)
        self.assertIn("alpha", json.loads(self.cache_path.read_text()))


class FakeDeezer:
    def __init__(self, fans, down=False):
        self.fans_by_isrc, self.down, self.calls = fans, down, []

    def fans(self, isrc, name):
        self.calls.append(isrc)
        if self.down:
            raise pl.requests.ConnectionError("down")
        return self.fans_by_isrc.get(isrc)


class RankTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cache = pl.TrackCache(Path(self.tmp.name) / "tracks.json")
        self.today = date(2026, 11, 28)
        self.track_lookups = []

        def handler(method, path, params, body):
            self.track_lookups.append(path)
            return Response(200, {"external_ids": {"isrc": "OLD1"}})

        self.sp = pl.Spotify(
            {"client_id": "c", "refresh_token": "r"}, FakeSession(handler)
        )

    def tearDown(self):
        self.tmp.cleanup()

    def entry(self, name, isrc="missing", **extra):
        found = {"uri": f"spotify:track:{name}", "track": "s", "artist": name}
        if isrc != "missing":
            found["isrc"] = isrc
        e = self.cache.put(name, found, self.today)
        e.update(extra)
        return e

    @patch.object(pl, "DEEZER_PAUSE", 0)
    def test_biggest_first_unknowns_last_ties_in_show_order(self):
        picks = [
            self.entry("Local", isrc=None),  # no ISRC: never ranked
            self.entry("Small", isrc="S"),
            self.entry("Old"),  # cached before ISRCs: one track lookup
            self.entry("Big", isrc="B"),
            self.entry("AlsoSmall", isrc="S2"),
        ]
        deezer = FakeDeezer({"S": 10, "OLD1": 500, "B": 90000, "S2": 10})
        ranked = pl.rank(self.sp, picks, self.cache, deezer, self.today)
        self.assertEqual(
            [p["artist"] for p in ranked], ["Big", "Old", "Small", "AlsoSmall", "Local"]
        )
        self.assertEqual(self.track_lookups, ["/tracks/Old"])
        saved = json.loads(self.cache.path.read_text())
        self.assertEqual((saved["old"]["isrc"], saved["old"]["fans"]), ("OLD1", 500))

    @patch.object(pl, "DEEZER_PAUSE", 0)
    def test_fans_are_rechecked_monthly_not_weekly(self):
        fresh = self.entry("A", isrc="A", fans=5, fans_checked="2026-11-21")
        old = self.entry("B", isrc="B", fans=5, fans_checked="2026-10-01")
        deezer = FakeDeezer({"A": 1, "B": 7})
        ranked = pl.rank(self.sp, [fresh, old], self.cache, deezer, self.today)
        self.assertEqual(deezer.calls, ["B"])
        self.assertEqual([p["artist"] for p in ranked], ["B", "A"])

    @patch.object(pl, "DEEZER_PAUSE", 0)
    def test_deezer_outage_keeps_cached_fans_and_stops_after_three_tries(self):
        picks = [self.entry(n, isrc=n) for n in "ABCDE"]
        picks[4]["fans"], picks[4]["fans_checked"] = 3, "2026-01-01"
        deezer = FakeDeezer({}, down=True)
        ranked = pl.rank(self.sp, picks, self.cache, deezer, self.today)
        self.assertEqual(len(deezer.calls), 3)
        self.assertEqual(ranked[0]["artist"], "E")  # last known count still ranks
        self.assertNotIn("fans_checked", picks[0])  # retried next week


class DeezerTest(unittest.TestCase):
    class Session:
        def __init__(self, bodies):
            self.bodies, self.urls = bodies, []

        def get(self, url, timeout=None):
            self.urls.append(url)
            return Response(
                200, self.bodies.get(url.replace(pl.DEEZER, ""), {"error": {}})
            )

    @patch.object(pl, "DEEZER_PAUSE", 0)
    def test_fans_of_the_named_contributor(self):
        session = self.Session(
            {
                "/track/isrc:X": {
                    "artist": {"id": 1, "name": "Famous"},
                    "contributors": [
                        {"id": 1, "name": "Famous"},
                        {"id": 2, "name": "Hell Beach"},
                    ],
                },
                "/artist/2": {"nb_fan": 1234},
            }
        )
        self.assertEqual(pl.Deezer(session).fans("X", "hell beach"), 1234)

    @patch.object(pl, "DEEZER_PAUSE", 0)
    def test_unknown_recording_or_other_artist_only_is_none(self):
        session = self.Session(
            {"/track/isrc:Y": {"artist": {"id": 1, "name": "Famous"}}}
        )
        self.assertIsNone(pl.Deezer(session).fans("Y", "Hell Beach"))
        self.assertIsNone(pl.Deezer(session).fans("NOPE", "Hell Beach"))


class PlaylistWriteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.cfg = {
            "name": "Test Calendar",
            "place": "Testville",
            "site": "test.example",
            "id": None,
        }
        self.data = {
            "events": [
                {"date": "2026-11-28", "time": "20:00", "artists": [f"Act {i}"]}
                for i in range(150)
            ]
        }

    def tearDown(self):
        self.tmp.cleanup()

    def run_refresh(self, playlists):
        writes = []

        def handler(method, path, params, body):
            if path == "/search":
                name = params["q"][len('artist:"') : -1]
                return Response(
                    200,
                    {"tracks": {"items": [track(name.replace(" ", ""), "s", name)]}},
                )
            if path == "/me":
                return Response(200, {"id": "me"})
            if path == "/me/playlists" and method == "GET":
                return Response(200, {"items": playlists, "next": None})
            if path == "/me/playlists" and method == "POST":
                writes.append(("create", body))
                return Response(201, {"id": "NEW"})
            writes.append((method, path, body))
            return Response(200, {"snapshot_id": "s"})

        sp = pl.Spotify({"client_id": "c", "refresh_token": "r"}, FakeSession(handler))
        with patch.object(pl, "SEARCH_PAUSE", 0):
            result = pl.refresh(
                self.cfg, self.data, 7, date(2026, 11, 28), sp, self.home
            )
        return result, writes

    def test_creates_then_writes_in_chunks(self):
        result, writes = self.run_refresh(playlists=[])
        self.assertEqual(result["id"], "NEW")
        self.assertEqual((result["tracks"], result["artists"]), (150, 150))
        self.assertEqual(writes[0][0], "create")
        self.assertTrue(writes[0][1]["public"])
        put, post, details = writes[1:]
        self.assertEqual(
            (put[0], put[1], len(put[2]["uris"])), ("PUT", "/playlists/NEW/items", 100)
        )
        self.assertEqual((post[0], len(post[2]["uris"])), ("POST", 50))
        self.assertEqual(details[1], "/playlists/NEW")
        self.assertIn(
            "150 artists playing Testville venues, Nov 28–Dec 4",
            details[2]["description"],
        )
        self.assertEqual(
            json.loads((self.home / "spotify-playlist.json").read_text())["id"], "NEW"
        )

    def test_reuses_my_playlist_with_the_same_name(self):
        theirs = {"id": "THEIRS", "name": "Test Calendar", "owner": {"id": "someone"}}
        mine = {"id": "MINE", "name": "Test Calendar", "owner": {"id": "me"}}
        result, writes = self.run_refresh(playlists=[theirs, mine])
        self.assertEqual(result["id"], "MINE")
        self.assertNotIn("create", [w[0] for w in writes])


class LoginTest(unittest.TestCase):
    def test_rotated_refresh_token_is_saved(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spotify.json"
            login = {"client_id": "c", "refresh_token": "old"}
            pl.save_login(login, path)
            session = FakeSession(
                lambda *a: Response(200, {"id": "me"}),
                {"access_token": "A", "refresh_token": "new"},
            )
            pl.Spotify(login, session, token_file=path).call("GET", "/me")
            self.assertEqual(json.loads(path.read_text())["refresh_token"], "new")
            self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")

    def test_refresh_uses_a_token_the_other_run_just_rotated(self):
        # After a sleep both calendars run at once; the second must not reuse the
        # refresh token the first one already traded in.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "spotify.json"
            pl.save_login({"client_id": "c", "refresh_token": "rotated"}, path)
            session = FakeSession(lambda *a: Response(200, {"id": "me"}))
            stale = {"client_id": "c", "refresh_token": "old"}
            pl.Spotify(stale, session, token_file=path).call("GET", "/me")
            self.assertEqual(session.calls[0][2]["refresh_token"], "rotated")

    def test_missing_login_skips_quietly(self):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(pl, "TOKEN_FILE", Path(tmp) / "none.json"),
        ):
            events = Path(tmp) / "events.json"
            events.write_text(json.dumps({"events": []}))
            with patch.object(pl, "load_login", lambda path=None: None):
                self.assertEqual(pl.main(["--events", str(events)]), 0)


if __name__ == "__main__":
    unittest.main()
