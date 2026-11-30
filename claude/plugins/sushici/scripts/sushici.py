#!/usr/bin/env python3
"""SushiCI: a Haiku supervisor that watches GitHub CI for one or more pull requests.

It works like SushiBuild: one handoff in, one result block out. The supervisor runs as its own
session (not a subagent), sets its own per-job timeouts from recent job durations, checks on an
interval it chooses, classifies a failed job's log, sends one-file fixes to SushiBuild's
sushi-fixer, runs the project gate, commits and pushes, and keeps watching until green or until
it escalates. This script does the bookkeeping and every GitHub, git and gate call.

Subcommands (run from the batch directory, or pass --project DIR anywhere)
  prepare --pr OWNER/REPO#N --clone PATH [--push REF]... [--sibling NAME=CLONE[@REF]]... [--config FILE]
          [--takeover]
                        The caller's step: make the batch directory, a worktree for the PR at
                        <batch>/pr<N>/<repo> on the PR head, take the PR lock, print how to start
                        the supervisor session.
  start                 Print how to start the supervisor session for this batch.
  playbook              Print the supervisor's playbook (agents/sushi-ci.md) with paths filled in.
  begin                 The supervisor's first call: starts the wall clock.
  durations [--pr P] [--refresh]
                        Typical duration of each job from recent runs, and the timeout set for it.
  status [--pr P] [--json]
                        One line per PR (jobs judged one by one, runs filtered by head SHA).
  wait [--pr P] [--max S] [--until-change] [--every S]
                        Sleep up to S seconds (at most 570), check, print one line. With
                        --until-change it checks every --every seconds (default 120) and returns
                        as soon as a job finishes or the PR leaves the running state.
  triage --pr P         Fetch and classify the logs of the failed jobs at the PR head; write the
                        fix plan; print next: fix | escalate.
  classify LOG [--tree DIR]
                        Classify one log file (JSON).
  log --pr P --job ID   Fetch one job's log, ANSI and timestamps stripped; print its path.
  regen --pr P          Run the plan's regenerate commands in the PR tree.
  fixlock --pr P --file F
                        Lock F for SushiBuild's sushi-fixer (through sushibuild.py lock) and print
                        the fixer prompt. Only files in the current plan.
  fixunlock --pr P --file F --status applied|not-one-file|unclear
                        Unlock, record the diff, print next: fix | gate | escalate.
  gate --pr P           Run the project gate on the PR tree.
  push --pr P           Commit the gated change and push it to the PR's push targets.
  escalate --pr P --reason R
                        Set the PR aside as escalated, with the job and key log lines.
  summary [--outcome failed --reason R]
                        Render the SUSHICI RESULT block, release the PR locks, end the batch.
  result [FILE|-]       Check a result block (default: the last summary's) and print its fields.
  hook                  PreToolUse hook: keeps the supervisor to its rules (see README).

Config: ~/.sushi/sushici.json overlaid by <batch>/.sushi/sushici.json ($SUSHICI_CONFIG replaces
both); a "repos": {"owner/repo": {...}} section overrides keys per repository.
State: <batch>/.sushi/state/sushici/. PR locks: ~/.sushi/state/sushici/locks/.
Python 3.9+, standard library only. GitHub calls go through `gh api`.
"""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

PLUGIN_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STATE_PARTS = (".sushi", "state", "sushici")
SUSHIBUILD_LOCK_PARTS = (".sushi", "state", "sushibuild", "fixlock.json")
MAX_WAIT_S = 570
RESULT_BEGIN = "=== SUSHICI RESULT ==="
RESULT_END = "=== END SUSHICI ==="

DEFAULT_CONFIG = {
    "gate_command": None,           # shell command run in the PR tree; placeholders below
    "gate_ok_regex": None,          # also required in the gate output when set
    "gate_timeout_s": 540,
    "regen_allow": r"^python3? (?:-[BI] )*tools/[\w./-]+\.py(?: [\w./=:-]+)*$",
    "regen_map": [],                # [{"match": "substring of the CI's command", "commands": [...]}]
    "regen_timeout_s": 300,
    "protected_paths": [".github/*", "*/tests/*", "tests/*", "*/test/*", "test/*", "*baseline*",
                        "*threshold*", "*.lock"],
    "max_fixes": 3,                 # per PR
    "max_wall_hours": 4,            # per batch
    "history_runs": 8,
    "durations_ttl_hours": 6,
    "timeout_factor": 1.5,
    "timeout_slack_minutes": 10,
    "default_job_timeout_minutes": 60,
    "queue_timeout_minutes": 30,
    "no_runs_timeout_minutes": 10,
    "flag_minutes": [30, 50],
    "remote": "origin",
    "commit_trailer": None,
    "siblings": [],                 # [{"name": "template_harness", "clone": "~/...", "ref": "origin/main"}]
    "sushibuild_script": None,      # default: template_harness's sushibuild beside this plugin
    "fixer_model": None,
    "fixer_agent_types": ["sushi-fixer"],
    "supervisor_agent_types": ["sushi-ci"],
    "lock_dir": "~/.sushi/state/sushici/locks",
}

OK_CONCLUSIONS = {"success", "skipped", "neutral"}
FAILED_CONCLUSIONS = {"failure", "cancelled", "timed_out", "action_required", "startup_failure", "stale"}


# ---------------------------------------------------------------- small helpers

