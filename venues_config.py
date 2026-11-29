#!/usr/bin/env python3
"""
Centralized venue configuration for the Boston Music Calendar.

This configuration is used by:
- cli.py for scraping and calendar display
- `bosmusic doctor` for live scraper health checks
- site/build.py for the website
- tests/ for fixture-driven parser tests

Adding a venue usually means picking the platform scraper that matches its
site (TicketWeb, JSON-LD, DICE, Squarespace, AEG, SeeTickets, Rockhouse)
and adding an entry here with its kind, city and area (see VENUE_KINDS);
write a dedicated scraper only for one-off sites.
"""

import unicodedata

from scrapers import (
    AegJsonScraper,
    AegPageScraper,
    DiceScraper,
    JsonLdScraper,
    NineteenHzScraper,
    SquarespaceScraper,
    TicketWebScraper,
    TicketWebVenueScraper,
)

# Number of venues to scrape in parallel
DEFAULT_MAX_WORKERS = 8

# Every venue has a "kind" (the website's type filter, in this order):
#   bar    a bar with a stage          club   a dance club
#   small  rooms up to ~600 people     mid    ~600-1,500
#   large  ~1,500 and up               arena  arenas and stadiums
#   other  arts and community spaces
# and a "city" (the website's city filter; all cities are shown by default).
VENUE_KINDS = ["bar", "club", "small", "mid", "large", "arena", "other"]
CITIES = ["Boston", "Cambridge", "Somerville"]
DEFAULT_CITY = "Boston"


VENUES_CONFIG = [
    # --- Cambridge -----------------------------------------------------------
    {
        "name": "The Middle East",
        "area": "Central Square",
        "kind": "small",
        "city": "Cambridge",
        "base_url": "https://mideastclub.com",
        # Upstairs, Downstairs, Corner/Bakery and ZuZu; Sonia is listed on its own
        "calendar_path": "/",
        "scraper_class": TicketWebScraper.for_room("Middle East"),
    },
    {
        "name": "Sonia",
        "area": "Central Square",
        "kind": "small",
        "city": "Cambridge",
        "base_url": "https://mideastclub.com",
        "calendar_path": "/",
        "home_url": "https://mideastclub.com",
        "scraper_class": TicketWebScraper.for_room("Sonia"),
    },
    {
        "name": "The Sinclair",
        "area": "Harvard Square",
        "kind": "small",
        "city": "Cambridge",
        "base_url": "https://www.sinclaircambridge.com",
        "calendar_path": "/",
        "scraper_class": AegPageScraper,
    },
    {
        "name": "Lizard Lounge",
        "area": "Harvard Square",
        "kind": "bar",
        "city": "Cambridge",
        "base_url": "https://lizardloungeclub.com",
        # month view; its JSON-LD covers the rest of this month
        "calendar_path": "/calendar/",
        "scraper_class": JsonLdScraper,
    },
    {
        "name": "The Lilypad",
        "area": "Inman Square",
        "kind": "small",
        "city": "Cambridge",
        "base_url": "https://www.lilypadinman.com",
        "calendar_path": "/",
        "scraper_class": SquarespaceScraper,
    },
    # Jazz clubs whose own sites link to their TicketWeb venue page. A venue's
    # "genre" tags every show there (site/genres.py).
    {
        "name": "Regattabar",
        "area": "Harvard Square",
        "kind": "small",
        "city": "Cambridge",
        "genre": "jazz",
        "base_url": "https://www.ticketweb.com",
        "calendar_path": "/venue/regattabar-cambridge-ma/748814",
        "home_url": "https://www.regattabarjazz.com",
        "scraper_class": TicketWebVenueScraper,
    },
    # --- Somerville ------------------------------------------------------------
    {
        "name": "ONCE Somerville",
        "area": "Boynton Yards",
        "kind": "small",
        "city": "Somerville",
        "base_url": "https://oncesomerville.com",
        "calendar_path": "/",
        "scraper_class": DiceScraper,
    },
    # --- Boston ----------------------------------------------------------------
    {
        "name": "House of Blues Boston",
        "area": "Fenway",
        "kind": "large",
        "city": "Boston",
        "base_url": "https://boston.houseofblues.com",
        "calendar_path": "/shows",
        "scraper_class": JsonLdScraper,
    },
    {
        "name": "Roadrunner",
        "area": "Brighton",
        "kind": "large",
        "city": "Boston",
        "base_url": "https://www.roadrunnerboston.com",
        "calendar_path": "/",
        "scraper_class": AegJsonScraper,
    },
    {
        "name": "Scullers Jazz Club",
        "area": "Allston",
        "kind": "small",
        "city": "Boston",
        "genre": "jazz",
        "base_url": "https://www.ticketweb.com",
        "calendar_path": "/venue/scullers-jazz-club-boston-ma/18647",
        "home_url": "https://scullersjazz.com",
        "scraper_class": TicketWebVenueScraper,
    },
    # Clubs without a readable calendar of their own, read from 19hz.info.
    # home_url is what the website links to (the calendar URL is 19hz's page).
    {
        "name": "Royale",
        "area": "Theater District",
        "kind": "club",
        "city": "Boston",
        "base_url": "https://19hz.info",
        "calendar_path": "/eventlisting_Massachusetts.php",
        "home_url": "https://royaleboston.com",
        "scraper_class": NineteenHzScraper,
    },
    {
        "name": "Big Night Live",
        "area": "West End",
        "kind": "club",
        "city": "Boston",
        "base_url": "https://19hz.info",
        "calendar_path": "/eventlisting_Massachusetts.php",
        "home_url": "https://bignightlive.com",
        "scraper_class": NineteenHzScraper,
    },
    {
        "name": "The Grand",
        "area": "Seaport",
        "kind": "club",
        "city": "Boston",
        "base_url": "https://19hz.info",
        "calendar_path": "/eventlisting_Massachusetts.php",
        "home_url": "https://www.thegrandboston.com",
        "scraper_class": NineteenHzScraper,
    },
    {
        "name": "Bijou",
        "area": "Theater District",
        "kind": "club",
        "city": "Boston",
        "base_url": "https://19hz.info",
        "calendar_path": "/eventlisting_Massachusetts.php",
        "home_url": "https://www.bijouboston.com",
        "scraper_class": NineteenHzScraper,
    },
]


