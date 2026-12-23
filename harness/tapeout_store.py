"""Entries of GUI.Forms tapeouts: their records and the cache that holds them on
the one host that builds them (tapeout.py is the command; docs/adopting.md, "One
tapeout for every application"). The cache is the store: no entry leaves it.

Its layout:

  entries/<name>/entry.json   the entry's record: what it is made of, and the
                              SHA-256 of every file of content/
  entries/<name>/content/     the files
  incoming/                   an entry being placed

An entry is written under incoming/ and renamed into entries/ when it is
complete, so it is there whole or not at all; nothing changes it afterwards.
Whoever uses an entry checks every byte against its record first.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from typing import Any, BinaryIO

SCHEMA: int = 1
RECORD_NAME: str = 'entry.json'
CONTENT_NAME: str = 'content'
ENTRY_NAME: re.Pattern[str] = re.compile(r'[a-z][a-z0-9-]*-[0-9a-f]{24}')
HOST_NAME: re.Pattern[str] = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
BLOCK: int = 1 << 20


class StoreError(Exception):
    """An entry that is damaged or cannot be placed; the message says why."""


# --- records -----------------------------------------------------------------------

def file_sha256(path: Path) -> str:
    digest: Any = hashlib.sha256()
    stream: BinaryIO
    with path.open('rb') as stream:
        block: bytes = stream.read(BLOCK)
        while block:
            digest.update(block)
            block = stream.read(BLOCK)
    result: str = digest.hexdigest()
    return result


def record_digest(record: dict[str, Any]) -> str:
    """The digest of a record's canonical text, less its own `digest` field."""
    fields: dict[str, Any] = {name: value for name, value in record.items() if name != 'digest'}
    text: str = json.dumps(fields, sort_keys=True, separators=(',', ':'))
    result: str = hashlib.sha256(text.encode('utf-8')).hexdigest()
    return result


def describe(content: Path) -> dict[str, dict[str, Any]]:
    """Every file and symbolic link under content by relative path; StoreError for a link that leaves it."""
    result: dict[str, dict[str, Any]] = {}
    root: Path = content.resolve()
    path: Path
    for path in sorted(content.rglob('*')):
        name: str = path.relative_to(content).as_posix()
        if path.is_symlink():
            target: str = os.readlink(path)
            if os.path.isabs(target) or not (path.parent / target).resolve().is_relative_to(root):
                raise StoreError(f'{name} is a link to {target}, outside the entry')
            result[name] = {'link': target}
        elif path.is_file():
            status: os.stat_result = path.stat()
            result[name] = {'sha256': file_sha256(path), 'size': status.st_size,
                            'executable': bool(status.st_mode & 0o100)}
    return result


def write_record(entry: Path, fields: dict[str, Any]) -> dict[str, Any]:
    """Complete fields with the description of entry/content and the digest, and write entry/entry.json."""
    record: dict[str, Any] = dict(fields, schema=SCHEMA, files=describe(entry / CONTENT_NAME))
    record['digest'] = record_digest(record)
    (entry / RECORD_NAME).write_text(json.dumps(record, indent=1, sort_keys=True) + '\n', encoding='utf-8')
    return record