class SushiError(Exception):
    pass


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    temporary = path + ".tmp"
    with open(temporary, "w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1, sort_keys=True)
        handle.write("\n")
    os.replace(temporary, path)


def emit(data):
    sys.stdout.write(json.dumps(data, indent=1, sort_keys=True) + "\n")


def minutes(seconds):
    if seconds is None:
        return "?"
    return "%dm" % int(round(seconds / 60.0))


def format_duration(seconds):
    seconds = int(seconds or 0)
    hours, rest = divmod(seconds, 3600)
    return ("%dh%02dm" % (hours, rest // 60)) if hours else ("%dm%02ds" % divmod(rest, 60))


def parse_time(text):
    if not text:
        return None
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()


def take_project_option(arguments):
    import importlib.util
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sushitree.py")
    spec = importlib.util.spec_from_file_location("sushici_sushitree", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.take_project_option(arguments)


# ---------------------------------------------------------------- project, config, state

PROJECT_OVERRIDE = None


def find_batch_root(start):
    """The nearest ancestor holding .sushi/ (a batch directory), else None."""
    directory = os.path.abspath(start)
    while True:
        if os.path.isdir(os.path.join(directory, ".sushi")):
            return directory
        parent = os.path.dirname(directory)
        if parent == directory:
            return None
        directory = parent


def batch_root(create=False):
    if PROJECT_OVERRIDE:
        root = os.path.abspath(os.path.expanduser(PROJECT_OVERRIDE))
    else:
        root = find_batch_root(os.getcwd()) or (os.getcwd() if create else None)
    if root is None:
        raise SushiError("no batch directory here (no .sushi/ above %s); run `prepare` first or pass --project"
                         % os.getcwd())
    if create:
        os.makedirs(os.path.join(root, *STATE_PARTS), exist_ok=True)
    return root


def state_dir(root):
    return os.path.join(root, *STATE_PARTS)


def load_config(root, repo=None):
    config = dict(DEFAULT_CONFIG)
    override = os.environ.get("SUSHICI_CONFIG")
    paths = [override] if override else [os.path.expanduser("~/.sushi/sushici.json"),
                                         os.path.join(root, ".sushi", "sushici.json") if root else None]
    repos = {}
    for path in paths:
        data = read_json(path) if path else None
        if isinstance(data, dict):
            repos.update(data.get("repos") or {})
            config.update({key: value for key, value in data.items() if key != "repos"})
    if repo and isinstance(repos.get(repo), dict):
        config.update(repos[repo])
    return config


def batch_path(root):
    return os.path.join(state_dir(root), "batch.json")


def load_batch(root):
    return read_json(batch_path(root), {}) or {}


def save_batch(root, batch):
    write_json(batch_path(root), batch)


def append_log(root, message):
    try:
        directory = os.path.join(root, ".sushi", "logs")
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "sushici.log"), "a", encoding="utf-8") as handle:
            handle.write("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), message))
    except OSError:
        pass


def parse_pr_spec(spec):
    match = re.match(r"^(?P<repo>[\w.-]+/[\w.-]+)#(?P<number>\d+)$", spec.strip())
    if not match:
        raise SushiError("a PR is OWNER/REPO#N, not %r" % spec)
    return match.group("repo"), int(match.group("number"))


def pr_key(repo, number):
    return "%s-%d" % (repo.split("/")[1], number)


def resolve_pr(batch, spec):
    """A registered PR from 'owner/repo#N', 'repo#N', 'repo-N' or 'N'."""
    prs = batch.get("prs") or {}
    if spec is None:
        watching = [key for key, pr in prs.items() if pr.get("state") == "watching"]
        if len(prs) == 1:
            return list(prs)[0]
        if len(watching) == 1:
            return watching[0]
        raise SushiError("several PRs in this batch; pass --pr (one of %s)" % ", ".join(sorted(prs)))
    text = spec.strip()
    if text in prs:
        return text
    found = []
    for key, pr in prs.items():
        names = {"%s#%d" % (pr["repo"], pr["number"]), "%s#%d" % (pr["repo"].split("/")[1], pr["number"]),
                 str(pr["number"])}
        if text in names:
            found.append(key)
    if len(found) == 1:
        return found[0]
    raise SushiError("no single PR matches %r in this batch (%s)" % (spec, ", ".join(sorted(prs)) or "none"))


def pr_dir(root, key):
    return os.path.join(state_dir(root), "pr-" + key)


# ---------------------------------------------------------------- GitHub

class GitHub:
    """`gh api` calls. Keeps the offset between GitHub's clock and this machine's (the laptop's clock
    may be off by an hour), so elapsed times use GitHub's clock."""

    def __init__(self):
        self.clock_offset = 0.0

    @staticmethod
    def refuse_under_test():
        # The tests set SUSHICI_NO_NETWORK=1, so a call that bypasses their fake fails loudly.
        if os.environ.get("SUSHICI_NO_NETWORK"):
            raise SushiError("network gh disabled (SUSHICI_NO_NETWORK is set)")

    def now(self):
        return time.time() + self.clock_offset

    def api(self, path):
        self.refuse_under_test()
        process = subprocess.run(["gh", "api", "--include", path], capture_output=True, text=True, timeout=120)
        if process.returncode != 0:
            raise SushiError("gh api %s failed: %s" % (path, (process.stderr or process.stdout).strip()[-300:]))
        head, _, body = process.stdout.replace("\r\n", "\n").partition("\n\n")
        for line in head.splitlines():
            if line.lower().startswith("date:"):
                try:
                    self.clock_offset = parsedate_to_datetime(line.split(":", 1)[1].strip()).timestamp() - time.time()
                except (TypeError, ValueError):
                    pass
        return json.loads(body) if body.strip() else None

    def job_log(self, repo, job_id):
        self.refuse_under_test()
        process = subprocess.run(["gh", "api", "--allow-escape-sequences",
                                  "repos/%s/actions/jobs/%s/logs" % (repo, job_id)],
                                 capture_output=True, timeout=300)
        if process.returncode != 0:
            raise SushiError("could not fetch the log of job %s: %s" % (
                job_id, process.stderr.decode("utf-8", "replace").strip()[-300:]))
        return process.stdout.decode("utf-8", "replace")


GH = GitHub()


def fetch_pr(repo, number):
    data = GH.api("repos/%s/pulls/%d" % (repo, number))
    return {"state": data.get("state"), "merged": bool(data.get("merged")),
            "head_sha": data["head"]["sha"], "head_ref": data["head"]["ref"],
            "head_repo": ((data["head"].get("repo") or {}).get("full_name")),
            "base_ref": data["base"]["ref"]}


def fetch_runs(repo, sha):
    data = GH.api("repos/%s/actions/runs?head_sha=%s&per_page=100" % (repo, sha)) or {}
    return [run for run in data.get("workflow_runs") or [] if run.get("head_sha") == sha]


def fetch_jobs(repo, run_id):
    jobs = []
    page = 1
    while True:
        data = GH.api("repos/%s/actions/runs/%s/jobs?per_page=100&page=%d" % (repo, run_id, page)) or {}
        batch = data.get("jobs") or []
        jobs.extend(batch)
        if len(jobs) >= int(data.get("total_count") or 0) or not batch or page >= 5:
            return jobs
        page += 1


# ---------------------------------------------------------------- durations

def duration_stats(samples):
    samples = sorted(samples)
    if not samples:
        return None
    middle = len(samples) // 2
    median = samples[middle] if len(samples) % 2 else (samples[middle - 1] + samples[middle]) / 2.0
    return {"n": len(samples), "median_s": int(median), "max_s": int(samples[-1])}


def job_seconds(job):
    started, completed = parse_time(job.get("started_at")), parse_time(job.get("completed_at"))
    if started is None or completed is None:
        return None
    return max(0, completed - started)


def history_from_jobs(job_lists):
    """{job name: stats} from lists of completed jobs; only successful jobs count."""
    samples = {}
    for jobs in job_lists:
        for job in jobs:
            if job.get("conclusion") != "success":
                continue
            seconds = job_seconds(job)
            if seconds is not None:
                samples.setdefault(job["name"], []).append(seconds)
    return {name: duration_stats(values) for name, values in samples.items()}


def job_timeout_s(stats, config):
    if not stats:
        return int(config["default_job_timeout_minutes"] * 60)
    longest = stats["max_s"]
    return int(max(config["timeout_factor"] * longest, longest + config["timeout_slack_minutes"] * 60))


def durations_path(root, repo):
    return os.path.join(state_dir(root), "durations-%s.json" % repo.replace("/", "_"))


def load_durations(root, repo, workflow_ids, config, refresh=False):
    path = durations_path(root, repo)
    cached = read_json(path) or {}
    fresh = (time.time() - cached.get("fetched_local", 0)) < config["durations_ttl_hours"] * 3600
    known = set(str(item) for item in cached.get("workflows") or [])
    wanted = set(str(item) for item in workflow_ids)
    if cached and fresh and not refresh and wanted <= known:
        return cached.get("jobs") or {}
    job_lists = []
    for workflow_id in sorted(wanted | known):
        data = GH.api("repos/%s/actions/workflows/%s/runs?status=completed&per_page=%d"
                      % (repo, workflow_id, int(config["history_runs"]))) or {}
        for run in data.get("workflow_runs") or []:
            job_lists.append(fetch_jobs(repo, run["id"]))
    jobs = history_from_jobs(job_lists)
    write_json(path, {"fetched_local": time.time(), "workflows": sorted(wanted | known), "jobs": jobs})
    return jobs


# ---------------------------------------------------------------- judging jobs

def latest_runs(runs):
    """One run per workflow: the newest (a re-push of the same SHA or a second event makes several)."""
    best = {}
    for run in runs:
        key = run.get("workflow_id") or run.get("name")
        current = best.get(key)
        if current is None or (run.get("id") or 0) > (current.get("id") or 0):
            best[key] = run
    return sorted(best.values(), key=lambda run: run.get("id") or 0)


def judge(pr, runs, jobs_by_run, durations, now, config, pr_state):
    """Judge the PR's head job by job. Pure: everything it needs is passed in.

    Returns {state, sha, counts, jobs, failed, overdue, next_check_s, line_detail}. state is one of
    closed, head-moved, no-runs, running, failed, overdue, green."""
    sha = pr["head_sha"]
    result = {"sha": sha, "jobs": [], "failed": [], "overdue": [], "next_check_s": 300,
              "counts": {"ok": 0, "running": 0, "queued": 0, "failed": 0}}
    if pr.get("state") != "open":
        result["state"] = "closed"
        result["detail"] = "the PR is %s" % ("merged" if pr.get("merged") else pr.get("state"))
        return result
    expected = pr_state.get("expected_sha")
    if expected and sha != expected:
        result["state"] = "head-moved"
        result["detail"] = "PR head is %s, expected %s: someone else pushed" % (sha[:7], expected[:7])
        return result
    runs = latest_runs(runs)
    first_seen = pr_state.get("sha_seen_at", {}).get(sha) or now
    result["workflow_ids"] = sorted(set(str(run.get("workflow_id") or run.get("name")) for run in runs))
    if not runs:
        waited = now - first_seen
        if waited > config["no_runs_timeout_minutes"] * 60:
            result["state"] = "overdue"
            result["detail"] = "no CI runs for %s after %s" % (sha[:7], format_duration(waited))
        else:
            result["state"] = "no-runs"
            result["next_check_s"] = 60
        return result
    candidates = []
    pending_runs = 0
    for run in runs:
        jobs = jobs_by_run.get(str(run["id"])) or []
        if run.get("status") != "completed":
            pending_runs += 1
        if run.get("status") == "completed" and run.get("conclusion") in FAILED_CONCLUSIONS and not any(
                job.get("conclusion") in FAILED_CONCLUSIONS for job in jobs):
            # A run that failed with no failed job (an invalid workflow file, a startup failure).
            entry = {"name": run.get("name"), "workflow": run.get("name"), "id": None, "run_id": run["id"],
                     "status": "completed", "conclusion": run.get("conclusion"), "elapsed_s": 0}
            result["failed"].append(entry)
            result["jobs"].append(entry)
            result["counts"]["failed"] += 1
        for job in jobs:
            stats = durations.get(job["name"])
            entry = {"name": job["name"], "workflow": run.get("name"), "id": job["id"], "run_id": run["id"],
                     "status": job.get("status"), "conclusion": job.get("conclusion"),
                     "expected_s": stats["median_s"] if stats else None, "timeout_s": job_timeout_s(stats, config)}
            started = parse_time(job.get("started_at"))
            created = parse_time(job.get("created_at")) or started
            if job.get("status") == "completed":
                entry["elapsed_s"] = job_seconds(job) or 0
                if job.get("conclusion") in OK_CONCLUSIONS:
                    result["counts"]["ok"] += 1
                else:
                    result["counts"]["failed"] += 1
                    result["failed"].append(entry)
            elif job.get("status") == "in_progress" and started:
                elapsed = max(0, now - started)
                entry["elapsed_s"] = elapsed
                result["counts"]["running"] += 1
                if elapsed > entry["timeout_s"]:
                    result["overdue"].append(entry)
                elif entry["expected_s"] and entry["expected_s"] > elapsed:
                    candidates.append(entry["expected_s"] - elapsed)
                else:
                    candidates.append(min(300, entry["timeout_s"] - elapsed))
            else:  # queued, waiting, pending, requested
                waited = max(0, now - (created or now))
                entry["elapsed_s"] = waited
                result["counts"]["queued"] += 1
                if waited > config["queue_timeout_minutes"] * 60:
                    entry["queued"] = True
                    result["overdue"].append(entry)
                candidates.append(120)
            result["jobs"].append(entry)
    if result["failed"]:
        result["state"] = "failed"
    elif result["overdue"]:
        result["state"] = "overdue"
    elif pending_runs or result["counts"]["running"] or result["counts"]["queued"]:
        result["state"] = "running"
    else:
        previous = set(pr_state.get("previous_workflows") or [])
        if previous - set(result["workflow_ids"]) and now - first_seen < config["no_runs_timeout_minutes"] * 60:
            result["state"] = "running"  # workflows the last head ran have not started yet
            candidates.append(60)
        else:
            result["state"] = "green"
    if candidates:
        result["next_check_s"] = int(min(MAX_WAIT_S - 30, max(60, min(candidates))))
    return result


def status_line(key, pr_state, judged):
    name = "%s#%d" % (pr_state["repo"].split("/")[1], pr_state["number"])
    sha = (judged.get("sha") or "")[:7]
    state = judged["state"]
    counts = judged.get("counts") or {}
    if state == "green":
        return "%s %s GREEN (%d jobs)" % (name, sha, counts.get("ok", 0))
    if state == "failed":
        job = judged["failed"][0]
        more = len(judged["failed"]) - 1
        return "%s %s FAILED: %s (job %s, %s)%s; next: triage --pr %s" % (
            name, sha, job["name"], job.get("id"), job.get("conclusion"),
            (" and %d more" % more) if more > 0 else "", key)
    if state == "overdue":
        if judged.get("overdue"):
            job = judged["overdue"][0]
            what = "queued" if job.get("queued") else "running"
            return "%s %s OVERDUE: %s %s %s, timeout %s; escalate" % (
                name, sha, job["name"], what, minutes(job.get("elapsed_s")), minutes(job.get("timeout_s")))
        return "%s %s OVERDUE: %s; escalate" % (name, sha, judged.get("detail"))
    if state in ("head-moved", "closed"):
        return "%s %s %s: %s; escalate" % (name, sha, state.upper(), judged.get("detail"))
    if state == "no-runs":
        return "%s %s waiting for runs to start; next %ds" % (name, sha, judged["next_check_s"])
    running = [job for job in judged["jobs"] if job.get("status") == "in_progress"]
    longest = ""
    if running:
        job = max(running, key=lambda item: item.get("elapsed_s") or 0)
        longest = "; longest %s %s of ~%s (timeout %s)" % (job["name"], minutes(job.get("elapsed_s")),
                                                          minutes(job.get("expected_s")), minutes(job.get("timeout_s")))
    return "%s %s running: %d ok, %d running, %d queued%s; next %ds" % (
        name, sha, counts.get("ok", 0), counts.get("running", 0), counts.get("queued", 0), longest,
        judged["next_check_s"])


def check_pr(root, key, config=None):
    """Fetch and judge one PR; update its state file (first-seen times, green job times)."""
    batch = load_batch(root)
    pr_state = batch["prs"][key]
    config = config or load_config(root, pr_state["repo"])
    pr = fetch_pr(pr_state["repo"], pr_state["number"])
    now = GH.now()
    seen = pr_state.setdefault("sha_seen_at", {})
    runs = latest_runs(fetch_runs(pr_state["repo"], pr["head_sha"]))
    if pr["head_sha"] not in seen:
        seen[pr["head_sha"]] = now
    jobs_by_run = {str(run["id"]): fetch_jobs(pr_state["repo"], run["id"]) for run in runs}
    durations = load_durations(root, pr_state["repo"], [run.get("workflow_id") for run in runs if run.get("workflow_id")],
                               config)
    judged = judge(pr, runs, jobs_by_run, durations, now, config, pr_state)
    pr_state["last_state"] = judged["state"]
    pr_state["last_check"] = now
    if judged["state"] == "green" and pr_state.get("state") == "watching":
        pr_state["state"] = "green"
        pr_state["job_times"] = [{"name": job["name"], "seconds": int(job.get("elapsed_s") or 0)}
                                 for job in judged["jobs"] if job.get("conclusion") != "skipped"]
        pr_state["green_sha"] = judged["sha"]
    batch["prs"][key] = pr_state
    save_batch(root, batch)
    write_json(os.path.join(pr_dir(root, key), "status.json"), judged)
    return judged


def wall_cap_line(root, batch, config):
    started = batch.get("started")
    if started and time.time() - started > config["max_wall_hours"] * 3600:
        return "WALL CAP: %s since begin (max %sh); escalate every PR still watching" % (
            format_duration(time.time() - started), config["max_wall_hours"])
    return None


# ---------------------------------------------------------------- logs and the classifier

RE_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
RE_TIMESTAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z ?", re.M)
RE_KEY_LINE = re.compile(r"error:|##\[error\]|FAILED|FAIL:|ERROR:|\*\*\*Failed|\*\*\*Timeout|tests failed|fatal|"
                         r"is stale|AssertionError|\[cert-|finding|[1-9]\d* new\b|^SMELL |\d+ raised", re.I | re.M)


def clean_log(text):
    text = RE_ANSI.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    return RE_TIMESTAMP.sub("", text.lstrip("\ufeff"))


def key_lines(text, limit=24):
    lines = text.splitlines()
    picked = []
    for index, line in enumerate(lines):
        if RE_KEY_LINE.search(line) and "Post job cleanup" not in line:
            picked.append(line.rstrip()[:240])
    if not any("##[error]" in line for line in picked):
        return picked[:limit]
    # The lines just before the first ##[error] usually say what failed.
    first = next(index for index, line in enumerate(lines) if "##[error]" in line)
    context = [line.rstrip()[:240] for line in lines[max(0, first - 8):first + 1]]
    merged = [line for line in picked if line not in context][: max(0, limit - len(context))]
    return merged + context


KNOWN_CLASSES = []


def known_class(name, fixable, summary):
    """Register a log class. The decorated function takes (text, context) and returns None when the
    class does not match, else a dict with at least `problems` (a list; non-empty means the matched
    failure is not fixable after all) and, for fixable classes, `steps` and `message`. Classes are
    tried in registration order; fixable ones first, then the named unfixable ones."""
    def register(function):
        KNOWN_CLASSES.append({"name": name, "fixable": fixable, "summary": summary, "detect": function})
        return function
    return register


RE_STALE = re.compile(r"is stale; run (?:`(?P<quoted>[^`]+)`|(?P<bare>python3? [^;\"'\n]+?))\s*(?:$|[;\"'])", re.M)


@known_class("stale-generated", True, "a committed generated file is out of date; regenerate it")
def detect_stale(text, context):
    commands = []
    for match in RE_STALE.finditer(text):
        command = (match.group("quoted") or match.group("bare") or "").strip()
        if command and "{" not in command and command not in commands:
            commands.append(command)
    if not commands:
        return None
    config = context.get("config") or DEFAULT_CONFIG
    resolved, problems = [], []
    for command in commands:
        for entry in config.get("regen_map") or []:
            if entry.get("match") and entry["match"] in command:
                chosen = list(entry.get("commands") or [])
                break
        else:
            chosen = [command]
        for item in chosen:
            if not re.match(config["regen_allow"], item):
                problems.append("regenerate command %r is not allowed by regen_allow" % item)
            elif item not in resolved:
                resolved.append(item)
    return {"problems": problems, "steps": [{"kind": "regen", "commands": resolved}],
            "message": "Regenerated a stale generated file (CI: run %s)" % "; ".join(commands),
            "detail": {"ci_commands": commands}}


RE_ERR33 = re.compile(r"^(?P<file>[^\s:][^:\n]*?):(?P<line>\d+):(?P<col>\d+): (?:warning|error): [^\n]*\[[^\]\n]*cert-err33-c[^\]\n]*\]",
                      re.M)
RE_STDERR_PRINT = re.compile(r"^(?P<indent>\s*)(?P<call>(?:std::)?f(?:printf|puts|putc|write)\s*\(.*\bstderr\b.*\))\s*;\s*(?://.*)?$")
ERR33_COMMENT = "// Nowhere to report a failed write to standard error."


def local_path(printed, tree):
    """The file in tree that a CI path names: the longest suffix of the printed path that exists."""
    parts = [part for part in re.split(r"[\\/]+", printed.strip()) if part not in ("", ".")]
    for start in range(len(parts)):
        candidate = os.path.join(tree, *parts[start:])
        if os.path.isfile(candidate):
            return os.path.normpath(candidate)
    return None


@known_class("cert-err33-c", True, "cert-err33-c on a print to standard error; discard the result explicitly")
def detect_err33(text, context):
    sites = []
    for match in RE_ERR33.finditer(text):
        site = (match.group("file"), int(match.group("line")))
        if site not in sites:
            sites.append(site)
    if not sites:
        return None
    tree = context.get("tree")
    problems, by_file = [], {}
    for printed, number in sites:
        path = local_path(printed, tree) if tree else None
        if not path:
            problems.append("%s:%d: file not found in the PR tree" % (printed, number))
            continue
        with open(path, encoding="utf-8", errors="replace") as handle:
            lines = handle.read().split("\n")
        source = lines[number - 1] if 0 < number <= len(lines) else ""
        if "static_cast<void>" in source:
            continue  # already fixed in this tree
        match = RE_STDERR_PRINT.match(source)
        if not match:
            problems.append("%s:%d is not a plain print to stderr: %s" % (printed, number, source.strip()[:120]))
            continue
        by_file.setdefault(path, []).append((number, match.group("call"), printed))
    steps = []
    for path, items in by_file.items():
        fixes = ["line %d: replace `%s;` with `static_cast<void>(%s);` and insert the line `%s` directly above it, "
                 "at the same indentation" % (number, call, call, ERR33_COMMENT) for number, call, _ in items]
        errors = ["%s:%d: [cert-err33-c] the value returned by this function should not be disregarded" % (printed, number)
                  for number, _, printed in items]
        steps.append({"kind": "fixer", "file": path, "errors": errors, "fix": "; ".join(fixes)})
    if not steps and not problems:
        problems.append("every cert-err33-c site is already fixed in the tree: the CI log is older than the tree")
    return {"problems": problems, "steps": steps,
            "message": "ERR33: discard stderr print results the cert gate flagged"}


@known_class("timeout", False, "the job hit its time limit")
def detect_timeout(text, context):
    if re.search(r"has exceeded the maximum execution time|\*\*\*Timeout|timed out after", text):
        return {"problems": ["the job timed out; SushiCI never raises limits or reruns"]}
    return None


@known_class("runner-lost", False, "the runner went away (infrastructure)")
def detect_runner_lost(text, context):
    if re.search(r"runner has received a shutdown signal|lost communication with the server|"
                 r"The hosted runner encountered an error", text):
        return {"problems": ["the runner was lost; this needs a rerun, which SushiCI never does"]}
    return None


@known_class("compile-error", False, "a compiler or linker error")
def detect_compile_error(text, context):
    if re.search(r"^\S+?:\d+:\d+: (?:fatal )?error: |^FAILED: |undefined reference to|Undefined symbols for|"
                 r"error LNK\d+|\): error C\d+", text, re.M):
        return {"problems": ["a build error; route it through SushiBuild on the build host, not through CI"]}
    return None


@known_class("test-failure", False, "a test failed")
def detect_test_failure(text, context):
    if re.search(r"^(?:FAIL|ERROR): test|^FAILED \(|tests? failed|\*\*\*Failed|AssertionError", text, re.M):
        return {"problems": ["a test failed; SushiCI never edits tests or what they check"]}
    return None


@known_class("gate-finding", False, "a source gate raised a new finding")
def detect_gate_finding(text, context):
    if re.search(r"SUMMARY [\w ]+: \d+ smells?, [1-9]\d* new|\d+ raised|[1-9]\d* finding\(s\)", text):
        return {"problems": ["a gate raised a new finding; it needs a code or design decision"]}
    return None


def classify_text(text, context):
    """{class, fixable, summary, problems, steps, message, key_lines}."""
    text = clean_log(text)
    for entry in KNOWN_CLASSES:
        found = entry["detect"](text, context)
        if found is None:
            continue
        problems = list(found.get("problems") or [])
        return {"class": entry["name"], "fixable": entry["fixable"] and not problems, "summary": entry["summary"],
                "problems": problems, "steps": found.get("steps") or [], "message": found.get("message"),
                "detail": found.get("detail"), "key_lines": key_lines(text)}
    return {"class": "unknown", "fixable": False, "summary": "not a known class",
            "problems": ["not a known class"], "steps": [], "message": None, "key_lines": key_lines(text)}


def fetch_log(root, key, repo, job_id):
    directory = os.path.join(pr_dir(root, key), "logs")
    os.makedirs(directory, exist_ok=True)
    path = os.path.join(directory, "job-%s.log" % job_id)
    if not os.path.exists(path) or os.path.getsize(path) == 0:
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(clean_log(GH.job_log(repo, job_id)))
    return path


# ---------------------------------------------------------------- triage and the plan

def plan_path(root, key):
    return os.path.join(pr_dir(root, key), "plan.json")


def build_plan(classified_jobs, pr_state, config):
    """Decide fix or escalate from the classified failed jobs of one head. Pure."""
    plan = {"next": "escalate", "jobs": [], "steps": [], "classes": [], "reason": None}
    for job, verdict in classified_jobs:
        plan["jobs"].append({"name": job["name"], "id": job.get("id"), "class": verdict["class"],
                             "log": verdict.get("log"), "key_lines": verdict["key_lines"][:24],
                             "problems": verdict["problems"]})
    blocking = [(job, verdict) for job, verdict in classified_jobs if not verdict["fixable"]]
    if blocking:
        job, verdict = blocking[0]
        plan["reason"] = "%s: %s (%s)" % (job["name"], "; ".join(verdict["problems"]) or verdict["summary"],
                                          verdict["class"])
        plan["escalate_job"] = plan["jobs"][classified_jobs.index((job, verdict))]
        return plan
    done = [fix["classes"] for fix in pr_state.get("fixes") or []]
    already = set(name for classes in done for name in classes)
    messages, by_file, regen = [], {}, []
    for job, verdict in classified_jobs:
        if verdict["class"] in already:
            plan["reason"] = "%s failed again with %s after a fix of that class on this PR" % (job["name"], verdict["class"])
            plan["escalate_job"] = plan["jobs"][classified_jobs.index((job, verdict))]
            return plan
        if verdict["class"] not in plan["classes"]:
            plan["classes"].append(verdict["class"])
            messages.append(verdict["message"])
        for step in verdict["steps"]:
            if step["kind"] == "regen":
                regen.extend(command for command in step["commands"] if command not in regen)
            elif step["kind"] == "fixer":
                merged = by_file.setdefault(step["file"], {"kind": "fixer", "file": step["file"], "errors": [], "fixes": []})
                merged["errors"].extend(error for error in step["errors"] if error not in merged["errors"])
                if step["fix"] not in merged["fixes"]:
                    merged["fixes"].append(step["fix"])
    if len(done) + 1 > int(config["max_fixes"]):
        plan["reason"] = "fix limit reached (%d fixes on this PR)" % len(done)
        plan["escalate_job"] = plan["jobs"][0]
        return plan
    for path in by_file:
        relative = os.path.relpath(path, pr_state["tree"])
        if protected(relative, config):
            plan["reason"] = "the fix would edit %s, which is protected (tests, baselines, thresholds, workflows)" % relative
            plan["escalate_job"] = plan["jobs"][0]
            return plan
    if regen:
        plan["steps"].append({"kind": "regen", "commands": regen, "status": "pending"})
    for step in by_file.values():
        plan["steps"].append({"kind": "fixer", "file": step["file"], "errors": step["errors"],
                              "fix": "; ".join(step["fixes"]), "status": "pending"})
    if not plan["steps"]:
        plan["reason"] = "nothing to fix in the tree"
        plan["escalate_job"] = plan["jobs"][0]
        return plan
    plan["next"] = "fix"
    plan["message"] = "; ".join(message for message in messages if message)
    return plan


def protected(relative, config):
    relative = relative.replace(os.sep, "/")
    return any(fnmatch.fnmatch(relative, pattern) for pattern in config.get("protected_paths") or [])


def compact_plan(plan):
    out = {"next": plan["next"], "classes": plan.get("classes"), "reason": plan.get("reason")}
    if plan["next"] == "fix":
        out["steps"] = [{"kind": step["kind"], "file": step.get("file"), "commands": step.get("commands"),
                         "fix": step.get("fix")} for step in plan["steps"]]
        out["then"] = ("regen (if a regen step), fixlock/Agent/fixunlock per fixer file, then gate, then push")
    else:
        job = plan.get("escalate_job") or {}
        out["job"] = "%s (%s)" % (job.get("name"), job.get("id"))
        out["key_lines"] = (job.get("key_lines") or [])[-12:]
        out["then"] = "escalate --pr <P> --reason <one line>"
    return out


# ---------------------------------------------------------------- git, gate and push

def git(tree, *arguments, check=True):
    process = subprocess.run(["git", "-C", tree] + list(arguments), capture_output=True, text=True, timeout=300)
    if check and process.returncode != 0:
        raise SushiError("git %s failed: %s" % (" ".join(arguments), (process.stderr or process.stdout).strip()[-400:]))
    return process.stdout


def changed_paths(tree):
    paths = []
    for line in git(tree, "status", "--porcelain", "--untracked-files=all").splitlines():
        if len(line) > 3:
            path = line[3:]
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            paths.append(path.strip('"'))
    return paths


def tree_fingerprint(tree):
    digest = hashlib.sha256()
    digest.update(git(tree, "rev-parse", "HEAD").encode())
    digest.update(git(tree, "diff", "HEAD", "--binary").encode())
    for path in sorted(changed_paths(tree)):
        digest.update(path.encode())
        full = os.path.join(tree, path)
        if os.path.isfile(full):
            with open(full, "rb") as handle:
                digest.update(handle.read())
    return digest.hexdigest()


def render_command(template, root, key, pr_state):
    values = {"tree": pr_state["tree"], "pr_dir": os.path.dirname(pr_state["tree"]), "batch": root, "key": key,
              "repo": pr_state["repo"].split("/")[1], "owner": pr_state["repo"].split("/")[0],
              "number": str(pr_state["number"])}
    return re.sub(r"\{(\w+)\}", lambda match: values.get(match.group(1), match.group(0)), template)


def find_sushibuild(config=None):
    """template_harness's sushibuild.py: the plugin beside this one in claude/plugins/ (owner, 2026-11-30:
    the fixes are in template_harness's copy, so an installed copy is never used). sushibuild_script or
    $SUSHIBUILD_SCRIPT may name another checkout of the same source."""
    config = config or {}
    path = (os.path.expanduser(config["sushibuild_script"]) if config.get("sushibuild_script")
            else os.environ.get("SUSHIBUILD_SCRIPT")
            or os.path.join(os.path.dirname(PLUGIN_ROOT), "sushibuild", "scripts", "sushibuild.py"))
    if not os.path.isfile(path):
        raise SushiError("template_harness's sushibuild.py not found at %s (SushiCI runs from template_harness's "
                         "claude/plugins/, beside sushibuild)" % path)
    return path


def sushibuild_call(root, config, *arguments):
    """Run sushibuild.py --project <batch root>, so its lock lands where its hook looks for the session."""
    script = find_sushibuild(config)
    process = subprocess.run([sys.executable, script, "--project", root] + list(arguments), cwd=root,
                             capture_output=True, text=True, timeout=60)
    try:
        data = json.loads(process.stdout)
    except ValueError:
        data = {"ok": False, "error": (process.stderr or process.stdout).strip()[-300:]}
    return process.returncode, data


# ---------------------------------------------------------------- the batch's permissions

def permission_rules(root, batch, config=None):
    """The batch's .claude/settings.json permissions: the narrow forms the supervisor and its script
    use, and denials for merging (only an integrator or coordinator decides that), reruns, cancels,
    writing gh api calls, forced or deleting pushes, hard resets and ref deletion. Deny rules win
    over allow rules in Claude Code, and `*` matches any text, spaces included."""
    script = os.path.abspath(__file__)
    try:
        sushibuild = find_sushibuild(config)
    except SushiError:
        sushibuild = os.path.join(os.path.dirname(PLUGIN_ROOT), "sushibuild", "scripts", "sushibuild.py")
    allow = []
    for program in (script, sushibuild):
        allow += ["Bash(python3 %s *)" % program, "Bash(python3 \"%s\" *)" % program]
    allow += ["Bash(gh pr view *)", "Bash(gh pr checks *)", "Bash(gh pr diff *)", "Bash(gh run view *)",
              "Bash(gh run list *)", "Bash(gh api repos/*)"]
    for verb in ("status", "diff", "log", "show"):
        allow += ["Bash(git %s*)" % verb, "Bash(git -C %s/* %s*)" % (root, verb)]
    for key, pr_state in sorted((batch.get("prs") or {}).items()):
        tree = pr_state["tree"]
        clone = pr_state.get("clone")
        allow += ["Bash(git -C %s fetch *)" % tree, "Bash(git -C %s add *)" % tree, "Bash(git -C %s commit *)" % tree,
                  "Bash(git -C %s checkout *)" % tree]
        if clone:
            allow += ["Bash(git -C %s fetch *)" % clone, "Bash(git -C %s worktree add * %s/*)" % (clone, root)]
        for ref in pr_state.get("push") or []:
            allow.append("Bash(git -C %s push origin HEAD:refs/heads/%s)" % (tree, ref))
    allow += ["Bash(ssh -o BatchMode=yes m4mini *)", "Bash(ssh m4mini *)",
              "Bash(rsync * m4mini:/Volumes/Storage/sushici/*)"]
    deny = [
        # Merging, in every form, and auto-merge: only an integrator or coordinator decides.
        "Bash(gh pr merge*)", "Bash(gh api *merge*)", "Bash(gh api *graphql*)",
        # Reruns and cancels.
        "Bash(gh run rerun*)", "Bash(gh run cancel*)", "Bash(gh workflow run*)",
        # gh api with a method other than GET (fields imply POST).
        "Bash(gh api *-X*)", "Bash(gh api *--method*)", "Bash(gh api *-f *)", "Bash(gh api *-F *)",
        "Bash(gh api *--field*)", "Bash(gh api *--raw-field*)", "Bash(gh api *--input*)",
        # Forced and deleting pushes, in any position, also through git -C. A refspec that starts with
        # ':' deletes and one that starts with '+' forces. The colon rules end in ':**', never ':*':
        # Claude Code reads a trailing ':*' as "any arguments", which would deny every push.
        "Bash(git *push*--force*)", "Bash(git *push*--force-if-includes*)", "Bash(git *push* -f)",
        "Bash(git *push* -f *)", "Bash(git *push* -uf*)", "Bash(git *push* -fu*)",
        "Bash(git *push* +*)", "Bash(git *push* \"+*)", "Bash(git *push* '+*)", "Bash(git *push*:+*)",
        "Bash(git *push* :**)", "Bash(git *push* \":**)", "Bash(git *push* ':**)",
        "Bash(git *push*--delete*)", "Bash(git *push* -d)", "Bash(git *push* -d *)",
        "Bash(git *push*--mirror*)", "Bash(git *push*--prune*)", "Bash(git *push*--all*)",
        # Hard resets (everywhere: an allow rule can't carve the batch out of a deny).
        "Bash(git *reset*--hard*)",
        # Branch, tag and ref deletion.
        "Bash(git *branch* -d*)", "Bash(git *branch* -D*)", "Bash(git *branch*--delete*)",
        "Bash(git *tag* -d*)", "Bash(git *tag*--delete*)", "Bash(git *update-ref* -d*)",
    ]
    return {"allow": allow, "deny": deny}


def write_permissions(root, batch, config=None):
    path = os.path.join(root, ".claude", "settings.json")
    settings = read_json(path, {}) or {}
    settings["permissions"] = permission_rules(root, batch, config)
    write_json(path, settings)
    return path


def cmd_prepare(args):
    root = batch_root(create=True)
    repo, number = parse_pr_spec(args.pr)
    if args.config:
        target = os.path.join(root, ".sushi", "sushici.json")
        if os.path.exists(target) and read_json(target) != read_json(os.path.expanduser(args.config)):
            raise SushiError("%s already exists and differs from %s" % (target, args.config))
        shutil.copyfile(os.path.expanduser(args.config), target)
    config = load_config(root, repo)
    key = pr_key(repo, number)
    clone = os.path.abspath(os.path.expanduser(args.clone))
    pr = fetch_pr(repo, number)
    if pr["state"] != "open":
        raise SushiError("%s#%d is %s" % (repo, number, pr["state"]))
    if pr["head_repo"] and pr["head_repo"] != repo:
        raise SushiError("%s#%d comes from the fork %s; SushiCI pushes only to branches of %s" % (
            repo, number, pr["head_repo"], repo))
    remote = config["remote"]
    url = git(clone, "remote", "get-url", remote).strip()
    if repo.lower() not in url.lower().replace(":", "/"):
        raise SushiError("%s's remote %s is %s, not %s" % (clone, remote, url, repo))
    take_lock(root, key, repo, number, config, args.takeover)
    tree = os.path.join(root, "pr%d" % number, repo.split("/")[1])
    git(clone, "fetch", "-q", remote, "+refs/heads/%s:refs/remotes/%s/%s" % (pr["head_ref"], remote, pr["head_ref"]))
    if not os.path.exists(tree):
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        git(clone, "worktree", "add", "-q", "--detach", tree, pr["head_sha"])
    else:
        head = git(tree, "rev-parse", "HEAD").strip()
        if head != pr["head_sha"]:
            if changed_paths(tree):
                raise SushiError("%s has local changes and is at %s, not the PR head %s" % (tree, head[:7], pr["head_sha"][:7]))
            git(tree, "checkout", "-q", "--detach", pr["head_sha"])
    siblings = list(config.get("siblings") or [])
    for text in args.sibling or []:
        name, _, rest = text.partition("=")
        sibling_clone, _, ref = rest.partition("@")
        siblings.append({"name": name, "clone": sibling_clone, "ref": ref or "origin/main"})
    for sibling in siblings:
        path = os.path.join(os.path.dirname(tree), sibling["name"])
        if not os.path.exists(path):
            source = os.path.expanduser(sibling["clone"])
            git(source, "fetch", "-q", remote)
            git(source, "worktree", "add", "-q", "--detach", path, sibling.get("ref") or "origin/main")
    batch = load_batch(root)
    batch.setdefault("created", time.time())
    previous = (batch.get("prs") or {}).get(key) or {}
    push = list(args.push or []) or [pr["head_ref"]]
    if pr["head_ref"] not in push:
        push.insert(0, pr["head_ref"])
    entry = {"repo": repo, "number": number, "tree": tree, "clone": clone, "head_ref": pr["head_ref"],
             "push": push, "expected_sha": pr["head_sha"], "state": "watching",
             "fixes": previous.get("fixes") or [], "sha_seen_at": previous.get("sha_seen_at") or {}}
    batch.setdefault("prs", {})[key] = entry
    save_batch(root, batch)
    write_permissions(root, batch, config)
    append_log(root, "prepare %s at %s, push %s" % (key, pr["head_sha"][:7], push))
    emit({"ok": True, "pr": key, "tree": tree, "head": pr["head_sha"], "push": push, "batch": root,
          "start": start_info(root)})
    return 0


def lock_path_for(config, repo, number):
    return os.path.join(os.path.expanduser(config["lock_dir"]), "%s_%d.json" % (repo.replace("/", "_"), number))


def take_lock(root, key, repo, number, config, takeover=False):
    path = lock_path_for(config, repo, number)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    held = read_json(path)
    if held and os.path.realpath(held.get("batch", "")) != os.path.realpath(root) and not takeover:
        other = held.get("batch", "")
        other_batch = read_json(os.path.join(other, *STATE_PARTS + ("batch.json",))) or {}
        other_pr = (other_batch.get("prs") or {}).get(key) or {}
        if other_pr.get("state") == "watching":
            raise SushiError("%s#%d is held by the batch %s (pass --takeover only if that supervisor is gone)"
                             % (repo, number, other))
    write_json(path, {"batch": root, "pr": key, "taken": time.time()})


def release_lock(root, repo, number, config):
    path = lock_path_for(config, repo, number)
    held = read_json(path)
    if held and os.path.realpath(held.get("batch", "")) == os.path.realpath(root):
        os.remove(path)


def start_info(root):
    script = os.path.abspath(__file__)
    try:
        sushibuild_dir = os.path.dirname(os.path.dirname(find_sushibuild()))
    except SushiError:
        sushibuild_dir = os.path.join(os.path.dirname(PLUGIN_ROOT), "sushibuild")
    prompt = ("You are the SushiCI supervisor for the batch in %s. First run `python3 %s playbook` and follow "
              "it exactly, in one turn: run every command from %s and never cd. End only with the SUSHICI "
              "RESULT block." % (root, script, root))
    return {
        "cwd": root,
        "model": "haiku",
        "prompt": prompt,
        "desktop": ("start_session: cwd=%s, model=<a Haiku model id>, wake_when_done=true, prompt=<prompt>. "
                    "A desktop session takes no plugin directories: it gets sushibuild and sushici from "
                    "template_harness only if the fransushi marketplace the app knows is %s (today it is the "
                    "deprecated ~/Developer/fransushi) with sushibuild@fransushi and sushici@fransushi enabled; "
                    "otherwise use the cli line." % (root, os.path.dirname(os.path.dirname(PLUGIN_ROOT)))),
        "cli": "cd %s && claude --plugin-dir %s --plugin-dir %s --agent sushici:sushi-ci --model haiku %s" % (
            shlex.quote(root), shlex.quote(sushibuild_dir), shlex.quote(PLUGIN_ROOT), shlex.quote(prompt)),
        "result": "python3 %s --project %s result" % (script, shlex.quote(root)),
    }


def cmd_start(args):
    emit(start_info(batch_root()))
    return 0


def cmd_playbook(args):
    with open(os.path.join(PLUGIN_ROOT, "agents", "sushi-ci.md"), encoding="utf-8") as handle:
        text = handle.read()
    if text.startswith("---"):
        text = text.split("---", 2)[2].lstrip("\n")
    sys.stdout.write(text.replace("${CLAUDE_PLUGIN_ROOT}", PLUGIN_ROOT))
    return 0


def cmd_begin(args):
    root = batch_root()
    batch = load_batch(root)
    if not batch.get("prs"):
        raise SushiError("no PRs in this batch; the caller runs `prepare` first")
    batch["started"] = batch.get("started") or time.time()
    save_batch(root, batch)
    lines = []
    for key, pr_state in sorted(batch["prs"].items()):
        lines.append("%s: %s#%d, tree %s, push %s, %d fixes so far, %s" % (
            key, pr_state["repo"], pr_state["number"], pr_state["tree"], ",".join(pr_state["push"]),
            len(pr_state.get("fixes") or []), pr_state["state"]))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def selected(batch, spec, only_watching=True):
    if spec:
        return [resolve_pr(batch, spec)]
    return [key for key, pr_state in sorted((batch.get("prs") or {}).items())
            if not only_watching or pr_state.get("state") == "watching"]


def cmd_durations(args):
    root = batch_root()
    batch = load_batch(root)
    lines = []
    for key in selected(batch, args.pr, only_watching=False):
        pr_state = batch["prs"][key]
        config = load_config(root, pr_state["repo"])
        pr = fetch_pr(pr_state["repo"], pr_state["number"])
        runs = latest_runs(fetch_runs(pr_state["repo"], pr["head_sha"]))
        jobs = load_durations(root, pr_state["repo"], [run.get("workflow_id") for run in runs if run.get("workflow_id")],
                              config, refresh=args.refresh)
        lines.append("%s (%d job names with history):" % (key, len(jobs)))
        for name, stats in sorted(jobs.items()):
            lines.append("  %s: typical %s, max %s (n=%d) -> timeout %s" % (
                name, minutes(stats["median_s"]), minutes(stats["max_s"]), stats["n"],
                minutes(job_timeout_s(stats, config))))
        lines.append("  any other job: timeout %s" % minutes(job_timeout_s(None, config)))
    sys.stdout.write("\n".join(lines) + "\n")
    return 0


def cmd_status(args):
    root = batch_root()
    batch = load_batch(root)
    keys = selected(batch, args.pr)
    results = {key: check_pr(root, key) for key in keys}
    batch = load_batch(root)
    if args.json:
        emit(results)
    else:
        lines = [status_line(key, batch["prs"][key], judged) for key, judged in results.items()]
        cap = wall_cap_line(root, batch, load_config(root))
        sys.stdout.write(" || ".join(lines + ([cap] if cap else [])) + "\n")
    return 0


def sleep(seconds):
    time.sleep(seconds)


def wall():
    return time.monotonic()


def completed_count(judged):
    return sum(1 for job in judged.get("jobs") or [] if job.get("status") == "completed")


def cmd_wait(args):
    root = batch_root()
    batch = load_batch(root)
    keys = selected(batch, args.pr)
    if not keys:
        sys.stdout.write("nothing is watching: run summary\n")
        return 0
    limit = max(10.0, min(float(args.max), MAX_WAIT_S))
    every = float(args.every) if args.every else (120.0 if args.until_change else limit)
    every = max(30.0, min(every, limit))
    before = {}
    if args.until_change:
        for key in keys:
            previous = read_json(os.path.join(pr_dir(root, key), "status.json")) or {}
            if previous.get("sha"):
                before[key] = (previous["sha"], completed_count(previous))
    started = wall()
    errors = 0
    while True:
        remaining = limit - (wall() - started)
        sleep(max(0.0, min(every, remaining)))
        results = {}
        try:
            results = {key: check_pr(root, key) for key in keys}
            errors = 0
        except SushiError as error:
            errors += 1
            if wall() - started >= limit or errors >= 3:
                sys.stdout.write("state=error after %ds: %s\n" % (wall() - started, str(error)[:200]))
                return 1
            continue
        done = wall() - started >= limit - 1
        settled = any(judged["state"] not in ("running", "no-runs") for judged in results.values())
        changed = args.until_change and any(
            key in before and before[key] != (judged.get("sha"), completed_count(judged))
            and before[key][0] == judged.get("sha")
            for key, judged in results.items())
        if done or settled or changed:
            batch = load_batch(root)
            lines = [status_line(key, batch["prs"][key], judged) for key, judged in results.items()]
            cap = wall_cap_line(root, batch, load_config(root))
            sys.stdout.write("waited %ds | %s\n" % (wall() - started, " || ".join(lines + ([cap] if cap else []))))
            return 0


def cmd_log(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    path = fetch_log(root, key, batch["prs"][key]["repo"], args.job)
    with open(path, encoding="utf-8") as handle:
        count = sum(1 for _ in handle)
    emit({"log": path, "lines": count})
    return 0


def cmd_classify(args):
    with open(args.logfile, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    root = find_batch_root(os.getcwd())
    verdict = classify_text(text, {"tree": args.tree, "config": load_config(root)})
    emit(verdict)
    return 0


def cmd_triage(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    config = load_config(root, pr_state["repo"])
    judged = check_pr(root, key, config)
    if judged["state"] != "failed":
        emit({"next": "wait", "reason": "the PR is %s, not failed" % judged["state"]})
        return 0
    head = git(pr_state["tree"], "rev-parse", "HEAD").strip()
    if head != judged["sha"]:
        raise SushiError("the PR tree is at %s but the PR head is %s" % (head[:7], judged["sha"][:7]))
    if changed_paths(pr_state["tree"]):
        raise SushiError("the PR tree has uncommitted changes from an earlier attempt: %s" % ", ".join(changed_paths(pr_state["tree"])[:5]))
    classified = []
    for job in judged["failed"]:
        if job.get("id") is None:
            verdict = {"class": "run-failure", "fixable": False, "summary": "a run failed without a failed job",
                       "problems": ["run %s concluded %s without a failed job (workflow file or startup)" % (
                           job["run_id"], job.get("conclusion"))], "steps": [], "key_lines": []}
        elif job.get("conclusion") == "cancelled":
            verdict = {"class": "cancelled", "fixable": False, "summary": "the job was cancelled",
                       "problems": ["the job was cancelled; SushiCI never reruns"], "steps": [], "key_lines": []}
        else:
            path = fetch_log(root, key, pr_state["repo"], job["id"])
            with open(path, encoding="utf-8", errors="replace") as handle:
                verdict = classify_text(handle.read(), {"tree": pr_state["tree"], "config": config})
            verdict["log"] = path
        classified.append((job, verdict))
    plan = build_plan(classified, pr_state, config)
    plan["sha"] = judged["sha"]
    write_json(plan_path(root, key), plan)
    append_log(root, "triage %s at %s: %s %s" % (key, judged["sha"][:7], plan["next"], plan.get("reason") or plan.get("classes")))
    emit(compact_plan(plan))
    return 0


def load_plan(root, key, want_next="fix"):
    plan = read_json(plan_path(root, key))
    if not plan or plan.get("next") != want_next:
        raise SushiError("no fix plan for %s: run triage first" % key)
    return plan


def cmd_regen(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    config = load_config(root, pr_state["repo"])
    plan = load_plan(root, key)
    steps = [step for step in plan["steps"] if step["kind"] == "regen"]
    if not steps:
        emit({"ok": True, "next": "fixer or gate", "note": "no regen step in the plan"})
        return 0
    outputs = []
    for command in steps[0]["commands"]:
        if not re.match(config["regen_allow"], command):
            raise SushiError("refusing %r: not allowed by regen_allow" % command)
        process = subprocess.run(["sh", "-c", command], cwd=pr_state["tree"], capture_output=True, text=True,
                                 timeout=int(config["regen_timeout_s"]),
                                 env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        outputs.append({"command": command, "exit": process.returncode,
                        "tail": (process.stdout + process.stderr).strip().splitlines()[-4:]})
        if process.returncode != 0:
            steps[0]["status"] = "failed"
            write_json(plan_path(root, key), plan)
            emit({"ok": False, "next": "escalate", "reason": "regenerate command failed: %s" % command, "runs": outputs})
            return 0
    changed = changed_paths(pr_state["tree"])
    bad = [path for path in changed if protected(path, config)]
    steps[0]["status"] = "applied"
    steps[0]["changed"] = changed
    write_json(plan_path(root, key), plan)
    if not changed:
        emit({"ok": False, "next": "escalate", "reason": "regeneration changed nothing", "runs": outputs})
    elif bad:
        emit({"ok": False, "next": "escalate", "reason": "regeneration touched protected files: %s" % ", ".join(bad[:5])})
    else:
        pending = [step for step in plan["steps"] if step["kind"] == "fixer" and step["status"] == "pending"]
        emit({"ok": True, "changed": changed, "next": "fixer" if pending else "gate"})
    return 0


def find_step(plan, path):
    real = os.path.realpath(path)
    for step in plan["steps"]:
        if step["kind"] == "fixer" and os.path.realpath(step["file"]) == real:
            return step
    return None


def cmd_fixlock(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    config = load_config(root, batch["prs"][key]["repo"])
    plan = load_plan(root, key)
    step = find_step(plan, args.file)
    if step is None:
        raise SushiError("%s is not a fixer file in the plan; the plan's files: %s" % (
            args.file, ", ".join(step["file"] for step in plan["steps"] if step["kind"] == "fixer") or "none"))
    if os.path.realpath(os.getcwd()) != os.path.realpath(root):
        raise SushiError("run fixlock from the batch directory %s (the fixer's lock is read from the session's "
                         "directory); never cd" % root)
    code, data = sushibuild_call(root, config, "lock", step["file"], "--fix", step["fix"][:900],
                                 "--error", step["errors"][0][:300])
    if code != 0 or not data.get("ok"):
        emit({"ok": False, "next": "escalate", "reason": "sushibuild lock refused: %s" % data.get("error")})
        return 0
    prompt = "FILE: %s\nERRORS (verbatim from CI):\n%s\nFIX: %s\nChange nothing else." % (
        step["file"], "\n".join(step["errors"]), step["fix"])
    step["status"] = "locked"
    write_json(plan_path(root, key), plan)
    emit({"ok": True, "agent": "sushibuild:sushi-fixer", "model": config.get("fixer_model"),
          "run_in_background": False, "prompt": prompt})
    return 0


def cmd_fixunlock(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    config = load_config(root, pr_state["repo"])
    plan = load_plan(root, key)
    step = find_step(plan, args.file)
    sushibuild_call(root, config, "unlock")
    if step is None:
        raise SushiError("%s is not a fixer file in the plan" % args.file)
    numstat = git(pr_state["tree"], "diff", "--numstat", "--", os.path.relpath(step["file"], pr_state["tree"])).split()
    diff = "+%s -%s" % (numstat[0], numstat[1]) if len(numstat) >= 2 else "+0 -0"
    step["status"] = args.status
    step["diff"] = diff
    allowed = set(os.path.realpath(item["file"]) for item in plan["steps"] if item["kind"] == "fixer")
    allowed.update(os.path.realpath(os.path.join(pr_state["tree"], path))
                   for item in plan["steps"] for path in item.get("changed") or [])
    others = [path for path in changed_paths(pr_state["tree"])
              if os.path.realpath(os.path.join(pr_state["tree"], path)) not in allowed]
    write_json(plan_path(root, key), plan)
    if args.status != "applied" or diff == "+0 -0":
        emit({"ok": False, "diff": diff, "next": "escalate",
              "reason": "the fixer reported %s for %s" % (args.status if args.status != "applied" else "no change", step["file"])})
    elif others:
        emit({"ok": False, "diff": diff, "next": "escalate", "reason": "files changed outside the plan: %s" % ", ".join(others[:5])})
    else:
        pending = [item["file"] for item in plan["steps"] if item["kind"] == "fixer" and item["status"] == "pending"]
        emit({"ok": True, "diff": diff, "next": "fixlock %s" % pending[0] if pending else "gate"})
    return 0


def cmd_gate(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    config = load_config(root, pr_state["repo"])
    plan = load_plan(root, key)
    if not config.get("gate_command"):
        sys.stdout.write("gate=missing: no gate_command configured for %s; escalate\n" % pr_state["repo"])
        return 0
    pending = [step for step in plan["steps"] if step["status"] in ("pending", "locked")]
    if pending:
        sys.stdout.write("gate=refused: plan steps not done: %s\n" % ", ".join(step.get("file") or step["kind"] for step in pending))
        return 0
    command = render_command(config["gate_command"], root, key, pr_state)
    number = len(plan.get("gates") or []) + 1
    log = os.path.join(pr_dir(root, key), "gate-%d.log" % number)
    started = time.time()
    try:
        process = subprocess.run(["sh", "-c", command], cwd=pr_state["tree"], capture_output=True, text=True,
                                 timeout=min(int(config["gate_timeout_s"]), MAX_WAIT_S))
        output, code = process.stdout + process.stderr, process.returncode
    except subprocess.TimeoutExpired as error:
        output, code = ((error.stdout or b"").decode("utf-8", "replace") if isinstance(error.stdout, bytes)
                        else (error.stdout or "")) + "\n[sushici] gate timed out\n", 124
    with open(log, "w", encoding="utf-8") as handle:
        handle.write(output)
    ok = code == 0 and (not config.get("gate_ok_regex") or re.search(config["gate_ok_regex"], output) is not None)
    plan.setdefault("gates", []).append({"ok": ok, "exit": code, "log": log, "seconds": int(time.time() - started)})
    plan["gate_ok"] = ok
    plan["gate_fingerprint"] = tree_fingerprint(pr_state["tree"]) if ok else None
    write_json(plan_path(root, key), plan)
    if ok:
        sys.stdout.write("gate=ok in %ds; next: push --pr %s\n" % (time.time() - started, key))
    else:
        tail = [line for line in output.strip().splitlines() if line.strip()][-10:]
        sys.stdout.write("gate=failed (exit %d) in %ds, log %s; escalate\n%s\n" % (
            code, time.time() - started, log, "\n".join("  | " + line[:200] for line in tail)))
    return 0


def cmd_push(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    config = load_config(root, pr_state["repo"])
    plan = load_plan(root, key)
    tree = pr_state["tree"]
    if not plan.get("gate_ok") or plan.get("gate_fingerprint") != tree_fingerprint(tree):
        sys.stdout.write("push=refused: the tree is not the one the gate passed; run gate first\n")
        return 0
    changed = changed_paths(tree)
    bad = [path for path in changed if protected(path, config)]
    if bad or not changed:
        sys.stdout.write("push=refused: %s; escalate\n" % (
            ("protected files changed: " + ", ".join(bad[:5])) if bad else "nothing to commit"))
        return 0
    pr = fetch_pr(pr_state["repo"], pr_state["number"])
    if pr["head_sha"] != pr_state["expected_sha"]:
        sys.stdout.write("push=refused: the PR head moved to %s (someone else pushed); escalate\n" % pr["head_sha"][:7])
        return 0
    message = plan.get("message") or "SushiCI fix"
    if config.get("commit_trailer"):
        message += "\n\n" + config["commit_trailer"]
    git(tree, "add", "-A")
    git(tree, "commit", "-q", "-m", message)
    sha = git(tree, "rev-parse", "HEAD").strip()
    failures = []
    for ref in pr_state["push"]:
        process = subprocess.run(["git", "-C", tree, "push", "-q", config["remote"], "HEAD:refs/heads/%s" % ref],
                                 capture_output=True, text=True, timeout=300)
        if process.returncode != 0:
            failures.append("%s: %s" % (ref, process.stderr.strip()[-200:]))
            if ref == pr_state["head_ref"]:
                break
    pushed_head = not any(failure.startswith(pr_state["head_ref"] + ":") for failure in failures)
    if pushed_head:
        previous = read_json(os.path.join(pr_dir(root, key), "status.json")) or {}
        pr_state["previous_workflows"] = previous.get("workflow_ids") or []
        pr_state["expected_sha"] = sha
        pr_state.setdefault("fixes", []).append({"sha": sha, "classes": plan["classes"], "message": plan.get("message"),
                                                 "files": changed, "at": time.time()})
        os.replace(plan_path(root, key), os.path.join(pr_dir(root, key), "plan-%s.json" % sha[:7]))
    batch["prs"][key] = pr_state
    save_batch(root, batch)
    append_log(root, "push %s %s: %s" % (key, sha[:7], "ok" if not failures else failures))
    if not pushed_head:
        sys.stdout.write("push=failed: %s; escalate\n" % "; ".join(failures))
    elif failures:
        sys.stdout.write("push=partial: %s pushed to %s, failed: %s; escalate\n" % (sha[:7], pr_state["head_ref"], "; ".join(failures)))
    else:
        sys.stdout.write("push=ok %s to %s (fix %d of %d); next: wait\n" % (
            sha[:7], ", ".join(pr_state["push"]), len(pr_state["fixes"]), int(config["max_fixes"])))
    return 0


def cmd_escalate(args):
    root = batch_root()
    batch = load_batch(root)
    key = resolve_pr(batch, args.pr)
    pr_state = batch["prs"][key]
    plan = read_json(plan_path(root, key)) or {}
    status = read_json(os.path.join(pr_dir(root, key), "status.json")) or {}
    job = plan.get("escalate_job") or (plan.get("jobs") or [None])[0]
    if job is None:
        candidates = (status.get("failed") or []) + (status.get("overdue") or [])
        job = {"name": candidates[0]["name"], "id": candidates[0].get("id"), "class": status.get("state"),
               "key_lines": []} if candidates else {"name": None, "id": None, "class": status.get("state"), "key_lines": []}
    pr_state["state"] = "escalated"
    pr_state["escalation"] = {"reason": args.reason, "job": job.get("name"), "job_id": job.get("id"),
                              "class": job.get("class"), "log": job.get("log"),
                              "key_lines": (job.get("key_lines") or [])[-15:], "sha": status.get("sha")}
    batch["prs"][key] = pr_state
    save_batch(root, batch)
    append_log(root, "escalate %s: %s" % (key, args.reason))
    left = [other for other, item in batch["prs"].items() if item.get("state") == "watching"]
    sys.stdout.write("escalated %s; %s\n" % (key, ("still watching " + ", ".join(left)) if left else "next: summary"))
    return 0


def flag(seconds, config):
    marks = sorted(config.get("flag_minutes") or [])
    over = [mark for mark in marks if seconds > mark * 60]
    return ("  OVER %d" % over[-1]) if over else ""


def render_summary(root, batch, outcome, reason=None):
    config = load_config(root)
    lines = [RESULT_BEGIN, "outcome: %s" % outcome]
    if reason:
        lines.append("reason: %s" % reason)
    if batch.get("started"):
        lines.append("elapsed: %s" % format_duration(time.time() - batch["started"]))
    for key, pr_state in sorted((batch.get("prs") or {}).items()):
        lines.append("pr: %s#%d" % (pr_state["repo"], pr_state["number"]))
        lines.append("  state: %s" % pr_state.get("state"))
        lines.append("  head: %s" % (pr_state.get("expected_sha") or "")[:7])
        fixes = pr_state.get("fixes") or []
        lines.append("  fixes: %d" % len(fixes))
        for fix in fixes:
            lines.append("    - %s %s: %s (files: %s)" % (fix["sha"][:7], ",".join(fix["classes"]), fix.get("message"),
                                                       ", ".join(fix.get("files") or [])[:300]))
        if pr_state.get("job_times"):
            lines.append("  jobs:")
            for job in sorted(pr_state["job_times"], key=lambda item: -item["seconds"]):
                lines.append("    - %s: %s%s" % (job["name"], minutes(job["seconds"]), flag(job["seconds"], config)))
        escalation = pr_state.get("escalation")
        if escalation:
            lines.append("  escalation:")
            lines.append("    job: %s (%s)" % (escalation.get("job"), escalation.get("job_id")))
            lines.append("    class: %s" % escalation.get("class"))
            lines.append("    why: %s" % escalation.get("reason"))
            if escalation.get("log"):
                lines.append("    log: %s" % escalation["log"])
            if escalation.get("key_lines"):
                lines.append("    key lines:")
                lines.extend("      | " + line for line in escalation["key_lines"])
    lines.append(RESULT_END)
    return "\n".join(lines) + "\n"


def cmd_summary(args):
    root = batch_root()
    batch = load_batch(root)
    prs = batch.get("prs") or {}
    watching = [key for key, pr_state in prs.items() if pr_state.get("state") == "watching"]
    if args.outcome == "failed":
        outcome = "failed"
    elif watching:
        sys.stdout.write("summary refused: still watching %s; keep waiting, or escalate them\n" % ", ".join(watching))
        return 2
    else:
        outcome = "green" if prs and all(pr_state.get("state") == "green" for pr_state in prs.values()) else "escalated"
    text = render_summary(root, batch, outcome, args.reason)
    with open(os.path.join(state_dir(root), "last-result.txt"), "w", encoding="utf-8") as handle:
        handle.write(text)
    for key, pr_state in prs.items():
        release_lock(root, pr_state["repo"], pr_state["number"], load_config(root, pr_state["repo"]))
    batch["ended"] = time.time()
    batch["outcome"] = outcome
    save_batch(root, batch)
    append_log(root, "summary %s" % outcome)
    sys.stdout.write(text)
    return 0


def parse_result_block(text):
    if RESULT_BEGIN not in text or RESULT_END not in text:
        raise SushiError("no SUSHICI RESULT block")
    body = text.split(RESULT_BEGIN, 1)[1].split(RESULT_END, 1)[0]
    result = {"prs": []}
    current = None
    for line in body.splitlines():
        if line.startswith("outcome: "):
            result["outcome"] = line.split(": ", 1)[1].strip()
        elif line.startswith("reason: "):
            result["reason"] = line.split(": ", 1)[1].strip()
        elif line.startswith("pr: "):
            current = {"pr": line.split(": ", 1)[1].strip()}
            result["prs"].append(current)
        elif current is not None and re.match(r"^  (state|head|fixes): ", line):
            name, value = line.strip().split(": ", 1)
            current[name] = value
        elif current is not None and line.startswith("    why: "):
            current["why"] = line.split(": ", 1)[1]
        elif current is not None and line.startswith("    job: "):
            current["job"] = line.split(": ", 1)[1]
    if result.get("outcome") not in ("green", "escalated", "failed"):
        raise SushiError("the block has no valid outcome line")
    return result


def cmd_result(args):
    if args.file == "-":
        text = sys.stdin.read()
    else:
        path = args.file or os.path.join(state_dir(batch_root()), "last-result.txt")
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    try:
        emit(parse_result_block(text))
    except SushiError as error:
        emit({"ok": False, "error": str(error)})
        return 1
    return 0


# ---------------------------------------------------------------- hook

ALLOWED_PROGRAMS = {"gh", "git", "grep", "egrep", "rg", "head", "tail", "cat", "wc", "ls", "sed", "awk", "jq",
                    "date", "echo", "printf", "sort", "uniq", "cut", "tr", "true", "test", "[", "python3", "python"}
GIT_READ = {"status", "log", "diff", "show", "rev-parse", "branch", "remote", "ls-files", "blame", "describe"}
GH_FORBIDDEN = [("run", "rerun"), ("run", "cancel"), ("run", "watch"), ("run", "delete"), ("workflow", "run"),
                ("workflow", "enable"), ("workflow", "disable"), ("pr", "merge"), ("pr", "close"), ("pr", "ready"),
                ("pr", "edit"), ("pr", "review"), ("pr", "checkout"), ("repo", None), ("secret", None),
                ("variable", None), ("cache", "delete")]
SEPARATORS = {";", "&", "&&", "|", "||", "|&", "(", ")", "\n"}


def agent_matches(agent_type, names):
    return bool(agent_type) and any(agent_type == name or agent_type.endswith(":" + name) for name in names)


def deny(reason):
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                   "permissionDecisionReason": reason}}


def command_segments(command):
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()<>")
        lexer.whitespace_split = True
        lexer.commenters = ""
        tokens = list(lexer)
    except ValueError:
        return None
    segments, current = [], []
    for token in tokens:
        if token in SEPARATORS:
            if current:
                segments.append(current)
            current = []
        else:
            current.append(token)
    if current:
        segments.append(current)
    return segments


def supervisor_bash_problem(command, state, cwd=None):
    if "$(" in command or "`" in command:
        return "command substitution"
    segments = command_segments(command)
    if segments is None:
        return "a command the hook cannot parse"
    for words in segments:
        while words and re.match(r"^\w+=", words[0]):
            words = words[1:]
        if not words:
            continue
        for index, word in enumerate(words):
            if word in (">", ">>", ">|", "&>"):
                target = words[index + 1] if index + 1 < len(words) else ""
                resolved = os.path.realpath(os.path.join(cwd or os.getcwd(), target))
                if target != "/dev/null" and not resolved.startswith(os.path.realpath(state) + os.sep) \
                        and not re.match(r"^&?\d$", target):
                    return "a redirect into %s" % target
        program = os.path.basename(words[0])
        if program not in ALLOWED_PROGRAMS:
            return "%s (the supervisor runs sushici.py, gh and read-only tools only; never cd, sleep, build or edit)" % program
        if program in ("python3", "python"):
            if len(words) < 2 or os.path.basename(words[1]) != "sushici.py":
                return "python other than sushici.py"
        if program == "sed" and any(word.startswith("-i") or word == "--in-place" for word in words[1:]):
            return "sed -i"
        if program == "git":
            verbs = [word for word in words[1:] if not word.startswith("-")]
            verb = verbs[0] if verbs else ""
            if words[1:2] == ["-C"] and len(verbs) > 1:
                verb = verbs[1]
            if verb not in GIT_READ:
                return "git %s (commits and pushes go through `sushici.py push`)" % verb
        if program == "gh":
            rest = [word for word in words[1:] if not word.startswith("-")]
            for group, action in GH_FORBIDDEN:
                if rest[:1] == [group] and (action is None or rest[1:2] == [action]):
                    return "gh %s %s (never rerun, cancel, merge or change the repository)" % (group, action or "")
            if rest[:1] == ["api"]:
                joined = " ".join(words)
                if re.search(r"/(?:rerun|rerun-failed-jobs|cancel|force-cancel|merge|dispatches|approve)\b", joined) or \
                        re.search(r"(?:-X|--method)\s*(?:POST|PUT|PATCH|DELETE)|\s-[fF]\s|--field|--raw-field|--input", joined):
                    return "a writing gh api call"
    return None


def hook_decision(payload, env=None):
    env = os.environ if env is None else env
    tool = payload.get("tool_name") or ""
    tool_input = payload.get("tool_input") or {}
    agent_type = payload.get("agent_type")
    agent_id = payload.get("agent_id")
    cwd = payload.get("cwd") or env.get("CLAUDE_PROJECT_DIR") or os.getcwd()
    root = find_batch_root(cwd)
    config = load_config(root)
    if agent_matches(agent_type, config["fixer_agent_types"]):
        return None  # SushiBuild's own hook governs its fixer
    state = os.path.join(root, *STATE_PARTS) if root else None
    is_supervisor = agent_matches(agent_type, config["supervisor_agent_types"])
    if not is_supervisor and state and os.path.isdir(state) and not agent_id:
        record = read_json(os.path.join(state, "supervisor.json")) or {}
        if record.get("session_id") and record.get("session_id") == payload.get("session_id"):
            is_supervisor = True
        elif tool == "Bash" and re.search(r"sushici\.py\b.*\bbegin\b", tool_input.get("command") or ""):
            # The supervisor's first call names this session as the supervisor.
            write_json(os.path.join(state, "supervisor.json"), {"session_id": payload.get("session_id"), "at": time.time()})
            return None
    if not is_supervisor:
        return None
    if tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
        raw = tool_input.get("file_path") or tool_input.get("notebook_path") or ""
        target = os.path.realpath(os.path.join(cwd, raw)) if raw else ""
        if state and target.startswith(os.path.realpath(state) + os.sep):
            return None
        return deny("SushiCI: the supervisor does not edit files. One-file fixes go to sushibuild:sushi-fixer "
                    "(sushici.py fixlock first); regeneration goes through sushici.py regen.")
    if tool == "Bash":
        problem = supervisor_bash_problem(tool_input.get("command") or "", state or cwd, cwd)
        if problem:
            return deny("SushiCI: not allowed for the supervisor: %s. Use `python3 .../sushici.py <subcommand>` "
                        "from the batch directory." % problem)
        return None
    if tool in ("Agent", "Task"):
        subagent = tool_input.get("subagent_type") or ""
        if not agent_matches(subagent, config["fixer_agent_types"]):
            return deny("SushiCI: the supervisor may start only sushibuild:sushi-fixer, not %r. It is never "
                        "started as a subagent itself, and it starts no other agents." % subagent)
        if tool_input.get("run_in_background"):
            return deny("SushiCI: run the fixer in the foreground.")
        if not root or not os.path.exists(os.path.join(root, *SUSHIBUILD_LOCK_PARTS)):
            return deny("SushiCI: lock the file first with `sushici.py fixlock --pr P --file F`, from the batch directory.")
        return None
    return None


def cmd_hook(args):
    root = None
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        root = find_batch_root(payload.get("cwd") or os.getcwd())
        output = hook_decision(payload)
        if output is not None:
            if root:
                append_log(root, "hook deny tool=%s: %s" % (payload.get("tool_name"),
                                                           output["hookSpecificOutput"]["permissionDecisionReason"][:200]))
            sys.stdout.write(json.dumps(output))
    except Exception as error:  # a hook must never break the session
        if root:
            append_log(root, "hook error: %r" % (error,))
    return 0


# ---------------------------------------------------------------- main

def build_parser():
    parser = argparse.ArgumentParser(prog="sushici")
    sub = parser.add_subparsers(dest="cmd")
    p = sub.add_parser("prepare")
    p.add_argument("--pr", required=True)
    p.add_argument("--clone", required=True)
    p.add_argument("--push", action="append")
    p.add_argument("--sibling", action="append")
    p.add_argument("--config")
    p.add_argument("--takeover", action="store_true")
    sub.add_parser("start")
    sub.add_parser("playbook")
    sub.add_parser("begin")
    p = sub.add_parser("durations")
    p.add_argument("--pr")
    p.add_argument("--refresh", action="store_true")
    p = sub.add_parser("status")
    p.add_argument("--pr")
    p.add_argument("--json", action="store_true")
    p = sub.add_parser("wait")
    p.add_argument("--pr")
    p.add_argument("--max", type=float, default=300)
    p.add_argument("--every", type=float)
    p.add_argument("--until-change", action="store_true")
    p = sub.add_parser("triage")
    p.add_argument("--pr")
    p = sub.add_parser("classify")
    p.add_argument("logfile")
    p.add_argument("--tree")
    p = sub.add_parser("log")
    p.add_argument("--pr")
    p.add_argument("--job", required=True)
    for name in ("regen", "gate", "push"):
        p = sub.add_parser(name)
        p.add_argument("--pr")
    p = sub.add_parser("fixlock")
    p.add_argument("--pr")
    p.add_argument("--file", required=True)
    p = sub.add_parser("fixunlock")
    p.add_argument("--pr")
    p.add_argument("--file", required=True)
    p.add_argument("--status", required=True, choices=["applied", "not-one-file", "unclear"])
    p = sub.add_parser("escalate")
    p.add_argument("--pr")
    p.add_argument("--reason", required=True)
    p = sub.add_parser("summary")
    p.add_argument("--outcome", choices=["failed"])
    p.add_argument("--reason")
    p = sub.add_parser("result")
    p.add_argument("file", nargs="?")
    sub.add_parser("hook")
    return parser


HANDLERS = {
    "prepare": cmd_prepare, "start": cmd_start, "playbook": cmd_playbook, "begin": cmd_begin,
    "durations": cmd_durations, "status": cmd_status, "wait": cmd_wait, "triage": cmd_triage,
    "classify": cmd_classify, "log": cmd_log, "regen": cmd_regen, "fixlock": cmd_fixlock,
    "fixunlock": cmd_fixunlock, "gate": cmd_gate, "push": cmd_push, "escalate": cmd_escalate,
    "summary": cmd_summary, "result": cmd_result, "hook": cmd_hook,
}


def main(argv=None):
    global PROJECT_OVERRIDE
    project, rest = take_project_option(list(sys.argv[1:] if argv is None else argv))
    PROJECT_OVERRIDE = project or None
    args = build_parser().parse_args(rest)
    if args.cmd not in HANDLERS:
        build_parser().print_help()
        return 2
    try:
        return HANDLERS[args.cmd](args)
    except SushiError as error:
        if args.cmd in ("status", "wait", "gate", "push"):
            sys.stdout.write("state=error: %s\n" % error)
        else:
            emit({"ok": False, "error": str(error)})
        return 1


if __name__ == "__main__":
    sys.exit(main())
