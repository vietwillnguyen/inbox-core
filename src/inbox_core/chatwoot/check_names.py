"""The contact names of the deployment's own channel checks, which only the service can make.

The demo's smoke test (``deploy/demo/smoke.py``) names each check's contact
``inbox-core-check-<seconds>-<id>-<tag>``: on the website chat as the
visitor's name, on Messenger and Instagram as the sender id, on WhatsApp as
the profile name. It asks the running service for each name (``python -m
inbox_core.chatwoot check-name``), so the tag is an HMAC-SHA256 of the time
it was made and a random id, under a key only the service holds, derived from
``INBOX_CORE_TAB_SECRET`` with a label of its own, so it signs nothing the
draft tab's key does. A name holds for :data:`VALID_SECONDS` after it was
made: a check's contact the smoke test failed to delete cannot be reused as a
customer's name later.

A contact's name is the customer's to choose (the widget's pre-chat form, a
WhatsApp or Instagram profile name), and the prefix is public. So the prefix
alone (:data:`CHECK_CONTACT_PREFIX`) only quiets the service's alerts and
assignment about that conversation, which still waits in the dashboard
(:attr:`inbox_core.messages.IncomingMessage.check`); only a name this service
made skips the send caps (:attr:`inbox_core.messages.IncomingMessage.own_check`).
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import time
from collections.abc import Callable

__all__ = ["CHECK_CONTACT_PREFIX", "VALID_SECONDS", "CheckNames"]

CHECK_CONTACT_PREFIX = "inbox-core-check-"
"""How every check names its contact; ``deploy/chatwoot/check_traffic.rb`` matches it too.

``check_traffic.rb`` keeps Chatwoot from looking such a Messenger or Instagram
sender up at Meta, from sending the bot's replies to them, and from assigning
the conversation to anyone.
"""
VALID_SECONDS = 3600
"""How long a made name proves a check: the smoke test asks each question within minutes."""
_NAME = re.compile(re.escape(CHECK_CONTACT_PREFIX) + r"(([0-9]{1,12})-[0-9a-f]{16})-([0-9a-f]{32})")


class CheckNames:
    """Make a check's contact name, and prove a name was made by this service."""

    def __init__(self, secret: str, *, clock: Callable[[], float] = time.time) -> None:
        self._key = hashlib.sha256(b"inbox-core check name v1\0" + secret.encode()).digest()
        self._clock = clock

    def __repr__(self) -> str:
        return "CheckNames(<secret>)"

    def _tag(self, made: str) -> str:
        # 128 bits: a guess costs the guesser one message to the bot.
        return hmac.new(self._key, made.encode(), hashlib.sha256).hexdigest()[:32]

    def mint(self) -> str:
        """A new name, never made before: the smoke test finds each check's contact by it."""
        made = f"{int(self._clock())}-{secrets.token_hex(8)}"
        return f"{CHECK_CONTACT_PREFIX}{made}-{self._tag(made)}"

    def proven(self, name: str) -> bool:
        """Whether this service made ``name`` within :data:`VALID_SECONDS`.

        The tag is compared in constant time.
        """
        found = _NAME.fullmatch(name)
        return (
            found is not None
            and hmac.compare_digest(found[3], self._tag(found[1]))
            and abs(self._clock() - int(found[2])) <= VALID_SECONDS
        )
