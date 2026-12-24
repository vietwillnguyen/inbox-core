"""deploy/demo/backup_archive.py: the archive demo.sh backup writes and demo.sh restore reads."""

from __future__ import annotations

import importlib.util
import io
import json
import sqlite3
import subprocess
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "deploy" / "demo" / "backup_archive.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("backup_archive", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


backup_archive = _load()


def _staging(tmp_path: Path) -> Path:
    staging = tmp_path / "staging"
    staging.mkdir()
    for name in backup_archive.MEMBERS:
        (staging / name).write_bytes(f"made-up {name}\n".encode())
    return staging


def _sealed(tmp_path: Path, **metadata: str) -> Path:
    out = tmp_path / "out" / "backup.tar"
    backup_archive.seal(
        _staging(tmp_path), out, {"project": "demo", "organisation": "Made-up Shop", **metadata}
    )
    return out


def _pack(root: Path) -> bytes:
    buffer = io.BytesIO()
    backup_archive.pack_volume(root, buffer)
    return buffer.getvalue()


def _names(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as tar:
        return sorted(info.name for info in tar)


def test_seal_writes_the_members_and_a_manifest_readable_only_by_its_owner(tmp_path: Path) -> None:
    out = _sealed(tmp_path, schema_version="20260101000000")

    assert out.stat().st_mode & 0o777 == 0o600
    with tarfile.open(out) as tar:
        names = [info.name for info in tar]
        manifest = json.loads(tar.extractfile("manifest.json").read())  # type: ignore[union-attr]
    assert names == ["manifest.json", *backup_archive.MEMBERS]
    assert manifest["format"] == 1
    assert manifest["organisation"] == "Made-up Shop"
    assert manifest["schema_version"] == "20260101000000"
    assert set(manifest["files"]) == set(backup_archive.MEMBERS)
    assert not list(out.parent.glob("*.partial"))


def test_seal_refuses_a_staging_directory_that_lacks_a_member(tmp_path: Path) -> None:
    staging = _staging(tmp_path)
    (staging / "secrets.env").unlink()

    with pytest.raises(backup_archive.ArchiveError, match=r"secrets\.env"):
        backup_archive.seal(staging, tmp_path / "backup.tar", {})
    assert not (tmp_path / "backup.tar").exists()


def test_seal_leaves_an_existing_archive_whole_when_it_fails(tmp_path: Path) -> None:
    out = _sealed(tmp_path)
    before = out.read_bytes()
    (tmp_path / "again").mkdir()
    staging = _staging(tmp_path / "again")
    (staging / "chatwoot.dump").unlink()

    with pytest.raises(backup_archive.ArchiveError):
        backup_archive.seal(staging, out, {})
    assert out.read_bytes() == before


def test_open_gives_back_the_members_and_the_manifest(tmp_path: Path) -> None:
    out = _sealed(tmp_path)
    restored = tmp_path / "restored"
    restored.mkdir()

    manifest = backup_archive.open_archive(out, restored)

    assert manifest["project"] == "demo"
    for name in backup_archive.MEMBERS:
        assert (restored / name).read_text() == f"made-up {name}\n"
        assert (restored / name).stat().st_mode & 0o777 == 0o600


def test_open_refuses_a_damaged_member(tmp_path: Path) -> None:
    out = _sealed(tmp_path)
    data = out.read_bytes()
    damaged = tmp_path / "damaged.tar"
    damaged.write_bytes(data.replace(b"made-up chatwoot.dump", b"MADE-UP chatwoot.dump"))
    restored = tmp_path / "restored"
    restored.mkdir()

    with pytest.raises(backup_archive.ArchiveError, match="damaged"):
        backup_archive.open_archive(damaged, restored)


def test_open_refuses_another_format(tmp_path: Path) -> None:
    staging = tmp_path / "staging"
    staging.mkdir()
    (staging / "manifest.json").write_text(json.dumps({"format": 2, "files": {}}))
    archive = tmp_path / "later.tar"
    with tarfile.open(archive, "w") as tar:
        tar.add(staging / "manifest.json", arcname="manifest.json")
    restored = tmp_path / "restored"
    restored.mkdir()

    with pytest.raises(backup_archive.ArchiveError, match="format 2"):
        backup_archive.open_archive(archive, restored)


def test_open_refuses_a_file_that_is_not_an_archive(tmp_path: Path) -> None:
    archive = tmp_path / "not.tar"
    archive.write_text("not a tar\n")
    restored = tmp_path / "restored"
    restored.mkdir()

    with pytest.raises(backup_archive.ArchiveError, match="not a backup archive"):
        backup_archive.open_archive(archive, restored)


def test_open_takes_only_known_plain_names(tmp_path: Path) -> None:
    out = _sealed(tmp_path)
    with tarfile.open(out, "a") as tar:
        for name in ("../escaped", "extra.txt", "nested/secrets.env"):
            info = tarfile.TarInfo(name)
            info.size = 3
            tar.addfile(info, io.BytesIO(b"bad"))
    restored = tmp_path / "restored" / "inner"
    restored.mkdir(parents=True)

    backup_archive.open_archive(out, restored)

    assert sorted(path.name for path in restored.iterdir()) == sorted(
        ["manifest.json", *backup_archive.MEMBERS]
    )
    assert not (tmp_path / "restored" / "escaped").exists()


def test_open_ignores_manifest_keys_and_files_it_does_not_know(tmp_path: Path) -> None:
    staging = _staging(tmp_path)
    out = tmp_path / "backup.tar"
    backup_archive.seal(staging, out, {"project": "demo", "added_later": "yes"})
    restored = tmp_path / "restored"
    restored.mkdir()

    assert backup_archive.open_archive(out, restored)["added_later"] == "yes"


def test_pack_volume_copies_a_live_sqlite_database_consistently(tmp_path: Path) -> None:
    volume = tmp_path / "volume"
    volume.mkdir()
    database = volume / "inbox-core.db"
    writer = sqlite3.connect(database)
    writer.execute("pragma journal_mode=wal")
    writer.execute("create table notes (id integer primary key)")
    writer.executemany("insert into notes values (?)", [(n,) for n in range(100)])
    writer.commit()
    # An open transaction on another connection: not in the copy.
    writer.execute("insert into notes values (1000)")

    data = _pack(volume)
    writer.rollback()
    writer.close()

    assert "inbox-core.db-wal" not in _names(data)
    assert "inbox-core.db-shm" not in _names(data)
    restored = tmp_path / "restored"
    restored.mkdir()
    backup_archive.unpack_volume(restored, io.BytesIO(data))
    reader = sqlite3.connect(restored / "inbox-core.db")
    assert reader.execute("select count(*) from notes").fetchone() == (100,)
    assert reader.execute("pragma integrity_check").fetchone() == ("ok",)
    reader.close()


def test_pack_volume_keeps_whole_lines_of_an_audit_file(tmp_path: Path) -> None:
    volume = tmp_path / "volume"
    (volume / "audit").mkdir(parents=True)
    (volume / "audit" / "audit.jsonl").write_bytes(b'{"n": 1}\n{"n": 2}\n{"n": 3')
    (volume / "notes.txt").write_bytes(b"kept as it is")

    data = _pack(volume)

    restored = tmp_path / "restored"
    restored.mkdir()
    backup_archive.unpack_volume(restored, io.BytesIO(data))
    assert (restored / "audit" / "audit.jsonl").read_bytes() == b'{"n": 1}\n{"n": 2}\n'
    assert (restored / "notes.txt").read_bytes() == b"kept as it is"


def test_unpack_volume_replaces_what_was_there(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "kept").write_text("from the backup")
    data = _pack(source)
    target = tmp_path / "target"
    (target / "old-directory").mkdir(parents=True)
    (target / "old-file").write_text("from a fresh host")
    (target / "kept").write_text("from a fresh host")

    backup_archive.unpack_volume(target, io.BytesIO(data))

    assert sorted(path.name for path in target.iterdir()) == ["kept"]
    assert (target / "kept").read_text() == "from the backup"


def test_unpack_volume_keeps_everything_inside_its_directory(tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("../outside")
        info.size = 3
        tar.addfile(info, io.BytesIO(b"bad"))
    target = tmp_path / "target"
    target.mkdir()

    with pytest.raises(tarfile.TarError):
        backup_archive.unpack_volume(target, io.BytesIO(buffer.getvalue()))
    assert not (tmp_path / "outside").exists()


def _script(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 - this file's own script, fixed arguments
        [sys.executable, str(SCRIPT), *args], capture_output=True, text=True, check=False
    )


def test_the_command_line_round_trip_prints_only_the_manifest_fields(tmp_path: Path) -> None:
    staging = _staging(tmp_path)
    out = tmp_path / "backup.tar"
    sealed = _script(
        "seal", str(staging), str(out), "--project", "demo",
        "--organisation", "Rosa's Club", "--schema-version", "20260101000000",
    )  # fmt: skip
    restored = tmp_path / "restored"
    restored.mkdir()
    opened = _script("open", str(out), str(restored))

    assert (sealed.returncode, sealed.stdout, opened.returncode) == (0, "", 0)
    assert "made-up" not in opened.stdout + opened.stderr
    show = 'eval "$1"; printf "%s|%s|%s" "$BACKUP_PROJECT" "$BACKUP_ORGANISATION" '
    show += '"$BACKUP_SCHEMA_VERSION"'
    values = subprocess.run(  # noqa: S603 - fixed arguments
        ["bash", "-c", show, "-", opened.stdout],  # noqa: S607
        capture_output=True,
        text=True,
        check=True,
    ).stdout
    assert values == "demo|Rosa's Club|20260101000000"


def test_the_command_line_says_why_it_refuses(tmp_path: Path) -> None:
    archive = tmp_path / "not.tar"
    archive.write_text("not a tar\n")
    restored = tmp_path / "restored"
    restored.mkdir()

    opened = _script("open", str(archive), str(restored))

    assert opened.returncode == 1
    assert opened.stdout == ""
    assert "not a backup archive" in opened.stderr


def test_pack_and_unpack_stream_through_pipes(tmp_path: Path) -> None:
    source = tmp_path / "source"
    (source / "audit").mkdir(parents=True)
    (source / "audit" / "audit.jsonl").write_text('{"n": 1}\n')
    target = tmp_path / "target"
    target.mkdir()
    packer = subprocess.Popen(  # noqa: S603 - this file's own script
        [sys.executable, str(SCRIPT), "pack-volume", str(source)], stdout=subprocess.PIPE
    )
    unpacker = subprocess.Popen(  # noqa: S603 - this file's own script
        [sys.executable, str(SCRIPT), "unpack-volume", str(target)], stdin=packer.stdout
    )
    assert packer.stdout is not None
    packer.stdout.close()

    assert unpacker.wait(timeout=30) == 0
    assert packer.wait(timeout=30) == 0
    assert (target / "audit" / "audit.jsonl").read_text() == '{"n": 1}\n'


def test_a_backup_carries_every_settings_version_and_a_restore_brings_them_back(
    tmp_path: Path,
) -> None:
    """The versions live in the service's database, so a backup holds them."""
    from sqlalchemy import create_engine

    from inbox_core.settings_versions import SqlAlchemySettingsVersions
    from inbox_core.store.sqlalchemy import create_schema

    volume = tmp_path / "volume"
    volume.mkdir()
    engine = create_engine(f"sqlite:///{volume / 'inbox-core.db'}")
    create_schema(engine)
    versions = SqlAlchemySettingsVersions(engine)
    one = {"agent": {"name": "Mai"}, "delivery": {"mode": "draft"}}
    two = {"agent": {"name": "Linh"}, "delivery": {"mode": "draft"}}
    versions.import_file(one, "digest-of-the-file")
    versions.save(two, base=1, author="Dana", note="a friendlier name", source="console")
    versions.save(one, base=2, author="Dana", note="put it back", source="restore")
    before = versions.history()
    engine.dispose()

    data = _pack(volume)
    restored = tmp_path / "restored"
    restored.mkdir()
    (restored / "stale.txt").write_text("from the host being restored over")
    backup_archive.unpack_volume(restored, io.BytesIO(data))

    engine = create_engine(f"sqlite:///{restored / 'inbox-core.db'}")
    try:
        after = SqlAlchemySettingsVersions(engine)
        assert after.history() == before
        assert [(v.number, v.source, v.author) for v in after.history()] == [
            (3, "restore", "Dana"),
            (2, "console", "Dana"),
            (1, "file", "client.toml"),
        ]
        current = after.current()
        assert current is not None
        assert current.mapping == one
        # The restored host's mounted file is the one last imported: nothing is added.
        assert after.import_file(one, "digest-of-the-file") is None
        # A newer file the host brought is a new version after the restored ones.
        newer = after.import_file(two, "digest-of-a-newer-file")
        assert newer is not None
        assert (newer.number, newer.source) == (4, "file")
    finally:
        engine.dispose()


def test_a_backup_carries_every_approved_answers_version_and_a_restore_brings_them_back(
    tmp_path: Path,
) -> None:
    """Approved answers live in the service's database, so a backup holds every version."""
    from datetime import UTC, datetime

    from sqlalchemy import create_engine

    from inbox_core.approved_answers import ApprovedAnswer, SqlAlchemyApprovedAnswers
    from inbox_core.store.sqlalchemy import create_schema

    volume = tmp_path / "volume"
    volume.mkdir()
    engine = create_engine(f"sqlite:///{volume / 'inbox-core.db'}")
    create_schema(engine)
    store = SqlAlchemyApprovedAnswers(engine)
    at = datetime(2026, 3, 2, 9, 0, tzinfo=UTC)
    parking = ApprovedAnswer(
        "approved-1", "Parking", ("parking",), "Guests may park in the yard.", None, "Dana", at
    )
    store.save([parking], base=0, next_id=2, author="Dana", note="from a reply", source="approve")
    store.save([], base=1, next_id=2, author="Dana", note="removed", source="manual")
    before = store.history()
    engine.dispose()

    data = _pack(volume)
    restored = tmp_path / "restored"
    restored.mkdir()
    backup_archive.unpack_volume(restored, io.BytesIO(data))

    engine = create_engine(f"sqlite:///{restored / 'inbox-core.db'}")
    try:
        after = SqlAlchemyApprovedAnswers(engine)
        assert after.history() == before
        assert [(v.number, v.source) for v in after.history()] == [(2, "manual"), (1, "approve")]
        first = after.get(1)
        assert first is not None
        assert [a.title for a in first.answers] == ["Parking"]
    finally:
        engine.dispose()
