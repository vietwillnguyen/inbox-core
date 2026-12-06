"""The package itself: importable, versioned, typed, and side-effect free on import."""

import importlib
import logging
from importlib import resources
from pathlib import Path

import pytest

import inbox_core


def test_version_is_exposed_and_matches_metadata() -> None:
    from importlib.metadata import version

    assert inbox_core.__version__ == version("inbox-core")


def test_package_ships_a_py_typed_marker() -> None:
    assert resources.files("inbox_core").joinpath("py.typed").is_file()


def test_import_adds_no_handlers_beyond_a_null_handler() -> None:
    # A library must never configure logging for its host application.
    importlib.reload(inbox_core)
    handlers = logging.getLogger("inbox_core").handlers
    assert all(isinstance(handler, logging.NullHandler) for handler in handlers)
    assert logging.getLogger("inbox_core").propagate is True


def test_import_creates_no_files(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    importlib.reload(inbox_core)
    assert list(tmp_path.iterdir()) == []


CORE_ONLY = """
import importlib.abc
import json
import sys

blocked = set(json.loads(sys.argv[1]))


class Blocker(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if name.partition(".")[0] in blocked:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)
        return None


sys.meta_path.insert(0, Blocker())

import inbox_core
from inbox_core.handlers import ExtractiveGenerator, GroundedAnswer, HandlerRequest
from inbox_core.knowledge import InMemoryRetriever, KnowledgeEntry
from inbox_core.triage import TriageDecision
from tests.helpers import bike_config, message

entries = (KnowledgeEntry("KB-1", "Calling", "Ring our coordinator on +1 415 555 2671."),)
handler = GroundedAnswer(InMemoryRetriever(entries), ExtractiveGenerator(), min_score=0.1)
decision = TriageDecision("faq", "en", 0.9, False, False, "test", tier="auto_answer")
request = HandlerRequest(message("How do I ring the coordinator?"), decision, bike_config())
result = handler.handle(request)
print(result.outcome, result.reason)
"""


def _extra_only_modules() -> list[str]:
    import re
    from importlib.metadata import packages_distributions, requires

    core: set[str] = set()
    extra: set[str] = set()
    for line in requires("inbox-core") or ():
        found = re.match(r"[A-Za-z0-9._-]+", line)
        assert found is not None
        name = found.group(0).lower().replace("_", "-")
        (extra if ";" in line else core).add(name)
    only = extra - core
    return sorted(
        module
        for module, dists in packages_distributions().items()
        if any(d.lower().replace("_", "-") in only for d in dists)
    )


def test_the_core_and_a_grounded_answer_need_no_extra() -> None:
    # The reply checks every answer for unlisted phone numbers, so whatever
    # does that must ship with the core: a core-only install imports the
    # package and still hands off a reply holding an unlisted number.
    import json
    import subprocess
    import sys

    blocked = _extra_only_modules()
    assert "bs4" in blocked
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run(  # noqa: S603 - this interpreter and our own script
        [sys.executable, "-c", CORE_ONLY, json.dumps(blocked)],
        capture_output=True,
        text=True,
        cwd=root,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "hand_off the answer gives an unlisted phone number"
