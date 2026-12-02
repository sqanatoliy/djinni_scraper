"""EPAM public sitemap and server-rendered vacancy pages; no private API."""
import gzip
import io
import json
import re
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from urllib.parse import urlsplit, urljoin

import scrapy
from scrapy.exceptions import CloseSpider

from djinni_scraper.adapters.epam_vacancy import BASE, PROFILE, TITLE, vacancy_from_job

SITEMAP = BASE + "/sitemap.xml.gz"
EXCLUDED_TITLE_LEVEL = re.compile(r"^(?:lead|principal|chief|staff|architect)-")
DETAIL_PATH = re.compile(r"/en/vacancy/([a-z0-9-]+)-blt[a-z0-9]+_en")


class EpamSpider(scrapy.Spider):
    name = "epam"
    allowed_domains = ["careers.epam.com"]
    discovery_profile = PROFILE
    notification_route = "main"
    custom_settings = {"ROBOTSTXT_OBEY": True, "DOWNLOAD_DELAY": 2, "DOWNLOAD_TIMEOUT": 45,
                       "DOWNLOAD_MAXSIZE": 10_000_000, "USER_AGENT": "djinni_scraper",
                       "DOWNLOAD_HANDLERS": {"https": "scrapy.core.downloader.handlers.http11.HTTP11DownloadHandler"}}

    def __init__(self, profile=PROFILE, cache=None, **kwargs):
        super().__init__(**kwargs)
        if profile != PROFILE:
            raise ValueError(f"Unknown EPAM profile: {profile}")
        self.cache = cache or {}
        self.candidates = {}
        self.checked = set()
        self.started_at = datetime.now(timezone.utc)

    async def start(self):
        self.crawler.stats.set_value("epam/search_requested", True)
        yield scrapy.Request(SITEMAP, callback=self.parse, errback=self.errback)

    def parse(self, response):
        body = response.body
        if body.startswith(b"\x1f\x8b"):
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(10_000_001)
        if len(body) > 10_000_000:
            raise CloseSpider("epam_sitemap_too_large")
        root = ET.fromstring(body)
        if root.tag != "{http://www.sitemaps.org/schemas/sitemap/0.9}urlset":
            raise CloseSpider("epam_invalid_sitemap")
        urls = {}
        vacancy_count = 0
        namespace = "{http://www.sitemaps.org/schemas/sitemap/0.9}"
        for entry in root.findall(f"{namespace}url"):
            url = entry.findtext(f"{namespace}loc") or ""
            parts = urlsplit(url)
            match = DETAIL_PATH.fullmatch(parts.path)
            if parts.scheme != "https" or parts.netloc != "careers.epam.com" or parts.query or parts.fragment or not match:
                continue
            vacancy_count += 1
            slug = match.group(1)
            if not TITLE.search(slug.replace("-", " ")):
                continue
            if EXCLUDED_TITLE_LEVEL.match(slug) and not re.search(r"(?:^|-)(?:senior|middle)(?:-|$)", slug):
                continue
            marker = entry.findtext(f"{namespace}lastmod")
            if not marker or len(marker) > 64:
                marker = None
            if url in urls and urls[url] != marker:
                marker = None
            urls[url] = marker
        if not vacancy_count:
            raise CloseSpider("epam_no_vacancy_urls")
        self.candidates = urls
        requests = [url for url, marker in sorted(urls.items())
                    if url not in self.cache or not self.cache[url].fresh(marker, self.started_at)]
        self.crawler.stats.set_value("epam/listing_completed", True)
        self.crawler.stats.set_value("epam/candidate_count", len(urls))
        self.crawler.stats.set_value("epam/cache_hits", len(urls) - len(requests))
        self.crawler.stats.set_value("epam/detail_requests", len(requests))
        for url in requests:
            yield scrapy.Request(url, callback=self.parse_detail, errback=self.errback,
                                 cb_kwargs={"candidate_url": url},
                                 meta={"handle_httpstatus_list": [308]})

    def parse_detail(self, response, candidate_url=None):
        # EPAM permanently redirects unavailable vacancy URLs to its jobs index.
        # Inspect the original response so distinct vacancies cannot share a
        # redirected request (and be deduplicated by Scrapy).
        if response.status == 308:
            original = candidate_url or response.url
            location = response.headers.get("Location", b"").decode("ascii")
            if (original == response.url and original.startswith(BASE + "/")
                    and DETAIL_PATH.fullmatch(urlsplit(original).path)
                    and urljoin(original, location) == BASE + "/en/jobs"):
                self.checked.add(original)
                self.crawler.stats.inc_value("epam/detail_completed")
                self.crawler.stats.inc_value("epam/detail_unavailable")
                self.logger.info("EPAM vacancy unavailable (308 to jobs index): %s", original)
                return
            raise ValueError("Unexpected EPAM permanent redirect")
        payload = json.loads(response.css("script#__NEXT_DATA__::text").get())
        if payload["page"] != "/vacancy/[jobId]":
            raise ValueError("Unexpected EPAM page type")
        job = payload["props"]["pageProps"]["job"]
        vacancy = vacancy_from_job(job, response.url)
        self.checked.add(candidate_url or response.url)
        self.crawler.stats.inc_value("epam/detail_completed")
        if vacancy is not None:
            self.crawler.stats.inc_value("epam/matches")
            yield {"canonical_vacancy": vacancy, "canonical_snapshot_complete": True}

    def errback(self, failure):
        self.crawler.stats.set_value("epam/infrastructure_failure", "request_failed")
        self.logger.error("EPAM public page request failed: %s", failure.request.url)
