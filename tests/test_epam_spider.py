import gzip
import json
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from scrapy.http import HtmlResponse, Request, Response
from scrapy.exceptions import CloseSpider
from scrapy.downloadermiddlewares.redirect import RedirectMiddleware
from scrapy.settings import Settings

from djinni_scraper.adapters.epam_vacancy import vacancy_from_job, PROFILE
from djinni_scraper.spiders.epam import EpamSpider, SITEMAP
from scripts.run_epam_profile import outcome_from_stats

URL = "https://careers.epam.com/en/vacancy/data-engineer-bltabc123_en"
JOB = {
    "uid": "bltabc123", "name": "Data Engineer", "country": [{"name": "Ukraine"}],
    "city": None, "vacancy_type": "Remote", "seniority": "Middle",
    "seo": {"url": "/en/vacancy/data-engineer-bltabc123_en"},
    "category": {"requirements": ["2+ years of experience in data engineering", "3 years of Python"],
                 "nice_to_have": ["5 years of experience in AWS"]},
    "description": "<p>Build pipelines</p>", "skills": ["Python"]
}


@pytest.mark.parametrize("requirements,expected", [
    (["3+ years of experience"], 36), (["2-4 years"], 24),
    (["2 years", "4+ years of Spark"], None), (["more than 3 years"], None),
    (["Python proficiency"], None), (["1.5 years"], 18),
])
def test_explicit_experience(requirements, expected):
    job = deepcopy(JOB)
    job["category"]["requirements"] = requirements
    vacancy = vacancy_from_job(job, URL)
    if expected is None:
        assert vacancy is None
    else:
        assert vacancy.experience_months == expected
        assert vacancy.source == "epam"
        assert vacancy.source_vacancy_id == "bltabc123"
        assert vacancy.discovery_profiles == (PROFILE,)


@pytest.mark.parametrize("country,city,mode,expected", [
    ("Ukraine", None, "Remote", True),
    ("Poland", None, "Remote", False),
    ("Ukraine", "Lviv", "Office", True),
    ("Ukraine", "Lviv", "Hybrid", True),
    ("Ukraine", "Kyiv", "Office", False),
    ("Ukraine", None, "Office", False),
])
def test_location(country, city, mode, expected):
    job = deepcopy(JOB)
    job.update(country=[{"name": country}], city=[{"name": city, "country": {"name": country}}] if city else None,
               vacancy_type=mode)
    assert (vacancy_from_job(job, URL) is not None) is expected


def spider():
    instance = EpamSpider()
    instance.crawler = SimpleNamespace(stats=Mock())
    return instance


@pytest.mark.parametrize("compressed", [False, True])
def test_sitemap_discovery(compressed):
    source = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{URL}</loc></url><url><loc>{URL}</loc></url><url><loc>https://careers.epam.com/en/vacancy/python-engineer-blt123_en</loc></url></urlset>'.encode()
    response = Response(SITEMAP, body=gzip.compress(source) if compressed else source)
    instance = spider()
    requests = list(instance.parse(response))
    assert [r.url for r in requests] == [URL]
    instance.crawler.stats.set_value.assert_any_call("epam/detail_requests", 1)


def test_invalid_sitemap_fails_closed():
    with pytest.raises(CloseSpider):
        list(spider().parse(Response(SITEMAP, body=b"<html/>")))


def test_detail_emits_canonical_item():
    payload = {"page": "/vacancy/[jobId]", "props": {"pageProps": {"job": JOB}}}
    response = HtmlResponse(URL, body=f'<script id="__NEXT_DATA__">{json.dumps(payload)}</script>'.encode(), encoding="utf-8")
    items = list(spider().parse_detail(response))
    assert items[0]["canonical_snapshot_complete"] is True
    assert items[0]["canonical_vacancy"].source == "epam"


