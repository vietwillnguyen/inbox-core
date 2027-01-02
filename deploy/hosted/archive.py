#!/usr/bin/env python3
"""The multi-client host's backup archives: one per client, and one for the shared Chatwoot.

It also opens the single-client demo's archives, to move a demo onto the host.

inbox-core-host backup and restore call it; it never talks to Docker or a cloud.

  archive.py seal KIND STAGING OUT [--client NAME] [--schema-version N] [--release TAG]
  archive.py open KIND ARCHIVE STAGING [--client NAME]

KIND is ``client`` or ``chatwoot``, or for ``open`` also ``demo``. An archive
is a plain tar of the files in MEMBERS[KIND] and ``manifest.json``, which names
the format, the kind, the client and each file's size and SHA-256 (the demo's
backup_archive.py does the same for a whole demo). ``open`` refuses, before
anything is restored, an archive of another kind or of another client, one in a format this reader
does not know, a missing file, and a size or digest that does not match.

A client's archive holds its service data (with its audit records), its
generated secrets and sign-in, its Chatwoot tokens, and the settings the
agent keeps for it: modes, commit and followed branch (``state.tar``). The
Chatwoot archive holds the database, the stored files, and the secrets and
super administrator sign-in they were made with. Both are written mode 600 and
nothing here prints what is in them.

A demo's archive is the one ``demo.sh backup`` makes (backup_archive.py): its
Chatwoot and its service's data together, with a manifest that names a project
and an organisation and no kind.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import json
import os
import shlex
import shutil
import sys
import tarfile
import tempfile
from pathlib import Path

FORMAT = 1
MANIFEST = "manifest.json"
MEMBERS = {
    "client": ("service.tar", "state.tar", "secrets.env", "people.env", "tokens.env"),
    "chatwoot": ("chatwoot.dump", "storage.tar", "chatwoot.env", "people.env"),
    # backup_archive.py's MEMBERS: read here, written only by the demo.
    "demo": ("chatwoot.dump", "storage.tar", "service.tar", "secrets.env", "people.env"),
}
# The files of a client's folder that are run-time settings, not generated secrets.
CLIENT_SETTINGS = ("mode", "mode-channels", "mode-inboxes", "commit", "branch")
CHUNK = 1 << 20


class ArchiveError(Exception):
    """An archive that cannot be written or restored, and why."""


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(CHUNK):
            sha.update(block)
    return sha.hexdigest()


def pack_settings(client_dir: Path, out: Path) -> None:
    """A tar of the run-time settings files that exist in ``client_dir``."""
    with tarfile.open(out, "w") as tar:
        for name in CLIENT_SETTINGS:
            path = client_dir / name
            if path.is_file() and not path.is_symlink():
                info = tar.gettarinfo(path, arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                with path.open("rb") as handle:
                    tar.addfile(info, handle)


def unpack_settings(archive: Path, client_dir: Path) -> None:
    """Put the settings in ``archive`` back; one the archive lacks is removed (it was unset)."""
    found: dict[str, bytes] = {}
    with tarfile.open(archive, "r:") as tar:
        for info in tar:
            if info.name in CLIENT_SETTINGS and info.isfile():
                source = tar.extractfile(info)
                if source is not None:
                    found[info.name] = source.read()
    for name in CLIENT_SETTINGS:
        target = client_dir / name
        if name in found:
            target.write_bytes(found[name])
            target.chmod(0o600)
        else:
            target.unlink(missing_ok=True)


def seal(
    kind: str,
    staging: Path,
    out: Path,
    metadata: dict[str, str],
    *,
    now: datetime.datetime | None = None,
) -> None:
    """Write ``staging``'s files and their manifest to ``out``, mode 600, renamed into place."""
    members = MEMBERS[kind]
    missing = [name for name in members if not (staging / name).is_file()]
    if missing:
        raise ArchiveError(f"missing from the backup: {', '.join(missing)}")
    created = (now or datetime.datetime.now(datetime.UTC)).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {
        "format": FORMAT,
        "kind": kind,
        "created": created,
        **metadata,
        "files": {
            name: {"size": (staging / name).stat().st_size, "sha256": _digest(staging / name)}
            for name in members
        },
    }
    (staging / MANIFEST).write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")
    out.parent.mkdir(parents=True, exist_ok=True)
    descriptor, partial = tempfile.mkstemp(
        prefix=f".{out.name}.", suffix=".partial", dir=out.parent
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle, tarfile.open(fileobj=handle, mode="w|") as tar:
            for name in (MANIFEST, *members):
                info = tar.gettarinfo(staging / name, arcname=name)
                info.uid = info.gid = 0
                info.uname = info.gname = ""
                info.mode = 0o600
                with (staging / name).open("rb") as member:
                    tar.addfile(info, member)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(partial, out)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(partial)
        raise


def open_archive(kind: str, archive: Path, staging: Path, client: str = "") -> dict[str, object]:
    """Extract ``archive`` into ``staging``, check it, and return its manifest."""
    wanted = {MANIFEST, *MEMBERS[kind]}
    try:
        with tarfile.open(archive, mode="r:") as tar:
            for info in tar:
                if info.name not in wanted or not info.isfile():
                    continue
                source = tar.extractfile(info)
                if source is None:
                    continue
                with source, (staging / info.name).open("wb") as handle:
                    os.fchmod(handle.fileno(), 0o600)
                    shutil.copyfileobj(source, handle, CHUNK)
    except (OSError, tarfile.TarError) as error:
        raise ArchiveError(f"{archive} is not a backup archive ({type(error).__name__})") from error
    if not (staging / MANIFEST).is_file():
        raise ArchiveError(f"{archive} has no manifest: it is not a backup archive")
    try:
        manifest = json.loads((staging / MANIFEST).read_text())
    except ValueError as error:
        raise ArchiveError(f"{archive}'s manifest cannot be read") from error
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise ArchiveError(f"{archive} is in a backup format this release does not restore")
    # The demo's manifest has no kind.
    found = manifest.get("kind") or ("demo" if "project" in manifest else "different")
    if found != kind:
        raise ArchiveError(f"{archive} is a {found} backup, not a {kind} one")
    if kind == "client" and manifest.get("client") != client:
        raise ArchiveError(
            f"{archive} is a backup of {manifest.get('client') or 'another client'}, not {client}"
        )
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ArchiveError(f"{archive}'s manifest lists no files")
    for name in MEMBERS[kind]:
        entry = files.get(name)
        path = staging / name
        if not isinstance(entry, dict) or not path.is_file():
            raise ArchiveError(f"{archive} lacks {name}")
        if path.stat().st_size != entry.get("size") or _digest(path) != entry.get("sha256"):
            raise ArchiveError(
                f"{name} in {archive} does not match its manifest: the archive is damaged"
            )
    return manifest


def _shell_lines(manifest: dict[str, object]) -> str:
    fields = {
        "created": "BACKUP_CREATED",
        "client": "BACKUP_CLIENT",
        "organisation": "BACKUP_ORGANISATION",
        "schema_version": "BACKUP_SCHEMA_VERSION",
        "release": "BACKUP_RELEASE",
    }
    return "".join(
        f"{name}={shlex.quote(str(manifest.get(key, '')))}\n" for key, name in fields.items()
    )


def main(argv: list[str] | None = None) -> int:
    """Run one command; see the module's docstring."""
    parser = argparse.ArgumentParser(prog="archive.py", description=__doc__.split("\n", 1)[0])
    commands = parser.add_subparsers(dest="command", required=True)
    sealing = commands.add_parser("seal")
    sealing.add_argument("kind", choices=["chatwoot", "client"])
    sealing.add_argument("staging", type=Path)
    sealing.add_argument("out", type=Path)
    sealing.add_argument("--client", default="")
    sealing.add_argument("--schema-version", default="")
    sealing.add_argument("--release", default="")
    opening = commands.add_parser("open")
    opening.add_argument("kind", choices=sorted(MEMBERS))
    opening.add_argument("archive", type=Path)
    opening.add_argument("staging", type=Path)
    opening.add_argument("--client", default="")
    settings = commands.add_parser("pack-settings")
    settings.add_argument("client_dir", type=Path)
    settings.add_argument("out", type=Path)
    restoring = commands.add_parser("unpack-settings")
    restoring.add_argument("archive", type=Path)
    restoring.add_argument("client_dir", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "seal":
            metadata = {
                "client": args.client,
                "schema_version": args.schema_version,
                "release": args.release,
            }
            seal(args.kind, args.staging, args.out, metadata)
        elif args.command == "open":
            sys.stdout.write(
                _shell_lines(open_archive(args.kind, args.archive, args.staging, args.client))
            )
        elif args.command == "pack-settings":
            pack_settings(args.client_dir, args.out)
        else:
            unpack_settings(args.archive, args.client_dir)
    except (ArchiveError, OSError, tarfile.TarError) as error:
        print(f"archive.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
