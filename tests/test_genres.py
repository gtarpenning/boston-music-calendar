"""Offline tests for site/genres.py: genre buckets, act names, and which source tags a show."""

import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import date, time, timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from models import Event  # noqa: E402
from scrapers.nineteenhz import Listing  # noqa: E402

spec = importlib.util.spec_from_file_location(
    "site_genres", ROOT / "site" / "genres.py"
)
gn = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gn)

DAY = date(2026, 12, 4)


def show(artists, venue="Bottom of the Hill", day=DAY):
    return Event(venue=venue, date=day, time=time(20), artists=artists, url="https://x")


class FakeDeezer:
    def __init__(self, known=None, fail=()):
        self.known, self.fail, self.asked = known or {}, set(fail), []

    def genres(self, name):
        self.asked.append(name)
        if name in self.fail:
            raise gn.LookupFailed("quota")
        return self.known.get(name, {})


class BucketTest(unittest.TestCase):
    def test_deezer_genres(self):
        cases = {
            "Alternative": "indie", "Rap/Hip Hop": "hip-hop", "Soul & Funk": "r&b",
            "Dance": "electronic", "Electro": "electronic", "Reggaeton": "latin",
            "Traditional Mexicano": "latin", "Brazilian Music": "latin",
            "African Music": "world", "Classical": "classical", "Metal": "metal",
            "Folk": "folk", "Country": "country", "Jazz": "jazz", "Blues": "blues",
            "Reggae": "reggae", "Pop": "pop", "Rock": "rock",
            "Kids": None, "Films/Games": None, "Christian": None,
        }  # fmt: skip
        for genre, want in cases.items():
            self.assertEqual(gn.bucket(genre), want, genre)

    def test_19hz_tags_that_look_like_other_genres(self):
        cases = {
            "Afro House": "electronic", "Trip-Hop": "electronic", "Pop EDM": "electronic",
            "Drum and Bass": "electronic", "Dancehall": "reggae", "Dubstep": "electronic",
            "Baile Funk": "latin", "Post-Punk": "goth", "Top 40": "pop", "Hip-Hop": "hip-hop",
            "Indie Dance": "electronic", "Afrobeats": "world",
        }  # fmt: skip
        for tag, want in cases.items():
            self.assertEqual(gn.bucket(tag), want, tag)

    def test_19hz_show_takes_its_most_common_tag(self):
        self.assertEqual(gn.tags_bucket(["Goth", "Darkwave", "Techno"]), "goth")
        self.assertEqual(
            gn.tags_bucket(["House", "Hip-Hop"]), "electronic"
        )  # tie: first
        self.assertEqual(gn.tags_bucket(["Hip-Hop", "House"]), "hip-hop")
        self.assertEqual(gn.tags_bucket(["Open Decks"]), "electronic")

    def test_theme_nights_by_the_genre_they_name(self):
        self.assertEqual(gn.title_bucket("Salsa Crazy Mondays"), "latin")
        self.assertEqual(
            gn.title_bucket("'WHEN THE LIGHTS ARE LOW' REGGAE SUNDAY"), "reggae"
        )
        self.assertEqual(
            gn.title_bucket("DOWNTOWN 81 MUTANT DISCO DANCE PARTY"), "electronic"
        )
        self.assertEqual(gn.title_bucket("Emo Night Karaoke"), "indie")
        self.assertIsNone(gn.title_bucket("Soul Coughing"))  # an act, not a soul night
        self.assertIsNone(gn.title_bucket("Metallica Tribute"))
        self.assertIsNone(gn.title_bucket("KRAZY FOR KARAOKE!"))

    def test_artist_takes_the_bucket_most_albums_share(self):
        self.assertEqual(
            gn.counts_bucket({"Pop": 4, "Dance": 3, "Electro": 3}), "electronic"
        )
        self.assertIsNone(gn.counts_bucket({"Kids": 2}))
        self.assertIsNone(gn.counts_bucket({}))


