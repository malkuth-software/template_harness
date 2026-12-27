#!/usr/bin/python3 -I
"""gf-live: the live-job agent inside a NUC job container (LIVE_JOBS.md).

One program under several names (the image links them):

  ninja, cmake, ctest   shims ahead of the real tools on PATH. Outside a NUC
                        job (no GF_JOB_ID), or nested inside another recorded
                        phase, they exec the real tool at once. Otherwise each
                        top-level call is a phase (configure, compile, test):
                        ninja gets -k 0, so every independent target is tried;
                        the output is passed through unchanged and parsed into
                        structured errors (clang, lld, ninja, CMake, CTest);
                        the phase's end is the hilltop the registry reports.
  gf-report             a step's own reports: phase-begin/phase-end around
                        work no shim sees, error records, log lines; start
                        and end (the runner's job hooks).
  gf-hold               the routing's failure-only last step: records the
                        failed step, asks the registry for a hold and returns.
                        The container then outlives its runner (entry) until
                        release, a hand-off, or the hold timeout.
  gf-live               everything else: begin (the hand-off first step),
                        wait (the hold loop), resume, adopt, publish, shell,
                        status. gf-job on the host runs these through
                        podman exec.

Every report is best effort: a registry that is down never fails a job.
Standard library only (Python 3.10+; the image has 3.12).
"""

from __future__ import annotations

import fcntl
import fnmatch
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

STATE = os.environ.get("GF_LIVE_STATE", "/home/runner/.gf-live")
SHIM_DIR = os.path.dirname(os.path.realpath(__file__)) + "/bin"
JOBS_URL = os.environ.get("GF_JOBS_URL", "http://host.containers.internal:8790/jobs").rstrip("/")
TAIL_LINES = 80
# Paths whose change makes the configure phase run again (LIVE_JOBS.md 4.6);
# a step adds its own with GF_LIVE_INPUTS (space-separated globs).
CONFIGURE_INPUTS = ("CMakeLists.txt", "*/CMakeLists.txt", "*.cmake", "*.cmake.in", "CMakePresets.json",
                    "CMakeUserPresets.json", "*.lock", "*/*.lock")
# The small class publish accepts: SushiBuild's (one local slip per file, at
# most three files a round), as one-file commits that modify a file in place.
SMALL_MAX_COMMITS = 3
SMALL_MAX_LINES = 40
GIT_ID = ["-c", "user.name=gf-live", "-c", "user.email=gf-live@localhost"]


def log(msg: str) -> None:
    sys.stderr.write("gf-live: " + msg + "\n")
    sys.stderr.flush()


def live() -> bool:
    return bool(os.environ.get("GF_JOB_ID"))


def job_id() -> str:
    return os.environ.get("GF_JOB_ID", "")


def state_path(*parts: str) -> str:
    return os.path.join(STATE, *parts)


def read_json(path: str, default=None):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path: str, obj) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = "%s.%d.tmp" % (path, os.getpid())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, default=str)
    os.replace(tmp, path)


class Lock:
    """One agent action at a time (the hold loop, resume, adopt, publish)."""

    def __init__(self, name: str = "lock"):
        os.makedirs(STATE, exist_ok=True)
        self.f = open(state_path(name), "a+")

    def __enter__(self):
        fcntl.flock(self.f, fcntl.LOCK_EX)
        return self

    def __exit__(self, *a):
        fcntl.flock(self.f, fcntl.LOCK_UN)
        self.f.close()


def next_seq() -> int:
    with Lock("seq.lock"):
        n = int(read_json(state_path("seq.json"), 0)) + 1
        write_json(state_path("seq.json"), n)
        return n


# --------------------------------------------------------------------------
# The registry
# --------------------------------------------------------------------------

