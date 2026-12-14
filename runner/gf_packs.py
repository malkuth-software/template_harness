"""Test packs: what a build host built for a target it cannot run, kept for
the test host that runs it (nuc/README.md, "Cross targets and the test
host").

A pack is one immutable file, named by its producer (the workflow names it by
repository, commit, run and target). The build host's jobs put it through the
cache server, /packs on the main port, signed with the job's own token. The
test host gets it over the LAN from a second listener (gf_cache_server.py
--packs-listen) that serves GET and HEAD only, so the LAN reaches nothing
else of the server. Every response names the file's SHA-256 (X-GF-SHA256),
and the client checks it.

Kept: --packs-cap bytes at most (oldest read first goes) and --packs-hours
since the last read (default 24): a pack lives only until its test job ran.

  PUT  /packs/<name>   X-GF-Job + X-GF-Job-Token (or X-GF-Admin); optional
                       X-GF-SHA256, checked; 201, or 409 if the name exists
  GET  /packs/<name>   the file (HEAD: its length and digest)
  GET  /packs          the list, JSON
"""

import hashlib
import hmac
import json
import os
import re
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import gf_jobs

PACKS_PREFIX = "/packs"
NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,200}$")
CHUNK = 1 << 20


class PackError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


class Packs:
    def __init__(self, root: str, secret: bytes, cap: int, max_age: float, clock=time.time):
        self.root = root
        self.secret = secret
        self.cap = cap
        self.max_age = max_age
        self.clock = clock
        self.lock = threading.Lock()
        os.makedirs(os.path.join(root, "tmp"), exist_ok=True)

    def path(self, name: str) -> str:
        if not NAME.match(name) or name.endswith(".sha256"):
            raise PackError(400, "bad pack name")
        return os.path.join(self.root, name)

    def check_writer(self, headers) -> None:
        job_id = headers.get("X-GF-Job") or ""
        token = headers.get("X-GF-Job-Token") or ""
        if job_id and hmac.compare_digest(token, gf_jobs.job_token(self.secret, job_id)):
            return
        admin = headers.get("X-GF-Admin") or ""
        if not hmac.compare_digest(admin, gf_jobs.admin_token(self.secret)):
            raise PackError(403, "bad or missing token")

    def put(self, name: str, stream, length: int, expected: str) -> dict:
        final = self.path(name)
        if os.path.exists(final):
            raise PackError(409, "pack exists: packs are immutable")
        tmp = os.path.join(self.root, "tmp", "%s.%d.%d" % (name, os.getpid(), threading.get_ident()))
        digest = hashlib.sha256()
        left = length
        with open(tmp, "wb") as out:
            while left > 0:
                chunk = stream.read(min(left, CHUNK))
                if not chunk:
                    break
                out.write(chunk)
                digest.update(chunk)
                left -= len(chunk)
            out.flush()
            os.fsync(out.fileno())
        sha = digest.hexdigest()
        if left > 0:
            os.unlink(tmp)
            raise PackError(400, "body shorter than Content-Length")
        if expected and expected.lower() != sha:
            os.unlink(tmp)
            raise PackError(400, "SHA-256 mismatch: got %s" % sha)
        with self.lock:
            if os.path.exists(final):
                os.unlink(tmp)
                raise PackError(409, "pack exists: packs are immutable")
            with open(final + ".sha256", "w") as f:
                f.write(sha + "\n")
            os.replace(tmp, final)
            self.evict(keep=name)
        return {"name": name, "bytes": length, "sha256": sha}

    def info(self, name: str) -> tuple[str, int, str]:
        final = self.path(name)
        try:
            with open(final + ".sha256") as f:
                sha = f.read().strip()
            size = os.path.getsize(final)
        except FileNotFoundError:
            raise PackError(404, "no such pack")
        return final, size, sha

    def touch(self, name: str) -> None:
        try:
            os.utime(self.path(name) + ".sha256")
        except FileNotFoundError:
            pass

    def entries(self) -> list[dict]:
        out = []
        for entry in os.listdir(self.root):
            if entry == "tmp" or entry.endswith(".sha256"):
                continue
            path = os.path.join(self.root, entry)
            try:
                out.append({"name": entry, "bytes": os.path.getsize(path),
                            "read": os.path.getmtime(path + ".sha256")})
            except FileNotFoundError:
                continue
        return sorted(out, key=lambda e: e["read"])

    def evict(self, keep: str = "") -> None:
        """Drops packs unread for max_age, then the least recently read past
        cap (never keep, the one just written)."""
        now = self.clock()
        entries = self.entries()
        total = sum(e["bytes"] for e in entries)
        for e in entries:
            if e["name"] == keep:
                continue
            if now - e["read"] > self.max_age or total > self.cap:
                self.drop(e["name"])
                total -= e["bytes"]

    def drop(self, name: str) -> None:
        for path in (os.path.join(self.root, name), os.path.join(self.root, name) + ".sha256"):
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass


