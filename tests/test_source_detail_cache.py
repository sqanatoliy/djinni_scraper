from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import sqlite3

from scrapy import Request

from djinni_scraper.persistence.detail_cache import DetailCache
from djinni_scraper.persistence.sqlite import SQLiteVacancyRepository, NotificationIntent
from djinni_scraper.spiders.dou import DouSpider
from scripts.run_dou_profile import outcome_from_stats as dou_outcome
from tests.test_dou_spider import _Stats, _html_response, _detail_requests, DETAIL_URL

NOW = datetime(2026, 11, 27, 12, tzinfo=timezone.utc)


def init_db(path):
    repo = SQLiteVacancyRepository(path)
    repo.open()
    repo.close()


def dou_spider(cache, profile):
    spider = DouSpider(profile, detail_cache=cache)
    spider.crawler = SimpleNamespace(stats=_Stats())
    return spider


def test_dou_cache_replays_complete_evidence_with_current_profile_and_no_duplicate_outbox(tmp_path):
    path = tmp_path / "state.db"
    init_db(path)
    cache = DetailCache(path, "dou", now=NOW)
    spider = dou_spider(cache, "dou-data-engineer-0-1")
    request = _detail_requests(list(spider.parse_listing(_html_response("listing_full.html"))))[0]
    item = request.cb_kwargs["listing_item"]
    cold = list(spider.parse_detail(_html_response("detail_full.html", url=DETAIL_URL), listing_item=item))[0]
    assert cache.publish()
    new_cache = DetailCache(path, "dou", now=NOW + timedelta(hours=1))
    new_spider = dou_spider(new_cache, "dou-data-engineer-1-3")
    item["listing_profile"] = "dou-data-engineer-1-3"
    warm = new_spider._detail_request(item)
    assert not isinstance(warm, Request)
    assert warm["canonical_snapshot_complete"] is True
    assert warm["canonical_vacancy"].source_vacancy_id == cold["canonical_vacancy"].source_vacancy_id
    assert warm["canonical_vacancy"].description == cold["canonical_vacancy"].description
    assert warm["canonical_vacancy"].discovery_profiles == ("dou-data-engineer-1-3",)
    assert new_spider.crawler.stats.get_value("dou/cache_hits") == 1
    repo = SQLiteVacancyRepository(path)
    repo.open()
    for row, profile in [(cold, "dou-data-engineer-0-1"), (warm, "dou-data-engineer-1-3")]:
        vacancy = row["canonical_vacancy"]
        repo.persist_observation(vacancy, observation_complete=True, observed_at=vacancy.scraped_at,
                                 notification_intent=NotificationIntent(profile_slug=profile, route="main"))
    repo.close()
    with sqlite3.connect(path) as db:
        assert db.execute("select count(*) from vacancies").fetchone()[0] == 1
        assert db.execute("select count(*) from vacancy_discoveries").fetchone()[0] == 2
        assert db.execute("select count(*) from notification_outbox").fetchone()[0] == 1
    assert not new_cache.publish()


def test_dou_runner_reject_missing_detail_or_persistence_and_allow_warm_only():
    d = {"dou/search_requested": True, "dou/listing_completed": True, "dou/xhr_completed": True,
         "dou/listing_job_cards": 2, "dou/cache_hits": 2, "item_scraped_count": 2}
    assert dou_outcome("dou-python-0-1", d).success
    assert not dou_outcome("dou-python-0-1", d | {"item_scraped_count": 1}).success
    assert not dou_outcome("dou-python-0-1", d | {"dou/cache_hits": 1}).success

def test_dou_cache_does_not_hide_republication_or_missing_date(tmp_path):
    path = tmp_path / "state.db"
    init_db(path)
    cache = DetailCache(path, "dou", now=NOW)
    spider = dou_spider(cache, "dou-data-engineer-0-1")
    request = _detail_requests(list(spider.parse_listing(_html_response("listing_full.html"))))[0]
    item = request.cb_kwargs["listing_item"]
    list(spider.parse_detail(_html_response("detail_full.html", url=DETAIL_URL), listing_item=item))
    assert cache.publish()
    warm = DetailCache(path, "dou", now=NOW + timedelta(hours=1))
    assert warm.lookup(item) is not None
    item["listing_date_text"] = "27 листопада 2026"
    assert warm.lookup(item) is None
    item["listing_date_text"] = None
    assert warm.lookup(item) is None


def test_deftech_cache_replay_retains_validated_surface_and_canonical_identity(tmp_path):
    from djinni_scraper.spiders.deftech_dou import DefTechDouSpider
    from tests.test_deftech_spider import _html_response as def_response, DETAIL_URL as DEF_URL

    path = tmp_path / "state.db"
    init_db(path)
    cache = DetailCache(path, "deftech", now=NOW)
    spider = DefTechDouSpider("deftech-data-engineer", detail_cache=cache)
    spider.crawler = SimpleNamespace(stats=_Stats())
    request = _detail_requests(list(spider.parse_listing(def_response("listing_data_engineer.html"))))[0]
    item = request.cb_kwargs["listing_item"]
    cold = list(spider.parse_detail(def_response("detail_374909.html", url=DEF_URL), listing_item=item))[0]
    assert cache.publish()
    warm_cache = DetailCache(path, "deftech", now=NOW + timedelta(hours=1))
    warm_spider = DefTechDouSpider("deftech-data-engineer", detail_cache=warm_cache)
    warm_spider.crawler = SimpleNamespace(stats=_Stats())
    warm = warm_spider._detail_request(item)
    assert warm["canonical_vacancy"].raw_source_metadata["source"] == cold["canonical_vacancy"].raw_source_metadata["source"]
    assert warm["canonical_vacancy"].url == cold["canonical_vacancy"].url
    assert warm["canonical_vacancy"].source_vacancy_id == "374909"
    assert warm_spider.crawler.stats.get_value("deftech/cache_hits") == 1
