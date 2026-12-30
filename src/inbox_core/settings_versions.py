"""A client's settings as numbered versions, kept in the service's own database.

A version is the mapping :meth:`inbox_core.config.ClientConfig.from_mapping`
reads (the parsed ``client.toml``), saved whole with who saved it, when, a
short note, where it came from and the names of the settings it changed. A
version is never edited: a change is a new version, and a restore is a new
version holding an older mapping.

**Golden cases.** A version also keeps the client's golden test cases (the
``cases`` list of a golden set file, :mod:`inbox_core.evals.golden`), saved in
the same transaction under the same number, so a category and the cases that
test it change together. A save that does not name the cases keeps the base
version's. Only their shape is checked here (a list of tables, no secret);
whether they fit the settings is for the checks and the golden-set test to say.

**Where versions come from.** ``file`` is the mounted ``client.toml``, with
the golden set file when the service names one, imported when the service
starts: as version 1 on an empty database, and as a new version when either
file's content differs from the last import. Each file is compared on its own:
a file that is unchanged since then adds nothing and keeps what the console
saved for it, so a console change survives a restart. ``console`` is an
administrator's publish. ``restore`` is an earlier version published again.

**Stale publishes.** Every publish names the version it was made from. The
version number is the table's primary key, so two publishes from one base
cannot both succeed: the later one is refused with
:class:`SettingsConflict`, which names the settings the newer versions changed.

**No secrets.** A version holds ``${VARIABLE}`` placeholders, never the secret
they stand for. :func:`secret_problems` refuses a mapping that has a setting
named like a secret, or a value shaped like a key, and it names where, never
what.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import pairwise
from typing import Any, Literal, cast

from sqlalchemy import Engine, func, insert, select
from sqlalchemy.exc import IntegrityError

from inbox_core.config import migrate_retired_settings
from inbox_core.store import as_naive_utc
from inbox_core.store.sqlalchemy import settings_golden, settings_versions

__all__ = [
    "MAX_GOLDEN_BYTES",
    "MAX_MAPPING_BYTES",
    "MAX_NOTE",
    "SettingsConflict",
    "SettingsRejected",
    "SettingsSource",
    "SettingsVersion",
    "SqlAlchemySettingsVersions",
    "changed_keys",
    "golden_changes",
    "normalise_golden",
    "normalise_mapping",
    "secret_problems",
    "summarise",
    "to_toml",
]

SettingsSource = Literal["console", "file", "restore"]
"""Where a version came from."""

MAX_NOTE = 400
"""The longest note on a version, in characters."""

MAX_MAPPING_BYTES = 262_144
"""The largest a version's mapping may be as JSON: far above any real client's file."""

MAX_GOLDEN_BYTES = 524_288
"""The largest a version's golden cases may be as JSON: about forty times the demo's 50 cases."""

_SECRET_WORDS = frozenset(
    {"secret", "secrets", "password", "passwd", "passphrase", "token", "apikey", "credential"}
)
_SECRET_PAIRS = frozenset({("api", "key"), ("private", "key"), ("access", "key"), ("auth", "key")})
# A provider's prefix counts only at the start of a word: "sk-" also ends "desk-" and
# "ask-", so an unanchored match refuses ordinary slugs and category names.
_SECRET_VALUE = re.compile(
    r"(?<![A-Za-z0-9_])(?:"
    r"AKIA[0-9A-Z]{16}"
    r"|sk-[A-Za-z0-9_-]{20,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|gh[pousr]_[A-Za-z0-9]{30,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r")"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|[A-Za-z][A-Za-z0-9+.-]*://[^/@\s:]+:[^/@\s]+@"
)
_PLACEHOLDER = re.compile(r"\$\{[A-Za-z_][A-Za-z0-9_]*\}")
_BARE_KEY = re.compile(r"[A-Za-z0-9_-]+")


class SettingsRejected(ValueError):  # noqa: N818 - the established name for a refused input
    """A mapping cannot be saved as a version. ``problems`` never quote a value."""

    def __init__(self, problems: Iterable[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))


@dataclass(frozen=True)
class SettingsVersion:
    """One saved version of a client's settings."""

    number: int
    mapping: Mapping[str, Any]
    author: str
    created_at: datetime
    note: str
    source: SettingsSource
    changed: tuple[str, ...]
    file_digest: str = ""
    golden: tuple[Mapping[str, Any], ...] = ()
    golden_digest: str = ""


