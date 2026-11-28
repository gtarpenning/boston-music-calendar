import os
from pathlib import Path


def app_home() -> Path:
    """Directory holding the database and HTTP cache.

    Defaults to ~/.bosmusic so `bosmusic` sees the same pins and stars no
    matter which directory it runs from. Override with BOSMUSIC_HOME.
    """
    home = Path(os.environ.get("BOSMUSIC_HOME") or Path.home() / ".bosmusic").expanduser()
    home.mkdir(parents=True, exist_ok=True)
    return home


def default_db_path() -> Path:
    return app_home() / "bosmusic.db"


def default_cache_dir() -> Path:
    return app_home() / "cache"
