"""Normalize email-discovered LinkedIn cards as incomplete observations."""
from datetime import datetime

from djinni_scraper.domain.vacancy import Company, Location, Vacancy
from djinni_scraper.parsers.linkedin_alert import JobAlertCard

PROFILE = "linkedin-data-engineer-email"


def vacancy_from_card(card: JobAlertCard, observed_at: datetime) -> Vacancy:
    return Vacancy(
        source="linkedin",
        source_vacancy_id=card.job_id,
        url=f"https://www.linkedin.com/jobs/view/{card.job_id}/",
        title=card.title,
        company=Company(name=card.company) if card.company else None,
        locations=(Location(region=card.location),) if card.location else (),
        scraped_at=observed_at,
        discovery_profiles=(PROFILE,),
        raw_source_metadata={"discovered_via": "linkedin_job_alert_email"},
    )