class SettingsConflict(Exception):  # noqa: N818 - the established name for a refused publish
    """A publish named a base that is no longer the newest version.

    ``changed`` holds the names of the settings and golden cases the versions
    after ``base`` changed, so the author can see what they would overwrite.
    """

    def __init__(self, base: int, current: int, changed: tuple[str, ...]) -> None:
        super().__init__(f"version {current} exists; the publish was made from version {base}")
        self.base = base
        self.current = current
        self.changed = changed


# ---- changed names ---------------------------------------------------------------


def _flatten(value: Any, path: str, out: dict[str, Any]) -> None:
    if isinstance(value, Mapping) and value:
        for key, inner in value.items():
            _flatten(inner, f"{path}.{key}" if path else str(key), out)
        return
    if isinstance(value, list) and value and all(isinstance(item, Mapping) for item in value):
        names = [item.get("name") for item in value]
        if all(isinstance(name, str) and name for name in names) and len(set(names)) == len(names):
            for item, name in zip(value, names, strict=True):
                _flatten(item, f"{path}[{name}]", out)
            return
    out[path] = value


def changed_keys(old: Mapping[str, Any], new: Mapping[str, Any]) -> tuple[str, ...]:
    """The names of the settings that differ between two mappings, sorted.

    A table is named down to its settings, and a list of tables that each have
    a ``name`` (the categories) down to the one that changed, as
    ``triage.categories[billing].auto_answer``. Only names are returned.
    """
    before: dict[str, Any] = {}
    after: dict[str, Any] = {}
    _flatten(old, "", before)
    _flatten(new, "", after)
    missing = object()
    return tuple(
        sorted(
            key
            for key in before.keys() | after.keys()
            if before.get(key, missing) != after.get(key, missing)
        )
    )


def golden_changes(
    old: Sequence[Mapping[str, Any]], new: Sequence[Mapping[str, Any]]
) -> tuple[str, ...]:
    """The golden cases that differ between two versions, as ``golden.cases[<id>]``, sorted.

    A case is matched by its ``id``; cases without one are named together as
    ``golden.cases``. A change of order alone names nothing.
    """

    def by_id(cases: Sequence[Mapping[str, Any]]) -> dict[str, list[Mapping[str, Any]]]:
        found: dict[str, list[Mapping[str, Any]]] = {}
        for case in cases:
            key = case.get("id")
            found.setdefault(key if isinstance(key, str) else "", []).append(case)
        return found

    before, after = by_id(old), by_id(new)
    return tuple(
        sorted(
            f"golden.cases[{key}]" if key else "golden.cases"
            for key in before.keys() | after.keys()
            if before.get(key) != after.get(key)
        )
    )


# ---- what a version may hold ---------------------------------------------------------


def _words(key: str) -> list[str]:
    return [word for word in re.split(r"[^a-z0-9]+", key.lower()) if word]


def _walk(value: Any, path: str) -> Iterable[tuple[str, str, Any]]:
    """Every ``(path, key, value)``, with the key of a table entry and the path of a leaf."""
    if isinstance(value, Mapping):
        for key, inner in value.items():
            here = f"{path}.{key}" if path else str(key)
            yield here, str(key), inner
            yield from _walk(inner, here)
    elif isinstance(value, (list, tuple)):
        for index, inner in enumerate(value):
            yield from _walk(inner, f"{path}[{index}]")


def secret_problems(mapping: Mapping[str, Any]) -> list[str]:
    """Where a mapping holds what looks like a secret. Names places, never values.

    A setting named like a secret (a ``token``, a ``password``, an ``api_key``)
    is refused unless its value is only a ``${VARIABLE}`` placeholder, and so is
    any text shaped like a provider key, a private key or a URL with a password.
    """
    problems: list[str] = []
    for path, key, value in _walk(mapping, ""):
        words = _words(key)
        named = any(word in _SECRET_WORDS for word in words) or any(
            pair in _SECRET_PAIRS for pair in pairwise(words)
        )
        if isinstance(value, str):
            stripped = _PLACEHOLDER.sub("", value)
            if named and stripped.strip():
                problems.append(
                    f"{path} is named like a secret; write a ${{VARIABLE}} placeholder "
                    "and keep the secret in the service's environment"
                )
            elif _SECRET_VALUE.search(stripped):
                problems.append(
                    f"{path} holds what looks like a key or a password; write a "
                    "${VARIABLE} placeholder and keep the secret in the service's environment"
                )
        elif named and not isinstance(value, (Mapping, list, tuple)):
            problems.append(f"{path} is named like a secret; a version holds no secrets")
    return problems


