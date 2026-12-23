"""The Zalo relay: carries messages between Zalo and a Chatwoot API inbox.

Chatwoot has no Zalo inbox. The relay gives each client an API inbox
(``Channel::Api``) in that client's own Chatwoot account, passes each Zalo
message into it, and sends the replies written there back to Zalo. Staff and
the assistant work in that inbox as in any other; the service reads its
channel kind as ``zalo``. The relay writes no answers of its own.

Two official Zalo APIs are supported, and neither signs in as a person:

- :mod:`inbox_core.zalo.bot`: the Zalo Bot Platform, a bot a client creates
  in the Zalo app and hands over as a token.
- :mod:`inbox_core.zalo.oa`: the Official Account API v3, authorised by the
  account's administrator through OAuth v4.

Message text and tokens never reach a log: the relay logs identifiers and
counts only. See ``docs/zalo.md``.
"""

import logging

__all__: list[str] = []

# httpx logs every request's URL at INFO, and a Bot Platform URL holds the
# bot's token. The relay's logs carry identifiers and counts only.
logging.getLogger("httpx").setLevel(logging.WARNING)