def fold(text: str) -> str:
    """Lowercase and strip accents so 'cafe' matches 'Café du Nord'."""
    normalized = unicodedata.normalize("NFKD", text)
    return "".join(c for c in normalized if not unicodedata.combining(c)).lower()


def _starred_names():
    from storage import Database

    return set(Database().get_starred_venues())


def get_enabled_venues():
    """Get list of enabled venue configurations with starred status"""
    starred = _starred_names()
    venues = []
    for venue in VENUES_CONFIG:
        if venue.get("enabled", True):
            venue_copy = venue.copy()
            venue_copy["starred"] = venue["name"] in starred
            venues.append(venue_copy)
    return venues


def get_venue_by_name(name: str):
    """Get venue configuration by exact (accent/case-insensitive) name with starred status"""
    target = fold(name)
    for venue in VENUES_CONFIG:
        if fold(venue["name"]) == target:
            venue_copy = venue.copy()
            venue_copy["starred"] = venue["name"] in _starred_names()
            return venue_copy
    return None


def _ensure_venue_row(venue_config):
    """Starring needs a venues row even before the venue was ever scraped."""
    from models import Venue
    from storage import Database

    Database().save_venue(
        Venue(
            venue_config["name"],
            venue_config["base_url"],
            venue_config.get("calendar_path", "/"),
        )
    )


def star_venue(venue_name: str):
    """Star a venue"""
    from storage import Database

    venue = get_venue_by_name(venue_name)
    if not venue:
        return False, f"Venue '{venue_name}' not found"

    db = Database()
    if db.is_venue_starred(venue["name"]):
        return True, f"'{venue['name']}' is already starred"

    _ensure_venue_row(venue)
    if db.star_venue(venue["name"]):
        return True, f"Starred '{venue['name']}'"
    return False, f"Failed to star '{venue['name']}'"


def unstar_venue(venue_name: str):
    """Unstar a venue"""
    from storage import Database

    venue = get_venue_by_name(venue_name)
    if not venue:
        return False, f"Venue '{venue_name}' not found"

    db = Database()
    if not db.is_venue_starred(venue["name"]):
        return True, f"'{venue['name']}' was not starred"

    if db.unstar_venue(venue["name"]):
        return True, f"Unstarred '{venue['name']}'"
    return False, f"Failed to unstar '{venue['name']}'"


def get_starred_venues():
    """Get list of starred venue names"""
    from storage import Database

    return Database().get_starred_venues()


def get_venue_names():
    """Get list of all venue names"""
    return [venue["name"] for venue in VENUES_CONFIG]


def get_venues_config():
    """Get all venue configurations"""
    return VENUES_CONFIG
