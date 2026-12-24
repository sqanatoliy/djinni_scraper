"""Narrow optional Gmail read-only adapter. No credential acquisition or storage."""
from __future__ import annotations

import base64
import binascii
import json
from datetime import datetime, timezone
from email import policy
from email.parser import BytesHeaderParser
import re
from typing import Callable

import requests

from .linkedin_alert import AlertParseError, is_target_alert

BASE = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
TOKEN_URL = "https://oauth2.googleapis.com/token"
READONLY_SCOPE = "https://www.googleapis.com/auth/gmail.readonly"


class GmailAlertError(RuntimeError):
    """Safe failure, without response bodies, tokens, or personal details."""


def refresh_access_token(
    oauth_json: str, expected_account: str, *,
    post: Callable = requests.post, get: Callable = requests.get,
) -> str:
    """Refresh the existing read-only credential; bind access to one mailbox.

    Credentials are used only against fixed Google HTTPS endpoints. Neither
    credential values nor server response bodies may reach output or storage.
    """
    expected_account = expected_account.strip().casefold()
    if not expected_account:
        raise GmailAlertError("Expected dedicated Gmail account is not configured")
    try:
        config = json.loads(oauth_json)
    except (ValueError, TypeError):
        raise GmailAlertError("Invalid Gmail OAuth configuration") from None
    if not isinstance(config, dict):
        raise GmailAlertError("Invalid Gmail OAuth configuration")
    if config.get("token_uri") != TOKEN_URL or config.get("scopes") != [READONLY_SCOPE]:
        raise GmailAlertError("Gmail OAuth configuration is not strictly read-only")
    fields = ("client_id", "client_secret", "refresh_token")
    if not all(isinstance(config.get(key), str) and config[key].strip() for key in fields):
        raise GmailAlertError("Incomplete Gmail OAuth configuration")
    configured_account = config.get("account")
    if configured_account and (
        not isinstance(configured_account, str)
        or configured_account.strip().casefold() != expected_account
    ):
        raise GmailAlertError("Gmail OAuth account does not match the expected mailbox")
    try:
        response = post(
            TOKEN_URL, data={
                "grant_type": "refresh_token",
                **{key: config[key] for key in fields},
            }, timeout=30, allow_redirects=False,
        )
        if response.status_code != 200:
            raise GmailAlertError(f"Gmail OAuth returned HTTP {response.status_code}")
        data = response.json()
        if not isinstance(data, dict):
            raise GmailAlertError("Invalid Gmail OAuth response")
        token = data.get("access_token")
        scope = data.get("scope")
        if not isinstance(token, str) or not token.strip():
            raise GmailAlertError("Invalid Gmail OAuth access token")
        if scope is not None and (not isinstance(scope, str) or scope.split() != [READONLY_SCOPE]):
            raise GmailAlertError("Gmail OAuth returned an unexpected scope")
        profile = get(
            PROFILE_URL, headers={"Authorization": f"Bearer {token}"},
            timeout=30, allow_redirects=False,
        )
        if profile.status_code != 200:
            raise GmailAlertError(f"Gmail profile returned HTTP {profile.status_code}")
        identity = profile.json()
    except requests.RequestException:
        raise GmailAlertError("Gmail OAuth or profile request failed") from None
    except ValueError:
        raise GmailAlertError("Invalid Gmail OAuth or profile response") from None
    if not isinstance(identity, dict) or not isinstance(identity.get("emailAddress"), str):
        raise GmailAlertError("Invalid Gmail profile response")
    if identity["emailAddress"].strip().casefold() != expected_account:
        raise GmailAlertError("Gmail account does not match the expected mailbox")
    return token


def alert_query(since: datetime) -> str:
    if since.tzinfo is None or since.utcoffset() is None:
        raise ValueError("Gmail start time must have a timezone")
    if since > datetime.now(timezone.utc):
        raise ValueError("Gmail start time cannot be in the future")
    return (
        f'after:{int(since.timestamp())} '
        '{from:jobalerts-noreply@linkedin.com from:jobs-noreply@linkedin.com} '
        '-in:spam -in:trash'
    )