def _send_json(handler, status: int, body) -> None:
    data = (json.dumps(body, indent=1) + "\n").encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json")
    handler.send_header("Content-Length", str(len(data)))
    handler.end_headers()
    if handler.command != "HEAD":
        handler.wfile.write(data)


def handle(handler, packs: Packs, path: str, writable: bool) -> None:
    """Serves /packs and /packs/<name> on handler; PUT only when writable."""
    parts = [p for p in path.split("/") if p][1:]
    method = handler.command
    rec = getattr(handler, "rec", None)
    if rec is not None:
        rec["op"] = "packs:" + method.lower()
        rec["key"] = parts[0] if parts else "-"
    try:
        if not parts and method in ("GET", "HEAD"):
            with packs.lock:
                return _send_json(handler, 200, packs.entries())
        if len(parts) != 1:
            raise PackError(404, "no such path")
        name = parts[0]
        if method == "PUT":
            if not writable:
                raise PackError(405, "this listener is read-only")
            packs.check_writer(handler.headers)
            length = int(handler.headers.get("Content-Length") or -1)
            if length < 0:
                raise PackError(411, "Content-Length required")
            result = packs.put(name, handler.rfile, length, handler.headers.get("X-GF-SHA256") or "")
            if rec is not None:
                rec["bytes"] = length
                rec["result"] = "stored"
            return _send_json(handler, 201, result)
        if method in ("GET", "HEAD"):
            final, size, sha = packs.info(name)
            packs.touch(name)
            handler.send_response(200)
            handler.send_header("Content-Type", "application/octet-stream")
            handler.send_header("Content-Length", str(size))
            handler.send_header("X-GF-SHA256", sha)
            handler.end_headers()
            if method == "GET":
                with open(final, "rb") as f:
                    while True:
                        chunk = f.read(CHUNK)
                        if not chunk:
                            break
                        handler.wfile.write(chunk)
                if rec is not None:
                    rec["bytes"] = size
                    rec["result"] = "served"
            return None
        raise PackError(405, "method not allowed")
    except PackError as e:
        if method == "PUT":
            handler.close_connection = True
        if rec is not None:
            rec["result"] = "refused"
        return _send_json(handler, e.status, {"error": e.message})


class ReadOnlyHandler(BaseHTTPRequestHandler):
    """The LAN listener: GET and HEAD of /packs, nothing else."""
    protocol_version = "HTTP/1.1"
    server_version = "gf-packs"
    sys_version = ""

    def log_message(self, fmt, *args):
        pass

    def _dispatch(self):
        path = urllib.parse.urlsplit(self.path).path
        if self.command not in ("GET", "HEAD"):
            self.close_connection = True
            return _send_json(self, 405, {"error": "read-only"})
        if path == PACKS_PREFIX or path.startswith(PACKS_PREFIX + "/"):
            try:
                return handle(self, self.server.packs, path, writable=False)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
                return None
        return _send_json(self, 404, {"error": "only /packs is served here"})

    do_GET = do_HEAD = do_PUT = do_POST = do_DELETE = do_PATCH = _dispatch


class ReadOnlyServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, addr, packs: Packs):
        self.packs = packs
        super().__init__(addr, ReadOnlyHandler)
