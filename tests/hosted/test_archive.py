"""deploy/hosted/archive.py: what a client's backup and the shared Chatwoot's backup accept.

Source: the plan's backups, each client restorable alone and Chatwoot only whole:
an archive of one client must never be restored as another's, nor as Chatwoot's.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import tarfile
from pathlib import Path
from types import ModuleType

import pytest

DEPLOY = Path(__file__).resolve().parents[2] / "deploy"


def _load(name: str, script: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, script)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


archive = _load("hosted_archive", DEPLOY / "hosted" / "archive.py")
demo = _load("demo_backup_archive", DEPLOY / "demo" / "backup_archive.py")


def staged(root: Path, kind: str) -> Path:
    staging = root / f"stage-{kind}"
    staging.mkdir()
    for name in archive.MEMBERS[kind]:
        (staging / name).write_bytes(f"{kind}:{name}".encode())
    return staging


def sealed(tmp_path: Path, kind: str = "client", client: str = "alpine") -> Path:
    out = tmp_path / f"{kind}.tar"
    archive.seal(
        kind,
        staged(tmp_path, kind),
        out,
        {"client": client, "schema_version": "42", "release": "v1.2.3"},
    )
    return out


def empty(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    return path


class TestRoundTrip:
    def test_a_client_archive_restores_what_was_sealed(self, tmp_path: Path) -> None:
        out = sealed(tmp_path)
        assert out.stat().st_mode & 0o777 == 0o600
        into = empty(tmp_path, "into")
        manifest = archive.open_archive("client", out, into, "alpine")
        assert manifest["client"] == "alpine"
        assert (into / "secrets.env").read_bytes() == b"client:secrets.env"

    def test_the_chatwoot_archive_needs_no_client(self, tmp_path: Path) -> None:
        out = sealed(tmp_path, "chatwoot", "")
        manifest = archive.open_archive("chatwoot", out, empty(tmp_path, "into"))
        assert manifest["schema_version"] == "42"

    def test_the_shell_lines_quote_what_they_print(self) -> None:
        """A value with a space, a quote and a dollar sign is read back by bash unchanged."""
        release = "v1 \"two\" 'three' $HOME `id`"
        lines = archive._shell_lines(
            {"created": "2026-12-01", "client": "alpine", "release": release}
        )
        read = subprocess.run(  # noqa: S603
            ["bash", "-c", f'{lines}printf %s "$BACKUP_RELEASE"'],  # noqa: S607
            capture_output=True,
            text=True,
            check=True,
            env={"HOME": "/home/never-expanded"},
        )
        assert read.stdout == release


class TestTheDemosArchive:
    """An archive made by the demo's own writer, so a change to its format fails here."""

    def made_by_the_demo(self, tmp_path: Path) -> Path:
        staging = empty(tmp_path, "demo-stage")
        for name in demo.MEMBERS:
            (staging / name).write_bytes(f"demo:{name}".encode())
        out = tmp_path / "demo.tar"
        metadata = {"project": "demo", "organisation": "Alpine Club", "schema_version": "42"}
        demo.seal(staging, out, metadata)
        return out

    def test_every_member_and_the_organisation_are_read(self, tmp_path: Path) -> None:
        into = empty(tmp_path, "into")
        manifest = archive.open_archive("demo", self.made_by_the_demo(tmp_path), into)
        assert "BACKUP_ORGANISATION='Alpine Club'" in archive._shell_lines(manifest)
        for name in demo.MEMBERS:
            assert (into / name).read_bytes() == f"demo:{name}".encode()

    @pytest.mark.parametrize("kind", ["client", "chatwoot"])
    def test_it_is_not_one_of_the_hosts_own(self, tmp_path: Path, kind: str) -> None:
        with pytest.raises(archive.ArchiveError, match=f"demo backup, not a {kind} one"):
            archive.open_archive(
                kind, self.made_by_the_demo(tmp_path), empty(tmp_path, "into"), "alpine"
            )

    def test_the_hosts_own_archive_is_not_a_demos(self, tmp_path: Path) -> None:
        with pytest.raises(archive.ArchiveError, match="client backup, not a demo one"):
            archive.open_archive("demo", sealed(tmp_path), empty(tmp_path, "into"))


