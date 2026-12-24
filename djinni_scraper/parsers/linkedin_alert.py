"""Offline parsing of LinkedIn alert MIME messages; no network or redirects."""
from __future__ import annotations

from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from email.utils import parseaddr
import re
from urllib.parse import urlsplit

from parsel import Selector


ALERT_SENDERS = frozenset({"jobalerts-noreply@linkedin.com", "jobs-noreply@linkedin.com"})
_JOB_PATH = re.compile(r"/(?:comm/)?jobs/view/(?:[a-zA-Z0-9_-]*-)?([0-9]+)/*$")
_ALERT_SUBJECT = re.compile(r"(?:job\s+alert|\bnew\b.*\bjobs?\b|\bjobs?\b.*\bnew\b)", re.I)
_ROLE_SUBJECT = re.compile(r"\bdata[\s-]+(?:platform[\s-]+)?engineer\b", re.I)
_CREATION_SUBJECT = re.compile(r"\bjob alert\b.*\bhas been created\b", re.I)
_BODY_ALERT = re.compile(
    r"\bbased\s+on\s+your\s+(?:job\s+)?alert\s+for\s*[\u0022\u0027\u201c\u2018]?\s*"
    r"data[\s-]+(?:platform[\s-]+)?engineer\b", re.I
)
_CTA = re.compile(r"^(?:view|see|apply|open|learn more|show)(?:\s+.*)?$", re.I)
_PLAIN_ROLE = re.compile(r"\b(?:data|analytics|ETL|database|big data)\b.*\b(?:engineer|developer|architect|specialist)\b", re.I)
_URL = re.compile(r"https://[^\s<>]+")
_MAX_MESSAGE_BYTES = 5 * 1024 * 1024


class AlertParseError(ValueError):
    """An expected alert could not be decoded without guessing."""


@dataclass(frozen=True, slots=True)
class JobAlertCard:
    job_id: str
    title: str
    company: str | None = None
    location: str | None = None


def _clean(text: str) -> str:
    return " ".join(text.split())


def job_id_from_url(url: str) -> str | None:
    """Recognize direct public LinkedIn job links and discard tracking parameters."""
    try:
        parsed = urlsplit(url)
    except ValueError:
        return None
    if parsed.scheme != "https" or parsed.netloc.lower() not in {"www.linkedin.com", "linkedin.com"}:
        return None
    match = _JOB_PATH.fullmatch(parsed.path)
    return match[1] if match else None


def _title(value: str) -> str | None:
    value = _clean(value)
    if not value or len(value) > 200 or _CTA.fullmatch(value) or not re.search(r"\w", value):
        return None
    if value.lower().startswith(("https://", "http://")):
        return None
    return value


def _card_fields(anchor, job_id: str) -> tuple[str | None, str | None]:
    # Search only a bounded ancestor that contains no different job ID. Do not
    # infer the applicant's eligibility or a real job location from the alert.
    for card in anchor.xpath("ancestor::*[self::td or self::div or self::tr or self::table or self::li]"):
        ids = {job_id_from_url(url) for url in card.xpath(".//a/@href").getall()} - {None}
        if ids != {job_id}:
            continue
        lines = [_clean(line) for line in card.xpath(".//text()").getall()]
        lines = [line for line in lines if line]
        if len(lines) > 16:
            continue
        company, location = None, None
        for line in lines:
            for label in ("Company:", "Location:"):
                if line.lower().startswith(label.lower()):
                    value = _clean(line[len(label):])
                    if not value or len(value) > 200:
                        continue
                    if label == "Company:":
                        company = value
                    else:
                        location = value
            # The real card uses an explicit company/location separator. Mode
            # is optional; do not infer it if the location has none.
            match = re.fullmatch(r"([^·]{1,150})\s·\s([^·]{1,150})", line, re.I)
            if match and not (company or location):
                company, location = map(_clean, match.groups())
        if company or location:
            return company, location
    return None, None