def api(method: str, path: str, body=None, timeout: float = 10.0, retry_start: bool = True):
    """Call the registry; None when it cannot be reached (never raises)."""
    if not live():
        return None
    data = None if body is None else json.dumps(body, default=str).encode()
    req = urllib.request.Request(JOBS_URL + path, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    req.add_header("X-GF-Job-Token", os.environ.get("GF_JOB_TOKEN", ""))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        if e.code == 404 and retry_start and path.startswith("/" + job_id() + "/"):
            # The server restarted and forgot us: register again, then retry.
            api("POST", "/%s/report" % job_id(), {"type": "start", "meta": meta(), "state": local_state()},
                retry_start=False)
            return api(method, path, body, timeout, retry_start=False)
        try:
            return {"error": json.loads(e.read().decode()).get("error"), "status": e.code}
        except ValueError:
            return {"error": str(e), "status": e.code}
    except (OSError, ValueError) as e:
        log("registry unreachable (%s %s: %s)" % (method, path, e))
        return None


def report(rec: dict) -> None:
    api("POST", "/%s/report" % job_id(), rec)


def local_state() -> str:
    hold = read_json(state_path("hold.json"))
    return "holding" if hold else "running"


def meta() -> dict:
    saved = read_json(state_path("meta.json"), {}) or {}
    env = os.environ
    if not env.get("GITHUB_REPOSITORY"):
        return saved
    event = read_json(env.get("GITHUB_EVENT_PATH", ""), {}) or {}
    pr = event.get("pull_request") or {}
    workflow = env.get("GITHUB_WORKFLOW_REF", "")
    if "@" in workflow:
        workflow = workflow.split("@", 1)[0]
        workflow = workflow.split("/", 2)[2] if workflow.count("/") >= 2 else workflow
    m = {
        "repo": env.get("GITHUB_REPOSITORY"), "event": env.get("GITHUB_EVENT_NAME"),
        "ref": env.get("GITHUB_REF"), "sha": env.get("GITHUB_SHA"),
        "pr": pr.get("number"), "head": (pr.get("head") or {}).get("sha") or env.get("GITHUB_SHA"),
        "head_ref": (pr.get("head") or {}).get("ref") or env.get("GITHUB_REF_NAME"),
        "head_repo": ((pr.get("head") or {}).get("repo") or {}).get("full_name") or env.get("GITHUB_REPOSITORY"),
        "workflow": workflow or env.get("GITHUB_WORKFLOW"), "job": env.get("GITHUB_JOB"),
        "matrix": env.get("GF_LIVE_MATRIX") or saved.get("matrix") or "",
        "run_id": env.get("GITHUB_RUN_ID"), "run_attempt": env.get("GITHUB_RUN_ATTEMPT"),
        "runner": env.get("RUNNER_NAME"), "workspace": env.get("GITHUB_WORKSPACE"),
        "server": env.get("GITHUB_SERVER_URL", "https://github.com"),
    }
    if m["matrix"]:
        try:
            m["matrix"] = json.dumps(json.loads(m["matrix"]), sort_keys=True, separators=(",", ":"))
        except ValueError:
            pass
    merged = dict(saved)
    merged.update({k: v for k, v in m.items() if v not in (None, "")})
    try:
        write_json(state_path("meta.json"), merged)
    except OSError:
        pass
    return merged


# --------------------------------------------------------------------------
# Error parsing: clang, lld, ninja, CMake, CTest into records
# --------------------------------------------------------------------------

ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
CLANG = re.compile(r"^(?P<file>[^\s:][^:]*?):(?P<line>\d+):(?:(?P<col>\d+):)? (?P<sev>fatal error|error): (?P<msg>.*)$")
LINKER = re.compile(r"^(?:\S*/)?(?:ld\.lld|ld64\.lld|lld-link|wasm-ld|ld|clang(?:\+\+)?)(?:-\d+)?: error: (?P<msg>.*)$")
LINK_REF = re.compile(r"^>>> referenced by (?P<where>.*)$")
NINJA_FAILED = re.compile(r"^FAILED: (?:\[code=(?P<code>\d+)\] )?(?P<target>.*)$")
NINJA_EDGE = re.compile(r"^\[(?P<n>\d+)/(?P<total>\d+)\] (?P<desc>.*)$")
CMAKE_ERROR = re.compile(r"^CMake Error(?: at (?P<file>[^:]+):(?P<line>\d+)(?: \((?P<fn>[^)]*)\))?)?:?\s*(?P<msg>.*)$")
CTEST_FAILED = re.compile(r"^\s*(?P<num>\d+) - (?P<name>.+?) \((?P<why>[^)]*)\)\s*$")


class ErrorParser:
    def __init__(self, cwd: str):
        self.cwd = cwd
        self.errors: list[dict] = []
        self.seen: set = set()
        self.edges: list[str] = []
        self.target = None
        self.cmake = None
        self.in_ctest = False
        self.last_link = None
        self.lock = threading.Lock()

    def _add(self, rec: dict) -> None:
        key = (rec.get("kind"), rec.get("file"), rec.get("line"), rec.get("col"), rec.get("message"),
               rec.get("target") if rec.get("kind") == "ninja" else None)
        if key in self.seen:
            return
        self.seen.add(key)
        self.errors.append(rec)

    def _path(self, path: str) -> str:
        path = os.path.normpath(os.path.join(self.cwd, path))
        ws = os.environ.get("GITHUB_WORKSPACE")
        if ws and path.startswith(ws.rstrip("/") + "/"):
            return path[len(ws.rstrip("/")) + 1:]
        return path

    def feed(self, raw: str) -> None:
        line = ANSI.sub("", raw.rstrip("\n"))
        with self.lock:
            self._feed(line)

    def _feed(self, line: str) -> None:
        if self.cmake is not None:
            if line.startswith("  ") or line == "":
                if line.strip():
                    self.cmake["message"] = (self.cmake["message"] + " " + line.strip()).strip()
                    return
                if self.cmake["message"]:
                    self._add(self.cmake)
                    self.cmake = None
                return
            self._add(self.cmake)
            self.cmake = None
        m = NINJA_EDGE.match(line)
        if m:
            self.edges.append(m.group("desc"))
            return
        m = NINJA_FAILED.match(line)
        if m:
            self.target = m.group("target").strip()
            self._add({"kind": "ninja", "target": self.target, "message": "FAILED: " + self.target})
            return
        m = CLANG.match(line)
        if m and not line.startswith("CMake "):
            rec = {"kind": "compile", "file": self._path(m.group("file")), "line": int(m.group("line")),
                   "col": int(m.group("col")) if m.group("col") else None, "severity": m.group("sev"),
                   "message": m.group("msg").strip()}
            if self.target:
                rec["target"] = self.target
            self._add(rec)
            return
        m = LINKER.match(line)
        if m:
            self.last_link = {"kind": "link", "message": m.group("msg").strip(), "target": self.target}
            self._add(self.last_link)
            return
        m = LINK_REF.match(line)
        if m and self.last_link is not None:
            self.last_link.setdefault("referenced_by", []).append(m.group("where").strip())
            return
        m = CMAKE_ERROR.match(line)
        if m:
            self.cmake = {"kind": "cmake", "file": self._path(m.group("file")) if m.group("file") else None,
                          "line": int(m.group("line")) if m.group("line") else None,
                          "message": (m.group("msg") or "").strip()}
            return
        if line.startswith("The following tests FAILED:"):
            self.in_ctest = True
            return
        if self.in_ctest:
            m = CTEST_FAILED.match(line)
            if m:
                self._add({"kind": "test", "test": m.group("name"), "number": int(m.group("num")),
                           "message": m.group("why")})
                return
            if line.strip() and not line.startswith(("\t", " ")):
                self.in_ctest = False

    def finish(self) -> list[dict]:
        with self.lock:
            if self.cmake is not None:
                self._add(self.cmake)
                self.cmake = None
            return list(self.errors)


# --------------------------------------------------------------------------
# Shims and phases
# --------------------------------------------------------------------------

def real_tool(tool: str) -> str:
    me = os.path.realpath(__file__)
    shim = os.path.realpath(SHIM_DIR)
    for d in os.environ.get("PATH", "").split(os.pathsep):
        if not d or os.path.realpath(d) == shim:
            continue
        cand = os.path.join(d, tool)
        if os.path.isfile(cand) and os.access(cand, os.X_OK) and os.path.realpath(cand) != me:
            return cand
    raise SystemExit("gf-live: no real %s on PATH" % tool)


def phase_kind(tool: str, args: list[str]):
    """The phase a tool call is, or None to pass it straight through."""
    if tool == "ninja":
        if any(a in ("-t", "--version", "-n", "-h", "--help") or a.startswith("-t") for a in args):
            return None
        return "compile"
    if tool == "ctest":
        if any(a in ("--version", "-N", "--show-only", "--help") or a.startswith("--show-only") for a in args):
            return None
        return "test"
    if tool == "cmake":
        passthrough = ("--build", "-E", "-P", "--install", "--help", "--version", "--system-information",
                       "--find-package", "--list-presets", "-N", "--workflow", "-L", "-LA", "-LH", "-LAH")
        if not args or any(a in passthrough or a.startswith("--help") for a in args):
            return None
        return "configure"
    return None


def cmake_build_dir(args: list[str], cwd: str):
    for i, a in enumerate(args):
        if a == "-B" and i + 1 < len(args):
            return os.path.join(cwd, args[i + 1])
        if a.startswith("-B") and len(a) > 2:
            return os.path.join(cwd, a[2:])
    if not any(a.startswith("-S") for a in args):
        return cwd
    return None


def ninja_args(args: list[str]) -> list[str]:
    if os.environ.get("GF_LIVE_KEEP_GOING", "1") == "0" or any(a == "-k" or a.startswith("-k") for a in args):
        return args
    return ["-k", "0"] + args


def phase_name(kind: str, tool: str, args: list[str], cwd: str) -> str:
    where = cwd
    if tool == "ninja":
        for i, a in enumerate(args):
            if a == "-C" and i + 1 < len(args):
                where = os.path.join(cwd, args[i + 1])
    elif tool == "cmake":
        where = cmake_build_dir(args, cwd) or cwd
    elif tool == "ctest":
        for i, a in enumerate(args):
            if a in ("--test-dir",) and i + 1 < len(args):
                where = os.path.join(cwd, args[i + 1])
    ws = (os.environ.get("GITHUB_WORKSPACE") or "").rstrip("/")
    where = os.path.normpath(where)
    if ws and where.startswith(ws):
        where = where[len(ws):].lstrip("/") or "."
    return "%s %s" % (kind, where)


def run_phase(kind: str, name: str, argv: list[str], cwd: str, env: dict, seq=None, step=None) -> int:
    """Run one phase: tee its output, parse it, report its end (the hilltop on failure)."""
    seq = seq or next_seq()
    step = step or env.get("GITHUB_ACTION")
    record = {"seq": seq, "kind": kind, "name": name, "argv": argv, "cwd": cwd, "step": step,
              "env": env, "started": time.time(), "resume": bool(env.get("GF_LIVE_RERUN"))}
    write_json(state_path("phases", "%05d.json" % seq), record)
    report({"type": "phase-begin", "seq": seq, "kind": kind, "name": name, "step": step,
            "argv": argv, "cwd": cwd})
    parser = ErrorParser(cwd)
    tail: list[str] = []
    child_env = dict(env)
    child_env["GF_LIVE_PHASE"] = str(seq)
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=child_env, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as e:
        log("cannot run %s: %s" % (argv[0], e))
        return 127

    def pump(src, dst):
        for raw in iter(src.readline, b""):
            dst.write(raw)
            dst.flush()
            text = raw.decode("utf-8", "replace")
            parser.feed(text)
            tail.append(ANSI.sub("", text.rstrip("\n")))
            del tail[:-TAIL_LINES]
        src.close()

    threads = [threading.Thread(target=pump, args=(proc.stdout, sys.stdout.buffer), daemon=True),
               threading.Thread(target=pump, args=(proc.stderr, sys.stderr.buffer), daemon=True)]
    for t in threads:
        t.start()

    def forward(signum, _frame):
        try:
            proc.send_signal(signum)
        except OSError:
            pass
    old = {s: signal.signal(s, forward) for s in (signal.SIGTERM, signal.SIGINT)}
    rc = proc.wait()
    for t in threads:
        t.join()
    for s, h in old.items():
        signal.signal(s, h)
    errors = parser.finish()
    if rc != 0 and not errors:
        errors = [{"kind": "exit", "message": "%s exited %d" % (os.path.basename(argv[0]), rc),
                   "command": " ".join(shlex.quote(a) for a in argv)[:400]}]
    record.update({"rc": rc, "ended": time.time(), "errors": errors, "edges": parser.edges})
    write_json(state_path("phases", "%05d.json" % seq), record)
    report({"type": "phase-end", "seq": seq, "kind": kind, "name": name, "step": step, "rc": rc,
            "errors": errors, "edges": parser.edges[-200:], "log_tail": tail[-40:]})
    return rc


def shim(tool: str, args: list[str]) -> int:
    real = real_tool(tool)
    kind = phase_kind(tool, args)
    if not live() or os.environ.get("GF_LIVE_PHASE") or kind is None:
        if tool == "ninja" and live() and kind is not None:
            args = ninja_args(args)
        os.execv(real, [real] + args)
    cwd = os.getcwd()
    if tool == "cmake" and os.environ.get("GF_LIVE_SKIP_CONFIGURE") == "1":
        build = cmake_build_dir(args, cwd)
        if build and os.path.isfile(os.path.join(build, "CMakeCache.txt")):
            log("configure skipped: no CMake input changed (%s)" % os.path.relpath(build, cwd))
            return 0
    if tool == "ninja":
        args = ninja_args(args)
    return run_phase(kind, phase_name(kind, tool, args, cwd), [real] + args, cwd, dict(os.environ))


# --------------------------------------------------------------------------
# Steps (captured by bash-env.sh) and the hold
# --------------------------------------------------------------------------

def captured_steps() -> list[dict]:
    """Each bash step the job ran, in order: its script, env and directory."""
    out = []
    root = state_path("steps")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        d = os.path.join(root, name)
        try:
            with open(os.path.join(d, "action"), encoding="utf-8") as f:
                action = f.read().strip()
            with open(os.path.join(d, "cwd"), encoding="utf-8") as f:
                cwd = f.read().strip()
            with open(os.path.join(d, "env"), "rb") as f:
                env = dict(item.split("=", 1) for item in f.read().decode("utf-8", "replace").split("\0")
                           if "=" in item)
        except OSError:
            continue
        out.append({"dir": d, "action": action, "cwd": cwd, "env": env, "script": os.path.join(d, "script.sh"),
                    "shell": open(os.path.join(d, "shell")).read().strip() if os.path.exists(
                        os.path.join(d, "shell")) else ""})
    return out


def phases() -> list[dict]:
    out = []
    root = state_path("phases")
    try:
        names = sorted(os.listdir(root))
    except OSError:
        return out
    for name in names:
        rec = read_json(os.path.join(root, name))
        if rec:
            out.append(rec)
    return out


def failed_step_of(steps: dict, order_all: list[str]):
    ids = order_all or list(steps)
    for sid in ids:
        if (steps.get(sid) or {}).get("outcome") == "failure":
            return sid
    for p in reversed(phases()):
        if p.get("rc"):
            return p.get("step")
    return None


def diag_tail(lines: int = 120) -> list[str]:
    """The runner's own step logs (_diag/pages): the failing step's tail."""
    pages = os.path.join(os.environ.get("RUNNER_ROOT", "/home/runner/actions-runner"), "_diag", "pages")
    try:
        files = sorted((os.path.join(pages, f) for f in os.listdir(pages)), key=os.path.getmtime)
    except OSError:
        return []
    out: list[str] = []
    for path in files[-3:-1] or files[-1:]:
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                out += [ANSI.sub("", l.rstrip("\n")) for l in f.readlines()[-lines:]]
        except OSError:
            pass
    return out[-lines:]


def kept_temp() -> str:
    temp = os.environ.get("RUNNER_TEMP") or ""
    return os.path.join(os.path.dirname(temp.rstrip("/")), "_gf_live_temp") if temp else ""


def keep_runner_temp() -> None:
    """The runner empties RUNNER_TEMP when the job ends: the step scripts' files,
    GITHUB_ENV, and what jobs install there (the pinned LLVM). Hard-link it
    beside itself (the same file system: instant, no copy), for the hold."""
    temp, kept = os.environ.get("RUNNER_TEMP"), kept_temp()
    if temp and os.path.isdir(temp):
        subprocess.run(["rm", "-rf", kept])
        r = subprocess.run(["cp", "-al", temp, kept], capture_output=True)
        if r.returncode:
            log("cannot keep RUNNER_TEMP: %s" % r.stderr.decode(errors="replace").strip()[:200])
        write_json(state_path("temp.json"), {"temp": temp, "kept": kept})


def restore_runner_temp() -> None:
    t = read_json(state_path("temp.json"))
    if t and os.path.isdir(t["kept"]):
        subprocess.run(["rm", "-rf", t["temp"]])
        os.rename(t["kept"], t["temp"])


def cmd_hold(args: list[str]) -> int:
    if not live():
        print("gf-hold: not a NUC job; nothing to hold")
        return 0
    steps = {}
    try:
        steps = json.loads(os.environ.get("GF_LIVE_STEPS") or "{}")
    except ValueError:
        pass
    order_work = (os.environ.get("GF_LIVE_ORDER") or "").split()
    order_all = (os.environ.get("GF_LIVE_ALL") or "").split()
    failed = failed_step_of(steps, order_all)
    later_work = order_work[order_work.index(failed) + 1:] if failed in order_work else ["?"]
    captured = [s for s in captured_steps() if s["action"] == failed]
    complete = bool(failed) and bool(order_work) and not later_work and bool(captured)
    m = meta()
    keep_runner_temp()
    report({"type": "start", "meta": m})
    report({"type": "steps", "steps": {k: (v or {}).get("outcome") for k, v in steps.items()},
            "failed_step": failed})
    tail = diag_tail()
    if tail:
        report({"type": "log", "lines": tail})
    granted = api("POST", "/%s/hold" % job_id(), {"failed_step": failed, "complete_if_green": complete}) or {}
    if not granted.get("granted"):
        print("gf-hold: not holding: %s" % (granted.get("reason") or granted.get("error") or "registry unreachable"))
        return 0
    write_json(state_path("hold.json"), {"since": time.time(), "deadline": granted["deadline"],
                                         "failed_step": failed, "complete_if_green": complete,
                                         "later_work": later_work})
    left = int(granted["deadline"] - time.time()) // 60
    print("gf-hold: job %s holds for %d minutes after the runner exits (failed step: %s; a green rerun %s)."
          % (job_id(), left, failed, "is the whole job's result" if complete else
             "does not cover the whole job: %s did not run" % " ".join(later_work)))
    print("gf-hold: on linux_build: gf-job shell %s | gf-job resume %s | gf-job release %s"
          % (job_id(), job_id(), job_id()))
    if "--block" in args:
        return hold_loop(after_runner=False)
    return 0


# --------------------------------------------------------------------------
# Git: the job's own checkout, fixes, adoption
# --------------------------------------------------------------------------

def git(repo: str, *args: str, check: bool = True, capture: bool = True, input_bytes=None) -> str:
    # Public repositories: fetch without the job's (expired) token header.
    base = ["git", "-C", repo, "-c", "http.extraheader=", "-c", "http.https://github.com/.extraheader="] + GIT_ID
    r = subprocess.run(base + list(args), capture_output=capture, input=input_bytes)
    if check and r.returncode != 0:
        raise RuntimeError("git %s: %s" % (" ".join(args), (r.stderr or b"").decode(errors="replace").strip()))
    return (r.stdout or b"").decode(errors="replace").strip() if capture else ""


def checkouts() -> list[str]:
    ws = os.environ.get("GITHUB_WORKSPACE") or (meta().get("workspace") or "")
    out = []
    if not ws or not os.path.isdir(ws):
        return out
    for root, dirs, _files in os.walk(ws):
        depth = root[len(ws):].count(os.sep)
        if ".git" in dirs or os.path.isfile(os.path.join(root, ".git")):
            out.append(root)
        dirs[:] = [d for d in dirs if d != ".git" and not d.startswith((".build", "build", "_"))] if depth < 2 else []
    return out


def own_checkout():
    repo = meta().get("repo") or ""
    for c in checkouts():
        url = git(c, "config", "--get", "remote.origin.url", check=False)
        if url.rstrip("/").removesuffix(".git").endswith("/" + repo):
            return c
    return None


def commit_pending(message) -> list[dict]:
    """Commit each changed file of each checkout as one fix (a one-file commit)."""
    made = []
    for c in checkouts():
        r = subprocess.run(["git", "-C", c, "status", "--porcelain=v1", "-z", "--untracked-files=no"],
                           capture_output=True)
        files = [item[3:].decode() for item in r.stdout.split(b"\0") if len(item) > 3 and item[:2].strip()]
        for path in files:
            git(c, "add", "--", path)
            msg = message or "%s: live fix in held job %s" % (path, job_id())
            git(c, "commit", "-q", "-m", msg, "--", path)
            sha = git(c, "rev-parse", "HEAD")
            made.append({"checkout": c, "sha": sha, "file": path, "message": msg})
    if made:
        fixes = read_json(state_path("fixes.json"), []) + made
        write_json(state_path("fixes.json"), fixes)
        report({"type": "fixes", "fixes": [{k: f[k] for k in ("sha", "file", "message")} | {
            "checkout": os.path.relpath(f["checkout"], os.environ.get("GITHUB_WORKSPACE", "/"))} for f in fixes]})
        for f in made:
            log("fix %s: %s" % (f["sha"][:12], f["file"]))
    return made


def fetch_sha(repo: str, sha: str) -> None:
    if subprocess.run(["git", "-C", repo, "cat-file", "-e", sha + "^{commit}"],
                      capture_output=True).returncode == 0:
        return
    git(repo, "fetch", "-q", "--no-tags", "--depth=1", "origin", sha)


def changed_paths(repo: str, old: str, new: str) -> list[str]:
    return [p for p in git(repo, "diff", "--name-only", old, new).splitlines() if p]


def matches(path: str, globs) -> bool:
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(os.path.basename(path), g) for g in globs)