def _decoded_raw(value) -> bytes:
    if not isinstance(value, str) or len(value) > 7 * 1024 * 1024:
        raise GmailAlertError("Invalid Gmail raw message")
    try:
        return base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    except (ValueError, binascii.Error):
        raise GmailAlertError("Invalid Gmail raw message") from None


def _authenticated_sender(raw: bytes) -> bool:
    # Gmail's receiving-domain verdict. Do not trust a From header by itself
    # or use a later Authentication-Results header after an earlier verdict.
    msg = BytesHeaderParser(policy=policy.default).parsebytes(raw)
    for result in msg.get_all("Authentication-Results", []):
        value = " ".join(str(result).split())
        if not value.lower().startswith("mx.google.com;"):
            continue
        return bool(re.search(r"\bdmarc=pass\b[^;]*\bheader\.from=linkedin\.com(?=\s|[;)]|$)", value, re.I))
    return False


def fetch_alerts(
    access_token: str, since: datetime, *, get: Callable = requests.get, max_messages: int = 500
) -> tuple[bytes, ...]:
    """Fetch only the matching message bodies, with bounded pagination.

    Externally provisioned, short-lived Gmail read-only token; never saved or
    logged. No refresh, mark-read, mutation, or outbound data transfer.
    """
    if not access_token or not access_token.strip():
        raise GmailAlertError("Gmail read-only token is not configured")
    query = alert_query(since)
    headers = {"Authorization": f"Bearer {access_token.strip()}"}

    def read_json(url, params):
        try:
            response = get(url, params=params, headers=headers, timeout=30, allow_redirects=False)
            if response.status_code != 200:
                raise GmailAlertError(f"Gmail returned HTTP {response.status_code}")
            data = response.json()
        except requests.RequestException:
            raise GmailAlertError("Gmail request failed") from None
        except ValueError:
            raise GmailAlertError("Invalid Gmail response") from None
        if not isinstance(data, dict):
            raise GmailAlertError("Invalid Gmail response")
        return data

    ids = []
    seen_ids: set[str] = set()
    page_tokens: set[str] = set()
    page_token = None
    while True:
        params = {"q": query, "maxResults": 100, "includeSpamTrash": "false"}
        if page_token:
            params["pageToken"] = page_token
        data = read_json(BASE, params)
        messages = data.get("messages", [])
        if not isinstance(messages, list):
            raise GmailAlertError("Invalid Gmail message list")
        for message in messages:
            message_id = message.get("id") if isinstance(message, dict) else None
            if not isinstance(message_id, str) or not re.fullmatch(r"[a-zA-Z0-9_-]+", message_id):
                raise GmailAlertError("Invalid Gmail message identity")
            if message_id in seen_ids:
                continue
            seen_ids.add(message_id)
            ids.append(message_id)
            if len(ids) > max_messages:
                raise GmailAlertError("Gmail alert batch exceeds configured limit")
        page_token = data.get("nextPageToken")
        if not page_token:
            break
        if not isinstance(page_token, str) or page_token in page_tokens:
            raise GmailAlertError("Invalid Gmail pagination")
        page_tokens.add(page_token)
        if len(page_tokens) > max_messages:
            raise GmailAlertError("Gmail page limit exceeded")

    result = []
    for message_id in ids:
        data = read_json(f"{BASE}/{message_id}", {"format": "raw"})
        raw = _decoded_raw(data.get("raw"))
        if not _authenticated_sender(raw):
            raise GmailAlertError("Gmail did not authenticate a LinkedIn sender")
        try:
            if is_target_alert(raw):
                result.append(raw)
        except AlertParseError:
            raise GmailAlertError("Invalid LinkedIn alert message") from None
    return tuple(result)
