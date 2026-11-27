"""Optional, versioned detail cache; canonical rows remain authoritative."""
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit, urlunsplit

TABLE = "source_detail_cache_v1"
TTL = timedelta(hours=24)
FIELDS = {
    "dou": ("title", "company", "listing_date_text", "listing_salary_text",
            "listing_locations_text", "listing_description"),
    "deftech": ("title", "company", "listing_date_text", "listing_salary_text",
                "listing_locations_text", "listing_description"),
    "djinni": ("title", "company", "listing_published_at", "listing_description", "tags"),
}


def _key(source, item):
    parsed = urlsplit(item["url"])
    url = urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path.rstrip("/"), "", ""))
    date_field = "listing_published_at" if source == "djinni" else "listing_date_text"
    if not item.get(date_field) or item.get(date_field) == "Not specified":
        return None
    fingerprint = sha256(json.dumps([item.get(field) for field in FIELDS[source]],
                                    ensure_ascii=False, sort_keys=True).encode()).hexdigest()
    return source, url, fingerprint


@dataclass(frozen=True)
class Entry:
    fingerprint: str
    checked_at: datetime
    payload: dict


class DetailCache:
    """Reads once per run, stages only complete detail evidence, commits on success."""

    def __init__(self, path, source, *, now=None):
        self.path = str(path)
        self.source = source
        self.now = now or datetime.now(timezone.utc)
        self.entries = {}
        self.pending = {}
        if Path(path).is_file():
            uri = Path(path).resolve().as_uri() + "?mode=ro"
            connection = sqlite3.connect(uri, uri=True)
            try:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (TABLE,)).fetchone():
                    for url, fingerprint, checked_at, payload in connection.execute(
                        f"SELECT url,fingerprint,checked_at,payload FROM {TABLE} WHERE source=?", (source,)
                    ):
                        try:
                            timestamp = datetime.fromisoformat(checked_at)
                            value = json.loads(payload)
                            if timestamp.tzinfo is not None and isinstance(value, dict):
                                self.entries[url] = Entry(fingerprint, timestamp, value)
                        except (ValueError, TypeError):
                            continue
            finally:
                connection.close()

    def lookup(self, item):
        key = _key(self.source, item)
        if key is None:
            return None
        _, url, fingerprint = key
        entry = self.entries.get(url)
        if entry and entry.fingerprint == fingerprint and timedelta(0) <= self.now - entry.checked_at < TTL:
            return dict(entry.payload)
        return None

    def remember(self, item, payload):
        key = _key(self.source, item)
        if key is not None:
            _, url, fingerprint = key
            self.pending[url] = (fingerprint, json.dumps(payload, ensure_ascii=False, sort_keys=True))

    def publish(self):
        if not self.pending:
            return False
        with sqlite3.connect(self.path) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute(f"""CREATE TABLE IF NOT EXISTS {TABLE} (
                source TEXT NOT NULL, url TEXT NOT NULL, fingerprint TEXT NOT NULL,
                checked_at TEXT NOT NULL, payload TEXT NOT NULL, PRIMARY KEY(source,url))""")
            # Bound cache growth. Expired records are never authoritative.
            cutoff = (self.now - TTL).astimezone(timezone.utc).isoformat()
            connection.execute(f"DELETE FROM {TABLE} WHERE checked_at < ?", (cutoff,))
            connection.executemany(f"""INSERT INTO {TABLE}(source,url,fingerprint,checked_at,payload)
                VALUES (?,?,?,?,?) ON CONFLICT(source,url) DO UPDATE SET
                fingerprint=excluded.fingerprint, checked_at=excluded.checked_at, payload=excluded.payload""",
                [(self.source, url, fingerprint, self.now.astimezone(timezone.utc).isoformat(), payload)
                 for url, (fingerprint, payload) in self.pending.items()])
        return True
