"""gf_jobs: the live-job registry beside the cache server (/jobs on the same port).

Every NUC job reports here (runner/nuc/live/gf_live.py inside the job
container): what it is, its phases and their structured errors, its log tail,
and whether it holds after a failure. One GET of /jobs reads the whole
machine; /jobs/events pushes the same facts as server-sent events, and a
"hilltop" event is sent once per failed phase with all of that phase's errors.

Writes are authenticated without state: a job's token is
HMAC(secret, "job\\n" + id), which the slot script gives the container it
starts; host-side tools (gf-job, as gfci) sign with HMAC(secret, "admin").
Reads need no token: the port is reachable only from the host and its
containers (nftables).

The registry is in memory. A restarted server forgets its jobs; a live job's
next report finds itself unknown and registers again (gf_live.py resends its
start record on a 404).

Standard library only.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import threading
import time
import urllib.parse

EVENT_RING = 2000
LOG_TAIL = 300
ERRORS_KEPT = 200
ENDED_KEEP = 3600.0
HOLDING = ("holding", "resuming", "adopting")


def job_token(secret: bytes, job_id: str) -> str:
    return hmac.new(secret, ("job\n" + job_id).encode(), hashlib.sha256).hexdigest()


def admin_token(secret: bytes) -> str:
    return hmac.new(secret, b"admin", hashlib.sha256).hexdigest()


class JobsError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def canonical_key(meta: dict) -> str:
    """The concurrency key: one live job per repository, PR or ref, workflow, job and matrix leg."""
    matrix = meta.get("matrix") or ""
    if isinstance(matrix, str):
        try:
            matrix = json.loads(matrix) if matrix.strip() else {}
        except ValueError:
            matrix = {"raw": matrix}
    where = ("pr:%s" % meta["pr"]) if meta.get("pr") else ("ref:%s" % meta.get("ref", ""))
    return json.dumps([meta.get("repo", ""), where, meta.get("workflow", ""), meta.get("job", ""), matrix],
                      sort_keys=True, separators=(",", ":"))


class Registry:
    def __init__(self, secret: bytes, hold_minutes: float = 20.0, max_held: int = 2,
                 clock=time.time):
        self.secret = secret
        self.hold_seconds = hold_minutes * 60.0
        self.max_held = max_held
        self.clock = clock
        self.jobs: dict[str, dict] = {}
        self.events: list[dict] = []
        self.next_event = 1
        self.cond = threading.Condition()

    # ---- auth ----
    def check_job(self, job_id: str, headers) -> None:
        got = headers.get("X-GF-Job-Token") or ""
        if hmac.compare_digest(got, job_token(self.secret, job_id)):
            return
        self.check_admin(headers)

    def check_admin(self, headers) -> None:
        got = headers.get("X-GF-Admin") or ""
        if not hmac.compare_digest(got, admin_token(self.secret)):
            raise JobsError(403, "bad or missing token")

    # ---- events ----
    def emit(self, etype: str, job_id: str, **data) -> dict:
        ev = {"id": self.next_event, "at": self.clock(), "type": etype, "job": job_id}
        ev.update(data)
        self.next_event += 1
        self.events.append(ev)
        del self.events[:-EVENT_RING]
        self.cond.notify_all()
        return ev

    def events_since(self, since: int) -> list[dict]:
        return [e for e in self.events if e["id"] > since]

    # ---- records ----
    def _get(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job is None:
            raise JobsError(404, "unknown job " + job_id)
        return job

    def _new(self, job_id: str, meta: dict) -> dict:
        now = self.clock()
        job = {"id": job_id, "created": now, "updated": now, "state": "running", "meta": meta,
               "key": canonical_key(meta), "phases": [], "errors": [], "first_error": None,
               "log_tail": [], "steps": {}, "failed_step": None, "hold": None, "result": None,
               "published_head": None, "adopted_head": None, "commands": [], "fixes": []}
        self.jobs[job_id] = job
        return job

    def summary(self, job: dict) -> dict:
        m = job["meta"]
        out = {k: job[k] for k in ("id", "state", "created", "updated", "failed_step", "result",
                                    "published_head", "adopted_head", "fixes")}
        out.update({k: m.get(k) for k in ("repo", "pr", "head", "workflow", "job", "matrix", "run_id")})
        out["errors"] = len(job["errors"])
        out["first_error"] = job["first_error"]
        out["phases"] = [{k: p.get(k) for k in ("seq", "name", "kind", "step", "state", "rc")}
                         for p in job["phases"]]
        hold = job["hold"]
        out["hold"] = None if not hold else {"since": hold["since"], "deadline": hold["deadline"],
                                             "left_s": max(0, int(hold["deadline"] - self.clock()))}
        return out

    def purge(self) -> None:
        now = self.clock()
        for job_id, job in list(self.jobs.items()):
            if job["state"] in HOLDING and job["hold"] and job["hold"]["deadline"] < now:
                self._release(job, "hold timeout")
            if job["state"] in ("ended", "released") and now - job["updated"] > ENDED_KEEP:
                del self.jobs[job_id]

    def held_count(self) -> int:
        return sum(1 for j in self.jobs.values() if j["state"] in HOLDING)

    def _release(self, job: dict, reason: str) -> None:
        if job["state"] in ("released", "ended"):
            return
        job["state"] = "released"
        job["updated"] = self.clock()
        if not any(c["cmd"] == "release" for c in job["commands"]):
            job["commands"].append({"cmd": "release", "reason": reason})
        self.emit("released", job["id"], reason=reason)

    def _renew(self, job: dict) -> None:
        if job["hold"]:
            job["hold"]["deadline"] = max(job["hold"]["deadline"], self.clock() + self.hold_seconds)

    # ---- operations (all under self.cond) ----
    def list(self) -> dict:
        self.purge()
        jobs = sorted(self.jobs.values(), key=lambda j: j["created"])
        return {"jobs": [self.summary(j) for j in jobs], "held": self.held_count(),
                "max_held": self.max_held, "hold_minutes": self.hold_seconds / 60, "now": self.clock()}

    def get(self, job_id: str) -> dict:
        self.purge()
        job = self._get(job_id)
        out = dict(job)
        out["summary"] = self.summary(job)
        return out

    def report(self, job_id: str, rec: dict) -> dict:
        kind = rec.get("type")
        now = self.clock()
        if kind == "start":
            meta = rec.get("meta") or {}
            job = self.jobs.get(job_id)
            if job is None:
                job = self._new(job_id, meta)
                self.emit("job-start", job_id, repo=meta.get("repo"), job=meta.get("job"),
                          head=meta.get("head"), pr=meta.get("pr"))
            else:
                job["meta"].update({k: v for k, v in meta.items() if v not in (None, "")})
                job["key"] = canonical_key(job["meta"])
            if rec.get("state") and job["state"] not in ("released", "ended"):
                job["state"] = rec["state"]
            job["updated"] = now
            return {"ok": True, "state": job["state"]}
        job = self._get(job_id)
        job["updated"] = now
        if kind == "phase-begin":
            phase = {"seq": rec.get("seq"), "name": rec.get("name"), "kind": rec.get("kind"),
                     "step": rec.get("step"), "state": "running", "started": now, "rc": None,
                     "argv": rec.get("argv"), "cwd": rec.get("cwd")}
            job["phases"] = [p for p in job["phases"] if p.get("seq") != phase["seq"]] + [phase]
            self.emit("phase-begin", job_id, phase=phase["name"], kind=phase["kind"], seq=phase["seq"])
        elif kind == "phase-end":
            errors = list(rec.get("errors") or [])[:ERRORS_KEPT]
            phase = next((p for p in job["phases"] if p.get("seq") == rec.get("seq")), None)
            if phase is None:
                phase = {"seq": rec.get("seq"), "name": rec.get("name"), "kind": rec.get("kind"),
                         "step": rec.get("step"), "started": now}
                job["phases"].append(phase)
            phase.update({"state": "ok" if rec.get("rc") == 0 and not errors else "failed",
                          "rc": rec.get("rc"), "ended": now, "errors": len(errors)})
            if rec.get("log_tail"):
                job["log_tail"] = (job["log_tail"] + list(rec["log_tail"]))[-LOG_TAIL:]
            if phase["state"] == "failed":
                job["errors"] = (job["errors"] + errors)[-ERRORS_KEPT:]
                if job["first_error"] is None and errors:
                    job["first_error"] = errors[0]
                # The hilltop: one event per failed phase, with the whole error set.
                self.emit("hilltop", job_id, phase=phase["name"], kind=phase["kind"], seq=phase["seq"],
                          step=phase.get("step"), rc=phase["rc"], errors=errors,
                          repo=job["meta"].get("repo"), head=job["meta"].get("head"),
                          workflow=job["meta"].get("workflow"), job_name=job["meta"].get("job"))
            else:
                self.emit("phase-ok", job_id, phase=phase["name"], seq=phase["seq"])
        elif kind == "log":
            job["log_tail"] = (job["log_tail"] + list(rec.get("lines") or []))[-LOG_TAIL:]
        elif kind == "steps":
            job["steps"] = rec.get("steps") or {}
            job["failed_step"] = rec.get("failed_step")
        elif kind == "state":
            state = rec.get("state")
            if job["state"] in ("released", "ended") and state != "ended":
                return {"ok": True, "state": job["state"]}
            if state in ("resuming", "adopting", "holding"):
                self._renew(job)
            if state in ("resuming", "adopting"):
                job["errors"] = []  # a rerun's hilltop carries the errors that remain
            job["state"] = state
            self.emit("state", job_id, state=state, detail=rec.get("detail"))
        elif kind == "result":
            job["result"] = {"head": rec.get("head"), "result": rec.get("result"),
                             "complete": bool(rec.get("complete")), "mode": rec.get("mode"),
                             "at": now, "rebuilt": rec.get("rebuilt")}
            if rec.get("adopted_head"):
                job["adopted_head"] = rec["adopted_head"]
            self._renew(job)
            if job["state"] in ("resuming", "adopting"):
                job["state"] = "holding"
            self.emit("result", job_id, **job["result"])
        elif kind == "fixes":
            job["fixes"] = rec.get("fixes") or []
        elif kind == "published":
            job["published_head"] = rec.get("head")
            self.emit("published", job_id, head=rec.get("head"), branch=rec.get("branch"),
                      commits=rec.get("commits"))
        elif kind == "ended":
            if job["state"] not in ("released",):
                job["state"] = "ended"
            job["hold"] = None
            self.emit("ended", job_id, reason=rec.get("reason"))
        else:
            raise JobsError(400, "unknown report type %r" % kind)
        return {"ok": True, "state": job["state"]}

    def hold(self, job_id: str, rec: dict) -> dict:
        self.purge()
        job = self._get(job_id)
        if job["state"] in HOLDING:
            return {"granted": True, "deadline": job["hold"]["deadline"]}
        if job["state"] in ("released", "ended"):
            return {"granted": False, "reason": "job already " + job["state"]}
        if self.held_count() >= self.max_held:
            self.emit("hold-refused", job_id, reason="host limit of %d held jobs" % self.max_held)
            return {"granted": False, "reason": "host limit of %d held jobs reached" % self.max_held}
        now = self.clock()
        job["hold"] = {"since": now, "deadline": now + self.hold_seconds}
        job["state"] = "holding"
        job["updated"] = now
        job["failed_step"] = rec.get("failed_step", job["failed_step"])
        job["complete_if_green"] = bool(rec.get("complete_if_green"))
        self.emit("hold", job_id, deadline=job["hold"]["deadline"], failed_step=job["failed_step"],
                  repo=job["meta"].get("repo"), head=job["meta"].get("head"), errors=len(job["errors"]))
        return {"granted": True, "deadline": job["hold"]["deadline"]}

    def poll(self, job_id: str) -> dict:
        """The hold loop's call: pending commands, and the deadline."""
        self.purge()
        job = self._get(job_id)
        commands, job["commands"] = job["commands"], []
        if any(c["cmd"] in ("resume", "adopt") for c in commands):
            self._renew(job)
        deadline = job["hold"]["deadline"] if job["hold"] else 0
        return {"state": job["state"], "deadline": deadline, "commands": commands, "now": self.clock()}

    def command(self, job_id: str, rec: dict) -> dict:
        job = self._get(job_id)
        cmd = rec.get("cmd")
        if cmd == "release":
            self._release(job, rec.get("reason") or "released by gf-job")
        elif cmd == "touch":
            self._renew(job)
        elif cmd in ("resume", "adopt"):
            if job["state"] not in HOLDING:
                raise JobsError(409, "job is %s, not holding" % job["state"])
            job["commands"].append({k: v for k, v in rec.items()})
            self._renew(job)
        else:
            raise JobsError(400, "unknown command %r" % cmd)
        self.cond.notify_all()
        return {"ok": True, "state": job["state"]}

    def handoff(self, asker: str, rec: dict) -> dict:
        """A new run's job asks whether a live job answers for its head.

        build:  no live job for this key (or it cannot answer): build normally.
        wait:   a live job is adopting or verifying this head; ask again.
        report: the live job's result for this head is the asker's result.
        """
        self.purge()
        key = canonical_key(rec.get("meta") or {})
        head = rec.get("head")
        live = None
        for job in self.jobs.values():
            if job["id"] != asker and job["key"] == key and job["state"] in HOLDING:
                live = job
        if live is None:
            return {"action": "build", "reason": "no live job for this key"}
        res = live["result"]
        if res and res["head"] == head and live["state"] == "holding":
            if res["result"] == "success" and res["complete"]:
                self._release(live, "result handed to %s" % asker)
                self.emit("handoff", live["id"], to=asker, head=head, result="success")
                return {"action": "report", "result": "success", "live": live["id"], "rebuilt": res.get("rebuilt")}
            if res["result"] == "failure":
                self.emit("handoff", live["id"], to=asker, head=head, result="failure")
                return {"action": "report", "result": "failure", "live": live["id"],
                        "errors": live["errors"][:50], "first_error": live["first_error"]}
            self._release(live, "superseded by %s (%s)" % (asker, res["result"] if res["result"] != "success"
                                                          else "green, but not the whole job"))
            return {"action": "build", "reason": "live job's result does not cover the whole job",
                    "live": live["id"]}
        pending = [c for c in live["commands"] if c["cmd"] == "adopt" and c.get("sha") == head]
        if not pending and not (live["state"] == "adopting" and live.get("adopting") == head):
            live["commands"].append({"cmd": "adopt", "sha": head, "by": asker})
            live["adopting"] = head
            self._renew(live)
            self.emit("adopt-queued", live["id"], head=head, by=asker)
            self.cond.notify_all()
        return {"action": "wait", "live": live["id"]}


