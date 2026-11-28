"""Offline tests for site/build.py: price tidying and the events.json export."""

import importlib.util
import json
import os
import re
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from models import Event, Venue  # noqa: E402
from storage.database import Database  # noqa: E402
from utils.parallel import VenueResult  # noqa: E402


def load_build():
    # "site" is also a stdlib module name, so load the script by path.
    spec = importlib.util.spec_from_file_location(
        "site_build", ROOT / "site" / "build.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class PriceTest(unittest.TestCase):
    def setUp(self):
        self.price = load_build().price

    def test_tidies_ranges_and_cents(self):
        self.assertEqual(self.price("$25.00 - $30.00"), "$25–$30")
        self.assertEqual(self.price("$12.33 - $47.32"), "$12.33–$47.32")
        self.assertEqual(self.price("$12-$30"), "$12–$30")
        self.assertEqual(self.price("$20 at the door"), "$20 at the door")

    def test_free_and_missing(self):
        for cost in ("$0", "$0.00", "Free", "$0 - $0"):
            self.assertEqual(self.price(cost), "free", cost)
        self.assertIsNone(self.price(None))
        self.assertIsNone(self.price("  "))


class ExportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.build = load_build()
        self.db = Database(os.path.join(self.tmp.name, "site.db"))
        self.configs = [
            {
                "name": "Alpha Hall",
                "area": "Back Bay",
                "base_url": "https://alpha.example/",
                "calendar_path": "/shows",
            },
            {
                "name": "Beta Room",
                "area": "Union Square",
                "kind": "club",
                "city": "Somerville",
                "base_url": "https://beta.example",
                "calendar_path": "/",
                "home_url": "https://beta.home/",
            },
        ]
        today = date.today()
        for cfg in self.configs:
            self.db.save_venue(
                Venue(cfg["name"], cfg["base_url"], cfg["calendar_path"])
            )
        # save_events stores one venue's events per call
        self.db.save_events(
            [
                Event(
                    today + timedelta(days=2),
                    time(20, 0),
                    ["Headliner", "Opener"],
                    "Alpha Hall",
                    "https://alpha.example/1",
                    "$15.00",
                )
            ]
        )
        self.db.save_events(
            [
                Event(
                    today,
                    None,
                    ["Matinee"],
                    "Beta Room",
                    "https://beta.example/2",
                    "$0.00",
                ),
                Event(
                    today - timedelta(days=1),
                    time(21, 0),
                    ["Yesterday"],
                    "Beta Room",
                    "https://beta.example/3",
                ),
            ]
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_export_shape(self):
        results = {
            "Alpha Hall": VenueResult("Alpha Hall", "fresh", 1),
            "Beta Room": VenueResult("Beta Room", "error", error="HTTP 403"),
        }
        data = self.build.export(self.configs, self.db, results)

        self.assertEqual(
            [
                (
                    v["name"],
                    v["area"],
                    v["city"],
                    v["kind"],
                    v["url"],
                    v["shows"],
                    v["stale"],
                )
                for v in data["venues"]
            ],
            [
                # no city or kind configured: Boston, "other"
                (
                    "Alpha Hall",
                    "Back Bay",
                    "Boston",
                    "other",
                    "https://alpha.example/shows",
                    1,
                    False,
                ),
                # home_url wins over the scraped calendar for the link
                (
                    "Beta Room",
                    "Union Square",
                    "Somerville",
                    "club",
                    "https://beta.home/",
                    1,
                    True,
                ),
            ],
        )
        # past shows are left out; events point at venues by index, in date order
        self.assertEqual(
            [e["artists"] for e in data["events"]],
            [["Matinee"], ["Headliner", "Opener"]],
        )
        matinee, headliner = data["events"]
        self.assertEqual(
            (matinee["venue"], matinee["time"], matinee["price"]), (1, None, "free")
        )
        self.assertEqual(
            (headliner["venue"], headliner["time"], headliner["price"]),
            (0, "20:00", "$15"),
        )

    def test_no_scrape_marks_nothing_stale(self):
        data = self.build.export(self.configs, self.db, {})
        self.assertFalse(any(v["stale"] for v in data["venues"]))
        self.assertEqual(data["tracks"], {})  # no playlist cache yet: no previews

    def test_headliners_get_the_track_the_playlist_matched(self):
        cache = {  # site/playlist.py's search cache, keyed by its normalized name
            "headliner": {"uri": "spotify:track:abc", "isrc": "US1"},
            "opener": {"uri": "spotify:track:def", "isrc": "US2"},
            "matinee": {"uri": None, "checked": "2026-01-01"},
            "yesterday": {"uri": "spotify:track:old", "isrc": "US3"},
        }
        Path(self.tmp.name, "spotify-tracks.json").write_text(json.dumps(cache))
        data = self.build.export(self.configs, self.db, {})
        # openers, acts with no match, and past shows get no preview
        self.assertEqual(data["tracks"], {"Headliner": ["abc", "US1"]})

    def set_scraped(self, db, venue, when):
        with db.connect() as conn:
            conn.execute(
                "UPDATE venues SET last_scraped = ? WHERE name = ?",
                (when.isoformat(), venue),
            )

    def mac_scrape(self, file, artist, when):
        """Another machine's database holding one Beta Room show, scraped at `when`."""
        mac = Database(os.path.join(self.tmp.name, file))
        mac.save_venue(Venue("Beta Room", "https://beta.example", "/"))
        day = date.today() + timedelta(days=5)
        mac.save_events([Event(day, time(19), [artist], "Beta Room", "https://b/9")])
        self.set_scraped(mac, "Beta Room", when)
        return mac.db_path

    def test_hydrate_fills_an_unreachable_venue_from_a_newer_scrape(self):
        now = datetime.now()
        self.set_scraped(self.db, "Beta Room", now - timedelta(days=7))
        mac = self.mac_scrape("mac.db", "From The Mac", now - timedelta(hours=3))
        results = {
            "Alpha Hall": VenueResult("Alpha Hall", "fresh", 1),
            "Beta Room": VenueResult("Beta Room", "error", error="403"),
        }
        self.assertEqual(
            self.build.hydrate(self.configs, self.db, results, mac), ["Beta Room"]
        )
        data = self.build.export(self.configs, self.db, results)
        beta = data["venues"][1]
        self.assertFalse(beta["stale"])
        self.assertEqual(
            beta["checked"], (now - timedelta(hours=3)).isoformat(timespec="minutes")
        )
        # the Mac's listings replace the venue's old ones; Alpha Hall is untouched
        by_venue = sorted((e["venue"], e["artists"]) for e in data["events"])
        self.assertEqual(
            by_venue, [(0, ["Headliner", "Opener"]), (1, ["From The Mac"])]
        )

    def test_hydrate_skips_a_file_that_isnt_a_database(self):
        junk = Path(self.tmp.name) / "._mac.db"
        junk.write_bytes(b"\x00\x05\x16\x07\x00\x02\x00\x00Mac OS X        ")
        results = {"Beta Room": VenueResult("Beta Room", "error")}
        self.assertEqual(self.build.hydrate(self.configs, self.db, results, junk), [])
        self.assertFalse(results["Beta Room"].ok)

    def test_hydrate_ignores_older_scrapes_and_old_ones_stay_stale(self):
        now = datetime.now()
        results = {"Beta Room": VenueResult("Beta Room", "error")}
        self.set_scraped(self.db, "Beta Room", now - timedelta(days=1))
        older = self.mac_scrape("older.db", "Old News", now - timedelta(days=2))
        self.assertEqual(self.build.hydrate(self.configs, self.db, results, older), [])

        self.set_scraped(self.db, "Beta Room", now - timedelta(days=40))
        stale = self.mac_scrape("stale.db", "Still Newer", now - timedelta(days=20))
        self.assertEqual(
            self.build.hydrate(self.configs, self.db, results, stale), ["Beta Room"]
        )
        data = self.build.export(self.configs, self.db, results)
        self.assertTrue(data["venues"][1]["stale"])  # newer, but too old to count
        self.assertIn(["Still Newer"], [e["artists"] for e in data["events"]])


class VenueConfigTest(unittest.TestCase):
    def test_every_venue_has_a_known_kind_and_city(self):
        from venues_config import CITIES, DEFAULT_CITY, VENUE_KINDS, get_venues_config

        for cfg in get_venues_config():
            self.assertIn(cfg.get("kind"), VENUE_KINDS, cfg["name"])
            self.assertIn(cfg.get("city", DEFAULT_CITY), CITIES, cfg["name"])

    def test_kind_labels_match_the_page(self):
        from venues_config import VENUE_KINDS

        app = (ROOT / "site" / "public" / "app.js").read_text(encoding="utf-8")
        block = app[
            app.index("const KINDS = {") : app.index("};", app.index("const KINDS = {"))
        ]

        self.assertEqual(re.findall(r"(\w+):\s*\"", block), VENUE_KINDS)


if __name__ == "__main__":
    unittest.main()
