"""EPAM public sitemap and server-rendered vacancy pages; no private API."""
import gzip
import io
import json
import re
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit

import scrapy
from scrapy.exceptions import CloseSpider

from djinni_scraper.adapters.epam_vacancy import BASE, PROFILE, TITLE, vacancy_from_job

SITEMAP = BASE + "/sitemap.xml.gz"
DETAIL_PATH = re.compile(r"/en/vacancy/([a-z0-9-]+)-blt[a-z0-9]+_en")


class EpamSpider(scrapy.Spider):
    name = "epam"
    allowed_domains = ["careers.epam.com"]
    discovery_profile = PROFILE
    notification_route = "main"
    custom_settings = {"ROBOTSTXT_OBEY": True, "DOWNLOAD_DELAY": 2, "DOWNLOAD_TIMEOUT": 45,
                       "DOWNLOAD_MAXSIZE": 10_000_000, "USER_AGENT": "djinni_scraper",
                       "DOWNLOAD_HANDLERS": {"https": "scrapy.core.downloader.handlers.http11.HTTP11DownloadHandler"}}

    def __init__(self, profile=PROFILE, **kwargs):
        super().__init__(**kwargs)
        if profile != PROFILE:
            raise ValueError(f"Unknown EPAM profile: {profile}")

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
        urls = set()
        vacancy_count = 0
        for loc in root.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc"):
            url = loc.text or ""
            parts = urlsplit(url)
            match = DETAIL_PATH.fullmatch(parts.path)
            if parts.scheme != "https" or parts.netloc != "careers.epam.com" or parts.query or parts.fragment or not match:
                continue
            vacancy_count += 1
            if TITLE.search(match.group(1).replace("-", " ")):
                urls.add(url)
        if not vacancy_count:
            raise CloseSpider("epam_no_vacancy_urls")
        self.crawler.stats.set_value("epam/listing_completed", True)
        self.crawler.stats.set_value("epam/detail_requests", len(urls))
        for url in sorted(urls):
            yield scrapy.Request(url, callback=self.parse_detail, errback=self.errback)

    def parse_detail(self, response):
        payload = json.loads(response.css("script#__NEXT_DATA__::text").get())
        if payload["page"] != "/vacancy/[jobId]":
            raise ValueError("Unexpected EPAM page type")
        job = payload["props"]["pageProps"]["job"]
        vacancy = vacancy_from_job(job, response.url)
        self.crawler.stats.inc_value("epam/detail_completed")
        if vacancy is not None:
            self.crawler.stats.inc_value("epam/matches")
            yield {"canonical_vacancy": vacancy, "canonical_snapshot_complete": True}

    def errback(self, failure):
        self.crawler.stats.set_value("epam/infrastructure_failure", "request_failed")
        self.logger.error("EPAM public page request failed: %s", failure.request.url)
