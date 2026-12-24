# LinkedIn email-alert ingestion (staged, not production-enabled)

This source uses LinkedIn's own email notifications, not scraping of LinkedIn
web pages. The parser is locally verified on a genuine post-configuration digest received
by the dedicated mailbox on 2026-12-24. The serialized workflow integration is prepared locally but not published. The current format contract
accepts direct LinkedIn job-view hyperlinks with titles, canonicalizes the URL
and does not follow redirect/tracking links. Company/location are optional; no
inference about job eligibility, sponsorship/booking, publication date or full
description is made. Unrecognized/incomplete job-card templates fail explicitly.

The configured alerts cover Data Engineer, remote EU / UK / US / Ukraine and
Lviv on-site / hybrid, without seniority or employment-type limitations. The
source currently records one discovery profile, linkedin-data-engineer-email;
the separate search geography that generated a particular message is not
claimed until the real template confirms a reliable mapping.

## Dry run of an exported original MIME file

    python scripts/run_linkedin_email.py /path/to/redacted-synthetic.eml

This does not open the database or send notifications. An explicitly isolated DB:

    python scripts/run_linkedin_email.py /path/to/redacted-synthetic.eml --persist --db /tmp/linkedin-test.db

Stable source=linkedin and job ID avoid repeated notifications across overlapping
daily digests; snapshots are incomplete so they cannot overwrite an existing
complete canonical vacancy. Notification intents use the existing main outbox.
This CLI does not send Telegram messages or modify any cloud storage.

## Optional read-only Gmail input

The adapter accepts an externally provisioned, short-lived OAuth access token in
LINKEDIN_GMAIL_ACCESS_TOKEN. It performs only Gmail GET operations: a scoped-down
search by LinkedIn job-alert sender and explicit start timestamp, then raw MIME
for matching message IDs. A daily digest may name a company/role in its subject;
the authenticated body must establish that it is the configured Data Engineer alert.
Creation confirmations and unrelated messages are excluded. In explicit
--gmail-since mode it never refreshes, stores or logs credentials. A matching From is not enough; Gmail's DMARC pass
verdict must validate sender provenance. It does not change mail labels,
read status or settings.

    python scripts/run_linkedin_email.py --gmail-since 2026-12-23T20:00:00+02:00

An isolated mailbox was authorized with Gmail read-only scope; credentials remain
outside the checkout. Explicit --gmail-since mode uses a caller-supplied
short-lived token; --scheduled mode uses the existing OAuth JSON secret. Gmail's readonly OAuth scope applies to
the mailbox as a whole, not to the query or a label. Choose explicitly between
the main mailbox (broader permission) and a dedicated job-alert-only mailbox
before installing a long-lived credential. External OAuth apps in Testing
typically issue refresh tokens that expire after seven days; choose a supported
durable authorization flow first. Never commit tokens or raw email bodies.
See Google's official documentation:
- https://developers.google.com/workspace/gmail/api/auth/scopes
- https://developers.google.com/workspace/gmail/api/guides/list-messages
- https://developers.google.com/identity/protocols/oauth2

## Remaining production acceptance

The real digest, read-only authorization, local integration, repeated ingestion
and mock dispatch are verified. The remaining steps are to configure the
expected-account secret, publish the reviewed patch, and verify the first
actual scheduled run including canonical R2 persistence and Telegram delivery.
Do not assume digests include every match on LinkedIn; they cover only jobs the
platform sends. No live delivery has been performed.

The existing scheduling mechanism remains untouched. A local workflow change
adds LinkedIn after the existing SQLite restoration/prerequisites and before the
first scraper, whose existing pipeline dispatches the shared outbox. LinkedIn
success and mutation outputs participate in the same persistence and failure
gates. No second R2 writer or Telegram transport is introduced.

The scheduled entry point refreshes the OAuth credential only at Google's fixed
HTTPS endpoint and verifies the dedicated account before reading. Configure
the existing GitHub Actions secret LINKEDIN_GMAIL_OAUTH_JSON and a separate
LINKEDIN_GMAIL_EXPECTED_ACCOUNT secret containing the dedicated mailbox address.
The latter must be configured before publishing/activating. Neither value
belongs in the repository or output.

    python scripts/run_linkedin_email.py --scheduled --persist --db /tmp/linkedin-test.db

The seven-day overlapping window starts no earlier than the forwarding filter
save at 2026-12-23 19:29 UTC. Replays are deduplicated by canonical vacancy ID.
If the scheduler is stopped for more than seven days, use an explicitly chosen
earlier --gmail-since boundary with a short-lived token for recovery. The normal
workflow does not require the Mac to be connected.

## Local acceptance, 2026-12-24

- Dedicated mailbox: five received messages, four creation confirmations and
  one daily digest. Google Gmail authentication verdict passed for all five.
- Live Gmail runner: one eligible digest, six distinct job cards, complete
  title/company/location fields, canonical URLs. The original send/creation
  date boundary catches the digest even after missed polls.
- Actual CLI dry run: six jobs, no database changes. Isolated SQLite persistence:
  six outbox intents, zero additional intents on repeat; no Telegram delivery.
- Sanitized Lviv confirmation: two extracted IDs with company and location;
  confirmation stays excluded from normal digest ingestion. Separate extraction
  and SQLite tests cover duplicate links and cross-email repeated job IDs.
- 441 local tests passed, including 17 LinkedIn tests. No workflow enablement,
  production SQLite/R2 changes, commit, or push.

## Local scheduled integration acceptance, 2026-12-24

- Remote main was verified at the exact draft base before integration.
- New scheduled mode used live read-only OAuth refresh, verified the mailbox
  and read the daily digest. First run: six pending intents; mocked existing
  Telegram dispatcher: six delivered, zero failures; repeat: zero new intents.
- The same workflow retains the existing trigger, concurrency, R2 restore,
  database validation/upload, and failure policy. GitHub has not been changed.

- Completed full regression suite: 453 tests passed. YAML syntax checked;
  simulated shared persistence and workflow-failure shells passed.
