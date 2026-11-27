"""Disposable EPAM detail freshness index in the shared SQLite state.

The table is optional and versioned independently of canonical schema: absence
means cold start. Only a successful crawl publishes checked entries.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3

TABLE = "epam_detail_cache_v1"
MAX_AGE = timedelta(hours=24)


@dataclass(frozen=True)
class CacheEntry:
    lastmod: str
    checked_at: datetime

    def fresh(self, marker: str | None, now: datetime) -> bool:
        return bool(marker and marker == self.lastmod and
                    timedelta(0) <= now - self.checked_at < MAX_AGE)


def load_cache(path: str) -> dict[str, CacheEntry]:
    if not Path(path).is_file():
        return {}
    uri = Path(path).resolve().as_uri() + "?mode=ro"
    with sqlite3.connect(uri, uri=True) as connection:
        if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
            return {}
        rows = connection.execute(f"SELECT url, lastmod, checked_at FROM {TABLE}").fetchall()
    result = {}
    for url, marker, checked in rows:
        try:
            timestamp = datetime.fromisoformat(checked)
            if timestamp.tzinfo is not None:
                result[url] = CacheEntry(marker, timestamp)
        except (ValueError, TypeError):
            continue
    return result


def publish_cache(path: str, candidates: dict[str, str | None],
                  checked: set[str], now: datetime) -> bool:
    """Record complete live checks and prune disappeared candidates atomically."""
    with sqlite3.connect(path) as connection:
        connection.execute("BEGIN IMMEDIATE")
        exists = connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone()
        if not exists:
            connection.execute(f"CREATE TABLE {TABLE} (url TEXT PRIMARY KEY, lastmod TEXT NOT NULL, checked_at TEXT NOT NULL)")
        before = connection.total_changes
        previous = {row[0] for row in connection.execute(f"SELECT url FROM {TABLE}")}
        stale = previous - {url for url, marker in candidates.items() if marker}
        connection.executemany(f"DELETE FROM {TABLE} WHERE url=?", [(url,) for url in stale])
        records = [(url, candidates[url], now.astimezone(timezone.utc).isoformat())
                   for url in checked if candidates[url]]
        connection.executemany(f"INSERT INTO {TABLE}(url,lastmod,checked_at) VALUES (?,?,?) "
                               "ON CONFLICT(url) DO UPDATE SET lastmod=excluded.lastmod,checked_at=excluded.checked_at",
                               records)
        return not exists or connection.total_changes != before