def test_runner_fails_closed():
    stats = {"finish_reason": "finished", "epam/search_requested": True, "epam/listing_completed": True,
             "epam/detail_requests": 2, "epam/detail_completed": 2, "epam/matches": 1, "item_scraped_count": 1}
    assert outcome_from_stats(stats)["success"]
    for failed in [{"epam/detail_completed": 1}, {"item_scraped_count": 0}, {"finish_reason": "shutdown"},
                   {"epam/infrastructure_failure": "request_failed"}, {"spider_exceptions/ValueError": 1}]:
        assert not outcome_from_stats(stats | failed)["success"]


def test_ukrainian_seo_url_does_not_change_english_sitemap_identity():
    job = deepcopy(JOB)
    job["seo"]["url"] = "/ua/vacancy/data-engineer-bltabc123_en"
    assert vacancy_from_job(job, URL).url == URL
    job["seo"]["url"] = "/ua/vacancy/data-engineer-bltwrong_en"
    with pytest.raises(ValueError):
        vacancy_from_job(job, URL)


@pytest.mark.parametrize("seniority,expected", [("Middle", True), ("Senior", True), ("Lead", False), ("Junior", False), (None, False)])
def test_structured_seniority(seniority, expected):
    job = deepcopy(JOB)
    job["seniority"] = seniority
    assert (vacancy_from_job(job, URL) is not None) is expected


@pytest.mark.parametrize("location", ["/en/jobs", "https://careers.epam.com/en/jobs"])
def test_permanent_redirect_to_jobs_is_unavailable(location):
    instance = spider()
    response = Response(URL, status=308, headers={"Location": location})
    assert list(instance.parse_detail(response, candidate_url=URL)) == []
    assert instance.checked == {URL}
    instance.crawler.stats.inc_value.assert_any_call("epam/detail_completed")
    instance.crawler.stats.inc_value.assert_any_call("epam/detail_unavailable")


@pytest.mark.parametrize("location", ["", "/en/jobs?x=1", "/en/login", "https://other.example/en/jobs"])
def test_other_permanent_redirect_fails_closed(location):
    instance = spider()
    response = Response(URL, status=308, headers={"Location": location})
    with pytest.raises(ValueError, match="Unexpected EPAM permanent redirect"):
        list(instance.parse_detail(response, candidate_url=URL))
    assert not instance.checked
    instance.crawler.stats.inc_value.assert_not_called()


def test_jobs_html_without_permanent_redirect_fails_closed():
    instance = spider()
    response = HtmlResponse("https://careers.epam.com/en/jobs",
                            body=b'<script id="__NEXT_DATA__">{"page":"/jobs"}</script>',
                            encoding="utf-8")
    with pytest.raises(ValueError, match="Unexpected EPAM page type"):
        list(instance.parse_detail(response, candidate_url=URL))
    assert not instance.checked


def test_sitemap_detail_requests_handle_308_before_redirect():
    instance = spider()
    source = f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"><url><loc>{URL}</loc></url></urlset>'
    request, = instance.parse(Response(SITEMAP, body=source.encode()))
    assert request.meta["handle_httpstatus_list"] == [308]
    middleware = RedirectMiddleware(Settings())
    middleware.crawler = instance.crawler
    middleware.crawler.spider = instance
    response = Response(URL, status=308, headers={"Location": "/en/jobs"}, request=request)
    assert middleware.process_response(request, response) is response


def test_runner_counts_unavailable_without_weakening_coverage():
    stats = {"finish_reason": "finished", "epam/search_requested": True, "epam/listing_completed": True,
             "epam/detail_requests": 2, "epam/detail_completed": 2, "epam/detail_unavailable": 1,
             "epam/matches": 1, "item_scraped_count": 1}
    assert outcome_from_stats(stats)["success"]
    assert outcome_from_stats(stats)["detail_unavailable"] == 1
    assert not outcome_from_stats(stats | {"epam/detail_completed": 1})["success"]
    assert not outcome_from_stats(stats | {"epam/detail_unavailable": 2})["success"]
    assert not outcome_from_stats(stats | {"epam/infrastructure_failure": "request_failed"})["success"]
