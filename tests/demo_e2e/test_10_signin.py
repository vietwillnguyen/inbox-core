"""The owner's dashboard sign-in, from ``.local/people.env``, and ``demo.sh signin``.

Chatwoot's Rack::Attack allows 5 sign-ins in 5 minutes per address. Behind the
proxy every browser on the machine has one address, so a few wrong passwords
refuse the right one too: the page stays on the sign-in form. ``demo.sh signin``
says so and lifts the lock. A password changed in the dashboard is never reset
by the seed; ``demo.sh signin`` and ``seed`` say so, and ``signin sync`` sets it
back to the file's. An email changed in the file after the seed is the seeded
administrator's once ``signin sync`` gives it the file's email.
"""

from __future__ import annotations

import time
from collections.abc import Iterator

import httpx
import pytest

from tests.demo_e2e.bundle import LOCAL, compose, demo, read_env, run_demo

DIFFERS = "has another password than deploy/demo/.local/people.env"


@pytest.fixture
def people(bundle: dict[str, str]) -> Iterator[dict[str, str]]:
    # Every test starts and ends with the file's password and no lock.
    demo("signin", "sync")
    yield read_env("people.env")
    demo("signin", "sync")


def sign_in(bundle: dict[str, str], email: str, password: str) -> int:
    response = httpx.post(
        f"{bundle['CHAT_ORIGIN']}/auth/sign_in",
        json={"email": email, "password": password},
        timeout=30,
    )
    return response.status_code


def test_the_files_password_signs_in(bundle: dict[str, str], people: dict[str, str]) -> None:
    lines = demo("signin").splitlines()
    assert "  Password         the file's password is the administrator's" in lines
    assert "  Lock             none: Chatwoot is not refusing sign-ins" in lines
    assert people["CHATWOOT_ADMIN_PASSWORD"] not in "\n".join(lines)
    email, password = people["CHATWOOT_ADMIN_EMAIL"], people["CHATWOOT_ADMIN_PASSWORD"]
    assert sign_in(bundle, email, password) == 200


def test_wrong_passwords_lock_out_the_right_one_until_signin_lifts_it(
    bundle: dict[str, str], people: dict[str, str]
) -> None:
    email, password = people["CHATWOOT_ADMIN_EMAIL"], people["CHATWOOT_ADMIN_PASSWORD"]
    # Rack::Attack counts in fixed 5-minute windows: all six in one.
    left = 300 - time.time() % 300
    if left < 30:
        time.sleep(left + 1)
    for attempt in range(5):
        assert sign_in(bundle, email, f"Saved-earlier-{attempt}-Aa1!") == 401
    assert sign_in(bundle, email, password) == 429
    lines = demo("signin").splitlines()
    assert "  Lock             lifted: Chatwoot was refusing every sign-in after 6 tries" in lines
    assert sign_in(bundle, email, password) == 200


def test_a_changed_password_is_reported_and_sync_sets_the_files(
    bundle: dict[str, str], people: dict[str, str]
) -> None:
    email, password = people["CHATWOOT_ADMIN_EMAIL"], people["CHATWOOT_ADMIN_PASSWORD"]
    changed = "Changed-in-profile-Aa1!"
    # As the owner would in Profile settings.
    change = (
        "User.find_by!(email: ENV['EMAIL'])"
        ".update!(password: ENV['CHANGED'], password_confirmation: ENV['CHANGED'])"
    )
    compose(
        *("exec", "-T", "-e", f"EMAIL={email}", "-e", f"CHANGED={changed}", "rails"),
        *("bundle", "exec", "rails", "runner", change),
    )
    assert sign_in(bundle, email, password) == 401

    refused = run_demo("signin", check=False)
    assert refused.returncode == 1
    assert DIFFERS in refused.stderr
    assert "signin sync" in refused.stderr
    seeded = run_demo("seed")
    assert DIFFERS in seeded.stderr
    # The seed keeps the password the owner chose.
    assert sign_in(bundle, email, changed) == 200

    lines = demo("signin", "sync").splitlines()
    assert "  Password         set to the file's (open dashboard sessions are signed out)" in lines
    assert sign_in(bundle, email, password) == 200
    assert sign_in(bundle, email, changed) == 401


def test_a_changed_email_is_reported_and_sync_gives_it_to_the_administrator(
    bundle: dict[str, str], people: dict[str, str]
) -> None:
    email, password = people["CHATWOOT_ADMIN_EMAIL"], people["CHATWOOT_ADMIN_PASSWORD"]
    changed = "new-owner@quillmoor.example"
    path = LOCAL / "people.env"
    kept = path.read_text()
    # As the owner would, after the seed: a new email in people.env.
    path.write_text(
        kept.replace(f"CHATWOOT_ADMIN_EMAIL={email}", f"CHATWOOT_ADMIN_EMAIL={changed}")
    )
    try:
        refused = run_demo("signin", check=False)
        assert refused.returncode == 1
        assert f"signs in as {email}, not with" in refused.stderr
        assert "signin sync" in refused.stderr
        assert password not in refused.stdout + refused.stderr

        lines = demo("signin", "sync").splitlines()
        assert f"  Email            set to the file's, {changed}" in lines
        assert sign_in(bundle, changed, password) == 200
        assert sign_in(bundle, email, password) == 401
        assert (
            "  Password         the file's password is the administrator's"
            in demo("signin").splitlines()
        )
    finally:
        # Back to the seeded email: the fixture's sync gives it back to the administrator.
        path.write_text(kept)
    lines = demo("signin", "sync").splitlines()
    assert f"  Email            set to the file's, {email}" in lines
    assert sign_in(bundle, email, password) == 200