# --------------------------------------------------------------------------
# HTTP glue (called from gf_cache_server.Handler)
# --------------------------------------------------------------------------

def _body(handler) -> dict:
    n = int(handler.headers.get("Content-Length") or 0)
    if n > 4 * 1024 * 1024:
        raise JobsError(413, "body too large")
    raw = handler.rfile.read(n) if n else b""
    try:
        return json.loads(raw.decode() or "{}")
    except ValueError:
        raise JobsError(400, "body is not JSON")


def _send(handler, status: int, obj) -> None:
    body = json.dumps(obj, default=str).encode()
    handler.respond(status, {"Content-Type": "application/json"}, body)


def handle(handler, registry: Registry, path: str) -> None:
    """Serve /jobs, /jobs/events, /jobs/handoff and /jobs/<id>[/<op>]."""
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(handler.path).query)
    parts = [p for p in path.split("/") if p][1:]
    method = handler.command
    handler.rec["op"] = "jobs:" + ("/".join(parts[1:2]) or (parts[0] if parts else "list"))
    try:
        if not parts and method == "GET":
            with registry.cond:
                return _send(handler, 200, registry.list())
        if parts == ["events"] and method == "GET":
            return stream_events(handler, registry, query)
        if parts == ["handoff"] and method == "POST":
            rec = _body(handler)
            asker = rec.get("job_id") or ""
            with registry.cond:
                registry.check_job(asker, handler.headers)
                return _send(handler, 200, registry.handoff(asker, rec))
        if len(parts) == 1 and method == "GET":
            with registry.cond:
                return _send(handler, 200, registry.get(parts[0]))
        if len(parts) == 2 and method == "POST":
            job_id, op = parts
            rec = _body(handler)
            with registry.cond:
                if op == "command":
                    registry.check_admin(handler.headers)
                    return _send(handler, 200, registry.command(job_id, rec))
                registry.check_job(job_id, handler.headers)
                if op == "report":
                    return _send(handler, 200, registry.report(job_id, rec))
                if op == "hold":
                    return _send(handler, 200, registry.hold(job_id, rec))
        if len(parts) == 2 and parts[1] == "poll" and method == "GET":
            job_id = parts[0]
            wait = min(float((query.get("wait") or ["0"])[0] or 0), 60.0)
            end = time.monotonic() + wait
            with registry.cond:
                registry.check_job(job_id, handler.headers)
                while True:
                    job = registry._get(job_id)
                    if job["commands"] or time.monotonic() >= end:
                        return _send(handler, 200, registry.poll(job_id))
                    registry.cond.wait(max(0.05, end - time.monotonic()))
        raise JobsError(404, "no such jobs route: %s %s" % (method, path))
    except JobsError as e:
        handler.rec["result"] = "jobs-error"
        _send(handler, e.status, {"error": e.message})