class ActNameTest(unittest.TestCase):
    def test_strips_billing_words(self):
        cases = {
            "An Evening With Rhiannon Giddens": "Rhiannon Giddens",
            "Noise Pop Presents: Wet Leg": "Wet Leg",
            "Khruangbin: A La Sala Tour": "Khruangbin",
            "Kaytranada w/ Special Guests": "Kaytranada",
            "Four Tet / Floating Points": "Four Tet",
            "Slow Joy/ aWannabe/ TBA": "Slow Joy",
            "MATINEE SHOW : KINK BUG + LOST PUPPY FOREVER": "KINK BUG",
            "Silent Civilian: feat. Jonny Santos": "Silent Civilian",
            "AC/DC": "AC/DC",
            "Bonobo (DJ Set)": "Bonobo",
            "Mdou Moctar Live": "Mdou Moctar",
            "Simon & Garfunkel": "Simon & Garfunkel",
            "The James Hunter Six with Special Guest Oscar Ladell": "The James Hunter Six",
            "Fred Hammond with Host Steven Parker": "Fred Hammond",
            "Tower of Power Residency": "Tower of Power",
            "The Girl with the Red Balloon": "The Girl with the Red Balloon",
        }
        for listed, want in cases.items():
            self.assertEqual(gn.act_name(listed), want, listed)

    def test_event_titles_are_not_looked_up(self):
        self.assertIsNone(gn.act_name("TBA"))
        self.assertIsNone(
            gn.act_name("A Very Long Holiday Party With All Your Favorite Local Bands")
        )


class DeezerTest(unittest.TestCase):
    def lookup(self, name, artists):
        """Deezer.genres(name) against a fake API that knows `artists` (name -> its
        albums' genre ids). Returns the genre counts and the names searched for."""
        searched = []
        names = list(artists)

        class Reply:
            def __init__(self, body):
                self.body = body

            def json(self):
                return self.body

        class Session:
            def get(self, url, timeout):
                if "/search/artist" in url:
                    q = unquote(url.split("q=")[1].split("&")[0])
                    searched.append(q)
                    hits = [n for n in names if n.lower() == q.lower()]
                    return Reply(
                        {"data": [{"id": names.index(n), "name": n} for n in hits]}
                    )
                albums = artists[names[int(url.split("/artist/")[1].split("/")[0])]]
                return Reply({"data": [{"genre_id": g} for g in albums]})

        with patch.object(gn.time, "sleep"):
            return gn.Deezer(Session()).genres(name), searched

    def test_ensemble_word_is_dropped_only_when_the_full_name_is_unknown(self):
        counts, searched = self.lookup(
            "Mike Stern Band", {"Mike Stern": [129, 129, 152]}
        )
        self.assertEqual(counts, {"Jazz": 2, "Rock": 1})
        self.assertEqual(searched, ["Mike Stern Band", "Mike Stern"])

        counts, searched = self.lookup(
            "Hiromi Trio", {"Hiromi Trio": [129], "Hiromi": [132]}
        )
        self.assertEqual((counts, searched), ({"Jazz": 1}, ["Hiromi Trio"]))

        counts, searched = self.lookup("DJ Quik with Band", {"DJ Quik": [116]})
        self.assertEqual((counts, searched[-1]), ({"Rap/Hip Hop": 1}, "DJ Quik"))
        counts, searched = self.lookup("Jack Kays and his Band", {})
        self.assertEqual(searched, ["Jack Kays and his Band", "Jack Kays"])

        self.assertEqual(
            self.lookup("Nobody Quartet", {}), ({}, ["Nobody Quartet", "Nobody"])
        )
        self.assertEqual(self.lookup("Nobody", {}), ({}, ["Nobody"]))


class TagTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.cache = Path(self.dir.name) / gn.CACHE_NAME

    def tearDown(self):
        self.dir.cleanup()

    def tag(self, events, configs=(), listings=(), deezer=None, **kw):
        return gn.tag(
            events,
            list(configs),
            list(listings),
            self.cache,
            deezer,
            log=lambda m: None,
            **kw,
        )

    def test_venue_then_19hz_then_deezer(self):
        events = [
            show(["Some Soloist"], venue="Davies Symphony Hall"),
            show(["Club Night"], venue="Public Works"),
            show(["Wet Leg"]),
        ]
        configs = [{"name": "Davies Symphony Hall", "genre": "classical"}]
        listings = [
            Listing(
                "Club Night",
                "Public Works",
                DAY,
                None,
                time(22),
                None,
                None,
                ("Techno",),
            )
        ]
        dz = FakeDeezer({"Wet Leg": {"Alternative": 3}})
        self.assertEqual(
            self.tag(events, configs, listings, dz),
            ["classical", "electronic", "indie"],
        )
        self.assertEqual(
            dz.asked, ["Wet Leg"]
        )  # only acts nothing else tagged are looked up

    def test_a_found_act_beats_the_billing_words(self):
        events = [show(["Soul Coughing"]), show(["Salsa Crazy Mondays"])]
        dz = FakeDeezer({"Soul Coughing": {"Alternative": 4}})
        self.assertEqual(self.tag(events, deezer=dz), ["indie", "latin"])

    def test_comedy_and_karaoke_get_no_genre(self):
        events = [show(["Thunder Clap: Comedy Show"]), show(["Heavy Metal Karaoke"])]
        dz = FakeDeezer({"Thunder Clap": {"Alternative": 3}})
        self.assertEqual(self.tag(events, deezer=dz), [None, None])
        self.assertEqual(dz.asked, [])

    def test_next_act_only_when_the_headliner_is_unknown(self):
        events = [
            show(["Unknown Local", "Wet Leg"]),
            show(["Bonobo", "Someone"], day=DAY + timedelta(1)),
        ]
        dz = FakeDeezer({"Wet Leg": {"Alternative": 1}, "Bonobo": {"Electro": 5}})
        self.assertEqual(self.tag(events, deezer=dz), ["indie", "electronic"])
        self.assertEqual(dz.asked, ["Unknown Local", "Bonobo", "Wet Leg"])

    def test_cache_is_reused_and_misses_are_rechecked_later(self):
        events = [show(["Wet Leg"]), show(["Nobody Knows"])]
        dz = FakeDeezer({"Wet Leg": {"Alternative": 1}})
        self.tag(events, deezer=dz)
        again = FakeDeezer()
        self.assertEqual(self.tag(events, deezer=again), ["indie", None])
        self.assertEqual(again.asked, [])  # both cached, the miss is recent

        data = json.loads(self.cache.read_text())
        data["nobodyknows"]["checked"] = (
            date.today() - timedelta(gn.RECHECK_MISS_DAYS)
        ).isoformat()
        self.cache.write_text(json.dumps(data))
        self.tag(events, deezer=again)
        self.assertEqual(again.asked, ["Nobody Knows"])

    def test_offline_build_uses_the_cache_only(self):
        self.assertEqual(self.tag([show(["Wet Leg"])]), [None])
        self.assertFalse(self.cache.exists())

    def test_failures_are_not_cached_and_stop_lookups(self):
        names = [f"Band {c}" for c in "ABCDE"]
        dz = FakeDeezer(fail=names)
        self.tag(
            [show([n], day=DAY + timedelta(i)) for i, n in enumerate(names)], deezer=dz
        )
        self.assertEqual(len(dz.asked), gn.MAX_FAILURES)
        self.assertEqual(json.loads(self.cache.read_text()), {})

    def test_time_budget(self):
        dz = FakeDeezer()
        self.tag([show(["Wet Leg"])], deezer=dz, budget=-1)
        self.assertEqual(dz.asked, [])


if __name__ == "__main__":
    unittest.main()
