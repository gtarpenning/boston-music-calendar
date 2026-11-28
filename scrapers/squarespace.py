"""Squarespace event collections, read through Squarespace's own JSON view.

Any Squarespace events page answers `?format=json` with an "upcoming" list
(title, startDate in epoch milliseconds, fullUrl, an HTML excerpt), so one
scraper covers every venue built on it. Used for The Lilypad, whose events
collection is its homepage. Titles are kept whole: small rooms bill one act
per night, and names like "Melissa Kassel & Tom Zicarelli Group" must not split.
"""

import html
import re
from datetime import datetime
from typing import List, Optional
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

from models import Event

from .base import LOCAL_TZ, BaseScraper

# Calendar placeholders that aren't shows
SKIP_TITLES = re.compile(r"\b(private event|closed)\b", re.I)


class SquarespaceScraper(BaseScraper):
    def scrape(self) -> List[Event]:
        data = self.fetch_json(self.find_calendar_url(), params={"format": "json"})
        return self.dedupe_events(e for e in self.parse_items(data.get("upcoming") or []) if e)

    def parse_events(self, html_content: str) -> List[Event]:
        # The JSON view is the source; scrape() never hands this an HTML page.
        return []

    def parse_items(self, items) -> List[Optional[Event]]:
        return [self._to_event(item) for item in items if isinstance(item, dict)]

    def _to_event(self, item: dict) -> Optional[Event]:
        title = self.clean_text(html.unescape(item.get("title") or "")).strip("* ")
        start = item.get("startDate")
        if not title or SKIP_TITLES.search(title) or not isinstance(start, (int, float)):
            return None
        when = datetime.fromtimestamp(start / 1000, ZoneInfo(LOCAL_TZ))
        excerpt = self.clean_text(html.unescape(re.sub(r"<[^>]+>", " ", item.get("excerpt") or "")))
        url = urljoin(self.venue.base_url, item.get("fullUrl") or "") if item.get("fullUrl") else self.find_calendar_url()
        return self.make_event(
            when.date(), when.time().replace(second=0, microsecond=0), [title], url,
            self.extract_price_from_text(excerpt),
        )
