"""Normalize public EPAM job-page evidence into the canonical domain."""
from datetime import datetime, timezone
import re
from urllib.parse import urljoin, urlsplit

from parsel import Selector

from djinni_scraper.domain.vacancy import Company, Location, Vacancy

BASE = "https://careers.epam.com"
PROFILE = "epam-data-engineer"
TITLE = re.compile(r"\bdata[\s-]+(?:(?:software|platform|integration|big)[\s-]+)?engineer(?:s)?\b", re.I)
YEARS = re.compile(r"(?<![\d.])(?P<strict>more than\s+|over\s+)?(?P<years>\d+(?:\.\d+)?)\s*(?:\+|[-–—]\s*\d+(?:\.\d+)?|to\s+\d+(?:\.\d+)?)?\s*(?:years?|yrs?)\b", re.I)


def plain(html):
    return " ".join(Selector(text=html).xpath("//text()").getall()).strip()


def names(entries):
    return {entry["name"].casefold() for entry in entries or []}


def vacancy_from_job(job, url):
    """Only emit explicit evidence of a suitable role, location and experience."""
    title = job["name"]
    if (not TITLE.search(title) or job.get("is_hidden") is True
            or str(job.get("seniority", "")).casefold() not in {"middle", "senior"}):
        return None
    countries = names(job["country"])
    cities = job.get("city") or []
    lviv = any(city["name"].casefold() == "lviv" and city["country"]["name"].casefold() == "ukraine" for city in cities)
    mode = job["vacancy_type"].casefold()
    remote = mode == "remote" and "ukraine" in countries
    if not (remote or (lviv and mode in {"office", "hybrid"})):
        return None
    category = job["category"]
    requirements = category["requirements"]
    if not isinstance(requirements, list):
        raise ValueError("EPAM requirements must be a list")
    matches = [match for requirement in requirements for match in YEARS.finditer(plain(requirement))]
    years = [float(match.group("years")) for match in matches]
    if any(match.group("strict") and float(match.group("years")) >= 3 for match in matches):
        return None
    # Unknown experience is not evidence of eligibility; mandatory skill-specific
    # requirements above the threshold also disqualify the role.
    if not years or max(years) > 3:
        return None
    # EPAM's SEO URL may point at its Ukrainian locale even when the
    # English sitemap detail page is fetched. Require the same stable UID.
    uid = job["uid"]
    if not re.fullmatch(r"blt[a-z0-9]+", uid):
        raise ValueError("Invalid EPAM vacancy UID")
    seo_url = urlsplit(urljoin(BASE, job["seo"]["url"]))
    detail_url = urlsplit(url)
    for parsed in (seo_url, detail_url):
        if (parsed.scheme != "https" or parsed.netloc != "careers.epam.com"
                or not re.fullmatch(r"/[a-z]{2}/vacancy/[^/]*" + re.escape(uid) + r"(?:_en)?", parsed.path)
                or parsed.query or parsed.fragment):
            raise ValueError("EPAM detail and SEO URLs must identify the same vacancy")
    canonical_url = url
    sections = [plain(job.get("description") or "")]
    for key in ("responsibilities", "requirements", "nice_to_have"):
        if category.get(key):
            sections.append(key.replace("_", " ").title() + ":\n" + "\n".join(plain(value) for value in category[key]))
    return Vacancy(
        source="epam", url=canonical_url, title=title,
        scraped_at=datetime.now(timezone.utc), source_vacancy_id=job["uid"],
        description="\n\n".join(sections), company=Company("EPAM", BASE),
        experience_months=max(years) * 12,
        locations=(Location(country="Ukraine", city="Lviv"),) if lviv else (Location(country="Ukraine"),),
        applicant_locations=(Location(country="Ukraine"),),
        category="Data Engineer", tags=tuple(job.get("skills") or []),
        discovery_profiles=(PROFILE,),
        raw_source_metadata={"vacancy_type": job["vacancy_type"], "seniority": job.get("seniority"), "requirements": requirements},
    )
