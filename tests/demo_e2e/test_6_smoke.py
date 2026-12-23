"""The operator's smoke test passes against the running bundle."""

from __future__ import annotations

import subprocess

from tests.demo_e2e.bundle import demo, refill_message_limit


def test_the_smoke_test_passes_and_checks_the_answer_and_its_sources_in_the_audit(
    bundle: dict[str, str],
) -> None:
    # The smoke test posts as a new visitor from the address the suite drained.
    refill_message_limit(bundle)
    try:
        lines = demo("smoke").splitlines()
    except subprocess.CalledProcessError as failed:
        raise AssertionError(f"the smoke test failed:\n{failed.stdout}") from None
    assert lines, "the smoke test printed nothing"
    assert all(line.startswith(("ok  ", "     ", "skip")) for line in lines), lines
    assert "ok   website: no reply names a source to the visitor" in lines
    assert "ok   website: the answer says what the client's [smoke] table expects" in lines
    assert "ok   website: the audit record keeps the answer's sources" in lines
    assert "ok   website: the check's conversation and contact are deleted" in lines


def test_a_model_changes_gate_passes_while_a_model_route_answers(
    bundle: dict[str, str],
) -> None:
    # The gate of a model change (inbox-core-deploy reload-models, and the
    # console's changes): a change whose routes answer must pass it.
    refill_message_limit(bundle)
    try:
        lines = demo("smoke", "--models").splitlines()
    except subprocess.CalledProcessError as failed:
        raise AssertionError(f"the model change's gate failed:\n{failed.stdout}") from None
    assert "ok   website: a model route classified the message" in lines
