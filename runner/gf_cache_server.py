#!/usr/bin/env python3
"""gf_cache_server: a local GitHub Actions cache service for the self-hosted runner.

Jobs on the box reach this server through ACTIONS_RESULTS_URL. It serves the
Twirp CacheService that @actions/cache (cache service v2) speaks, hands out
signed URLs to its own blob endpoints (enough of the Azure Blob REST API for
@azure/storage-blob's BlockBlobClient.uploadFile and a plain GET download),
and passes every other request (the ArtifactService and anything else on the
results URL) through to GitHub's real results service. /jobs is the live-job
registry (gf_jobs.py, beside this file). /packs holds test packs (gf_packs.py).

Standard library only.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hashlib
import hmac
import http.client
import json
import os
import shutil
import socket
import sqlite3
import ssl
import sys
import threading
import time
import urllib.parse
import uuid
import xml.etree.ElementTree as ET
from email.utils import formatdate
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gf_jobs
import gf_packs

CACHE_SERVICE = "github.actions.results.api.v1.CacheService"
CACHE_PREFIX = "/twirp/" + CACHE_SERVICE + "/"
BLOB_PREFIX = "/blob/"
JOBS_PREFIX = "/jobs"
AZURE_VERSION = "2025-01-05"
GIB = 1024 ** 3
CHUNK = 1024 * 1024

HOP_BY_HOP = {
    "connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
    "te", "trailer", "trailers", "transfer-encoding", "upgrade", "proxy-connection",
}

# Twirp error code -> HTTP status (twirp spec).
TWIRP_STATUS = {
    "invalid_argument": 400, "malformed": 400, "bad_route": 404, "not_found": 404,
    "already_exists": 409, "permission_denied": 403, "unauthenticated": 401,
    "resource_exhausted": 429, "failed_precondition": 412, "internal": 500,
    "unavailable": 503, "unimplemented": 501,
}


def log(msg: str) -> None:
    sys.stderr.write(time.strftime("%Y-%m-%dT%H:%M:%S") + " " + msg + "\n")
    sys.stderr.flush()


def http_date(ts: float | None = None) -> str:
    return formatdate(ts if ts is not None else time.time(), usegmt=True)


def etag_for(entry_id: int, mtime: float, size: int) -> str:
    return '"0x%X%08X%X"' % (int(mtime * 1000), entry_id, size)


def fsync_dir(path: str) -> None:
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


# --------------------------------------------------------------------------
# Token identity
# --------------------------------------------------------------------------

class Identity:
    def __init__(self, repo: str, write_scope: str | None, read_scopes: list[str],
                 parsed: bool, note: str = ""):
        self.repo = repo
        self.write_scope = write_scope
        self.read_scopes = read_scopes
        self.parsed = parsed
        self.note = note

    @property
    def ref(self) -> str:
        return self.write_scope or (self.read_scopes[0] if self.read_scopes else "-")


REPO_CLAIMS = ("repository", "repository_id", "repo", "repo_id", "RepositoryId",
               "repositoryId")


def decode_jwt_payload(token: str) -> dict:
    parts = token.split(".")
    if len(parts) < 2:
        raise ValueError("not a JWT")
    seg = parts[1] + "=" * (-len(parts[1]) % 4)
    payload = json.loads(base64.urlsafe_b64decode(seg.encode("ascii")))
    if not isinstance(payload, dict):
        raise ValueError("JWT payload is not an object")
    return payload


def parse_ac(value) -> list[tuple[str, int]]:
    """The `ac` claim: a JSON string (or list) of {"Scope": ref, "Permission": n},
    Permission a bit set: 1 read, 2 write."""
    if isinstance(value, str):
        value = json.loads(value) if value.strip() else []
    out = []
    for item in value or []:
        if not isinstance(item, dict):
            continue
        low = {str(k).lower(): v for k, v in item.items()}
        scope = low.get("scope")
        try:
            perm = int(low.get("permission", 0))
        except (TypeError, ValueError):
            perm = 0
        if isinstance(scope, str) and scope:
            out.append((scope, perm))
    return out


def identity_from_headers(headers, default_branch: str) -> Identity:
    auth = headers.get("Authorization", "") or ""
    claims: dict = {}
    problems = []
    if auth.lower().startswith("bearer "):
        try:
            claims = decode_jwt_payload(auth[7:].strip())
        except (ValueError, binascii.Error, UnicodeError, json.JSONDecodeError) as e:
            problems.append("token not decodable (%s)" % e)
    else:
        problems.append("no bearer token")

    repo = None
    for name in REPO_CLAIMS:
        v = claims.get(name)
        if v not in (None, ""):
            repo = str(v)
            break
    if repo is None:
        problems.append("no repository claim")

    scopes: list[tuple[str, int]] = []
    if "ac" in claims:
        try:
            scopes = parse_ac(claims["ac"])
        except (ValueError, TypeError, json.JSONDecodeError) as e:
            problems.append("ac claim not parsable (%s)" % e)
    elif isinstance(claims.get("ref"), str) and claims["ref"]:
        scopes = [(claims["ref"], 3)]
    if not scopes:
        problems.append("no cache scopes")

    if problems:
        note = "; ".join(problems) + "; claim names: " + (",".join(sorted(claims)) or "-")
        log("!!! TOKEN IDENTITY INCOMPLETE: %s" % note)

    if not scopes:
        # Unparsable: everything lands in one namespace and ref, still isolated
        # from parsed jobs.
        return Identity(repo or "unknown", "unknown", ["unknown"], False,
                        "; ".join(problems))

    write = next((s for s, p in scopes if p & 2), None)
    reads = []
    for s in ([write] if write else []) + [s for s, p in scopes if p & 1]:
        if s not in reads:
            reads.append(s)
    if reads and default_branch not in reads:
        reads.append(default_branch)
    return Identity(repo or "unknown", write, reads, repo is not None,
                    "; ".join(problems))


# --------------------------------------------------------------------------
# Storage
# --------------------------------------------------------------------------

class StoreError(Exception):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class Store:
    """Entries index in sqlite3, payloads on disk.

    root/index.sqlite3       the index
    root/entries/<id>        finalized payloads (only these are ever served)
    root/uploads/<id>/data   the blob as committed so far (Put Blob / Put Block List)
    root/uploads/<id>/blocks staged, uncommitted blocks
    """

    def __init__(self, root: str, cap: int, stale_upload: float):
        self.root = os.path.abspath(root)
        self.cap = cap
        self.stale_upload = stale_upload
        self.entries_dir = os.path.join(self.root, "entries")
        self.uploads_dir = os.path.join(self.root, "uploads")
        os.makedirs(self.entries_dir, exist_ok=True)
        os.makedirs(self.uploads_dir, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(os.path.join(self.root, "index.sqlite3"),
                                  check_same_thread=False, isolation_level=None)
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS entries ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " repo TEXT NOT NULL, scope TEXT NOT NULL, key TEXT NOT NULL,"
            " version TEXT NOT NULL, state TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0,"
            " created REAL NOT NULL, accessed REAL NOT NULL, finalized REAL)")
        self.db.execute("CREATE INDEX IF NOT EXISTS entries_lookup"
                        " ON entries(repo, scope, version, key)")
        self.db.execute("CREATE INDEX IF NOT EXISTS entries_lru ON entries(state, accessed)")
        self.janitor()

    # -- paths --
    def entry_path(self, eid: int) -> str:
        return os.path.join(self.entries_dir, str(eid))

    def upload_dir(self, eid: int) -> str:
        return os.path.join(self.uploads_dir, str(eid))

    # -- rows --
    def _row(self, sql: str, args=()):
        cur = self.db.execute(sql, args)
        cols = [c[0] for c in cur.description]
        r = cur.fetchone()
        return dict(zip(cols, r)) if r else None

    def get(self, eid: int):
        with self.lock:
            return self._row("SELECT * FROM entries WHERE id=?", (eid,))

    def _drop(self, eid: int) -> None:
        self.db.execute("DELETE FROM entries WHERE id=?", (eid,))
        shutil.rmtree(self.upload_dir(eid), ignore_errors=True)
        try:
            os.unlink(self.entry_path(eid))
        except FileNotFoundError:
            pass

    # -- twirp operations --
    def create(self, repo: str, scope: str, key: str, version: str):
        now = time.time()
        with self.lock:
            r = self._row("SELECT id FROM entries WHERE repo=? AND scope=? AND key=?"
                          " AND version=? AND state='ready'", (repo, scope, key, version))
            if r:
                return None, "Cache entry already exists for key %s" % key
            r = self._row("SELECT id, created FROM entries WHERE repo=? AND scope=? AND key=?"
                          " AND version=? AND state='pending' ORDER BY id DESC",
                          (repo, scope, key, version))
            if r:
                if r["created"] > now - self.stale_upload:
                    return None, "Another job is creating cache entry %s" % key
                self._drop(r["id"])
            cur = self.db.execute(
                "INSERT INTO entries(repo, scope, key, version, state, size, created, accessed)"
                " VALUES (?,?,?,?, 'pending', 0, ?, ?)", (repo, scope, key, version, now, now))
            eid = cur.lastrowid
            os.makedirs(os.path.join(self.upload_dir(eid), "blocks"), exist_ok=True)
            return eid, ""

    def finalize(self, repo: str, scope: str, key: str, version: str, size: int | None):
        with self.lock:
            r = self._row("SELECT id FROM entries WHERE repo=? AND scope=? AND key=?"
                          " AND version=? AND state='pending' ORDER BY id DESC LIMIT 1",
                          (repo, scope, key, version))
            if not r:
                return None, "No pending cache entry for key %s" % key
            eid = r["id"]
            data = os.path.join(self.upload_dir(eid), "data")
            try:
                actual = os.path.getsize(data)
            except FileNotFoundError:
                return None, "Cache entry %s has no committed upload" % key
            if size is not None and size != actual:
                return None, ("Cache entry %s size mismatch: finalize says %d, uploaded %d"
                              % (key, size, actual))
            if actual > self.cap:
                self._drop(eid)
                return None, "Cache entry %s (%d bytes) is larger than the cache cap" % (key, actual)
            fd = os.open(data, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(data, self.entry_path(eid))
            fsync_dir(self.entries_dir)
            now = time.time()
            # A same-key entry may have been finalized meanwhile; keep the newest.
            for old in self.db.execute(
                    "SELECT id FROM entries WHERE repo=? AND scope=? AND key=? AND version=?"
                    " AND state='ready'", (repo, scope, key, version)).fetchall():
                self._drop(old[0])
            self.db.execute("UPDATE entries SET state='ready', size=?, accessed=?, finalized=?"
                            " WHERE id=?", (actual, now, now, eid))
            shutil.rmtree(self.upload_dir(eid), ignore_errors=True)
            self.evict()
            return eid, ""

    def lookup(self, repo: str, scopes: list[str], key: str, restore_keys: list[str],
               version: str):
        """GitHub order: in each readable scope (own ref first, then the others),
        the exact key, then each restore key as a prefix, newest first."""
        with self.lock:
            for scope in scopes:
                r = self._row("SELECT * FROM entries WHERE repo=? AND scope=? AND version=?"
                              " AND key=? AND state='ready' ORDER BY finalized DESC LIMIT 1",
                              (repo, scope, version, key))
                kind = "exact"
                if not r:
                    kind = "prefix"
                    for rk in restore_keys:
                        if not rk:
                            continue
                        r = self._row(
                            "SELECT * FROM entries WHERE repo=? AND scope=? AND version=?"
                            " AND substr(key, 1, ?)=? AND state='ready'"
                            " ORDER BY finalized DESC LIMIT 1",
                            (repo, scope, version, len(rk), rk))
                        if r:
                            break
                if r:
                    if not os.path.exists(self.entry_path(r["id"])):
                        self._drop(r["id"])
                        continue
                    self.db.execute("UPDATE entries SET accessed=? WHERE id=?",
                                    (time.time(), r["id"]))
                    return r, kind
            return None, "miss"

    def touch(self, eid: int) -> None:
        with self.lock:
            self.db.execute("UPDATE entries SET accessed=? WHERE id=?", (time.time(), eid))

    # -- space --
    def ready_bytes(self) -> int:
        with self.lock:
            return self.db.execute(
                "SELECT COALESCE(SUM(size),0) FROM entries WHERE state='ready'").fetchone()[0]

    def evict(self, extra: int = 0) -> int:
        """Drop least-recently-used ready entries until ready bytes + extra fit the cap."""
        dropped = 0
        with self.lock:
            total = self.ready_bytes()
            while total + extra > self.cap:
                r = self._row("SELECT id, size, key FROM entries WHERE state='ready'"
                              " ORDER BY accessed ASC, id ASC LIMIT 1")
                if not r:
                    break
                self._drop(r["id"])
                total -= r["size"]
                dropped += 1
                log("evict id=%d key=%s bytes=%d" % (r["id"], r["key"], r["size"]))
        return dropped

    def make_room(self, need: int) -> None:
        """Before accepting upload bytes: keep the filesystem from filling."""
        with self.lock:
            while True:
                st = os.statvfs(self.root)
                free = st.f_bavail * st.f_frsize
                if free >= need + 64 * 1024 * 1024:
                    return
                r = self._row("SELECT id, size, key FROM entries WHERE state='ready'"
                              " ORDER BY accessed ASC, id ASC LIMIT 1")
                if not r:
                    raise StoreError(503, "ServerBusy", "Cache storage is full")
                self._drop(r["id"])
                log("evict-for-space id=%d key=%s bytes=%d" % (r["id"], r["key"], r["size"]))

    def janitor(self) -> None:
        with self.lock:
            cutoff = time.time() - self.stale_upload
            for (eid,) in self.db.execute("SELECT id FROM entries WHERE state='pending'"
                                          " AND created < ?", (cutoff,)).fetchall():
                log("drop stale upload id=%d" % eid)
                self._drop(eid)
            ids = {str(r[0]): r[1] for r in self.db.execute("SELECT id, state FROM entries")}
            for name in os.listdir(self.entries_dir):
                if ids.get(name) != "ready":
                    try:
                        os.unlink(os.path.join(self.entries_dir, name))
                    except OSError:
                        pass
            for name in os.listdir(self.uploads_dir):
                if ids.get(name) != "pending":
                    shutil.rmtree(os.path.join(self.uploads_dir, name), ignore_errors=True)
            for eid, state in list(ids.items()):
                if state == "ready" and not os.path.exists(self.entry_path(int(eid))):
                    self.db.execute("DELETE FROM entries WHERE id=?", (int(eid),))
            self.evict()


# --------------------------------------------------------------------------
# Server
# --------------------------------------------------------------------------

class Config:
    def __init__(self, root: str, cap: int, secret: bytes, upstream: str,
                 default_branch: str, read_ttl: float = 3600.0, write_ttl: float = 6 * 3600.0,
                 stale_upload: float = 6 * 3600.0, janitor_interval: float = 300.0,
                 hold_minutes: float = 20.0, max_held: int = 2,
                 packs_root: str = "", packs_cap: int = 8 << 30, packs_hours: float = 24.0):
        self.root = root
        self.cap = cap
        self.secret = secret
        self.upstream = upstream.rstrip("/")
        self.default_branch = default_branch
        self.read_ttl = read_ttl
        self.write_ttl = write_ttl
        self.stale_upload = stale_upload
        self.janitor_interval = janitor_interval
        self.hold_minutes = hold_minutes
        self.max_held = max_held
        self.packs_root = packs_root
        self.packs_cap = packs_cap
        self.packs_hours = packs_hours


class CacheServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def __init__(self, addr, config: Config):
        self.config = config
        self.store = Store(config.root, config.cap, config.stale_upload)
        self.jobs = gf_jobs.Registry(config.secret, config.hold_minutes, config.max_held)
        self.packs = (gf_packs.Packs(config.packs_root, config.secret, config.packs_cap,
                                     config.packs_hours * 3600) if config.packs_root else None)
        self._stop = threading.Event()
        super().__init__(addr, Handler)
        self._janitor = threading.Thread(target=self._janitor_loop, daemon=True)
        self._janitor.start()

    def _janitor_loop(self):
        while not self._stop.wait(self.config.janitor_interval):
            try:
                self.store.janitor()
            except Exception as e:  # keep the janitor alive
                log("janitor error: %r" % e)

    def server_close(self):
        self._stop.set()
        super().server_close()

    # signatures
    def sign(self, eid: int, cls: str, exp: int) -> str:
        msg = ("%d\n%s\n%d" % (eid, cls, exp)).encode()
        return hmac.new(self.config.secret, msg, hashlib.sha256).hexdigest()

    def signed_url(self, host: str, eid: int, cls: str, ttl: float) -> str:
        exp = int(time.time() + ttl)
        # /blob/c/<id>: the Azure SDK reads "blob"/"c/<id>" as container/blob on
        # a host name, and "blob"/"c"/"<id>" as account/container/blob on an
        # IP or localhost; both parse.
        return "http://%s%sc/%d?perm=%s&exp=%d&sig=%s" % (
            host, BLOB_PREFIX, eid, cls, exp, self.sign(eid, cls, exp))

    def check_sig(self, eid: int, cls: str, query: dict) -> None:
        try:
            exp = int(query.get("exp", [""])[0])
        except ValueError:
            raise StoreError(403, "AuthenticationFailed", "Missing or bad expiry")
        sig = query.get("sig", [""])[0]
        if query.get("perm", [""])[0] != cls:
            raise StoreError(403, "AuthorizationPermissionMismatch",
                             "Signature does not permit this operation")
        if not hmac.compare_digest(sig, self.sign(eid, cls, exp)):
            raise StoreError(403, "AuthenticationFailed", "Signature mismatch")
        if exp < time.time():
            raise StoreError(403, "AuthenticationFailed", "Signed URL expired")


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server: CacheServer
    server_version = "gf-cache-server"
    sys_version = ""

    def log_message(self, fmt, *args):  # replaced by our one-line log
        pass

    # ---- dispatch ----
    def _dispatch(self):
        self.t0 = time.monotonic()
        self.rec = {"repo": "-", "ref": "-", "op": self.command, "key": "-",
                    "result": "-", "bytes": 0}
        self.request_id = str(uuid.uuid4())
        self.status = 0
        try:
            path = urllib.parse.urlsplit(self.path).path
            if path == JOBS_PREFIX or path.startswith(JOBS_PREFIX + "/"):
                gf_jobs.handle(self, self.server.jobs, path)
            elif self.server.packs and (path == gf_packs.PACKS_PREFIX or path.startswith(gf_packs.PACKS_PREFIX + "/")):
                gf_packs.handle(self, self.server.packs, path, writable=True)
            elif path.startswith(CACHE_PREFIX):
                self.handle_twirp(path[len(CACHE_PREFIX):])
            elif path.startswith(BLOB_PREFIX):
                self.handle_blob()
            else:
                self.handle_passthrough()
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True
            self.rec["result"] = "client-gone"
        except Exception as e:
            log("error handling %s %s: %r" % (self.command, self.path, e))
            self.rec["result"] = "error"
            self.close_connection = True
            if not getattr(self, "_headers_sent", False):
                try:
                    self.send_twirp_error("internal", str(e))
                except OSError:
                    pass
        finally:
            ms = (time.monotonic() - self.t0) * 1000
            r = self.rec
            log("repo=%s ref=%s op=%s key=%s result=%s status=%s bytes=%d ms=%.1f" % (
                r["repo"], r["ref"], r["op"], r["key"], r["result"], self.status,
                r["bytes"], ms))

    do_GET = do_POST = do_PUT = do_HEAD = do_DELETE = do_PATCH = do_OPTIONS = _dispatch

    # ---- low-level output ----
    def send_response(self, code, message=None):
        self.status = code
        self._headers_sent = True
        super().send_response(code, message)

    def respond(self, status: int, headers: dict, body: bytes = b""):
        self.send_response(status)
        for k, v in headers.items():
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if body and self.command != "HEAD":
            self.wfile.write(body)

    def drain_body(self):
        n = int(self.headers.get("Content-Length") or 0)
        while n > 0:
            got = self.rfile.read(min(n, CHUNK))
            if not got:
                break
            n -= len(got)

    def read_body(self, limit: int) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        if n > limit:
            self.close_connection = True
            raise StoreError(413, "RequestBodyTooLarge", "Request body too large")
        return self.rfile.read(n) if n else b""

    # ---- Twirp ----
    def send_twirp_error(self, code: str, msg: str):
        body = json.dumps({"code": code, "msg": msg}).encode()
        self.respond(TWIRP_STATUS.get(code, 500), {"Content-Type": "application/json"}, body)

    def send_json(self, obj: dict):
        self.respond(200, {"Content-Type": "application/json"}, json.dumps(obj).encode())

    def handle_twirp(self, method: str):
        self.rec["op"] = method or "twirp"
        if self.command != "POST":
            self.drain_body()
            return self.send_twirp_error("bad_route", "Twirp requires POST")
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        try:
            raw = self.read_body(1024 * 1024)
        except StoreError as e:
            return self.send_twirp_error("malformed", e.message)
        if ctype != "application/json":
            return self.send_twirp_error("bad_route", "Only application/json is supported")
        try:
            req = json.loads(raw or b"{}")
            if not isinstance(req, dict):
                raise ValueError("body is not an object")
        except ValueError as e:
            return self.send_twirp_error("malformed", "Bad JSON: %s" % e)

        cfg = self.server.config
        ident = identity_from_headers(self.headers, cfg.default_branch)
        self.rec["repo"] = ident.repo
        self.rec["ref"] = ident.ref

        def field(*names, default=None):
            for n in names:
                if n in req:
                    return req[n]
            return default

        key = field("key", default="") or ""
        version = field("version", default="") or ""
        self.rec["key"] = key or "-"
        host = self.headers.get("Host") or "%s:%d" % self.server.server_address[:2]
        store = self.server.store

        if method == "CreateCacheEntry":
            if not key or not version:
                return self.send_twirp_error("invalid_argument", "key and version are required")
            if not ident.write_scope:
                self.rec["result"] = "denied"
                return self.send_json({"ok": False, "message":
                                       "cache write denied: token has no writable cache scope"})
            eid, msg = store.create(ident.repo, ident.write_scope, key, version)
            if eid is None:
                # ok=false with no message: the client then reports "another
                # job may be creating this cache" at info level. A message would
                # also raise a ::warning:: annotation in the job.
                self.rec["result"] = "exists"
                self.rec["key"] = "%s (%s)" % (key, msg)
                return self.send_json({"ok": False})
            self.rec["result"] = "created:%d" % eid
            return self.send_json({"ok": True, "signed_upload_url":
                                   self.server.signed_url(host, eid, "w", cfg.write_ttl)})

        if method == "FinalizeCacheEntryUpload":
            if not key or not version:
                return self.send_twirp_error("invalid_argument", "key and version are required")
            if not ident.write_scope:
                return self.send_json({"ok": False, "message":
                                       "cache write denied: token has no writable cache scope"})
            size = field("size_bytes", "sizeBytes")
            try:
                size = int(size) if size not in (None, "") else None
            except (TypeError, ValueError):
                return self.send_twirp_error("invalid_argument", "size_bytes is not an integer")
            eid, msg = store.finalize(ident.repo, ident.write_scope, key, version, size)
            if eid is None:
                self.rec["result"] = "finalize-failed"
                return self.send_json({"ok": False, "message": msg})
            self.rec["result"] = "finalized:%d" % eid
            self.rec["bytes"] = size or 0
            return self.send_json({"ok": True, "entry_id": str(eid)})

        if method == "GetCacheEntryDownloadURL":
            if not key or not version:
                return self.send_twirp_error("invalid_argument", "key and version are required")
            if not ident.read_scopes:
                self.rec["result"] = "denied"
                return self.send_twirp_error("permission_denied",
                                             "cache read denied: token has no readable cache scope")
            restore = field("restore_keys", "restoreKeys", default=[]) or []
            if not isinstance(restore, list):
                return self.send_twirp_error("invalid_argument", "restore_keys must be a list")
            row, kind = store.lookup(ident.repo, ident.read_scopes, key,
                                     [str(k) for k in restore], version)
            if not row:
                self.rec["result"] = "miss"
                return self.send_json({"ok": False, "signed_download_url": "", "matched_key": ""})
            self.rec["result"] = "%s:%s" % (kind, row["scope"])
            self.rec["bytes"] = row["size"]
            return self.send_json({
                "ok": True,
                "signed_download_url": self.server.signed_url(host, row["id"], "r", cfg.read_ttl),
                "matched_key": row["key"]})

        return self.send_twirp_error("bad_route", "Unknown CacheService method: %s" % method)

    # ---- Azure-ish blob endpoints ----
    def azure_headers(self, extra: dict | None = None) -> dict:
        h = {"x-ms-request-id": self.request_id,
             "x-ms-version": self.headers.get("x-ms-version") or AZURE_VERSION,
             "Date": http_date()}
        crid = self.headers.get("x-ms-client-request-id")
        if crid:
            h["x-ms-client-request-id"] = crid
        if extra:
            h.update(extra)
        return h

    def send_azure_error(self, status: int, code: str, message: str):
        body = ('<?xml version="1.0" encoding="utf-8"?><Error><Code>%s</Code>'
                '<Message>%s\nRequestId:%s\nTime:%s</Message></Error>' % (
                    code, message.replace("&", "&amp;").replace("<", "&lt;"),
                    self.request_id, time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())))
        self.respond(status, self.azure_headers({"x-ms-error-code": code,
                                                 "Content-Type": "application/xml"}),
                     body.encode())

    def handle_blob(self):
        parts = urllib.parse.urlsplit(self.path)
        query = urllib.parse.parse_qs(parts.query, keep_blank_values=True)
        name = parts.path.rstrip("/").rsplit("/", 1)[-1]
        try:
            try:
                eid = int(name)
            except ValueError:
                raise StoreError(404, "BlobNotFound", "No such blob")
            entry = self.server.store.get(eid)
            if entry:
                self.rec.update(repo=entry["repo"], ref=entry["scope"], key=entry["key"])
            if self.command in ("GET", "HEAD"):
                self.server.check_sig(eid, "r", query)
                self.rec["op"] = "download" if self.command == "GET" else "head"
                self.drain_body()
                return self.blob_get(eid, entry)
            if self.command == "PUT":
                self.server.check_sig(eid, "w", query)
                if not entry or entry["state"] != "pending":
                    raise StoreError(409, "BlobImmutable" if entry else "BlobNotFound",
                                     "Blob is not open for upload")
                comp = query.get("comp", [""])[0]
                if comp == "block":
                    self.rec["op"] = "put-block"
                    return self.put_block(eid, query.get("blockid", [""])[0])
                if comp == "blocklist":
                    self.rec["op"] = "put-block-list"
                    return self.put_block_list(eid)
                if comp:
                    raise StoreError(400, "UnsupportedQueryParameter", "comp=%s" % comp)
                self.rec["op"] = "put-blob"
                return self.put_blob(eid)
            raise StoreError(405, "UnsupportedHttpVerb", "Method not allowed")
        except StoreError as e:
            if self.command == "PUT":
                # The body is unread; drop the connection rather than parse it.
                self.close_connection = True
            self.rec["result"] = e.code
            return self.send_azure_error(e.status, e.code, e.message)

    def _content_length(self) -> int:
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            raise StoreError(411, "MissingContentLengthHeader", "Content-Length is required")
        v = self.headers.get("Content-Length")
        if v is None:
            raise StoreError(411, "MissingContentLengthHeader", "Content-Length is required")
        n = int(v)
        if n < 0:
            raise StoreError(400, "InvalidHeaderValue", "Bad Content-Length")
        if n > self.server.config.cap:
            raise StoreError(413, "RequestBodyTooLarge", "Upload larger than the cache cap")
        return n

    def _receive_to(self, final_path: str, n: int) -> str:
        """Stream n body bytes into a temp file next to final_path, fsync, rename.
        Returns base64 MD5 of the bytes."""
        self.server.store.make_room(n)
        tmp = "%s.tmp.%s" % (final_path, uuid.uuid4().hex)
        md5 = hashlib.md5()
        left = n
        try:
            with open(tmp, "wb") as f:
                while left > 0:
                    buf = self.rfile.read(min(left, CHUNK))
                    if not buf:
                        raise StoreError(400, "IncompleteBody", "Body shorter than Content-Length")
                    md5.update(buf)
                    f.write(buf)
                    left -= len(buf)
                f.flush()
                os.fsync(f.fileno())
            want = self.headers.get("Content-MD5")
            digest = base64.b64encode(md5.digest()).decode()
            if want and want != digest:
                raise StoreError(400, "Md5Mismatch", "Content-MD5 does not match the body")
            os.replace(tmp, final_path)
        except FileNotFoundError:
            raise StoreError(409, "BlobImmutable", "Upload was finalized or dropped")
        finally:
            if os.path.exists(tmp):
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
        self.rec["bytes"] = n
        return digest

    def put_blob(self, eid: int):
        btype = self.headers.get("x-ms-blob-type")
        if btype is None:
            raise StoreError(400, "MissingRequiredHeader", "x-ms-blob-type is required")
        if btype != "BlockBlob":
            raise StoreError(400, "InvalidHeaderValue", "Only BlockBlob is supported")
        n = self._content_length()
        d = self.server.store.upload_dir(eid)
        digest = self._receive_to(os.path.join(d, "data"), n)
        self._write_manifest(eid, [])
        mtime = time.time()
        self.rec["result"] = "stored"
        self.respond(201, self.azure_headers({
            "ETag": etag_for(eid, mtime, n), "Last-Modified": http_date(mtime),
            "Content-MD5": digest, "x-ms-request-server-encrypted": "false"}))

    @staticmethod
    def _block_file(eid_dir: str, blockid: str) -> str:
        try:
            raw = base64.b64decode(blockid, validate=True)
        except (binascii.Error, ValueError):
            raise StoreError(400, "InvalidQueryParameterValue", "blockid is not base64")
        if not raw or len(raw) > 64:
            raise StoreError(400, "InvalidQueryParameterValue", "blockid length is invalid")
        return os.path.join(eid_dir, "blocks", raw.hex())

    def put_block(self, eid: int, blockid: str):
        d = self.server.store.upload_dir(eid)
        path = self._block_file(d, blockid)
        n = self._content_length()
        if n > 4000 * 1024 * 1024:
            raise StoreError(413, "RequestBodyTooLarge", "Block larger than 4000 MiB")
        digest = self._receive_to(path, n)
        self.rec["result"] = "staged"
        self.respond(201, self.azure_headers({
            "Content-MD5": digest, "x-ms-request-server-encrypted": "false"}))

    def _manifest_path(self, eid: int) -> str:
        return os.path.join(self.server.store.upload_dir(eid), "committed.json")

    def _read_manifest(self, eid: int) -> list:
        try:
            with open(self._manifest_path(eid)) as f:
                return json.load(f)
        except FileNotFoundError:
            return []

    def _write_manifest(self, eid: int, blocks: list) -> None:
        p = self._manifest_path(eid)
        tmp = p + ".tmp." + uuid.uuid4().hex
        try:
            with open(tmp, "w") as f:
                json.dump(blocks, f)
            os.replace(tmp, p)
        except FileNotFoundError:
            raise StoreError(409, "BlobImmutable", "Upload was finalized or dropped")

    def put_block_list(self, eid: int):
        n = self._content_length()
        if n > 8 * 1024 * 1024:
            raise StoreError(413, "RequestBodyTooLarge", "Block list too large")
        body = self.rfile.read(n)
        try:
            root = ET.fromstring(body)
        except ET.ParseError:
            raise StoreError(400, "InvalidXmlDocument", "Block list is not valid XML")
        if root.tag != "BlockList":
            raise StoreError(400, "InvalidXmlDocument", "Root element must be BlockList")
        d = self.server.store.upload_dir(eid)
        committed = {b["id"]: b for b in self._read_manifest(eid)}
        plan = []  # (blockid, ("file", path) | ("committed", offset, size))
        for el in root:
            bid = (el.text or "").strip()
            path = self._block_file(d, bid)
            staged = os.path.exists(path)
            if el.tag == "Uncommitted" or (el.tag == "Latest" and staged):
                if not staged:
                    raise StoreError(400, "InvalidBlockList", "Block %s is not staged" % bid)
                plan.append((bid, ("file", path)))
            elif el.tag in ("Committed", "Latest"):
                if bid not in committed:
                    raise StoreError(400, "InvalidBlockList", "Block %s is not committed" % bid)
                b = committed[bid]
                plan.append((bid, ("committed", b["offset"], b["size"])))
            else:
                raise StoreError(400, "InvalidXmlDocument", "Unknown element %s" % el.tag)
        need = sum(os.path.getsize(s[1]) if s[0] == "file" else s[2] for _, s in plan)
        if need > self.server.config.cap:
            raise StoreError(413, "RequestBodyTooLarge", "Blob larger than the cache cap")
        self.server.store.make_room(need)
        data = os.path.join(d, "data")
        tmp = data + ".tmp." + uuid.uuid4().hex
        manifest = []
        off = 0
        try:
            old = open(data, "rb") if any(s[0] == "committed" for _, s in plan) else None
            try:
                with open(tmp, "wb") as out:
                    for bid, src in plan:
                        if src[0] == "file":
                            with open(src[1], "rb") as f:
                                size = os.fstat(f.fileno()).st_size
                                shutil.copyfileobj(f, out, CHUNK)
                        else:
                            old.seek(src[1])
                            size = src[2]
                            left = size
                            while left > 0:
                                buf = old.read(min(left, CHUNK))
                                if not buf:
                                    raise StoreError(500, "InternalError", "Committed data short")
                                out.write(buf)
                                left -= len(buf)
                        manifest.append({"id": bid, "offset": off, "size": size})
                        off += size
                    out.flush()
                    os.fsync(out.fileno())
            finally:
                if old:
                    old.close()
            os.replace(tmp, data)
        except FileNotFoundError:
            raise StoreError(409, "BlobImmutable", "Upload was finalized or dropped")
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)
        self._write_manifest(eid, manifest)
        shutil.rmtree(os.path.join(d, "blocks"), ignore_errors=True)
        os.makedirs(os.path.join(d, "blocks"), exist_ok=True)
        mtime = time.time()
        self.rec["bytes"] = off
        self.rec["result"] = "committed:%d" % len(manifest)
        self.respond(201, self.azure_headers({
            "ETag": etag_for(eid, mtime, off), "Last-Modified": http_date(mtime),
            "x-ms-request-server-encrypted": "false"}))

    @staticmethod
    def parse_range(value: str, size: int):
        """Returns (start, end_inclusive) or None for the whole body; raises on 416."""
        if not value:
            return None
        value = value.strip()
        if not value.startswith("bytes=") or "," in value:
            return None
        a, _, b = value[6:].partition("-")
        a, b = a.strip(), b.strip()
        if a == "":
            if not b:
                return None
            n = int(b)
            if n == 0:
                raise StoreError(416, "InvalidRange", "Range not satisfiable")
            return max(0, size - n), size - 1
        start = int(a)
        end = int(b) if b else size - 1
        if start >= size or end < start:
            raise StoreError(416, "InvalidRange", "Range not satisfiable")
        return start, min(end, size - 1)

    def blob_get(self, eid: int, entry):
        if not entry or entry["state"] != "ready":
            raise StoreError(404, "BlobNotFound", "The specified blob does not exist")
        path = self.server.store.entry_path(eid)
        try:
            f = open(path, "rb")
        except FileNotFoundError:
            raise StoreError(404, "BlobNotFound", "The specified blob does not exist")
        with f:
            st = os.fstat(f.fileno())
            size = st.st_size
            rng_header = self.headers.get("x-ms-range") or self.headers.get("Range") or ""
            try:
                rng = self.parse_range(rng_header, size)
            except ValueError:
                rng = None
            headers = self.azure_headers({
                "Content-Type": "application/octet-stream",
                "ETag": etag_for(eid, st.st_mtime, size),
                "Last-Modified": http_date(st.st_mtime),
                "Accept-Ranges": "bytes",
                "x-ms-blob-type": "BlockBlob",
                "x-ms-server-encrypted": "false",
                "x-ms-creation-time": http_date(entry["finalized"] or st.st_mtime),
            })
            if rng is None:
                start, count, status = 0, size, 200
            else:
                start, count, status = rng[0], rng[1] - rng[0] + 1, 206
                headers["Content-Range"] = "bytes %d-%d/%d" % (rng[0], rng[1], size)
            self.send_response(status)
            for k, v in headers.items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(count))
            self.end_headers()
            self.rec["result"] = "range" if status == 206 else "full"
            if self.command == "HEAD":
                return
            self.wfile.flush()
            sent = 0
            if count:
                try:
                    sent = self.connection.sendfile(f, start, count)
                except (AttributeError, OSError, ValueError):
                    f.seek(start)
                    left = count
                    while left > 0:
                        buf = f.read(min(left, CHUNK))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        left -= len(buf)
                        sent += len(buf)
            self.rec["bytes"] = sent
            if sent != count:
                self.close_connection = True
        self.server.store.touch(eid)

    # ---- pass-through ----
    def _iter_request_body(self):
        te = (self.headers.get("Transfer-Encoding") or "").lower()
        if "chunked" in te:
            while True:
                line = self.rfile.readline(65537)
                size = int(line.split(b";")[0].strip() or b"0", 16)
                if size == 0:
                    while self.rfile.readline(65537) not in (b"\r\n", b"\n", b""):
                        pass
                    return
                left = size
                while left > 0:
                    buf = self.rfile.read(min(left, CHUNK))
                    if not buf:
                        return
                    left -= len(buf)
                    yield buf
                self.rfile.readline(65537)
        else:
            left = int(self.headers.get("Content-Length") or 0)
            while left > 0:
                buf = self.rfile.read(min(left, CHUNK))
                if not buf:
                    return
                left -= len(buf)
                yield buf

    def handle_passthrough(self):
        self.rec["op"] = "pass:" + urllib.parse.urlsplit(self.path).path
        up = urllib.parse.urlsplit(self.server.config.upstream)
        if up.scheme == "https":
            conn = http.client.HTTPSConnection(up.hostname, up.port or 443, timeout=300,
                                               context=ssl.create_default_context())
        else:
            conn = http.client.HTTPConnection(up.hostname, up.port or 80, timeout=300)
        base = up.path.rstrip("/")
        target = base + self.path if base else self.path
        conn.putrequest(self.command, target, skip_host=True, skip_accept_encoding=True)
        conn.putheader("Host", up.netloc)
        conn_tokens = {t.strip().lower() for t in (self.headers.get("Connection") or "").split(",")}
        has_body = ("Content-Length" in self.headers
                    or "chunked" in (self.headers.get("Transfer-Encoding") or "").lower())
        chunked_up = "Content-Length" not in self.headers and has_body
        for k, v in self.headers.items():
            lk = k.lower()
            if lk in HOP_BY_HOP or lk in conn_tokens or lk == "host":
                continue
            conn.putheader(k, v)
        if chunked_up:
            conn.putheader("Transfer-Encoding", "chunked")
        conn.endheaders()
        sent = 0
        for buf in self._iter_request_body():
            sent += len(buf)
            if chunked_up:
                conn.send(b"%x\r\n" % len(buf) + buf + b"\r\n")
            else:
                conn.send(buf)
        if chunked_up:
            conn.send(b"0\r\n\r\n")
        try:
            resp = conn.getresponse()
        except (OSError, http.client.HTTPException) as e:
            conn.close()
            self.rec["result"] = "upstream-error"
            self.close_connection = True
            return self.respond(502, {"Content-Type": "text/plain"},
                                ("upstream error: %s" % e).encode())
        try:
            self.send_response(resp.status, resp.reason)
            resp_conn_tokens = {t.strip().lower()
                                for t in (resp.getheader("Connection") or "").split(",")}
            length = resp.getheader("Content-Length")
            no_body = self.command == "HEAD" or resp.status in (204, 304) or resp.status < 200
            for k, v in resp.getheaders():
                lk = k.lower()
                if lk in HOP_BY_HOP or lk in resp_conn_tokens:
                    continue
                self.send_header(k, v)
            chunked_down = length is None and not no_body
            if chunked_down:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            got = 0
            if not no_body:
                while True:
                    buf = resp.read1(CHUNK) if hasattr(resp, "read1") else resp.read(CHUNK)
                    if not buf:
                        break
                    got += len(buf)
                    if chunked_down:
                        self.wfile.write(b"%x\r\n" % len(buf) + buf + b"\r\n")
                    else:
                        self.wfile.write(buf)
                if chunked_down:
                    self.wfile.write(b"0\r\n\r\n")
            self.rec["bytes"] = sent + got
            self.rec["result"] = "upstream"
        finally:
            conn.close()


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def parse_size(s: str) -> int:
    s = s.strip().upper()
    mult = 1
    for suffix, m in (("TIB", 1024 ** 4), ("GIB", GIB), ("MIB", 1024 ** 2), ("KIB", 1024),
                      ("T", 1024 ** 4), ("G", GIB), ("M", 1024 ** 2), ("K", 1024)):
        if s.endswith(suffix):
            s, mult = s[:-len(suffix)], m
            break
    return int(float(s) * mult)


def read_secret(path: str) -> bytes:
    with open(path, "rb") as f:
        secret = f.read().strip()
    if len(secret) < 16:
        raise SystemExit("secret in %s is shorter than 16 bytes" % path)
    return secret


def make_server(listen: str, config: Config) -> CacheServer:
    host, _, port = listen.rpartition(":")
    host = host.strip("[]") or "0.0.0.0"
    return CacheServer((host, int(port)), config)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--listen", default="0.0.0.0:8790", help="host:port (default 0.0.0.0:8790)")
    p.add_argument("--root", default="/srv/gf-cache/actions", help="storage root")
    p.add_argument("--cap", default="12GiB", help="byte cap for finalized entries (default 12GiB)")
    p.add_argument("--secret-file", required=True, help="file holding the URL-signing secret")
    p.add_argument("--upstream", default="https://results-receiver.actions.githubusercontent.com",
                   help="results service for everything that is not cache")
    p.add_argument("--default-branch", default="refs/heads/main",
                   help="ref every job may also read from (default refs/heads/main)")
    p.add_argument("--stale-upload-hours", type=float, default=6.0,
                   help="drop unfinalized uploads older than this (default 6)")
    p.add_argument("--hold-minutes", type=float, default=20.0,
                   help="how long a failed job holds after its last activity (default 20)")
    p.add_argument("--max-held", type=int, default=2,
                   help="held jobs the host keeps at once; a failure past it does not hold (default 2)")
    p.add_argument("--packs-root", default="",
                   help="keep test packs here and serve them at /packs (gf_packs.py; default: off)")
    p.add_argument("--packs-cap", default="8GiB", help="byte cap for test packs (default 8GiB)")
    p.add_argument("--packs-hours", type=float, default=24.0,
                   help="drop a pack unread for this long (default 24)")
    p.add_argument("--packs-listen", default="",
                   help="host:port of a second, read-only listener for /packs, for the test host")
    a = p.parse_args(argv)
    config = Config(root=a.root, cap=parse_size(a.cap), secret=read_secret(a.secret_file),
                    upstream=a.upstream, default_branch=a.default_branch,
                    stale_upload=a.stale_upload_hours * 3600,
                    write_ttl=a.stale_upload_hours * 3600,
                    hold_minutes=a.hold_minutes, max_held=a.max_held,
                    packs_root=a.packs_root, packs_cap=parse_size(a.packs_cap), packs_hours=a.packs_hours)
    srv = make_server(a.listen, config)
    if a.packs_listen:
        if not srv.packs:
            raise SystemExit("--packs-listen needs --packs-root")
        host, _, port = a.packs_listen.rpartition(":")
        reader = gf_packs.ReadOnlyServer((host.strip("[]") or "0.0.0.0", int(port)), srv.packs)
        threading.Thread(target=reader.serve_forever, daemon=True).start()
        log("gf-cache-server: test packs read-only on %s" % a.packs_listen)
    log("gf-cache-server listening on %s root=%s cap=%d upstream=%s default_branch=%s" % (
        a.listen, config.root, config.cap, config.upstream, config.default_branch))
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
