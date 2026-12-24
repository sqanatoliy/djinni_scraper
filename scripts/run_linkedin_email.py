#!/usr/bin/env python3
"""Read LinkedIn job-alert EML files or optional authenticated Gmail input.

Default is dry run. No Telegram delivery in this entry point.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from djinni_scraper.adapters.linkedin_alert import PROFILE, vacancy_from_card
from djinni_scraper.notifications.routing import MAIN_ROUTE
from djinni_scraper.parsers.linkedin_alert import AlertParseError, parse_alert
from djinni_scraper.parsers.linkedin_gmail import GmailAlertError, fetch_alerts, refresh_access_token
from djinni_scraper.persistence.sqlite import NotificationIntent, SQLiteVacancyRepository


# First forwarding filter was saved at 19:29 UTC, 23 December.
# Seven-day overlap covers delayed/missed hourly polls without relying on
# workflow enablement time. Persistent vacancy IDs deduplicate repeat reads.
FORWARDING_START = datetime(2026, 12, 23, 19, 29, tzinfo=timezone.utc)
LOOKBACK = timedelta(days=7)


def scheduled_since(now: datetime) -> datetime:
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("Scheduled time must be timezone-aware")
    return max(FORWARDING_START, now.astimezone(timezone.utc) - LOOKBACK)


def emit_result(result: dict, github_output: str | None) -> int:
    if github_output:
        with open(github_output, "a", encoding="utf-8") as output:
            for key in ("success", "state_mutated", "jobs", "persisted", "notification_enqueued"):
                output.write(f"{key}={str(result[key]).lower()}\n")
    print(json.dumps(result, sort_keys=True))
    return 0 if result["success"] else 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("eml", nargs="*", type=Path)
    parser.add_argument("--gmail-since", help="Fetch Gmail since ISO-8601 timestamp with UTC offset")
    parser.add_argument("--scheduled", action="store_true", help="Refresh scoped OAuth and use the overlapping scheduled window")
    parser.add_argument("--github-output", default=os.environ.get("GITHUB_OUTPUT"))
    parser.add_argument("--db", type=Path)
    parser.add_argument("--persist", action="store_true", help="Persist incomplete snapshots and outbox intents")
    args = parser.parse_args()
    if sum(map(bool, (args.eml, args.gmail_since, args.scheduled))) != 1:
        parser.error("choose exported EML input, --gmail-since, or --scheduled")
    if args.persist and args.db is None:
        parser.error("--persist requires an explicit --db")
    if args.db is not None and not args.persist:
        parser.error("--db requires --persist")

    cards = {}
    try:
        if args.scheduled:
            since = scheduled_since(datetime.now(timezone.utc))
            token = refresh_access_token(
                os.environ.get("LINKEDIN_GMAIL_OAUTH_JSON", ""),
                os.environ.get("LINKEDIN_GMAIL_EXPECTED_ACCOUNT", ""),
            )
            messages = fetch_alerts(token, since)
        elif args.gmail_since:
            try:
                since = datetime.fromisoformat(args.gmail_since)
                messages = fetch_alerts(os.environ.get("LINKEDIN_GMAIL_ACCESS_TOKEN", ""), since)
            except ValueError:
                raise GmailAlertError("Invalid start time") from None
        else:
            messages = (file.read_bytes() for file in args.eml)
        for raw in messages:
            for card in parse_alert(raw):
                cards.setdefault(card.job_id, card)
    except (AlertParseError, GmailAlertError, OSError) as error:
        return emit_result({
            "success": False, "profile": PROFILE, "jobs": 0, "state_mutated": False,
            "notification_enqueued": 0, "persisted": 0,
            "error": str(error) if isinstance(error, (AlertParseError, GmailAlertError)) else "eml_read_failed",
        }, args.github_output)

    result = {"success": True, "profile": PROFILE, "jobs": len(cards), "state_mutated": False,
              "notification_enqueued": 0, "persisted": 0}
    if args.persist:
        repository = SQLiteVacancyRepository(args.db)
        try:
            repository.open()
            now = datetime.now(timezone.utc)
            for card in cards.values():
                vacancy = vacancy_from_card(card, now)
                observation = repository.persist_observation(
                    vacancy,
                    observation_complete=False,
                    observed_at=now,
                    notification_intent=NotificationIntent(route=MAIN_ROUTE, profile_slug=PROFILE),
                )
                result["persisted"] += 1
                result["notification_enqueued"] += int(observation.notification_enqueued)
            result["state_mutated"] = repository.state_mutated
        except Exception:
            result.update(success=False, error="persistence_failed", state_mutated=repository.state_mutated)
        finally:
            repository.close()
    return emit_result(result, args.github_output)


if __name__ == "__main__":
    raise SystemExit(main())
