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
from djinni_scraper.persistence.epam_cache import load_cache, publish_cache
from djinni_scraper.persistence.sqlite import PERSISTENCE_STATE_MUTATED_STAT
from djinni_scraper.spiders.epam import EpamSpider


def outcome_from_stats(stats):
    requested = stats.get("epam/detail_requests", 0)
    completed = stats.get("epam/detail_completed", 0)
    matches = stats.get("epam/matches", 0)
    unavailable = stats.get("epam/detail_unavailable", 0)
    persisted = stats.get("item_scraped_count", 0)
    candidate_count = stats.get("epam/candidate_count", requested)
    cache_hits = stats.get("epam/cache_hits", 0)
    success = (
        stats.get("finish_reason") == "finished"
        and stats.get("epam/search_requested") is True
        and stats.get("epam/listing_completed") is True
        and candidate_count == cache_hits + requested
        and requested == completed and matches == persisted
        and 0 <= unavailable <= completed and matches + unavailable <= completed
        and not stats.get("epam/infrastructure_failure")
        and not any(key.startswith(("spider_exceptions/", "item_error_count", "item_dropped_count")) for key in stats)
    )
    return {"profile": PROFILE, "success": success, "state_mutated": stats.get(PERSISTENCE_STATE_MUTATED_STAT) is True,
            "candidate_count": candidate_count, "cache_hits": cache_hits,
            "detail_requests": requested, "detail_completed": completed, "detail_unavailable": unavailable,
            "items_persisted": persisted}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", required=True, choices=[PROFILE])
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    args = parser.parse_args()
    settings = get_project_settings()
    process = CrawlerProcess(settings)
    crawler = process.create_crawler(EpamSpider)
    try:
        cache = load_cache(settings["VACANCY_DB_PATH"])
        process.crawl(crawler, profile=args.profile, cache=cache)
        process.start()
        stats = crawler.stats.get_stats()
    except Exception:
        stats = dict(crawler.stats.get_stats() if crawler.stats else {})
        stats["epam/infrastructure_failure"] = "runner_exception"
    result = outcome_from_stats(stats)
    if result["success"]:
        try:
            spider = crawler.spider
            if publish_cache(settings["VACANCY_DB_PATH"], spider.candidates, spider.checked, spider.started_at):
                stats[PERSISTENCE_STATE_MUTATED_STAT] = True
            result = outcome_from_stats(stats)
        except Exception:
            stats["epam/infrastructure_failure"] = "cache_publish_failed"
            result = outcome_from_stats(stats)
    if args.github_output:
        with open(args.github_output, "a", encoding="utf-8") as output:
            for key, value in result.items():
                output.write(f"{key}={str(value).lower()}\n")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["success"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
