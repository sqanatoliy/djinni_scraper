from datetime import timedelta
from types import SimpleNamespace

from scrapy import Request

from djinni_scraper.persistence.detail_cache import DetailCache
from djinni_scraper.spiders.djinni import DjinniSpider
from scripts.run_djinni_profile import outcome_from_stats as djinni_outcome
from tests.test_dou_spider import _Stats
from tests.test_djinni_detail_parser import detail_response, listing_item
from tests.test_source_detail_cache import NOW, init_db


def djinni_spider(cache, profile):
    spider = DjinniSpider(profile, detail_cache=cache)
    spider.crawler = SimpleNamespace(stats=_Stats())
    return spider


def test_changed_date_description_and_expired_cache_force_detail(tmp_path):
    path = tmp_path / "state.db"
    init_db(path)
    cache = DetailCache(path, "djinni", now=NOW)
    item = listing_item()
    spider = djinni_spider(cache, "python")
    cold = list(spider.parse_job_detail(detail_response("job_detail_full.html"), item))[0]
    assert cache.publish()
    warm_cache = DetailCache(path, "djinni", now=NOW + timedelta(hours=1))
    warm_spider = djinni_spider(warm_cache, "python")
    warm = warm_spider._detail_request(item)
    assert warm["canonical_vacancy"].source_vacancy_id == cold["canonical_vacancy"].source_vacancy_id
    assert warm["canonical_vacancy"].description == cold["canonical_vacancy"].description
    assert warm_spider.crawler.stats.get_value("djinni/cache_hits") == 1
    item["listing_published_at"] = "14:01 27.11.2026"
    assert isinstance(warm_spider._detail_request(item), Request)
    item["listing_published_at"] = "14:01 12.08.2026"
    item["listing_description"] = "changed"
    assert isinstance(warm_spider._detail_request(item), Request)
    expired = DetailCache(path, "djinni", now=NOW + timedelta(hours=24))
    assert expired.lookup(listing_item()) is None
    assert DetailCache(path, "deftech", now=NOW).lookup({"url": item["url"], "listing_date_text": "2026-11-27"}) is None



def test_djinni_runner_rejects_missing_detail_or_persistence_and_allows_warm_only():
    j = {"djinni/authenticated": True, "djinni/search_requested": True, "djinni/listing_completed": True,
         "djinni/listing_job_cards": 2, "djinni/cache_hits": 2, "item_scraped_count": 2}
    assert djinni_outcome("python", j).success
    assert not djinni_outcome("python", j | {"item_scraped_count": 1}).success
    assert not djinni_outcome("python", j | {"djinni/cache_hits": 1}).success

def test_redirect_diagnostics_do_not_change_request_or_log_queries(tmp_path):
    from scrapy.http import HtmlResponse
    spider = djinni_spider(DetailCache(tmp_path / "state.db", "djinni"), "python")
    final = "https://djinni.co/jobs/842583-strong-junior-middle-ai-engineer/"
    request = Request(final, meta={"redirect_urls": [final.rstrip("/")]})
    spider._record_detail_redirect(HtmlResponse(final, request=request, body=b"", encoding="utf-8"))
    assert spider.crawler.stats.get_value("djinni/detail_redirect/trailing_slash") == 1