def plan_for(paths: list[str], steps: list[dict], failed: str):
    """The phase map (LIVE_JOBS.md 4.5-4.6): which steps rerun, and whether configure does.

    Steps rerun from the earliest captured step whose declared inputs
    (GF_LIVE_INPUTS) a changed path matches, through the failed step; the
    failed step always reruns. Configure reruns only when a CMake input (or a
    lock file) changed; compile is ninja's and ccache's to keep incremental;
    tests always run."""
    idx = [i for i, s in enumerate(steps) if s["action"] == failed]
    if not idx:
        return {"steps": [], "configure": True, "reason": "failed step not captured"}
    last = idx[-1]
    first = last
    for i, s in enumerate(steps[:last]):
        globs = (s["env"].get("GF_LIVE_INPUTS") or "").split()
        if globs and any(matches(p, globs) for p in paths):
            first = i
            break
    configure = any(matches(p, CONFIGURE_INPUTS) for p in paths)
    return {"steps": steps[first:last + 1], "configure": configure,
            "first": steps[first]["action"], "changed": paths[:200]}


def rerun_step(step: dict, skip_configure: bool) -> int:
    env = dict(step["env"])
    env["GF_LIVE_RERUN"] = "1"
    env["GF_LIVE_SKIP_CONFIGURE"] = "1" if skip_configure else "0"
    for k in ("GF_JOB_ID", "GF_JOB_TOKEN", "GF_JOBS_URL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    shell = step.get("shell") or "bash --noprofile --norc -eo pipefail {0}"
    argv = [a.replace("{0}", step["script"]) for a in shlex.split(shell)]
    if "{0}" not in shell:
        argv.append(step["script"])
    log("rerun step %s (%s)%s" % (step["action"], step["cwd"], ", configure skipped" if skip_configure else ""))
    return subprocess.run(argv, cwd=step["cwd"], env=env).returncode


def rerun_failed_phases(skip_configure: bool):
    """Rerun the phases that failed last time, in order; return (rc, rebuilt edges)."""
    latest = {}
    for p in phases():
        key = (p.get("name"), p.get("step"))
        latest[key] = p
    failed = sorted((p for p in latest.values() if p.get("rc")), key=lambda p: p["seq"])
    if not failed:
        log("no failed phase to rerun")
        return 0, []
    rc_all, edges = 0, []
    for p in failed:
        if p["kind"] == "configure" and skip_configure:
            continue
        env = dict(p["env"])
        env["GF_LIVE_RERUN"] = "1"
        env.pop("GF_LIVE_PHASE", None)
        for k in ("GF_JOB_ID", "GF_JOB_TOKEN", "GF_JOBS_URL"):
            if os.environ.get(k):
                env[k] = os.environ[k]
        seq = next_seq()
        log("rerun phase %s (was #%d)" % (p["name"], p["seq"]))
        rc = run_phase(p["kind"], p["name"], p["argv"], p["cwd"], env, seq=seq, step=p.get("step"))
        edges += (read_json(state_path("phases", "%05d.json" % seq), {}) or {}).get("edges", [])
        rc_all = rc_all or rc
    return rc_all, edges


def tree_head():
    h = read_json(state_path("heads.json"), {}) or {}
    return h.get("adopted") or h.get("published") or meta().get("head")


def edges_since(seq0: int) -> list[str]:
    return [e for p in phases() if p["seq"] > seq0 for e in p.get("edges", [])]


def current_seq() -> int:
    return int(read_json(state_path("seq.json"), 0) or 0)


def cmd_resume(args: list[str]) -> int:
    message = None
    if "-m" in args:
        message = args[args.index("-m") + 1]
    step_mode = "--step" in args
    hold = read_json(state_path("hold.json"), {}) or {}
    with Lock():
        report({"type": "state", "state": "resuming", "detail": "step" if step_mode else "phases"})
        commit_pending(message)
        seq0 = current_seq()
        failed = hold.get("failed_step")
        target = [s for s in captured_steps() if s["action"] == failed]
        if step_mode and target:
            rc = rerun_step(target[-1], skip_configure=False)
        else:
            step_mode = False
            rc, _ = rerun_failed_phases(skip_configure=False)
        rebuilt = edges_since(seq0)
        result = "success" if rc == 0 else "failure"
        head = tree_head() if not read_json(state_path("fixes.json"), []) else "local"
        report({"type": "result", "head": head, "result": result, "mode": "step" if step_mode else "phases",
                "complete": step_mode and hold.get("complete_if_green") and rc == 0, "rebuilt": rebuilt})
        report({"type": "state", "state": "holding"})
    print("gf-live resume: %s; rebuilt %d edge(s)%s" % (result, len(rebuilt),
          "".join("\n  " + e for e in rebuilt[:50])))
    return rc


def cmd_adopt(args: list[str]) -> int:
    sha = args[0]
    hold = read_json(state_path("hold.json"), {}) or {}
    with Lock():
        report({"type": "state", "state": "adopting", "detail": sha})
        repo = own_checkout()
        failed = hold.get("failed_step")
        steps = captured_steps()
        try:
            if repo is None:
                raise RuntimeError("no checkout of %s in the workspace" % meta().get("repo"))
            commit_pending(None)
            heads = read_json(state_path("heads.json"), {}) or {}
            current = tree_head()
            if sha in (current, heads.get("published")):
                paths = []
            else:
                fetch_sha(repo, current)
                fetch_sha(repo, sha)
                paths = changed_paths(repo, current, sha)
                diff = subprocess.run(["git", "-C", repo, "diff", "--binary", current, sha],
                                      capture_output=True, check=True).stdout
                r = subprocess.run(["git", "-C", repo, "apply", "--3way", "--index"], input=diff,
                                   capture_output=True)
                if r.returncode != 0:
                    git(repo, "reset", "-q", "--hard", "HEAD", check=False)
                    raise RuntimeError("the change does not apply to the held tree: "
                                       + r.stderr.decode(errors="replace").strip()[:400])
                git(repo, "commit", "-q", "--allow-empty", "-m", "adopt %s" % sha)
            heads["adopted"] = sha
            write_json(state_path("heads.json"), heads)
        except (RuntimeError, subprocess.CalledProcessError) as e:
            log("adopt %s failed: %s" % (sha[:12], e))
            report({"type": "result", "head": sha, "result": "adopt-failed", "complete": False,
                    "mode": "adopt"})
            report({"type": "state", "state": "holding"})
            return 2
        plan = plan_for(paths, steps, failed)
        write_json(state_path("plan.json"), plan)
        log("adopt %s: %d path(s) changed; rerun %s; configure %s" % (
            sha[:12], len(paths), " ".join(s["action"] for s in plan["steps"]) or "failed phases",
            "reruns" if plan["configure"] else "skipped"))
        seq0 = current_seq()
        complete = False
        if plan["steps"]:
            rc = 0
            for s in plan["steps"]:
                rc = rerun_step(s, skip_configure=not plan["configure"])
                if rc:
                    break
            complete = bool(hold.get("complete_if_green")) and rc == 0
        else:
            rc, _ = rerun_failed_phases(skip_configure=not plan["configure"])
        rebuilt = edges_since(seq0)
        result = "success" if rc == 0 else "failure"
        report({"type": "result", "head": sha, "result": result, "complete": complete, "mode": "adopt",
                "adopted_head": sha, "rebuilt": rebuilt})
        report({"type": "state", "state": "holding"})
    print("gf-live adopt %s: %s (%s); rebuilt %d edge(s)" % (sha[:12], result,
          "the whole job" if complete else "not the whole job", len(rebuilt)))
    return rc


def small_class(repo: str, base: str, fixes: list[dict]) -> list[str]:
    problems = []
    if len(fixes) > SMALL_MAX_COMMITS:
        problems.append("%d fixes; the small class is at most %d" % (len(fixes), SMALL_MAX_COMMITS))
    for f in fixes:
        stat = git(repo, "diff-tree", "--no-commit-id", "-r", "--numstat", "--diff-filter=ACDMRT", "-M",
                   f["sha"]).splitlines()
        status = git(repo, "diff-tree", "--no-commit-id", "-r", "--name-status", "-M", f["sha"]).splitlines()
        if len(stat) != 1:
            problems.append("%s changes %d files" % (f["sha"][:12], len(stat)))
            continue
        added, removed, _path = stat[0].split("\t", 2)
        if added == "-":
            problems.append("%s is a binary change" % f["sha"][:12])
        elif int(added) + int(removed) > SMALL_MAX_LINES:
            problems.append("%s changes %d lines; the small class is at most %d" % (
                f["sha"][:12], int(added) + int(removed), SMALL_MAX_LINES))
        if status and not status[0].startswith("M"):
            problems.append("%s %s a file; the small class only edits one in place" % (
                f["sha"][:12], {"A": "adds", "D": "deletes"}.get(status[0][:1], "renames")))
    return problems


def cmd_publish(args: list[str]) -> int:
    """Put the in-place fixes on the PR head as one commit each; write a git bundle to stdout.

    The job's token ends with its runner, so the push is the caller's
    (gf-job publish streams the bundle; LIVE_JOBS.md names the class)."""
    push = "--push" in args
    with Lock():
        repo = own_checkout()
        if repo is None:
            log("no checkout of %s" % meta().get("repo"))
            return 2
        fixes = [f for f in read_json(state_path("fixes.json"), []) if f["checkout"] == repo]
        others = [f for f in read_json(state_path("fixes.json"), []) if f["checkout"] != repo]
        if others:
            log("fixes outside %s are not published: %s" % (meta().get("repo"), ", ".join(
                "%s (%s)" % (f["file"], os.path.basename(f["checkout"])) for f in others)))
        if not fixes:
            log("no fixes to publish")
            return 2
        m = meta()
        base = tree_head()
        problems = small_class(repo, base, fixes)
        if problems:
            log("refused: not the small class:\n  " + "\n  ".join(problems))
            return 3
        fetch_sha(repo, base)
        work = state_path("publish")
        subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", work], capture_output=True)
        git(repo, "worktree", "add", "-q", "--detach", work, base)
        try:
            for f in fixes:
                git(work, "cherry-pick", "-x", f["sha"])
            tip = git(work, "rev-parse", "HEAD")
            branch = m.get("head_ref")
            if push:
                git(work, "push", "origin", "HEAD:refs/heads/%s" % branch)
            bundle = state_path("publish.bundle")
            git(work, "bundle", "create", bundle, "%s..HEAD" % base)
        except RuntimeError as e:
            log("publish failed: %s" % e)
            return 2
        finally:
            subprocess.run(["git", "-C", repo, "worktree", "remove", "--force", work], capture_output=True)
        heads = read_json(state_path("heads.json"), {}) or {}
        heads["published"] = tip
        heads.pop("adopted", None)
        heads["published_fixes"] = heads.get("published_fixes", []) + fixes
        write_json(state_path("heads.json"), heads)
        write_json(state_path("fixes.json"), others)
        report({"type": "published", "head": tip, "branch": branch, "commits": [f["sha"] for f in fixes]})
    info = {"repo": m.get("repo"), "branch": branch, "base": base, "tip": tip, "commits": len(fixes),
            "pushed": push}
    sys.stderr.write("gf-live publish: " + json.dumps(info) + "\n")
    if not push and "--quiet" not in args:
        with open(bundle, "rb") as f:
            sys.stdout.buffer.write(f.read())
    return 0


# --------------------------------------------------------------------------
# The hold loop, the hand-off, the shell
# --------------------------------------------------------------------------

def hold_loop(after_runner: bool = True) -> int:
    """Keep the container after its runner: serve queued commands until release or the deadline."""
    hold = read_json(state_path("hold.json"))
    if not hold:
        return 0
    stop = {"now": False}

    def on_term(_s, _f):
        stop["now"] = True
    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)
    deadline = hold["deadline"]
    if after_runner:
        restore_runner_temp()
    report({"type": "state", "state": "holding", "detail": "runner exited" if after_runner else "in the step"})
    print("gf-live: holding %s until %s" % (job_id(), time.strftime("%H:%M:%S", time.localtime(deadline))),
          flush=True)
    reason = "hold timeout"
    while not stop["now"]:
        if time.time() >= deadline:
            break
        got = api("GET", "/%s/poll?wait=20" % job_id(), timeout=30)
        if got is None:
            time.sleep(5)
            continue
        if got.get("deadline"):
            deadline = got["deadline"]
        for c in got.get("commands") or []:
            if c["cmd"] == "release":
                reason = c.get("reason") or "released"
                stop["now"] = True
                break
            try:
                if c["cmd"] == "adopt":
                    cmd_adopt([c["sha"]])
                elif c["cmd"] == "resume":
                    cmd_resume(["--step"] if c.get("step") else [])
            except Exception as e:  # a failed command never ends the hold
                log("%s failed: %r" % (c["cmd"], e))
                report({"type": "state", "state": "holding", "detail": "%s failed" % c["cmd"]})
        if got.get("state") in ("released", "ended"):
            reason = "released"
            break
    if stop["now"] and reason == "hold timeout":
        reason = "container stopped"
    report({"type": "ended", "reason": reason})
    try:
        os.replace(state_path("hold.json"), state_path("hold.done.json"))
    except OSError:
        pass
    print("gf-live: hold over (%s)" % reason, flush=True)
    return 0


