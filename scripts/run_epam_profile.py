#!/usr/bin/env python3
"""Run the EPAM profile with explicit completion and SQLite mutation outputs."""
import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scrapy.crawler import CrawlerProcess
from scrapy.utils.project import get_project_settings
from djinni_scraper.adapters.epam_vacancy import PROFILE
from djinni_scraper.persistence.sqlite import PERSISTENCE_STATE_MUTATED_STAT
from djinni_scraper.spiders.epam import EpamSpider


def outcome_from_stats(stats):
    requested = stats.get("epam/detail_requests", 0)
    completed = stats.get("epam/detail_completed", 0)
    matches = stats.get("epam/matches", 0)
    persisted = stats.get("item_scraped_count", 0)
    success = (
        stats.get("finish_reason") == "finished"
        and stats.get("epam/search_requested") is True
        and stats.get("epam/listing_completed") is True
        and requested == completed and matches == persisted
        and not stats.get("epam/infrastructure_failure")
        and not any(key.startswith(("spider_exceptions/", "item_error_count", "item_dropped_count")) for key in stats)
    )
    return {"profile": PROFILE, "success": success, "state_mutated": stats.get(PERSISTENCE_STATE_MUTATED_STAT) is True,
            "detail_requests": requested, "detail_completed": completed, "items_persisted": persisted}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=[PROFILE])
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    args = parser.parse_args()
    process = CrawlerProcess(get_project_settings())
    crawler = process.create_crawler(EpamSpider)
    try:
        process.crawl(crawler, profile=args.profile)
        process.start()
        stats = crawler.stats.get_stats()
    except Exception:
        stats = dict(crawler.stats.get_stats() if crawler.stats else {})
        stats["epam/infrastructure_failure"] = "runner_exception"
    result = outcome_from_stats(stats)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as output:
            for key, value in result.items():
                output.write(f"{key}={str(value).lower()}\n")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