class TestRefusals:
    def test_another_clients_archive_is_refused(self, tmp_path: Path) -> None:
        out = sealed(tmp_path, client="bravo")
        with pytest.raises(archive.ArchiveError, match="backup of bravo, not alpine"):
            archive.open_archive("client", out, empty(tmp_path, "into"), "alpine")

    def test_a_client_archive_is_not_a_chatwoot_backup(self, tmp_path: Path) -> None:
        out = sealed(tmp_path)
        with pytest.raises(archive.ArchiveError, match="client backup, not a chatwoot one"):
            archive.open_archive("chatwoot", out, empty(tmp_path, "into"))

    def test_a_changed_byte_is_a_damaged_archive(self, tmp_path: Path) -> None:
        out = sealed(tmp_path)
        data = bytearray(out.read_bytes())
        data[data.index(b"client:secrets.env")] ^= 1
        out.write_bytes(bytes(data))
        with pytest.raises(archive.ArchiveError, match="does not match its manifest"):
            archive.open_archive("client", out, empty(tmp_path, "into"), "alpine")

    def test_a_file_that_is_not_an_archive_is_refused(self, tmp_path: Path) -> None:
        junk = tmp_path / "junk.tar"
        junk.write_text("not a tar")
        with pytest.raises(archive.ArchiveError, match="not a backup archive"):
            archive.open_archive("client", junk, empty(tmp_path, "into"), "alpine")

    def test_a_tar_without_a_manifest_is_refused(self, tmp_path: Path) -> None:
        plain = tmp_path / "plain.tar"
        with tarfile.open(plain, "w") as tar:
            (tmp_path / "x").write_text("x")
            tar.add(tmp_path / "x", arcname="secrets.env")
        with pytest.raises(archive.ArchiveError, match="no manifest"):
            archive.open_archive("client", plain, empty(tmp_path, "into"), "alpine")

    def test_a_missing_member_stops_the_seal(self, tmp_path: Path) -> None:
        staging = staged(tmp_path, "client")
        (staging / "tokens.env").unlink()
        with pytest.raises(archive.ArchiveError, match=r"tokens\.env"):
            archive.seal("client", staging, tmp_path / "out.tar", {})
        assert not (tmp_path / "out.tar").exists()
        assert not list(tmp_path.glob(".out.tar.*"))


class TestSettings:
    def test_modes_commit_and_branch_come_back_and_unset_ones_go(self, tmp_path: Path) -> None:
        client = empty(tmp_path, "client")
        (client / "mode").write_text("auto\n")
        (client / "commit").write_text("a" * 40 + "\n")
        (client / "branch").write_text("main\n")
        (client / "secrets.env").write_text("not a setting\n")
        packed = tmp_path / "state.tar"
        archive.pack_settings(client, packed)
        (client / "mode").write_text("off\n")
        (client / "mode-inboxes").write_text("7=off\n")
        (client / "branch").unlink()
        archive.unpack_settings(packed, client)
        assert (client / "mode").read_text() == "auto\n"
        assert (client / "commit").read_text() == "a" * 40 + "\n"
        assert (client / "branch").read_text() == "main\n"
        assert not (client / "mode-inboxes").exists()
        assert (client / "secrets.env").read_text() == "not a setting\n"


class TestCommandLine:
    def test_seal_open_and_the_shell_lines(
        self, tmp_path: Path, capsys: pytest.CaptureFixture[str]
    ) -> None:
        staging = staged(tmp_path, "client")
        out = tmp_path / "c.tar"
        assert (
            archive.main(
                ["seal", "client", str(staging), str(out), "--client", "alpine", "--release", "v1"]
            )
            == 0
        )
        into = empty(tmp_path, "into")
        assert archive.main(["open", "client", str(out), str(into), "--client", "alpine"]) == 0
        assert "BACKUP_CLIENT=alpine" in capsys.readouterr().out
        assert (
            archive.main(
                ["open", "client", str(out), str(empty(tmp_path, "again")), "--client", "bravo"]
            )
            == 1
        )
        assert "not bravo" in capsys.readouterr().err
        client = empty(tmp_path, "cd")
        (client / "mode").write_text("draft\n")
        assert archive.main(["pack-settings", str(client), str(tmp_path / "s.tar")]) == 0
        assert archive.main(["unpack-settings", str(tmp_path / "s.tar"), str(client)]) == 0
