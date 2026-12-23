"""Fixtures for the Zalo relay: the real relay over fake Zalo and fake Chatwoot."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine

from inbox_core.crypto import FieldCipher, generate_key_entry, parse_keys
from inbox_core.zalo.relay import OaApp, Relay
from inbox_core.zalo.store import ZaloStore, create_schema
from tests.zalo.fakes import APP_ID, APP_SECRET, CHATWOOT, OA_SECRET, FakeWorld

ORIGIN = "https://relay.example.com"


class Clock:
    """A naive-UTC clock a test can move."""

    def __init__(self) -> None:
        self.now = datetime(2026, 12, 20, 9, 0, 0, tzinfo=UTC).replace(tzinfo=None)

    def __call__(self) -> datetime:
        return self.now


@pytest.fixture
def cipher() -> FieldCipher:
    return parse_keys(generate_key_entry("k1"))


@pytest.fixture
def world() -> FakeWorld:
    return FakeWorld()


@pytest.fixture
def clock() -> Clock:
    return Clock()


@pytest.fixture
def store(tmp_path: Path, cipher: FieldCipher, clock: Clock) -> Iterator[ZaloStore]:
    engine = create_engine(f"sqlite:///{tmp_path / 'zalo.db'}")
    create_schema(engine)
    yield ZaloStore(engine, cipher, clock)
    # Python 3.13 reports a pooled SQLite connection left open as an error under
    # filterwarnings = error.
    engine.dispose()


@pytest.fixture
def relay(store: ZaloStore, world: FakeWorld, clock: Clock) -> Relay:
    return Relay(
        store,
        chatwoot_url=CHATWOOT,
        public_origin=ORIGIN,
        http=world.client(),
        oa_app=OaApp(APP_ID, APP_SECRET, OA_SECRET),
        clock=clock,
    )