def github_output(**kv) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            for k, v in kv.items():
                f.write("%s=%s\n" % (k, v))


def cmd_begin(args: list[str]) -> int:
    """The routing's first step: does a live job answer for this head? (LIVE_JOBS.md 4)"""
    if not live():
        github_output(adopted="false")
        return 0
    m = meta()
    report({"type": "start", "meta": m})
    minutes = float(os.environ.get("GF_LIVE_HANDOFF_MINUTES", "30"))
    end = time.time() + minutes * 60
    said = False
    while time.time() < end:
        got = api("POST", "/handoff", {"job_id": job_id(), "meta": m, "head": m.get("head")}) or {}
        action = got.get("action")
        if action == "wait":
            if not said:
                print("gf-live: live job %s is adopting %s; waiting for its result" % (got.get("live"),
                      (m.get("head") or "")[:12]), flush=True)
                said = True
            time.sleep(5)
            continue
        if action == "report":
            if got.get("result") == "success":
                print("gf-live: live job %s built %s green; this job reports its result and builds nothing"
                      % (got.get("live"), (m.get("head") or "")[:12]))
                for e in got.get("rebuilt") or []:
                    print("  rebuilt: " + e)
                github_output(adopted="true", live=got.get("live"))
                return 0
            print("gf-live: live job %s failed on %s:" % (got.get("live"), (m.get("head") or "")[:12]))
            for e in got.get("errors") or []:
                where = ":".join(str(e[k]) for k in ("file", "line") if e.get(k))
                print("  %s%s%s" % (where, ": " if where else "", e.get("message")))
            github_output(adopted="true", live=got.get("live"))
            return 1
        print("gf-live: %s; building" % (got.get("reason") or "no answer from the registry"))
        github_output(adopted="false")
        return 0
    print("gf-live: no result from the live job within %g minutes; building" % minutes)
    github_output(adopted="false")
    return 0


