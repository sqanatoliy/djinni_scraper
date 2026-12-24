"""Synthetic contracts only; not evidence of LinkedIn's current real MIME format."""
import base64
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
import json
from pathlib import Path
import subprocess
import sys

import pytest

from djinni_scraper.adapters.linkedin_alert import PROFILE, vacancy_from_card
from djinni_scraper.notifications.telegram import format_vacancy_notification
from djinni_scraper.parsers.linkedin_alert import AlertParseError, job_id_from_url, parse_alert
from djinni_scraper.parsers.linkedin_gmail import BASE, GmailAlertError, fetch_alerts
from djinni_scraper.persistence.sqlite import NotificationIntent, SQLiteVacancyRepository
from dataclasses import replace


HTML = """
<html><body>
<table><tr><td>
<a href="https://www.linkedin.com/comm/jobs/view/123?trackingId=secret-synthetic">Junior Data Engineer</a>
<p>Example Company · Lviv (Hybrid)</p>
<a href="https://www.linkedin.com/jobs/view/junior-data-engineer-123?trk=dummy">View job</a>
</td></tr>
<tr><td>
<a href="https://www.linkedin.com/jobs/view/senior-data-engineer-456/">Senior Data Engineer</a>
<p>Company: Second Company</p><p>Location: London (Remote)</p>
</td></tr></table>
<a href="https://www.linkedin.com/jobs/search/">See jobs</a>
<a href="https://linkedin.com.evil.invalid/jobs/view/111">Data Engineer</a>
</body></html>
"""


def message(html=HTML, *, sender="LinkedIn <jobalerts-noreply@linkedin.com>",
            subject="Data Engineer: 2 new jobs", authenticate=True, plain=""):
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "synthetic@example.invalid"
    msg["Subject"] = subject
    if authenticate:
        msg["Authentication-Results"] = (
            "mx.google.com; dkim=pass header.i=@linkedin.com; "
            "dmarc=pass (p=REJECT) header.from=linkedin.com"
        )
    msg.set_content(plain or "Synthetic test message")
    if html is not None:
        msg.add_alternative(html, subtype="html")
    return msg.as_bytes()


def test_parse_two_cards_deduplicate_tracking_and_keep_all_levels():
    cards = parse_alert(message())
    assert [(card.job_id, card.title, card.company, card.location) for card in cards] == [
        ("123", "Junior Data Engineer", "Example Company", "Lviv (Hybrid)"),
        ("456", "Senior Data Engineer", "Second Company", "London (Remote)"),
    ]
    vacancy = vacancy_from_card(cards[0], datetime.now(timezone.utc))
    assert vacancy.url == "https://www.linkedin.com/jobs/view/123/"
    assert vacancy.description is None
    assert vacancy.published_at is None
    assert vacancy.applicant_locations == ()
    assert vacancy.discovery_profiles == (PROFILE,)
    rendered = format_vacancy_notification(vacancy)
    assert "Junior Data Engineer" in rendered and "Example Company" in rendered
    assert "secret-synthetic" not in rendered
    assert "Lviv" in rendered


@pytest.mark.parametrize("url", [
    "https://linkedin.com.evil.invalid/jobs/view/123",
    "http://www.linkedin.com/jobs/view/123",
    "https://www.linkedin.com@elsewhere.invalid/jobs/view/123",
    "https://www.linkedin.com/jobs/search?currentJobId=123",
    "https://www.linkedin.com/redirect?url=https://www.linkedin.com/jobs/view/123",
])
def test_untrusted_or_non_job_urls_are_rejected(url):
    assert job_id_from_url(url) is None


def test_plain_text_fallback():
    cards = parse_alert(message(None, plain="Staff Data Engineer\nhttps://www.linkedin.com/jobs/view/888/?trk=x\n"))
    assert cards[0].title == "Staff Data Engineer"
    assert cards[0].company is None


@pytest.mark.parametrize("raw", [
    message(sender="Recruiter <jobs-noreply@linkedin.com>", subject="Capgemini Engineering: Opportunity for Senior Data Engineer"),
    message(sender="Spoof <jobs-noreply@evil.invalid>"),
    message(html="<p>Unknown template</p>"),
    message(html=HTML + '<a href="https://www.linkedin.com/jobs/view/124">View job</a>'),
])
def test_wrong_mail_or_incomplete_template_is_not_success(raw):
    with pytest.raises(AlertParseError):
        parse_alert(raw)


