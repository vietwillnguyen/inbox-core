"""The demo bundle's backup archive: everything a restore onto a fresh host needs.

demo.sh backup and demo.sh restore call it; it never talks to Docker or a cloud.

  pack-volume DIR        a tar of DIR on stdout, safe to take while the service runs
  unpack-volume DIR      empty DIR, then extract a tar from stdin into it
  seal STAGING OUT ...   the files in STAGING and a manifest, as one archive at OUT
  open ARCHIVE STAGING   check ARCHIVE and extract it into STAGING; print its manifest

An archive is a plain tar of the files in ``MEMBERS`` and ``manifest.json``,
which names the format and each file's size and SHA-256. A reader accepts the
formats it knows and ignores manifest keys and files it does not: a later writer
may add either without a new format number, which changes only when an older
reader could no longer restore what is written. The archive holds the
conversations and every generated secret, so it is written mode 600 and nothing
here prints what is in it.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import hashlib
import io
import json
import os
import shlex
import shutil
import sqlite3
import stat
import sys
import tarfile
import tempfile
from collections.abc import Iterator
from pathlib import Path

FORMAT = 1
MANIFEST = "manifest.json"
# What a restore needs: Chatwoot's database, its stored files, the service's
# data volume, and the secrets and sign-in the database was made with.
MEMBERS = ("chatwoot.dump", "storage.tar", "service.tar", "secrets.env", "people.env")
# The manifest fields open prints, for demo.sh to read with eval.
PRINTED = {
    "created": "BACKUP_CREATED",
    "project": "BACKUP_PROJECT",
    "organisation": "BACKUP_ORGANISATION",
    "schema_version": "BACKUP_SCHEMA_VERSION",
}
SQLITE_HEADER = b"SQLite format 3\x00"
# SQLite's side files: the backup API copies their content into the main file.
SQLITE_SIDE_FILES = ("-wal", "-shm", "-journal")
CHUNK = 1 << 20


class ArchiveError(Exception):
    """An archive that cannot be restored, and why."""


def _is_sqlite(path: Path) -> bool:
    with path.open("rb") as handle:
        return handle.read(len(SQLITE_HEADER)) == SQLITE_HEADER


@contextlib.contextmanager
def _sqlite_copy(path: Path) -> Iterator[Path]:
    """A consistent copy of a live SQLite database, through SQLite's backup API."""
    with tempfile.TemporaryDirectory() as scratch:
        copy = Path(scratch) / path.name
        source = sqlite3.connect(path)
        target = sqlite3.connect(copy)
        try:
            source.backup(target)
        finally:
            target.close()
            source.close()
        yield copy


def _whole_lines(path: Path) -> bytes:
    """An append-only JSON lines file up to its last complete line."""
    data = path.read_bytes()
    return data[: data.rfind(b"\n") + 1]


def pack_volume(root: Path, out: io.BufferedIOBase) -> None:
    """Write a tar of everything under ``root`` to ``out``.

    SQLite databases are copied through the backup API, so a write in progress
    is either in the copy or not; their side files are left out. A JSON lines
    file is cut after its last complete line, so a record being appended is
    never half in. Every other file is copied as it is.
    """
    with tarfile.open(fileobj=out, mode="w|", format=tarfile.PAX_FORMAT) as tar:
        for directory, names, files in os.walk(root):
            names.sort()
            here = Path(directory)
            for name in names:
                tar.add(here / name, arcname=str((here / name).relative_to(root)), recursive=False)
            for name in sorted(files):
                path = here / name
                arcname = str(path.relative_to(root))
                if name.endswith(SQLITE_SIDE_FILES) or not path.is_file() or path.is_symlink():
                    continue
                info = tar.gettarinfo(path, arcname=arcname)
                if _is_sqlite(path):
                    with _sqlite_copy(path) as copy, copy.open("rb") as handle:
                        info.size = copy.stat().st_size
                        tar.addfile(info, handle)
                elif name.endswith(".jsonl"):
                    data = _whole_lines(path)
                    info.size = len(data)
                    tar.addfile(info, io.BytesIO(data))
                else:
                    with path.open("rb") as handle:
                        tar.addfile(info, handle)