def cmd_shell(args: list[str]) -> int:
    """A shell in the failed step's environment and directory (gf-job shell)."""
    hold = read_json(state_path("hold.json"), {}) or {}
    steps = [s for s in captured_steps() if s["action"] == hold.get("failed_step")] or captured_steps()[-1:]
    env, cwd = dict(os.environ), os.environ.get("HOME", "/")
    if steps:
        env.update(steps[-1]["env"])
        cwd = steps[-1]["cwd"]
    env.pop("BASH_ENV", None)
    env["GF_LIVE_RERUN"] = "1"
    for k in ("GF_JOB_ID", "GF_JOB_TOKEN", "GF_JOBS_URL"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    if args and args[0] == "--":
        args = args[1:]
    script = args[0] if len(args) == 1 else " ".join(shlex.quote(a) for a in args)
    argv = ["bash", "-c", script] if args else ["bash", "-i"]
    os.chdir(cwd if os.path.isdir(cwd) else "/")
    os.execvpe(argv[0], argv, env)
    return 0


def cmd_status(args: list[str]) -> int:
    out = {"job": job_id(), "meta": meta(), "hold": read_json(state_path("hold.json")),
           "heads": read_json(state_path("heads.json")), "fixes": read_json(state_path("fixes.json")),
           "steps": [{"action": s["action"], "cwd": s["cwd"]} for s in captured_steps()],
           "phases": [{k: p.get(k) for k in ("seq", "kind", "name", "step", "rc")} for p in phases()]}
    print(json.dumps(out, indent=1, default=str))
    return 0


# --------------------------------------------------------------------------
# gf-report
# --------------------------------------------------------------------------

def cmd_report(args: list[str]) -> int:
    if not args:
        print("usage: gf-report start|end|phase-begin NAME|phase-end NAME [--rc N]|error ...|log", file=sys.stderr)
        return 2
    if not live():
        return 0
    op, rest = args[0], args[1:]

    def opt(name, default=None):
        return rest[rest.index(name) + 1] if name in rest and rest.index(name) + 1 < len(rest) else default
    if op == "start":
        report({"type": "start", "meta": meta()})
    elif op == "end":
        # The runner's job-completed hook: a held job keeps its container.
        if read_json(state_path("hold.json")):
            report({"type": "log", "lines": ["runner: job completed; the container holds"]})
        else:
            report({"type": "ended", "reason": "job completed"})
    elif op == "phase-begin":
        name = rest[0]
        seq = next_seq()
        write_json(state_path("manual", name + ".json"), {"seq": seq, "errors": [], "kind": opt("--kind", "step")})
        report({"type": "phase-begin", "seq": seq, "name": name, "kind": opt("--kind", "step"),
                "step": os.environ.get("GITHUB_ACTION"), "cwd": os.getcwd()})
    elif op == "error":
        name = opt("--phase") or "step"
        path = state_path("manual", name + ".json")
        rec = read_json(path) or {"seq": next_seq(), "errors": [], "kind": "step"}
        e = {"kind": opt("--kind", "error"), "message": opt("--message", "")}
        if opt("--file"):
            e["file"] = opt("--file")
        if opt("--line"):
            e["line"] = int(opt("--line"))
        rec["errors"].append(e)
        write_json(path, rec)
    elif op == "phase-end":
        name = rest[0]
        rc = int(opt("--rc", "0"))
        rec = read_json(state_path("manual", name + ".json")) or {"seq": next_seq(), "errors": [], "kind": "step"}
        report({"type": "phase-end", "seq": rec["seq"], "name": name, "kind": rec["kind"],
                "step": os.environ.get("GITHUB_ACTION"), "rc": rc, "errors": rec["errors"]})
    elif op == "log":
        report({"type": "log", "lines": [l.rstrip("\n") for l in sys.stdin][-TAIL_LINES:]})
    else:
        print("gf-report: unknown %s" % op, file=sys.stderr)
        return 2
    return 0


COMMANDS = {"begin": cmd_begin, "hold": cmd_hold, "wait": lambda a: hold_loop(), "resume": cmd_resume,
            "adopt": cmd_adopt, "publish": cmd_publish, "shell": cmd_shell, "status": cmd_status,
            "report": cmd_report}


def main(argv: list[str]) -> int:
    name = os.path.basename(argv[0])
    if name in ("ninja", "cmake", "ctest"):
        return shim(name, argv[1:])
    if name == "gf-report":
        return cmd_report(argv[1:])
    if name == "gf-hold":
        return cmd_hold(argv[1:])
    if len(argv) < 2 or argv[1] not in COMMANDS:
        print("usage: gf-live %s" % "|".join(COMMANDS), file=sys.stderr)
        return 2
    return COMMANDS[argv[1]](argv[2:])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
