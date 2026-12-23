"""What the relay keeps: clients, their tokens, threads, the event queue and sent ids.

Every token, secret and message body is stored only as a
:class:`inbox_core.crypto.FieldCipher` token, bound to its column and client
so a value moved between rows fails to open. Timestamps are naive UTC.
Every method runs in its own transaction and commits before it returns.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import (
    Boolean,
    Column,
    DateTime,
    Engine,
    ForeignKey,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    delete,
    insert,
    or_,
    select,
    update,
)
from sqlalchemy.exc import IntegrityError

from inbox_core.crypto import FieldCipher
from inbox_core.zalo.model import InboundEvent

__all__ = ["Client", "QueuedEvent", "Thread", "ZaloStore", "create_schema", "metadata"]

metadata = MetaData()

clients = Table(
    "zalo_clients",
    metadata,
    Column("name", String(64), primary_key=True),
    Column("route", String(8), nullable=False),
    Column("status", String(16), nullable=False),
    Column("account_id", Integer, nullable=False),
    Column("inbox_id", Integer, nullable=True),
    Column("chatwoot_token", Text, nullable=False),
    Column("hook_hash", String(64), nullable=False),
    Column("bot_token", Text, nullable=True),
    Column("bot_secret", Text, nullable=True),
    Column("oa_id", String(64), nullable=True, unique=True),
    Column("oa_access", Text, nullable=True),
    Column("oa_refresh", Text, nullable=True),
    Column("oa_expires_at", DateTime, nullable=True),
)
threads = Table(
    "zalo_threads",
    metadata,
    Column("client", String(64), ForeignKey("zalo_clients.name"), primary_key=True),
    Column("user_id", String(128), primary_key=True),
    Column("contact_id", Integer, nullable=False),
    Column("conversation_id", Integer, nullable=False),
    Column("last_inbound_at", DateTime, nullable=True),
    UniqueConstraint("client", "conversation_id"),
)
events = Table(
    "zalo_events",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("client", String(64), nullable=False),
    Column("dedupe_key", String(200), nullable=False),
    Column("payload", Text, nullable=False),
    Column("received_at", DateTime, nullable=False),
    Column("attempts", Integer, nullable=False, default=0),
    Column("done", Boolean, nullable=False, default=False),
    Column("retry_at", DateTime, nullable=True),
    UniqueConstraint("client", "dedupe_key"),
)
sent = Table(
    "zalo_sent",
    metadata,
    Column("client", String(64), nullable=False),
    Column("key", String(200), nullable=False),
    UniqueConstraint("client", "key"),
)
pending = Table(
    "zalo_oauth_pending",
    metadata,
    Column("state_hash", String(64), primary_key=True),
    Column("client", String(64), nullable=False),
    Column("verifier", Text, nullable=False),
    Column("created_at", DateTime, nullable=False),
)

PENDING_LIFETIME = timedelta(minutes=30)
MAX_ATTEMPTS = 6
RETRY_SECONDS = 10


def create_schema(engine: Engine) -> None:
    """Create the relay's tables if they do not exist."""
    metadata.create_all(engine)


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


@dataclass(frozen=True)
class Client:
    """One client's relay settings. Secrets are decrypted and hidden from ``repr``."""

    name: str
    route: str
    status: str
    account_id: int
    inbox_id: int | None
    hook_hash: str = field(repr=False)
    chatwoot_token: str = field(repr=False)
    bot_token: str = field(default="", repr=False)
    bot_secret: str = field(default="", repr=False)
    oa_id: str = ""
    oa_access: str = field(default="", repr=False)
    oa_refresh: str = field(default="", repr=False)
    oa_expires_at: datetime | None = None


@dataclass(frozen=True)
class Thread:
    """A Zalo user's conversation in a client's Chatwoot inbox."""

    client: str
    user_id: str
    contact_id: int
    conversation_id: int
    last_inbound_at: datetime | None


