"""The store of GUI.Forms tapeouts: finished entries, claims on the ones being
built, and comparisons (tapeout.py is the command; docs/adopting.md, "One
tapeout for every application").

A store is a directory tree. The one hosts share and each host's own cache
have the same layout:

  entries/<name>/entry.json   the entry's record: what it is made of, and the
                              SHA-256 of every file of content/
  entries/<name>/content/     the files
  claims/<name>.json          who is building the entry; the file's age is the
                              time since that builder was last heard from
  comparisons/<name>/<host>.json   what another host's build of it differed in
  incoming/, damaged/         an upload in progress; an entry that failed its check

An entry is written under incoming/, checked against its record, and renamed
into entries/ under the store's lock, so it is there completely or not at
all; nothing changes it afterwards. The operating system drops the lock with
its holder. A claim is taken under the lock too, and one not heard from for
the stale time is taken over, measured by the store's own clock alone.

This file is also the program that runs where the store is: a client sends it
to `python3 -I` there over ssh (Client), so a store needs Python 3.11 and
nothing installed. It therefore imports only the standard library.
"""
from __future__ import annotations

from collections.abc import Callable
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tarfile
import threading
import time
from typing import Any, BinaryIO, IO

SCHEMA: int = 1
RECORD_NAME: str = 'entry.json'
CONTENT_NAME: str = 'content'
ENTRY_NAME: re.Pattern[str] = re.compile(r'[a-z][a-z0-9-]*-[0-9a-f]{24}')
HOST_NAME: re.Pattern[str] = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
STALE_SECONDS: float = 300.0
BEAT_SECONDS: float = 30.0
LOCK_POLL_SECONDS: float = 0.1
BLOCK: int = 1 << 20
# Runs this file's text, which the client sends first on standard input.
BOOTSTRAP: str = ("import sys; exec(compile(sys.stdin.buffer.read(int(sys.argv.pop(1))), 'tapeout_store', 'exec'), "
                  "{'__name__': '__main__'})")


class StoreError(Exception):
    """An operation the store refuses or cannot do; the message says why."""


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
        wanted: dict[str, Any] = dict(recorded[path])
        actual: dict[str, Any] = dict(found[path])
        if os.name == 'nt':
            # Windows keeps no executable bit.
            wanted.pop('executable', None)
            actual.pop('executable', None)
        if wanted != actual:
            result.append(path + ' differs from the record')
    return result


# --- streams ------------------------------------------------------------------------

def pack(entry: Path, stream: IO[bytes]) -> None:
    """Write an entry directory to stream as a tar, without the packer's names or times."""
    def plain(member: tarfile.TarInfo) -> tarfile.TarInfo:
        member.uid = member.gid = 0
        member.uname = member.gname = ''
        member.mtime = 0
        return member

    with tarfile.open(fileobj=stream, mode='w|', format=tarfile.PAX_FORMAT) as archive:
        archive.add(entry / RECORD_NAME, RECORD_NAME, filter=plain)
        archive.add(entry / CONTENT_NAME, CONTENT_NAME, filter=plain)


def unpack(stream: IO[bytes], destination: Path) -> None:
    try:
        with tarfile.open(fileobj=stream, mode='r|') as archive:
            archive.extractall(destination, filter='data')
    except (tarfile.TarError, EOFError) as error:
        raise StoreError('the transfer broke off: ' + str(error)) from error


# --- the store -----------------------------------------------------------------------