def normalise_mapping(mapping: object) -> dict[str, Any]:
    """The mapping as plain JSON data, or :class:`SettingsRejected`.

    Settings are text, numbers, booleans, lists and tables; a date, a NaN or a
    key that is not text is refused rather than saved in a form the next read
    would change. A retired setting is saved as what it meant
    (:func:`inbox_core.config.migrate_retired_settings`), so a version holds
    only settings the console shows.
    """
    if not isinstance(mapping, Mapping):
        raise SettingsRejected(["the settings must be a table"])
    try:
        text = json.dumps(mapping, allow_nan=False, sort_keys=False)
    except (TypeError, ValueError):
        raise SettingsRejected(
            ["the settings hold a value that is not text, a number, a boolean, a list or a table"]
        ) from None
    if len(text.encode("utf-8")) > MAX_MAPPING_BYTES:
        raise SettingsRejected([f"the settings are larger than {MAX_MAPPING_BYTES} bytes"])
    return migrate_retired_settings(json.loads(text))


def normalise_golden(cases: object) -> list[dict[str, Any]]:
    """Golden cases as plain JSON data, or :class:`SettingsRejected`.

    They must be a list of tables, each made of text, numbers, booleans, lists
    and tables, :data:`MAX_GOLDEN_BYTES` at most as JSON, and hold no secret.
    What each case says is not checked here.
    """
    if not isinstance(cases, (list, tuple)):
        raise SettingsRejected(["the golden cases must be a list of cases"])
    problems = [
        f"golden case {number} must be a table"
        for number, case in enumerate(cases, start=1)
        if not isinstance(case, Mapping)
    ]
    if problems:
        raise SettingsRejected(problems)
    try:
        text = json.dumps(list(cases), allow_nan=False)
    except (TypeError, ValueError):
        raise SettingsRejected(
            ["a golden case holds a value that is not text, a number, a boolean, a list or a table"]
        ) from None
    if len(text.encode("utf-8")) > MAX_GOLDEN_BYTES:
        raise SettingsRejected([f"the golden cases are larger than {MAX_GOLDEN_BYTES} bytes"])
    clean = cast("list[dict[str, Any]]", json.loads(text))
    secrets = secret_problems({"golden": clean})
    if secrets:
        raise SettingsRejected(secrets)
    return clean


# ---- TOML out ------------------------------------------------------------------------


def _key(key: str) -> str:
    return key if _BARE_KEY.fullmatch(key) else json.dumps(key, ensure_ascii=False)


def _scalar(value: Any) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("TOML holds no NaN or infinity")
        return repr(value)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(_scalar(item) for item in value) + "]"
    if isinstance(value, Mapping):
        return "{ " + ", ".join(f"{_key(str(k))} = {_scalar(v)}" for k, v in value.items()) + " }"
    raise ValueError("a setting holds a value TOML cannot write")


def _is_table_list(value: Any) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(i, Mapping) for i in value)


def _table(
    lines: list[str], path: tuple[str, ...], table: Mapping[str, Any], *, array: bool
) -> None:
    header = ".".join(_key(part) for part in path)
    if path:
        if lines:
            lines.append("")
        lines.append(f"[[{header}]]" if array else f"[{header}]")
    nested: list[tuple[str, Any]] = []
    for key, value in table.items():
        if (isinstance(value, Mapping) and value) or _is_table_list(value):
            nested.append((key, value))
        else:
            lines.append(f"{_key(str(key))} = {_scalar(value)}")
    for key, value in nested:
        if isinstance(value, Mapping):
            _table(lines, (*path, str(key)), value, array=False)
        else:
            for item in value:
                _table(lines, (*path, str(key)), item, array=True)


def to_toml(mapping: Mapping[str, Any]) -> str:
    """A mapping as a TOML document that ``tomllib`` reads back to the same mapping.

    Written here, rather than by a package, because a client's settings use only
    text, numbers, booleans, lists and tables. Comments in a file are not part
    of a version and are not kept.
    """
    lines: list[str] = []
    _table(lines, (), mapping, array=False)
    return "\n".join(lines) + "\n"


# ---- the table -------------------------------------------------------------------------