def stream_events(handler, registry: Registry, query) -> None:
    """Server-sent events. ?since=N resumes after event N (or Last-Event-ID);
    ?once=1 returns what is buffered as JSON lines and closes (for a poll);
    ?type=a,b filters by event type."""
    since = int((query.get("since") or [handler.headers.get("Last-Event-ID") or "0"])[0] or 0)
    types = set(",".join(query.get("type") or []).split(",")) - {""}
    if (query.get("once") or ["0"])[0] not in ("", "0"):
        with registry.cond:
            evs = [e for e in registry.events_since(since) if not types or e["type"] in types]
        body = "".join(json.dumps(e, default=str) + "\n" for e in evs).encode()
        handler.respond(200, {"Content-Type": "application/x-ndjson"}, body)
        return
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.end_headers()
    handler.close_connection = True
    handler.wfile.write(b": gf-jobs events\n\n")
    handler.wfile.flush()
    while True:
        with registry.cond:
            evs = registry.events_since(since)
            if not evs:
                registry.cond.wait(15.0)
                evs = registry.events_since(since)
        if evs:
            since = evs[-1]["id"]
        chunk = "".join("id: %d\nevent: %s\ndata: %s\n\n" % (e["id"], e["type"], json.dumps(e, default=str))
                        for e in evs if not types or e["type"] in types)
        handler.wfile.write((chunk or ": keepalive\n\n").encode())
        handler.wfile.flush()