def _html_cards(body: str) -> tuple[set[str], dict[str, JobAlertCard]]:
    seen: set[str] = set()
    cards: dict[str, JobAlertCard] = {}
    for anchor in Selector(text=body, type="html").xpath("//a[@href]"):
        job_id = job_id_from_url(anchor.attrib["href"])
        if job_id is None:
            continue
        seen.add(job_id)
        title = _title(" ".join(anchor.xpath(".//text()").getall()))
        if title is None:
            continue
        company, location = _card_fields(anchor, job_id)
        candidate = JobAlertCard(job_id, title, company, location)
        if job_id not in cards:
            cards[job_id] = candidate
    return seen, cards


def _text_cards(body: str) -> tuple[set[str], dict[str, JobAlertCard]]:
    seen: set[str] = set()
    cards: dict[str, JobAlertCard] = {}
    previous = ""
    for raw in body.splitlines():
        line = raw.strip()
        if not line:
            continue
        for match in _URL.finditer(line):
            job_id = job_id_from_url(match.group().rstrip(").,;"))
            if job_id is None:
                continue
            seen.add(job_id)
            candidate = line[:match.start()].strip(" -:·") or previous
            title = _title(candidate)
            if title and _PLAIN_ROLE.search(title):
                cards.setdefault(job_id, JobAlertCard(job_id, title))
        previous = line
    return seen, cards


def _is_target_message(msg) -> bool:
    sender = parseaddr(str(msg.get("From", "")))[1].casefold()
    subject = str(msg.get("Subject", ""))
    if sender not in ALERT_SENDERS or _CREATION_SUBJECT.search(subject):
        return False
    if _ALERT_SUBJECT.search(subject) and _ROLE_SUBJECT.search(subject):
        return True
    # Real daily digests can use an employer/role subject, not "job alert".
    # Require an explicit body reference to the selected alert.
    for kind in ("plain", "html"):
        part = msg.get_body(preferencelist=(kind,))
        if part is None:
            continue
        try:
            body = part.get_content()
        except (ValueError, LookupError):
            continue
        if not isinstance(body, str):
            continue
        if kind == "html":
            body = " ".join(Selector(text=body, type="html").xpath("//body//text()").getall())
        if _BODY_ALERT.search(_clean(body)):
            return True
    return False


def is_target_alert(raw: bytes) -> bool:
    """Classify a bounded MIME message; caller must authenticate its sender."""
    if len(raw) > _MAX_MESSAGE_BYTES:
        raise AlertParseError("LinkedIn alert exceeds size limit")
    return _is_target_message(BytesParser(policy=policy.default).parsebytes(raw))


def parse_alert(raw: bytes) -> tuple[JobAlertCard, ...]:
    """Extract named direct job URLs from a narrowly selected alert.

    The caller must additionally establish trusted sender provenance at ingestion
    (the MIME From header alone is not authentication). Unsupported formats fail
    explicitly, with neither tracking URLs nor private email data in the error.
    """
    if len(raw) > _MAX_MESSAGE_BYTES:
        raise AlertParseError("LinkedIn alert exceeds size limit")
    msg = BytesParser(policy=policy.default).parsebytes(raw)
    if not _is_target_message(msg):
        raise AlertParseError("Message does not match the LinkedIn Data Engineer alert contract")

    all_seen: set[str] = set()
    all_cards: dict[str, JobAlertCard] = {}
    # Both alternatives may repeat the same card. Prefer HTML, with plain text
    # as a conservative fallback for a missing title.
    for kind, parse in (("html", _html_cards), ("plain", _text_cards)):
        part = msg.get_body(preferencelist=(kind,))
        if part is None:
            continue
        try:
            body = part.get_content()
        except (ValueError, LookupError):
            raise AlertParseError("Cannot decode LinkedIn alert body") from None
        if not isinstance(body, str):
            raise AlertParseError("Unexpected LinkedIn alert body")
        seen, cards = parse(body)
        all_seen.update(seen)
        for job_id, card in cards.items():
            all_cards.setdefault(job_id, card)

    if not all_cards or all_seen != set(all_cards):
        raise AlertParseError("Unsupported or incomplete LinkedIn job-card template")
    return tuple(all_cards.values())