def test_incomplete_observations_do_not_overwrite_complete_snapshot():
    repo = SQLiteVacancyRepository(":memory:")
    repo.open()
    now = datetime.now(timezone.utc)
    vacancy = vacancy_from_card(parse_alert(message())[0], now)
    full = replace(vacancy, description="Full original job text")
    first = repo.persist_observation(full, observation_complete=True, observed_at=now)
    repo.persist_observation(vacancy, observation_complete=False, observed_at=now + timedelta(seconds=1),
                            notification_intent=NotificationIntent(route="main", profile_slug=PROFILE))
    assert repo.get_vacancy(vacancy).description == full.description
    versions = repo.list_vacancy_versions(first.vacancy_id)
    assert len(versions) == 1 and versions[0].snapshot_complete
    assert not repo.list_due_notification_events(now=now + timedelta(seconds=2), limit=10)
    repo.close()


def test_cli_dry_run_persist_repeat_and_atomic_outbox(tmp_path):
    eml_path = tmp_path / "synthetic.eml"
    eml_path.write_bytes(message())
    db = tmp_path / "test.db"
    entry = Path(__file__).parents[1] / "scripts" / "run_linkedin_email.py"
    def run(*args):
        return subprocess.run([sys.executable, "-B", str(entry), str(eml_path), *args],
                              capture_output=True, text=True, check=True)
    dry = json.loads(run().stdout)
    assert dry["jobs"] == 2 and dry["persisted"] == 0 and not db.exists()
    first = json.loads(run("--persist", "--db", str(db)).stdout)
    assert first["notification_enqueued"] == 2 and first["state_mutated"]
    repeat = json.loads(run("--persist", "--db", str(db)).stdout)
    assert repeat["notification_enqueued"] == 0
    repo = SQLiteVacancyRepository(db)
    repo.open()
    now = datetime.now(timezone.utc) + timedelta(seconds=1)
    events = repo.list_due_notification_events(now=now, limit=10)
    assert len(events) == 2 and all(event.route == "main" for event in events)
    for event in events:
        [version] = repo.list_vacancy_versions(event.vacancy_id)
        assert not version.snapshot_complete
    repo.close()


class Response:
    status_code = 200
    def __init__(self, data): self.data = data
    def json(self): return self.data


def test_gmail_adapter_uses_pagination_narrow_query_and_only_raw_read():
    raw = message()
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        if url == BASE:
            if "pageToken" not in kwargs["params"]:
                return Response({"messages": [{"id": "msg1"}], "nextPageToken": "next"})
            return Response({"messages": [{"id": "msg2"}, {"id": "msg1"}]})
        return Response({"raw": base64.urlsafe_b64encode(raw).decode().rstrip("=")})
    result = fetch_alerts("synthetic-token", datetime.now(timezone.utc) - timedelta(days=3), get=get)
    assert result == (raw, raw)
    assert [url for url, _ in calls] == [BASE, BASE, BASE + "/msg1", BASE + "/msg2"]
    assert "subject:" not in calls[0][1]["params"]["q"]
    assert "from:jobalerts-noreply@linkedin.com" in calls[0][1]["params"]["q"]
    assert "-in:trash" in calls[0][1]["params"]["q"]
    assert all(call[1]["allow_redirects"] is False for call in calls)
    assert calls[-1][1]["params"] == {"format": "raw"}


def test_gmail_adapter_rejects_unverified_sender():
    def get(url, **kwargs):
        if url == BASE:
            return Response({"messages": [{"id": "msg1"}]})
        return Response({"raw": base64.urlsafe_b64encode(message(authenticate=False)).decode()})
    with pytest.raises(GmailAlertError, match="authenticate"):
        fetch_alerts("synthetic-token", datetime.now(timezone.utc) - timedelta(days=3), get=get)


def test_real_digest_subject_and_non_mode_location():
    html = (
        '<html><body><p>Based on your alert for “Data Engineer”.</p>'
        '<table><tr><td><a href="https://www.linkedin.com/comm/jobs/view/999?trk=synthetic">'
        'Data Engineer</a><p>Example Company · Lviv, Lviv, Ukraine</p>'
        '<a href="https://www.linkedin.com/comm/jobs/view/999">View job</a>'
        '</td></tr></table></body></html>'
    )
    [card] = parse_alert(message(html, subject="Example Company Data Engineer (WFH)"))
    assert (card.job_id, card.title, card.company, card.location) == (
        "999", "Data Engineer", "Example Company", "Lviv, Lviv, Ukraine"
    )