class SqlAlchemySettingsVersions:
    """Versions in ``inbox_settings_versions``, each call in its own transaction."""

    def __init__(
        self, engine: Engine, *, clock: Callable[[], datetime] = lambda: datetime.now(UTC)
    ) -> None:
        self._engine = engine
        self._clock = clock

    @staticmethod
    def _row(row: Any) -> SettingsVersion:
        return SettingsVersion(
            number=row.version,
            mapping=row.mapping,
            author=row.author,
            created_at=row.created_at.replace(tzinfo=UTC),
            note=row.note,
            source=row.source,
            changed=tuple(row.changed),
            file_digest=row.file_digest,
            # A version saved before golden cases were kept has no row: no cases.
            golden=tuple(row.golden or ()),
            golden_digest=row.golden_digest or "",
        )

    @staticmethod
    def _select() -> Any:
        """Each version with its golden cases."""
        return select(
            settings_versions,
            settings_golden.c.cases.label("golden"),
            settings_golden.c.file_digest.label("golden_digest"),
        ).select_from(
            settings_versions.outerjoin(
                settings_golden, settings_golden.c.version == settings_versions.c.version
            )
        )

    def latest_number(self) -> int:
        """The newest version's number, 0 when there is none. One cheap read per message."""
        with self._engine.connect() as connection:
            found = connection.execute(select(func.max(settings_versions.c.version))).scalar()
        return int(found or 0)

    def get(self, number: int) -> SettingsVersion | None:
        """One version, or None."""
        with self._engine.connect() as connection:
            row = connection.execute(
                self._select().where(settings_versions.c.version == number)
            ).first()
        return self._row(row) if row is not None else None

    def current(self) -> SettingsVersion | None:
        """The newest version, or None on an empty database."""
        with self._engine.connect() as connection:
            row = connection.execute(
                self._select().order_by(settings_versions.c.version.desc()).limit(1)
            ).first()
        return self._row(row) if row is not None else None

    def history(self, limit: int = 200) -> tuple[SettingsVersion, ...]:
        """The newest ``limit`` versions, newest first."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._select().order_by(settings_versions.c.version.desc()).limit(limit)
            ).all()
        return tuple(self._row(row) for row in rows)

    def since(self, base: int) -> tuple[SettingsVersion, ...]:
        """The versions after ``base``, oldest first."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                self._select()
                .where(settings_versions.c.version > base)
                .order_by(settings_versions.c.version)
            ).all()
        return tuple(self._row(row) for row in rows)

    def golden_file_import(self) -> SettingsVersion | None:
        """The newest version that brought in a golden set file's tests, or None.

        A file import carries the last golden digest forward when the file did
        not change, so only a version whose digest differs from the one before
        it among file imports counts. Reads each file import's number and
        digest alone, then the one version found.
        """
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(settings_versions.c.version, settings_golden.c.file_digest)
                .select_from(
                    settings_versions.outerjoin(
                        settings_golden, settings_golden.c.version == settings_versions.c.version
                    )
                )
                .where(settings_versions.c.source == "file")
                .order_by(settings_versions.c.version)
            ).all()
        seen = ""
        found = 0
        for number, digest in rows:
            if digest and digest != seen:
                found = number
            seen = digest or seen
        return self.get(found) if found else None

    def last_file_digests(self) -> tuple[str, str] | None:
        """The client file's and the golden set file's digests at the newest file import.

        None when nothing was imported from a file; a digest is empty for a
        file that import did not have.
        """
        with self._engine.connect() as connection:
            row = connection.execute(
                self._select()
                .where(settings_versions.c.source == "file")
                .order_by(settings_versions.c.version.desc())
                .limit(1)
            ).first()
        return (row.file_digest, row.golden_digest or "") if row is not None else None

    def save(
        self,
        mapping: Mapping[str, Any],
        *,
        base: int,
        author: str,
        note: str,
        source: SettingsSource,
        file_digest: str = "",
        golden: Sequence[Mapping[str, Any]] | None = None,
        golden_digest: str = "",
    ) -> SettingsVersion:
        """Save ``mapping`` and ``golden``, the golden cases, as version ``base + 1``.

        ``golden`` None keeps the base version's cases; an empty list keeps none.
        Raises :class:`SettingsRejected` for a mapping or cases that cannot be
        a version and :class:`SettingsConflict` when ``base`` is not the newest
        version. The mapping must already have been validated as a whole by the
        caller.
        """
        clean = normalise_mapping(mapping)
        problems = secret_problems(clean)
        if len(note) > MAX_NOTE:
            problems.append(f"the note is longer than {MAX_NOTE} characters")
        if golden is not None:
            try:
                cases = normalise_golden(golden)
            except SettingsRejected as rejected:
                problems.extend(rejected.problems)
        if problems:
            raise SettingsRejected(problems)
        previous = self.get(base) if base > 0 else None
        if base > 0 and previous is None:
            raise SettingsRejected([f"there is no version {base} to publish from"])
        if golden is None:
            cases = [dict(case) for case in previous.golden] if previous else []
        changed = (
            tuple(
                sorted(
                    changed_keys(previous.mapping, clean) + golden_changes(previous.golden, cases)
                )
            )
            if previous
            else ()
        )
        number = base + 1
        saved_at = self._clock()
        values = {
            "version": number,
            "mapping": clean,
            "author": author[:160],
            "created_at": as_naive_utc(saved_at),
            "note": note.strip(),
            "source": source,
            "changed": list(changed),
            "file_digest": file_digest,
        }
        try:
            # One transaction: a version is never seen without its cases.
            with self._engine.begin() as connection:
                connection.execute(insert(settings_versions).values(**values))
                connection.execute(
                    insert(settings_golden).values(
                        version=number, cases=cases, file_digest=golden_digest
                    )
                )
        except IntegrityError:
            raise self._conflict(base) from None
        return SettingsVersion(
            number=number,
            mapping=clean,
            author=str(values["author"]),
            created_at=saved_at.astimezone(UTC),
            note=str(values["note"]),
            source=source,
            changed=changed,
            file_digest=file_digest,
            golden=tuple(cases),
            golden_digest=golden_digest,
        )

    def _conflict(self, base: int) -> SettingsConflict:
        newer = self.since(base)
        before = self.get(base) if base > 0 else None
        latest = newer[-1] if newer else None
        if latest is None:
            return SettingsConflict(base, base, ())
        keys = changed_keys(before.mapping if before else {}, latest.mapping) + golden_changes(
            before.golden if before else (), latest.golden
        )
        return SettingsConflict(base, latest.number, tuple(sorted(keys)))

    def check_base(self, base: int) -> None:
        """Raise :class:`SettingsConflict` unless ``base`` is the newest version."""
        if self.latest_number() != base:
            raise self._conflict(base)

    def import_file(
        self,
        mapping: Mapping[str, Any],
        digest: str,
        *,
        golden: Sequence[Mapping[str, Any]] | None = None,
        golden_digest: str = "",
        author: str = "client.toml",
    ) -> SettingsVersion | None:
        """Import the mounted files: version 1, or a new version when one changed.

        ``mapping`` is the client file's settings and ``golden`` the golden set
        file's cases, None when the service names no golden set file. Each is
        compared with the last import by its digest: one that changed comes
        from its file, one that did not keeps the newest version's, so what
        the console saved survives a restart. Returns the version it saved, or
        None when neither file changed.
        """
        latest = self.current()
        last = self.last_file_digests()
        settings_new = latest is None or last is None or digest != last[0]
        golden_new = golden is not None and (
            latest is None or last is None or golden_digest != last[1]
        )
        if not settings_new and not golden_new:
            return None
        if latest is None:
            note = "the mounted client file"
        elif settings_new and golden_new:
            note = "a newer client file and golden set file"
        elif settings_new:
            note = "a newer client file"
        else:
            note = "a newer golden set file"
        try:
            return self.save(
                mapping if settings_new or latest is None else latest.mapping,
                base=latest.number if latest else 0,
                author=author,
                note=note,
                source="file",
                file_digest=digest,
                golden=golden if golden_new else None,
                # Without a golden set file the last one's digest stands, so naming
                # the same file again later adds nothing.
                golden_digest=golden_digest if golden is not None else (last[1] if last else ""),
            )
        except SettingsConflict:
            # A second worker imported the same file first.
            return None


def summarise(versions: Sequence[SettingsVersion]) -> list[dict[str, Any]]:
    """Each version without its mapping, as the console lists them."""
    return [
        {
            "version": item.number,
            "author": item.author,
            "at": item.created_at.isoformat(),
            "note": item.note,
            "source": item.source,
            "changed": list(item.changed),
        }
        for item in versions
    ]