@dataclass(frozen=True)
class QueuedEvent:
    """An accepted webhook event waiting to be relayed. ``event`` holds message text."""

    id: int
    client: str
    attempts: int
    event: InboundEvent = field(repr=False)


class ZaloStore:
    """SQLAlchemy-backed relay state."""

    def __init__(
        self, engine: Engine, cipher: FieldCipher, clock: Callable[[], datetime] = _now
    ) -> None:
        self._engine = engine
        self._cipher = cipher
        self._clock = clock

    def _seal(self, value: str, column: str, client: str) -> str:
        return self._cipher.encrypt(value, f"zalo.{column}:{client}")

    def _open(self, token: str | None, column: str, client: str) -> str:
        if not token:
            return ""
        return self._cipher.decrypt(token, f"zalo.{column}:{client}", ids=client)

    def _client(self, row: Any) -> Client:
        name = row["name"]
        return Client(
            name=name,
            route=row["route"],
            status=row["status"],
            account_id=row["account_id"],
            inbox_id=row["inbox_id"],
            hook_hash=row["hook_hash"],
            chatwoot_token=self._open(row["chatwoot_token"], "chatwoot_token", name),
            bot_token=self._open(row["bot_token"], "bot_token", name),
            bot_secret=self._open(row["bot_secret"], "bot_secret", name),
            oa_id=row["oa_id"] or "",
            oa_access=self._open(row["oa_access"], "oa_access", name),
            oa_refresh=self._open(row["oa_refresh"], "oa_refresh", name),
            oa_expires_at=row["oa_expires_at"],
        )

    # -- clients ---------------------------------------------------------

    def add_client(
        self,
        name: str,
        route: str,
        *,
        account_id: int,
        chatwoot_token: str,
        hook_token: str,
        bot_token: str = "",
        bot_secret: str = "",
        status: str = "active",
    ) -> None:
        """Add a client; :class:`ValueError` when the name is taken."""
        values = {
            "name": name,
            "route": route,
            "status": status,
            "account_id": account_id,
            "chatwoot_token": self._seal(chatwoot_token, "chatwoot_token", name),
            "hook_hash": _hash(hook_token),
            "bot_token": self._seal(bot_token, "bot_token", name) if bot_token else None,
            "bot_secret": self._seal(bot_secret, "bot_secret", name) if bot_secret else None,
        }
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(clients).values(**values))
        except IntegrityError:
            raise ValueError(f"client {name!r} already exists") from None

    def get_client(self, name: str) -> Client | None:
        """The client called ``name``, or None."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(select(clients).where(clients.c.name == name)).mappings().first()
            )
        return self._client(row) if row else None

    def client_for_oa(self, oa_id: str) -> Client | None:
        """The client whose Official Account is ``oa_id``, or None."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(select(clients).where(clients.c.oa_id == oa_id))
                .mappings()
                .first()
            )
        return self._client(row) if row else None

    def list_clients(self) -> list[Client]:
        """Every client, by name."""
        with self._engine.connect() as connection:
            rows = connection.execute(select(clients).order_by(clients.c.name)).mappings().all()
        return [self._client(row) for row in rows]

    def set_status(self, name: str, status: str) -> None:
        """Set a client's status (``active``, ``paused`` or ``needs_oa``)."""
        with self._engine.begin() as connection:
            connection.execute(update(clients).where(clients.c.name == name).values(status=status))

    def set_inbox(self, name: str, inbox_id: int) -> None:
        """Record the Chatwoot inbox made for a client."""
        with self._engine.begin() as connection:
            connection.execute(
                update(clients).where(clients.c.name == name).values(inbox_id=inbox_id)
            )

    def replace_oa_tokens(
        self, name: str, *, oa_id: str, access: str, refresh: str, expires_at: datetime
    ) -> None:
        """Store a new token pair, encrypted. Commits before it returns.

        Called with every pair Zalo issues before the access token is used,
        because the pair's refresh token replaces a single-use one.
        """
        with self._engine.begin() as connection:
            connection.execute(
                update(clients)
                .where(clients.c.name == name)
                .values(
                    oa_id=oa_id,
                    oa_access=self._seal(access, "oa_access", name),
                    oa_refresh=self._seal(refresh, "oa_refresh", name),
                    oa_expires_at=expires_at,
                    status="active",
                )
            )

    def hook_matches(self, name: str, hook_token: str) -> bool:
        """True when ``hook_token`` is the one Chatwoot was given for this client's inbox."""
        client = self.get_client(name)
        return client is not None and _hash(hook_token) == client.hook_hash

    # -- OAuth in flight ---------------------------------------------------

    def begin_oauth(self, name: str, state: str, verifier: str) -> None:
        """Keep a PKCE verifier until the administrator comes back with ``state``."""
        with self._engine.begin() as connection:
            connection.execute(delete(pending).where(pending.c.client == name))
            connection.execute(
                insert(pending).values(
                    state_hash=_hash(state),
                    client=name,
                    verifier=self._seal(verifier, "verifier", name),
                    created_at=self._clock(),
                )
            )

    def finish_oauth(self, state: str) -> tuple[str, str] | None:
        """``(client, verifier)`` for a state seen once and not expired, else None."""
        digest = _hash(state)
        with self._engine.begin() as connection:
            row = (
                connection.execute(select(pending).where(pending.c.state_hash == digest))
                .mappings()
                .first()
            )
            connection.execute(delete(pending).where(pending.c.state_hash == digest))
        if row is None or self._clock() - row["created_at"] > PENDING_LIFETIME:
            return None
        return row["client"], self._open(row["verifier"], "verifier", row["client"])

    # -- threads -----------------------------------------------------------

    def get_thread(self, client: str, user_id: str) -> Thread | None:
        """A user's thread in a client's inbox, or None."""
        return self._thread(
            select(threads).where(threads.c.client == client, threads.c.user_id == user_id)
        )

    def thread_for_conversation(self, client: str, conversation_id: int) -> Thread | None:
        """The thread of a Chatwoot conversation, or None."""
        return self._thread(
            select(threads).where(
                threads.c.client == client, threads.c.conversation_id == conversation_id
            )
        )

    def _thread(self, statement: Any) -> Thread | None:
        with self._engine.connect() as connection:
            row = connection.execute(statement).mappings().first()
        if row is None:
            return None
        return Thread(
            row["client"],
            row["user_id"],
            row["contact_id"],
            row["conversation_id"],
            row["last_inbound_at"],
        )

    def save_thread(self, client: str, user_id: str, contact_id: int, conversation_id: int) -> None:
        """Remember which conversation a Zalo user's messages go to."""
        with self._engine.begin() as connection:
            connection.execute(
                delete(threads).where(threads.c.client == client, threads.c.user_id == user_id)
            )
            connection.execute(
                insert(threads).values(
                    client=client,
                    user_id=user_id,
                    contact_id=contact_id,
                    conversation_id=conversation_id,
                )
            )

    def drop_thread(self, client: str, user_id: str) -> None:
        """Forget a user's thread, after Chatwoot no longer has its conversation."""
        with self._engine.begin() as connection:
            connection.execute(
                delete(threads).where(threads.c.client == client, threads.c.user_id == user_id)
            )

    def touch_inbound(self, client: str, user_id: str, when: datetime) -> None:
        """Record when the customer last wrote, for the OA's seven-day reply window."""
        with self._engine.begin() as connection:
            connection.execute(
                update(threads)
                .where(threads.c.client == client, threads.c.user_id == user_id)
                .values(last_inbound_at=when)
            )

    # -- queue -------------------------------------------------------------

    def enqueue(self, client: str, event: InboundEvent, *, delay: timedelta = timedelta(0)) -> bool:
        """Queue an event, to be relayed after ``delay``; False when its message id is queued."""
        payload = json.dumps(
            {
                "kind": event.kind,
                "user_id": event.user_id,
                "message_id": event.message_id,
                "sent_at_ms": event.sent_at_ms,
                "display_name": event.display_name,
                "text": event.text,
                "media_urls": list(event.media_urls),
                "echo": event.echo,
                "oa_id": event.oa_id,
            }
        )
        key = f"{'echo' if event.echo else 'in'}:{event.message_id}"
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(events).values(
                        client=client,
                        dedupe_key=key,
                        payload=self._seal(payload, "payload", client),
                        received_at=self._clock(),
                        retry_at=self._clock() + delay if delay else None,
                        attempts=0,
                        done=False,
                    )
                )
        except IntegrityError:
            return False
        return True

    def next_event(self) -> QueuedEvent | None:
        """The oldest event not done and not given up on, or None."""
        with self._engine.connect() as connection:
            row = (
                connection.execute(
                    select(events)
                    .where(
                        events.c.done.is_(False),
                        events.c.attempts < MAX_ATTEMPTS,
                        or_(events.c.retry_at.is_(None), events.c.retry_at <= self._clock()),
                    )
                    .order_by(events.c.id)
                    .limit(1)
                )
                .mappings()
                .first()
            )
        if row is None:
            return None
        data = json.loads(self._open(row["payload"], "payload", row["client"]))
        event = InboundEvent(
            kind=data["kind"],
            user_id=data["user_id"],
            message_id=data["message_id"],
            sent_at_ms=data["sent_at_ms"],
            display_name=data["display_name"],
            text=data["text"],
            media_urls=tuple(data["media_urls"]),
            echo=data["echo"],
            oa_id=data["oa_id"],
        )
        return QueuedEvent(row["id"], row["client"], row["attempts"], event)

    def finish_event(self, event_id: int, *, failed: bool) -> None:
        """Mark an event done, or count a failed attempt and delay the next one.

        The wait grows from 10 seconds, times three each attempt, so an
        outage of Chatwoot is ridden out in minutes without a retry storm.
        """
        values: dict[str, Any]
        if failed:
            with self._engine.connect() as connection:
                tried = connection.execute(
                    select(events.c.attempts).where(events.c.id == event_id)
                ).scalar_one()
            wait = timedelta(seconds=RETRY_SECONDS * 3**tried)
            values = {"attempts": tried + 1, "retry_at": self._clock() + wait}
        else:
            values = {"done": True}
        with self._engine.begin() as connection:
            connection.execute(update(events).where(events.c.id == event_id).values(**values))
            if not failed:
                # Done events keep only their dedupe key; the text goes at once.
                connection.execute(update(events).where(events.c.id == event_id).values(payload=""))

    def retry_given_up(self) -> int:
        """Give every event that failed all its attempts a fresh start; returns how many."""
        with self._engine.begin() as connection:
            result = connection.execute(
                update(events)
                .where(events.c.done.is_(False), events.c.attempts >= MAX_ATTEMPTS)
                .values(attempts=0, retry_at=None)
            )
        return int(result.rowcount)

    def given_up(self) -> int:
        """How many events failed every attempt and wait for a person."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(events.c.id).where(
                    events.c.done.is_(False), events.c.attempts >= MAX_ATTEMPTS
                )
            ).all()
        return len(rows)

    # -- ids already relayed -----------------------------------------------

    def first_time(self, client: str, key: str) -> bool:
        """Record ``key`` for a client; False when it was recorded before."""
        try:
            with self._engine.begin() as connection:
                connection.execute(insert(sent).values(client=client, key=key))
        except IntegrityError:
            return False
        return True

    def seen(self, client: str, key: str) -> bool:
        """True when ``key`` was recorded for this client."""
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(sent.c.key).where(sent.c.client == client, sent.c.key == key)
                ).first()
                is not None
            )