def test_gmail_adapter_skips_confirmation_and_unrelated_authenticated_mail():
    real = message(subject="Example Company Data Engineer (WFH)",
                   plain="This is based on your alert for “Data Engineer”.")
    confirmation = message(subject="Your job alert for Data Engineer has been created",
                           plain="This is based on your alert for “Data Engineer”.")
    unrelated = message(subject="Opportunity for Data Engineer")
    raw_by_id = {"real": real, "confirmation": confirmation, "unrelated": unrelated}

    def get(url, **kwargs):
        if url == BASE:
            return Response({"messages": [{"id": key} for key in raw_by_id]})
        return Response({"raw": base64.urlsafe_b64encode(raw_by_id[url.rsplit("/", 1)[-1]]).decode()})

    result = fetch_alerts("synthetic-token", datetime.now(timezone.utc) - timedelta(days=3), get=get)
    assert result == (real,)
    with pytest.raises(AlertParseError):
        parse_alert(confirmation)

def _oauth_config(**changes):
    from djinni_scraper.parsers.linkedin_gmail import TOKEN_URL, READONLY_SCOPE
    config = {
        "token_uri": TOKEN_URL, "scopes": [READONLY_SCOPE],
        "client_id": "test-client", "client_secret": "test-secret",
        "refresh_token": "test-refresh",
    }
    return json.dumps(config | changes)


def test_scheduled_oauth_refresh_binds_readonly_account():
    from djinni_scraper.parsers.linkedin_gmail import (
        refresh_access_token, TOKEN_URL, PROFILE_URL, READONLY_SCOPE,
    )
    calls = []
    def post(url, **kw):
        calls.append(("post", url, kw))
        return Response({"access_token": "test-access", "scope": READONLY_SCOPE})
    def get(url, **kw):
        calls.append(("get", url, kw))
        return Response({"emailAddress": "jobs@example.invalid"})
    assert refresh_access_token(_oauth_config(), "JOBS@example.invalid",
                                post=post, get=get) == "test-access"
    assert [(m, u) for m, u, _ in calls] == [("post", TOKEN_URL), ("get", PROFILE_URL)]
    assert calls[0][2]["data"]["grant_type"] == "refresh_token"
    assert calls[1][2]["headers"] == {"Authorization": "Bearer test-access"}
    assert all(kw["allow_redirects"] is False for _, _, kw in calls)


@pytest.mark.parametrize("change", [
    {"scopes": ["https://mail.google.com/"]},
    {"token_uri": "https://example.invalid/token"},
    {"account": "wrong@example.invalid"},
    {"refresh_token": ""},
])
def test_oauth_rejects_invalid_configuration_before_network(change):
    from djinni_scraper.parsers.linkedin_gmail import refresh_access_token
    def unexpected(*args, **kwargs):
        pytest.fail("Invalid configuration must not contact any endpoint")
    with pytest.raises(GmailAlertError):
        refresh_access_token(_oauth_config(**change), "jobs@example.invalid",
                             post=unexpected, get=unexpected)


def test_oauth_rejects_wrong_mailbox_and_expanded_scope():
    from djinni_scraper.parsers.linkedin_gmail import refresh_access_token, READONLY_SCOPE
    def post(url, **kw):
        return Response({"access_token": "test-access", "scope": READONLY_SCOPE})
    def get(url, **kw):
        return Response({"emailAddress": "wrong@example.invalid"})
    with pytest.raises(GmailAlertError, match="expected mailbox"):
        refresh_access_token(_oauth_config(), "jobs@example.invalid", post=post, get=get)
    def expanded(url, **kw):
        return Response({"access_token": "test-access", "scope": "https://mail.google.com/"})
    def unexpected(*args, **kwargs):
        pytest.fail("Expanded scope must not be used")
    with pytest.raises(GmailAlertError, match="unexpected scope"):
        refresh_access_token(_oauth_config(), "jobs@example.invalid", post=expanded, get=unexpected)


