from datetime import datetime, timedelta, timezone
import sqlite3
from types import SimpleNamespace
from unittest.mock import Mock

from scrapy.http import Response

from djinni_scraper.persistence.epam_cache import CacheEntry, load_cache, publish_cache
from djinni_scraper.persistence.sqlite import SQLiteVacancyRepository
from djinni_scraper.spiders.epam import EpamSpider, SITEMAP
from scripts.validate_sqlite_state import validate_database
from scripts.run_epam_profile import outcome_from_stats

NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)
MARKER = "2026-11-25"
URL = "https://careers.epam.com/en/vacancy/data-engineer-blta_en"
NEW = "https://careers.epam.com/en/vacancy/senior-data-engineer-bltb_en"
LEAD = "https://careers.epam.com/en/vacancy/lead-data-engineer-bltc_en"


def test_optional_cache_round_trip_and_pruning(tmp_path):
    path = tmp_path / "state.db"
    repo = SQLiteVacancyRepository(path)
    repo.open()
    repo.close()
    assert load_cache(str(path)) == {}
    assert publish_cache(str(path), {URL: MARKER, NEW: MARKER}, {URL, NEW}, NOW)
    assert load_cache(str(path))[URL].fresh(MARKER, NOW)
    assert not publish_cache(str(path), {URL: MARKER, NEW: MARKER}, set(), NOW)
    assert publish_cache(str(path), {URL: MARKER}, set(), NOW)
    assert set(load_cache(str(path))) == {URL}
    assert validate_database(path, require_current_schema=True)[0]


def test_marker_change_missing_and_age():
    entry = CacheEntry(MARKER, NOW)
    assert entry.fresh(MARKER, NOW + timedelta(hours=23))
    assert not entry.fresh("2026-11-26", NOW)
    assert not entry.fresh(None, NOW)
    assert not entry.fresh(MARKER, NOW + timedelta(hours=24))
    assert not entry.fresh(MARKER, NOW - timedelta(minutes=1))


def test_sitemap_requests_only_uncached_and_non_lead():
    spider = EpamSpider(cache={URL: CacheEntry(MARKER, NOW)})
    spider.started_at = NOW
    spider.crawler = SimpleNamespace(stats=Mock())
    xml = '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + "".join(
        f"<url><loc>{url}</loc><lastmod>{MARKER}</lastmod></url>" for url in [URL, NEW, LEAD]
    ) + "</urlset>"
    requests = list(spider.parse(Response(SITEMAP, body=xml.encode())))
    assert [request.url for request in requests] == [NEW]
    spider.crawler.stats.set_value.assert_any_call("epam/cache_hits", 1)
    spider.crawler.stats.set_value.assert_any_call("epam/candidate_count", 2)


def test_warm_run_must_account_for_every_candidate():
    stats = {"finish_reason": "finished", "epam/search_requested": True, "epam/listing_completed": True,
             "epam/candidate_count": 2, "epam/cache_hits": 2}
    assert outcome_from_stats(stats)["success"]
    assert not outcome_from_stats(stats | {"epam/cache_hits": 1})["success"]
