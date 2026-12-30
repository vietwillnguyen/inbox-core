"""The source list the running service holds, fetched for the nightly sync.

An administrator edits a client's knowledge sources in the console and the
service keeps them in its settings versions. The sync job runs elsewhere (a
scheduled workflow), so it asks the service for that one list. The service
answers a bearer key, the sync's *read key*, with the running version's
``knowledge.sources`` and nothing else: a settings version never holds a
secret, so the list holds none. The Instagram token and the key of the model
that reads posts stay in the sync job's own environment.

The key is sent only to an ``https`` address (or a loopback one for a local
stack) and never to a redirect target, so a misdirected address cannot hand it
to another host.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import httpx

from inbox_core.knowledge.sync import SourceError

__all__ = [
    "READ_KEY_VARIABLE",
    "SOURCES_URL_VARIABLE",
    "RemoteSources",
    "SourcesUnavailableError",
    "fetch_sources",
]

SOURCES_URL_VARIABLE = "KNOWLEDGE_SYNC_SOURCES_URL"
"""The service's sources address, such as ``https://inbox.example.org/sync/knowledge-sources``."""
READ_KEY_VARIABLE = "KNOWLEDGE_SYNC_READ_KEY"
"""The read key; the service holds the same value as ``INBOX_CORE_SYNC_READ_KEY``."""
_MAX_BYTES = 256 * 1024
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})


class SourcesUnavailableError(SourceError):
    """The service's source list could not be had. The sync writes nothing."""


@dataclass(frozen=True)
class RemoteSources:
    """The running settings version's source list, as the configuration file writes it."""

    version: int
    sources: tuple[Mapping[str, Any], ...]


def _check_address(url: str) -> None:
    parts = urlsplit(url)
    secure = parts.scheme == "https" or (
        parts.scheme == "http" and (parts.hostname or "") in _LOOPBACK
    )
    if not secure or not parts.hostname:
        raise SourcesUnavailableError(
            "the service's source list must be asked for at an https address, "
            "so the read key is never sent in clear"
        )


def fetch_sources(client: httpx.Client, url: str, key: str | None) -> RemoteSources:
    """Ask the service for its running source list; raises :class:`SourcesUnavailableError`.

    Every reason names what failed and never the key or the response body.
    """
    _check_address(url)
    if not key:
        raise SourcesUnavailableError(
            f"{READ_KEY_VARIABLE} is not set, so the service's source list cannot be read"
        )
    try:
        response = client.get(
            url,
            headers={"Authorization": f"Bearer {key}", "Accept": "application/json"},
            follow_redirects=False,
        )
    except httpx.HTTPError as exc:
        raise SourcesUnavailableError(
            f"the service's source list could not be reached ({type(exc).__name__})"
        ) from None
    reasons = {
        401: "the service refused the read key",
        403: "the service refused the read key",
        404: "the service does not offer its source list (no read key is set there)",
        503: "the service keeps no settings versions to read sources from",
    }
    if response.status_code != 200:
        why = reasons.get(response.status_code, f"it answered HTTP {response.status_code}")
        raise SourcesUnavailableError(f"the service's source list could not be read: {why}")
    if len(response.content) > _MAX_BYTES:
        raise SourcesUnavailableError("the service's source list is larger than the sync accepts")
    try:
        body = response.json()
    except ValueError:
        body = None
    version = body.get("version") if isinstance(body, dict) else None
    sources = body.get("sources") if isinstance(body, dict) else None
    if (
        isinstance(version, bool)
        or not isinstance(version, int)
        or not isinstance(sources, list)
        or not all(isinstance(entry, dict) for entry in sources)
    ):
        raise SourcesUnavailableError(
            "the service's source list is not in the shape the sync reads"
        )
    return RemoteSources(version, tuple(sources))