class StoreLock:
    """The store's lock file, held for one short step."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.stream: BinaryIO | None = None

    def __enter__(self) -> StoreLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        stream: BinaryIO = open(self.path, 'a+b')
        while not try_lock(stream):
            time.sleep(LOCK_POLL_SECONDS)
        self.stream = stream
        return self

    def __exit__(self, kind: object, value: object, trace: object) -> None:
        stream: BinaryIO | None = self.stream
        self.stream = None
        if stream is not None:
            unlock(stream)
            stream.close()


def try_lock(stream: BinaryIO) -> bool:
    """Take the exclusive lock on stream without waiting; whether it was taken (lockstep.py's, which a
    program sent to another machine cannot import)."""
    if os.name == 'nt':
        import msvcrt
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl
    try:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def unlock(stream: BinaryIO) -> None:
    if os.name == 'nt':
        import msvcrt
        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        return
    import fcntl
    fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def checked_name(name: str) -> str:
    if ENTRY_NAME.fullmatch(name) is None:
        raise StoreError(f'{name!r} is not an entry name')
    return name


def checked_host(host: str) -> str:
    if HOST_NAME.fullmatch(host) is None:
        raise StoreError(f'{host!r} is not a host name (letters, digits, dot, dash and underscore)')
    return host


class Store:
    """One store directory. `shared` is false only for a host's own cache, which alone may hold what was built
    against Apple's SDK."""

    def __init__(self, root: Path, shared: bool = True) -> None:
        self.root = root
        self.shared = shared

    def lock(self) -> StoreLock:
        return StoreLock(self.root / 'lock')

    def entry(self, name: str) -> Path:
        return self.root / 'entries' / checked_name(name)

    def claim_file(self, name: str) -> Path:
        return self.root / 'claims' / (checked_name(name) + '.json')

    def record(self, name: str) -> dict[str, Any] | None:
        """The record of a finished entry, or None: a directory without a whole record is no entry."""
        record: dict[str, Any] | None = read_record(self.entry(name))
        result: dict[str, Any] | None = record if record is not None and record.get('name') == name else None
        return result

    def read_claim(self, name: str) -> dict[str, Any] | None:
        """The claim on name with its age in seconds, or None. An unreadable claim is one nobody can hold."""
        path: Path = self.claim_file(name)
        try:
            value: Any = json.loads(path.read_text(encoding='utf-8'))
            heard: float = path.stat().st_mtime
        except (OSError, ValueError):
            return None
        if type(value) is not dict:
            return None
        # A clock set back makes a claim look fresh for ever, so distance counts either way.
        result: dict[str, Any] = dict(value, age=abs(time.time() - heard))
        return result

    def look(self, name: str) -> dict[str, Any]:
        record: dict[str, Any] | None = self.record(name)
        claim: dict[str, Any] | None = self.read_claim(name)
        result: dict[str, Any] = {'entry': record, 'claim': None}
        if claim is not None:
            result['claim'] = {'host': claim.get('host'), 'started': claim.get('started'), 'age': claim['age']}
        return result

    def claim(self, name: str, host: str, stale: float) -> dict[str, Any]:
        """Take the right to build name: `entry` when it is finished, `held` with who builds it, or `claimed`."""
        checked_host(host)
        with self.lock():
            if self.record(name) is not None:
                return {'state': 'entry'}
            held: dict[str, Any] | None = self.read_claim(name)
            if held is not None and held['age'] < stale:
                return {'state': 'held', 'host': held.get('host'), 'started': held.get('started'), 'age': held['age']}
            token: str = secrets.token_hex(16)
            path: Path = self.claim_file(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            staged: Path = path.with_name(path.name + '.' + token)
            staged.write_text(json.dumps({'host': host, 'token': token, 'started': time.time()}), encoding='utf-8')
            os.replace(staged, path)
        return {'state': 'claimed', 'token': token, 'took_over': held.get('host') if held is not None else None}

    def holds(self, name: str, token: str) -> bool:
        claim: dict[str, Any] | None = self.read_claim(name)
        return claim is not None and claim.get('token') == token

    def beat(self, name: str, token: str) -> dict[str, Any]:
        """Say that the claim's builder is alive; `lost` when another host has taken the claim over."""
        with self.lock():
            if not self.holds(name, token):
                return {'state': 'lost'}
            os.utime(self.claim_file(name))
        return {'state': 'claimed'}

    def release(self, name: str, token: str) -> dict[str, Any]:
        with self.lock():
            if not self.holds(name, token):
                return {'state': 'lost'}
            self.claim_file(name).unlink()
        return {'state': 'released'}

    def receive(self, name: str, token: str, fill: Callable[[Path], None]) -> dict[str, Any]:
        """Make an entry of what fill writes: checked while still under incoming/, then renamed into place."""
        checked_name(name)
        if re.fullmatch('[0-9a-f]{32}', token) is None:
            raise StoreError('not a claim token')
        incoming: Path = self.root / 'incoming' / (name + '.' + token)
        shutil.rmtree(incoming, ignore_errors=True)
        incoming.mkdir(parents=True)
        try:
            fill(incoming)
            record: dict[str, Any] | None = read_record(incoming)
            if self.shared and (record is None or record.get('apple_sdk') is not False):
                raise StoreError(f"{name} was built against Apple's SDK or does not say it was not: nothing of that "
                                 'SDK leaves the Mac that built it, so the store does not take it')
            if self.shared and record.get('trial'):
                raise StoreError(f'{name} is a trial, whose compiler cache is unchecked: it stays on its host')
            problems: list[str] = problems_of(incoming, name)
            if problems:
                raise StoreError(f'{name} arrived damaged: ' + '; '.join(problems[:10]))
            if hasattr(os, 'sync'):
                os.sync()
            with self.lock():
                if self.record(name) is not None:
                    return {'state': 'entry'}
                if not self.holds(name, token):
                    return {'state': 'lost'}
                place: Path = self.entry(name)
                if place.exists():
                    self.set_aside(name)
                place.parent.mkdir(parents=True, exist_ok=True)
                os.replace(incoming, place)
                self.claim_file(name).unlink()
        finally:
            shutil.rmtree(incoming, ignore_errors=True)
        return {'state': 'published'}

    def publish(self, name: str, token: str, stream: IO[bytes]) -> dict[str, Any]:
        return self.receive(name, token, lambda incoming: unpack(stream, incoming))

    def set_aside(self, name: str) -> None:
        """Move an entry directory that is not whole out of entries/."""
        damaged: Path = self.root / 'damaged'
        damaged.mkdir(parents=True, exist_ok=True)
        os.replace(self.entry(name), damaged / (name + '.' + secrets.token_hex(8)))

    def fetch(self, name: str, stream: IO[bytes]) -> None:
        if self.record(name) is None:
            raise StoreError(f'the store has no {name}')
        pack(self.entry(name), stream)

    def listing(self) -> dict[str, Any]:
        """Every entry in brief, every claim and every comparison."""
        entries: list[dict[str, Any]] = []
        claims: list[dict[str, Any]] = []
        comparisons: dict[str, dict[str, Any]] = {}
        path: Path
        for path in sorted((self.root / 'entries').glob('*')):
            record: dict[str, Any] | None = read_record(path)
            if record is None or record.get('name') != path.name:
                continue
            brief: dict[str, Any] = {field: record.get(field) for field in ('name', 'part', 'target', 'built_by',
                                                                           'started', 'finished', 'compiles',
                                                                           'source')}
            brief['bytes'] = sum(item.get('size', 0) for item in record['files'].values())
            brief['used'] = (path / RECORD_NAME).stat().st_mtime
            entries.append(brief)
        for path in sorted((self.root / 'claims').glob('*.json')):
            claim: dict[str, Any] | None = self.read_claim(path.stem) if ENTRY_NAME.fullmatch(path.stem) else None
            if claim is not None:
                claims.append({'name': path.stem, 'host': claim.get('host'), 'started': claim.get('started'),
                               'age': claim['age']})
        for path in sorted((self.root / 'comparisons').glob('*/*.json')):
            comparisons.setdefault(path.parent.name, {})[path.stem] = json.loads(path.read_text(encoding='utf-8'))
        return {'entries': entries, 'claims': claims, 'comparisons': comparisons}

    def remove(self, name: str) -> dict[str, Any]:
        with self.lock():
            place: Path = self.entry(name)
            if not place.exists():
                return {'state': 'absent'}
            self.set_aside(name)
        shutil.rmtree(self.root / 'comparisons' / name, ignore_errors=True)
        self.sweep()
        return {'state': 'removed'}

    def sweep(self) -> None:
        """Delete what was set aside, and uploads whose claim is gone."""
        shutil.rmtree(self.root / 'damaged', ignore_errors=True)
        with self.lock():
            path: Path
            for path in (self.root / 'incoming').glob('*'):
                name: str
                token: str
                name, _, token = path.name.rpartition('.')
                if ENTRY_NAME.fullmatch(name) is None or not self.holds(name, token):
                    shutil.rmtree(path, ignore_errors=True)

    def note(self, name: str, host: str, text: str) -> dict[str, Any]:
        """Record what host's own build of name differed in."""
        path: Path = self.root / 'comparisons' / checked_name(name) / (checked_host(host) + '.json')
        value: Any = json.loads(text)
        with self.lock():
            path.parent.mkdir(parents=True, exist_ok=True)
            staged: Path = path.with_name(path.name + '.new')
            staged.write_text(json.dumps(value, indent=1, sort_keys=True) + '\n', encoding='utf-8')
            os.replace(staged, path)
        return {'state': 'noted'}


# --- the program where the store is, and its client ------------------------------------

def serve(arguments: list[str], source: IO[bytes], sink: IO[bytes]) -> int:
    """Run one operation: `<root> <operation> [argument...]`, the answer as JSON (fetch: a tar) on sink."""
    try:
        store: Store = Store(Path(arguments[0]))
        operation: str = arguments[1]
        rest: list[str] = arguments[2:]
        answer: dict[str, Any]
        if operation == 'fetch':
            store.fetch(rest[0], sink)
            return 0
        if operation == 'look':
            answer = store.look(rest[0])
        elif operation == 'claim':
            answer = store.claim(rest[0], rest[1], float(rest[2]))
        elif operation == 'beat':
            answer = store.beat(rest[0], rest[1])
        elif operation == 'release':
            answer = store.release(rest[0], rest[1])
        elif operation == 'publish':
            answer = store.publish(rest[0], rest[1], source)
        elif operation == 'list':
            answer = store.listing()
        elif operation == 'remove':
            answer = store.remove(rest[0])
        elif operation == 'note':
            answer = store.note(rest[0], rest[1], source.read().decode('utf-8'))
        else:
            raise StoreError('no operation ' + operation)
    except (StoreError, OSError, ValueError, IndexError) as error:
        print('tapeout store: ' + str(error), file=sys.stderr, flush=True)
        return 1
    sink.write(json.dumps(answer).encode('utf-8'))
    sink.flush()
    return 0


def split_location(location: str) -> tuple[str, str]:
    """A store location as (ssh host, absolute path); the host is '' for a directory of this machine."""
    host: str
    separator: str
    path: str
    host, separator, path = location.partition(':')
    if not separator or len(host) == 1:
        # A single letter before the colon is a Windows drive.
        return '', location
    if host.startswith('-') or not path.startswith('/'):
        raise StoreError(f'the store location {location!r} is neither a directory nor host:/absolute/path')
    return host, path


class Client:
    """The shared store as a host uses it: every operation runs the program above where the store is."""

    def __init__(self, location: str, transport: tuple[str, ...] = ('ssh', '-o', 'BatchMode=yes')) -> None:
        self.location = location
        self.host, self.path = split_location(location)
        self.program: bytes = Path(__file__).read_bytes()
        self.transport = transport

    def command(self, arguments: tuple[str, ...]) -> list[str]:
        remote: list[str] = ['-I', '-c', BOOTSTRAP, str(len(self.program)), self.path, *arguments]
        if not self.host:
            return [sys.executable, *remote]
        return [*self.transport, self.host, shlex.join(['python3', *remote])]

    def run(self, arguments: tuple[str, ...], send: Callable[[IO[bytes]], None] | None = None,
            receive: Callable[[IO[bytes]], None] | None = None) -> bytes:
        """Run one operation, sending the program and then what send writes; what it answered, unless receive
        reads it."""
        process: subprocess.Popen[bytes] = subprocess.Popen(self.command(arguments), stdin=subprocess.PIPE,
                                                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        errors: list[bytes] = []
        reader: threading.Thread = threading.Thread(target=lambda: errors.append(process.stderr.read()), daemon=True)
        reader.start()
        answer: bytes = b''
        failure: Exception | None = None
        try:
            process.stdin.write(self.program)
            if send is not None:
                send(process.stdin)
            process.stdin.close()
        except BrokenPipeError:
            # The far side stopped first; its message says why.
            pass
        try:
            if receive is not None:
                receive(process.stdout)
            answer = process.stdout.read()
        except StoreError as error:
            failure = error
        finally:
            process.stdout.close()
            status: int = process.wait()
            reader.join()
            process.stderr.close()
        if status != 0 or failure is not None:
            message: str = b''.join(errors).decode('utf-8', 'replace').strip()
            raise StoreError(f'{arguments[0]} at {self.location}: '
                             + (message or (str(failure) if failure is not None else f'exit status {status}')))
        return answer

    def ask(self, *arguments: str, text: str = '') -> dict[str, Any]:
        result: dict[str, Any] = json.loads(self.run(arguments, lambda stream: stream.write(text.encode('utf-8'))))
        return result

    def look(self, name: str) -> dict[str, Any]:
        return self.ask('look', name)

    def claim(self, name: str, host: str, stale: float) -> dict[str, Any]:
        return self.ask('claim', name, host, str(stale))

    def beat(self, name: str, token: str) -> dict[str, Any]:
        return self.ask('beat', name, token)

    def release(self, name: str, token: str) -> dict[str, Any]:
        return self.ask('release', name, token)

    def listing(self) -> dict[str, Any]:
        return self.ask('list')

    def remove(self, name: str) -> dict[str, Any]:
        return self.ask('remove', name)

    def note(self, name: str, host: str, text: str) -> dict[str, Any]:
        return self.ask('note', name, host, text=text)

    def publish(self, name: str, token: str, entry: Path) -> dict[str, Any]:
        """Send a finished entry directory; refused here already when it was built against Apple's SDK."""
        record: dict[str, Any] | None = read_record(entry)
        if record is None or record.get('apple_sdk') is not False:
            raise StoreError(f"{name} was built against Apple's SDK: it stays on this Mac")
        result: dict[str, Any] = json.loads(self.run(('publish', name, token), lambda stream: pack(entry, stream)))
        return result

    def fetch(self, name: str, destination: Path) -> None:
        self.run(('fetch', name), receive=lambda stream: unpack(stream, destination))


class Beat:
    """Keeps a claim alive from another thread while its holder builds; `lost` once another host took it."""

    def __init__(self, store: Store | Client, name: str, token: str, interval: float = BEAT_SECONDS) -> None:
        self.store = store
        self.name = name
        self.token = token
        self.interval = interval
        self.lost: bool = False
        self.stopping: threading.Event = threading.Event()
        self.thread: threading.Thread = threading.Thread(target=self.run, daemon=True)

    def run(self) -> None:
        while not self.stopping.wait(self.interval):
            try:
                self.lost = self.store.beat(self.name, self.token)['state'] == 'lost'
            except (StoreError, OSError):
                # One unanswered beat is not a lost claim; the store's clock decides.
                continue
            if self.lost:
                return

    def __enter__(self) -> Beat:
        self.thread.start()
        return self

    def __exit__(self, kind: object, value: object, trace: object) -> None:
        self.stopping.set()
        self.thread.join()


if __name__ == '__main__':
    raise SystemExit(serve(sys.argv[1:], sys.stdin.buffer, sys.stdout.buffer))