def test_scheduled_window_catches_first_digest_and_skipped_poll():
    from scripts.run_linkedin_email import scheduled_since, FORWARDING_START
    received = datetime(2026, 12, 24, 7, 11, 51, tzinfo=timezone.utc)
    # First workflow starts after the digest and skips an hourly poll.
    assert scheduled_since(received + timedelta(hours=8)) == FORWARDING_START < received
    assert scheduled_since(received + timedelta(days=8)) == received + timedelta(days=1)


def test_scheduled_runner_outputs_and_existing_pipeline_dispatch(monkeypatch, tmp_path, capsys):
    import logging
    from types import SimpleNamespace
    from scripts import run_linkedin_email as runner
    from djinni_scraper import pipelines
    from djinni_scraper.notifications.routing import TelegramDestination
    sent = []
    class FakeClient:
        def __init__(self, **kwargs): pass
        def send(self, destination, text):
            assert destination == TelegramDestination("test-token", "test-chat")
            sent.append(text)
    monkeypatch.setenv("LINKEDIN_GMAIL_OAUTH_JSON", _oauth_config())
    monkeypatch.setenv("LINKEDIN_GMAIL_EXPECTED_ACCOUNT", "jobs@example.invalid")
    monkeypatch.setenv("TELEGRAM_TOKEN", "test-token")
    monkeypatch.setenv("CHAT_ID", "test-chat")
    monkeypatch.setattr(runner, "refresh_access_token", lambda config, account: "test-access")
    def fetch(token, since):
        assert token == "test-access"
        return (message(), message())  # Repeated messages from overlapping polls.
    monkeypatch.setattr(runner, "fetch_alerts", fetch)
    db = tmp_path / "state.db"
    out = tmp_path / "github-output"
    monkeypatch.setattr(sys, "argv", ["runner", "--scheduled", "--persist",
                                    "--db", str(db), "--github-output", str(out)])
    assert runner.main() == 0
    assert "success=true" in out.read_text() and "state_mutated=true" in out.read_text()
    assert "notification_enqueued=2" in out.read_text()
    assert not sent
    monkeypatch.setattr(pipelines, "TelegramClient", FakeClient)
    pipeline = pipelines.SQLitePipeline(str(db), telegram_send_interval_seconds=0.001)
    spider = SimpleNamespace(logger=logging.getLogger("test"), crawler=None)
    pipeline.open_spider(spider)
    pipeline.close_spider(spider)
    assert len(sent) == 2
    assert any("https://www.linkedin.com/jobs/view/123" in x for x in sent)
    assert "secret-synthetic" not in "".join(sent)
    assert runner.main() == 0
    assert "notification_enqueued=0" in out.read_text().split("notification_enqueued=2")[-1]
    pipeline.open_spider(spider)
    pipeline.close_spider(spider)
    assert len(sent) == 2


def test_scheduled_runner_failure_emits_safe_status(monkeypatch, tmp_path, capsys):
    from scripts import run_linkedin_email as runner
    monkeypatch.setenv("LINKEDIN_GMAIL_OAUTH_JSON", _oauth_config())
    monkeypatch.setenv("LINKEDIN_GMAIL_EXPECTED_ACCOUNT", "jobs@example.invalid")
    def invalid(*args):
        raise GmailAlertError("Gmail account does not match the expected mailbox")
    monkeypatch.setattr(runner, "refresh_access_token", invalid)
    db = tmp_path / "state.db"
    out = tmp_path / "github-output"
    monkeypatch.setattr(sys, "argv", ["runner", "--scheduled", "--persist",
                                    "--db", str(db), "--github-output", str(out)])
    assert runner.main() == 1 and not db.exists()
    assert "success=false" in out.read_text() and "state_mutated=false" in out.read_text()
    result = capsys.readouterr().out
    assert "test-secret" not in result and "test-refresh" not in result


def test_scheduled_runner_empty_digest_is_success(monkeypatch, tmp_path):
    from scripts import run_linkedin_email as runner
    monkeypatch.setattr(runner, "refresh_access_token", lambda *_: "test-access")
    monkeypatch.setattr(runner, "fetch_alerts", lambda *_: ())
    db = tmp_path / "state.db"
    out = tmp_path / "github-output"
    monkeypatch.setattr(sys, "argv", ["runner", "--scheduled", "--persist",
                                    "--db", str(db), "--github-output", str(out)])
    assert runner.main() == 0 and db.exists()
    assert "success=true" in out.read_text() and "jobs=0" in out.read_text()