def unpack_volume(root: Path, source: io.BufferedIOBase) -> None:
    """Replace everything under ``root`` with the tar read from ``source``.

    Extracted with the ``data`` filter: nothing lands outside ``root``, and the
    files belong to whoever runs this (the service's own user).
    """
    for entry in root.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    with tarfile.open(fileobj=source, mode="r|") as tar:
        tar.extractall(root, filter="data")


def _digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(CHUNK):
            sha.update(block)
    return sha.hexdigest()


def seal(staging: Path, out: Path, metadata: dict[str, str]) -> None:
    """Write the files in ``staging`` and their manifest to ``out``, mode 600.

    The archive is written next to ``out`` and renamed into place, so ``out``
    is either the whole archive or untouched.
    """
    missing = [name for name in MEMBERS if not (staging / name).is_file()]
    if missing:
        raise ArchiveError(f"missing from the backup: {', '.join(missing)}")
    manifest = {
        "format": FORMAT,
        "created": datetime.datetime.now(datetime.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        **metadata,
        "files": {
            name: {"size": (staging / name).stat().st_size, "sha256": _digest(staging / name)}
            for name in MEMBERS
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
            for name in (MANIFEST, *MEMBERS):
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


def open_archive(archive: Path, staging: Path) -> dict[str, object]:
    """Extract ``archive`` into ``staging`` and check it; return its manifest.

    Only the manifest and the known files are taken, as regular files with
    plain names; anything else in the archive is skipped. A missing file, a
    size or digest that does not match, or a format this reader does not know
    is refused before anything is restored.
    """
    wanted = {MANIFEST, *MEMBERS}
    try:
        with tarfile.open(archive, mode="r:") as tar:
            for info in tar:
                if info.name not in wanted or not info.isfile():
                    continue
                source = tar.extractfile(info)
                if source is None:
                    continue
                target = staging / info.name
                with source, target.open("wb") as handle:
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
        found = manifest.get("format") if isinstance(manifest, dict) else None
        raise ArchiveError(
            f"{archive} is in backup format {found!r}; this release restores format {FORMAT} only"
        )
    files = manifest.get("files")
    if not isinstance(files, dict):
        raise ArchiveError(f"{archive}'s manifest lists no files")
    for name in MEMBERS:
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
    return "".join(
        f"{variable}={shlex.quote(str(manifest.get(key, '')))}\n"
        for key, variable in PRINTED.items()
    )


def main(argv: list[str] | None = None) -> int:
    """Run one command; see the module's docstring."""
    parser = argparse.ArgumentParser(
        prog="backup_archive.py", description=__doc__.split("\n", 1)[0]
    )
    commands = parser.add_subparsers(dest="command", required=True)
    pack = commands.add_parser("pack-volume")
    pack.add_argument("root", type=Path)
    unpack = commands.add_parser("unpack-volume")
    unpack.add_argument("root", type=Path)
    sealing = commands.add_parser("seal")
    sealing.add_argument("staging", type=Path)
    sealing.add_argument("out", type=Path)
    for key in ("project", "organisation", "schema_version"):
        sealing.add_argument(f"--{key.replace('_', '-')}", dest=key, default="")
    opening = commands.add_parser("open")
    opening.add_argument("archive", type=Path)
    opening.add_argument("staging", type=Path)
    args = parser.parse_args(argv)

    try:
        if args.command == "pack-volume":
            pack_volume(args.root, sys.stdout.buffer)
        elif args.command == "unpack-volume":
            unpack_volume(args.root, sys.stdin.buffer)
        elif args.command == "seal":
            metadata = {
                key: getattr(args, key) for key in ("project", "organisation", "schema_version")
            }
            seal(args.staging, args.out, metadata)
        else:
            if not stat.S_ISDIR(args.staging.stat().st_mode):
                raise ArchiveError(f"{args.staging} is not a directory")
            sys.stdout.write(_shell_lines(open_archive(args.archive, args.staging)))
    except ArchiveError as error:
        print(f"backup_archive.py: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