def read_record(entry: Path) -> dict[str, Any] | None:
    """The record of the entry directory, or None when it has none that is whole and its own."""
    try:
        value: Any = json.loads((entry / RECORD_NAME).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return None
    if type(value) is not dict or value.get('schema') != SCHEMA or type(value.get('files')) is not dict:
        return None
    if value.get('digest') != record_digest(value):
        return None
    return value


def problems_of(entry: Path, name: str) -> list[str]:
    """What is wrong with an entry directory, reading every byte: empty when it is exactly its record."""
    record: dict[str, Any] | None = read_record(entry)
    if record is None:
        return [RECORD_NAME + ' is missing or damaged']
    if record.get('name') != name:
        return [f'{RECORD_NAME} names {record.get("name")}']
    try:
        found: dict[str, dict[str, Any]] = describe(entry / CONTENT_NAME)
    except (OSError, StoreError) as error:
        return [str(error)]
    recorded: dict[str, dict[str, Any]] = record['files']
    result: list[str] = [path + ' is missing' for path in sorted(set(recorded) - set(found))]
    result.extend(path + ' is not in the record' for path in sorted(set(found) - set(recorded)))
    path: str
    for path in sorted(set(found) & set(recorded)):
        if recorded[path] != found[path]:
            result.append(path + ' differs from the record')
    return result


def checked_name(name: str) -> str:
    if ENTRY_NAME.fullmatch(name) is None:
        raise StoreError(f'{name!r} is not an entry name')
    return name


def checked_host(host: str) -> str:
    if HOST_NAME.fullmatch(host) is None:
        raise StoreError(f'{host!r} is not a host name (letters, digits, dot, dash and underscore)')
    return host


# --- locks ------------------------------------------------------------------------------

@contextmanager
def held(path: Path, waiting: Callable[[], None] | None = None) -> Iterator[BinaryIO]:
    """The lock file at path, held for the block; waiting() is called once when another process holds it. The
    operating system drops the lock with its holder."""
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    stream: BinaryIO
    with open(path, 'a+b') as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            if waiting is not None:
                waiting()
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        try:
            yield stream
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def remove_tree(path: Path) -> None:
    """Delete a directory, file or link, whichever path is."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    elif path.exists() or path.is_symlink():
        path.unlink()


# --- a host's own copies -----------------------------------------------------------------

class Copies:
    """A directory of entries: the cache."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def entry(self, name: str) -> Path:
        return self.root / 'entries' / checked_name(name)

    def record(self, name: str) -> dict[str, Any] | None:
        """The record of a placed entry, or None: a directory without a whole record is no entry."""
        record: dict[str, Any] | None = read_record(self.entry(name))
        result: dict[str, Any] | None = record if record is not None and record.get('name') == name else None
        return result

    def place(self, name: str, fill: Callable[[Path], None]) -> Path:
        """Make an entry of what fill puts at the path it is given, which does not exist yet: checked in incoming/,
        then renamed into entries/. An entry placed meanwhile by another process is kept, and this one dropped; a
        directory in the way that is no whole entry is an error naming it (cached() removes a damaged copy first)."""
        incoming: Path = self.root / 'incoming' / f'{checked_name(name)}.{os.getpid()}'
        remove_tree(incoming)
        incoming.parent.mkdir(parents=True, exist_ok=True)
        try:
            fill(incoming)
            problems: list[str] = problems_of(incoming, name)
            if problems:
                raise StoreError(f'{name} arrived damaged: ' + '; '.join(problems[:10]))
            if self.record(name) is None:
                self.entry(name).parent.mkdir(parents=True, exist_ok=True)
                try:
                    # A rename onto an entry another process placed meanwhile fails on every system, and keeps it.
                    os.rename(incoming, self.entry(name))
                except OSError as error:
                    if self.record(name) is None:
                        raise StoreError(f'{self.entry(name)} is in the way of {name} and is no whole entry; '
                                         'remove it') from error
        finally:
            remove_tree(incoming)
        return self.entry(name)

    def remove(self, name: str) -> None:
        """Take the entry out of entries/ with one rename, so no process finds part of one, then delete it."""
        gone: Path = self.root / 'incoming' / f'{checked_name(name)}.{os.getpid()}.gone'
        remove_tree(gone)
        gone.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.rename(self.entry(name), gone)
        except FileNotFoundError:
            return
        remove_tree(gone)

    def listing(self) -> list[dict[str, Any]]:
        """Every placed entry in brief, with its size and the time it was last used."""
        result: list[dict[str, Any]] = []
        path: Path
        for path in sorted((self.root / 'entries').glob('*')):
            record: dict[str, Any] | None = read_record(path)
            if record is None or record.get('name') != path.name:
                continue
            brief: dict[str, Any] = {field: record.get(field) for field in ('name', 'part', 'target', 'built_by',
                                                                           'started', 'finished', 'compiled')}
            brief['bytes'] = sum(item.get('size', 0) for item in record['files'].values())
            brief['used'] = (path / RECORD_NAME).stat().st_mtime
            result.append(brief)
        return result

