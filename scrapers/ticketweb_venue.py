"""A club's venue page on ticketweb.com, for clubs whose own site only links there.

ticketweb.com/venue/<slug>/<id> carries each upcoming show as schema.org
JSON-LD, so this is the JSON-LD scraper plus one fix: these clubs type names
in capitals ("CYRUS CHESTNUT"), which are recased ("Cyrus Chestnut"). Used
for Scullers and Regattabar. (Not the TicketWeb WordPress plugin, which
scrapers/ticketweb.py reads from a venue's own site.)
"""

import re
from typing import List

from models import Event

from .jsonld import JsonLdScraper

# left alone when a name in capitals is recased ("DJ", "II"); small words are
# lowercased inside one ("Amanda Carr and the Ken Clark Organ Trio")
KEEP_CAPS = {"DJ", "MC", "II", "III", "IV", "USA", "UK", "NYC", "R&B", "BBQ"}
SMALL_WORDS = {"a", "an", "and", "at", "by", "feat", "feat.", "for", "in", "of", "on", "the", "to", "with", "w/"}  # fmt: skip
LETTERS = re.compile(r"[^\W\d_]+(?:'[^\W\d_]+)?")  # "JETÉ", "MELBA'S", each part of "JEAN-LUC"


def shouting(words) -> bool:
    """Every word in capitals, bar small ones ("AMANDA CARR and the KEN CLARK ORGAN TRIO")."""
    return any(w.isupper() for w in words) and all(
        w.isupper() or w.lower() in SMALL_WORDS or not LETTERS.search(w) for w in words
    )


def recase(name: str) -> str:
    """'CYRUS CHESTNUT' -> 'Cyrus Chestnut'; names not in capitals are left as written."""
    if not shouting(name.split()):
        return name
    words = []
    for i, word in enumerate(name.split()):
        if word in KEEP_CAPS:
            words.append(word)
        elif i and word.lower() in SMALL_WORDS:
            words.append(word.lower())
        else:
            word = LETTERS.sub(lambda m: m[0].capitalize(), word)  # "Melba's", "O'brien"
            words.append(re.sub(r"\b(O'|Mc)([a-z])", lambda m: m[1] + m[2].upper(), word))
    return " ".join(words)


class TicketWebVenueScraper(JsonLdScraper):
    def parse_events(self, html_content: str) -> List[Event]:
        events = super().parse_events(html_content)
        for event in events:
            event.artists = self.dedupe_artists(recase(a) for a in event.artists)
        return events
