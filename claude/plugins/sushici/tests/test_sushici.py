"""Tests for SushiCI. Run: python3 -m unittest discover -s plugins/sushici/tests

No network: GitHub is a fake that serves recorded responses. tests/logs/gh_*.log are real GitHub
Actions job logs from malkuth-software/gui_forms (house-style, code integrity and Windows build
jobs, 2026-11-24 to 2026-11-30). tests/logs/clang_tidy_err33_constructed.log is constructed in
clang-tidy's output format from the sites the 2026-11-29 rollup fixed by hand (r1-err33.py),
because no CI job log with cert-err33-c was still retained. tests/fixtures/gui_forms_pr500_closing.json
is the recorded PR, runs and jobs of gui_forms#500 at 2026-11-30T07:02Z, as the PR was being closed:
three deployment and cache jobs had just been cancelled and the Linux build had finished.
running_snapshot() turns it into the same head mid-run (states listed there).

Network gh is impossible here: SUSHICI_NO_NETWORK makes sushici.GitHub raise (in this process and in
the script's subprocesses), and GH_HOST/GH_TOKEN point any stray gh at an invalid host, so a call that
bypasses the fake fails loudly.
"""

import atexit
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(os.path.dirname(HERE), "scripts", "sushici.py")
SUSHIBUILD = os.path.join(os.path.dirname(os.path.dirname(HERE)), "sushibuild", "scripts", "sushibuild.py")
LOGS = os.path.join(HERE, "logs")
FIXTURES = os.path.join(HERE, "fixtures")
sys.path.insert(0, os.path.dirname(SCRIPT))
import sushici  # noqa: E402

ISOLATED_HOME = tempfile.mkdtemp(prefix="sushici-home-")
os.environ["HOME"] = ISOLATED_HOME
os.environ.pop("SUSHICI_CONFIG", None)
os.environ["SUSHICI_NO_NETWORK"] = "1"
os.environ["GH_TOKEN"] = "invalid-under-test"
os.environ["GH_HOST"] = "github.invalid"
for name, value in (("GIT_AUTHOR_NAME", "t"), ("GIT_AUTHOR_EMAIL", "t@example.invalid"),
                    ("GIT_COMMITTER_NAME", "t"), ("GIT_COMMITTER_EMAIL", "t@example.invalid")):
    os.environ[name] = value
atexit.register(shutil.rmtree, ISOLATED_HOME, True)

NOW = sushici.parse_time("2026-11-30T07:05:00Z")


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def recorded():
    return json.loads(read_text(os.path.join(FIXTURES, "gui_forms_pr500_closing.json")))


def fixture():
    """The recorded head mid-run: the jobs cancelled by the closing are dropped and the Linux build,
    which finished at 07:01:34, is put back in progress (started 06:37:49)."""
    data = recorded()
    cancelled_at_close = {141686293130, 141686293600, 141686365050}
    for run_id, jobs in data["jobs"].items():
        data["jobs"][run_id] = [job for job in jobs if job["id"] not in cancelled_at_close]
        for job in data["jobs"][run_id]:
            if job["id"] == 141677095344:
                job.update(status="in_progress", conclusion=None, completed_at=None)
    return data


def settled_fixture():
    """The recorded head with every run and job finished green; tests then fail the jobs they need."""
    data = fixture()
    for run in data["runs"]:
        run["status"], run["conclusion"] = "completed", "success"
    for jobs in data["jobs"].values():
        for job in jobs:
            if job["status"] != "completed":
                job.update(status="completed", conclusion="success", completed_at="2026-11-30T07:04:00Z")
    return data


def fail_job(data, name):
    for run_id, jobs in data["jobs"].items():
        for job in jobs:
            if job["name"] == name:
                job["conclusion"] = "failure"
                for run in data["runs"]:
                    if str(run["id"]) == run_id:
                        run["conclusion"] = "failure"
                return job["id"]
    raise KeyError(name)


HOUSE_STYLE = "house-style"
WINDOWS = "native (windows-2022, windows-x64, msys2 {0}) / build"


def pr_from(data, state="open"):
    return {"state": state, "merged": False, "head_sha": data["pr"]["head"]["sha"], "head_ref": data["pr"]["head"]["ref"],
            "head_repo": data["pr"]["head"]["repo"]["full_name"], "base_ref": data["pr"]["base"]["ref"]}


def classify(name, tree=None, config=None):
    return sushici.classify_text(read_text(os.path.join(LOGS, name)), {"tree": tree, "config": config or sushici.DEFAULT_CONFIG})


class FakeGitHub:
    """Serves {path or path-before-'?': body}; a list body is served one item per call."""

    def __init__(self, responses, logs=None, now=NOW):
        self.responses = responses
        self.logs = logs or {}
        self.fixed_now = now
        self.calls = []

    def now(self):
        return self.fixed_now

    def api(self, path):
        self.calls.append(path)
        for key in (path, path.split("?")[0]):
            if key in self.responses:
                value = self.responses[key]
                if isinstance(value, list) and value and isinstance(value[0], dict) and "__seq__" in value[0]:
                    item = value.pop(0) if len(value) > 1 else value[0]
                    return item["__seq__"]
                return value
        raise sushici.SushiError("no fake response for %s" % path)

    def job_log(self, repo, job_id):
        return self.logs[str(job_id)]


def quiet(function, *args):
    buffer = io.StringIO()
    with redirect_stdout(buffer):
        code = function(*args)
    return code, buffer.getvalue()


# ---------------------------------------------------------------- classifier

class ClassifyTests(unittest.TestCase):
    def test_stale_members_page_gives_the_render_command(self):
        verdict = classify("gh_stale_members_render.log")
        self.assertEqual(verdict["class"], "stale-generated")
        self.assertTrue(verdict["fixable"])
        self.assertEqual(verdict["steps"], [{"kind": "regen", "commands": ["python3 tools/control_registry.py render"]}])
        self.assertIn("members.md is stale", "\n".join(verdict["key_lines"]))

    def test_stale_reference_unquoted_command(self):
        verdict = classify("gh_stale_library_docs.log")
        self.assertEqual(verdict["steps"][0]["commands"], ["python3 tools/generate_library_docs.py"])

    def test_regen_map_replaces_the_command_with_the_project_sequence(self):
        config = dict(sushici.DEFAULT_CONFIG)
        config["regen_map"] = [{"match": "control_registry", "commands": [
            "python3 -B tools/control_registry.py members", "python3 -B tools/control_registry.py render",
            "python3 -B tools/generate_library_docs.py"]}]
        verdict = classify("gh_stale_members_render.log", config=config)
        self.assertEqual(len(verdict["steps"][0]["commands"]), 3)
        self.assertTrue(verdict["fixable"])

    def test_a_command_outside_regen_allow_is_not_fixable(self):
        text = "x.md is stale; run `rm -rf / && python3 tools/a.py`\n##[error]Process completed with exit code 1.\n"
        verdict = sushici.classify_text(text, {"config": sushici.DEFAULT_CONFIG})
        self.assertEqual(verdict["class"], "stale-generated")
        self.assertFalse(verdict["fixable"])
        self.assertIn("regen_allow", verdict["problems"][0])

    def test_unfixable_classes_from_real_logs(self):
        self.assertEqual(classify("gh_test_failure.log")["class"], "test-failure")
        self.assertEqual(classify("gh_windows_compile_error.log")["class"], "compile-error")
        smell = classify("gh_smell_gate.log")
        self.assertEqual(smell["class"], "gate-finding")
        self.assertFalse(smell["fixable"])
        self.assertTrue(any("1 new" in line for line in smell["key_lines"]))

    def test_unknown_log_escalates_with_the_lines_before_the_error(self):
        text = "step one\nsomething odd happened\n##[error]Process completed with exit code 2.\n"
        verdict = sushici.classify_text(text, {})
        self.assertEqual(verdict["class"], "unknown")
        self.assertFalse(verdict["fixable"])
        self.assertIn("something odd happened", verdict["key_lines"])

    def test_ansi_bom_and_timestamps_are_stripped(self):
        raw = "\ufeff2026-11-30T04:49:57.9043134Z \x1b[36;1mhello\x1b[0m\r\n2026-11-30T04:49:58.0Z world\n"
        self.assertEqual(sushici.clean_log(raw), "hello\nworld\n")

    def test_adding_a_class_is_one_decorated_function(self):
        @sushici.known_class("flaky-network", False, "a download failed")
        def detect(text, context):
            return {"problems": ["network"]} if "Could not resolve host" in text else None
        try:
            verdict = sushici.classify_text("curl: Could not resolve host\n", {})
            self.assertEqual(verdict["class"], "flaky-network")
        finally:
            sushici.KNOWN_CLASSES.pop()


class Err33Tests(unittest.TestCase):
    def setUp(self):
        self.tree = tempfile.mkdtemp(prefix="sushici-tree-")
        self.addCleanup(shutil.rmtree, self.tree, True)
        for relative, line, call in (("tools/attach/gui_forms_attach.cpp", 41, 'std::fprintf(stderr, "gui_forms_attach: %s\\n", error.what());'),
                                     ("tools/allocator_probe/allocator_probe.cpp", 58, 'std::fprintf(stderr, "allocator_probe: %s\\n", error.what());')):
            path = os.path.join(self.tree, relative)
            os.makedirs(os.path.dirname(path))
            lines = ["// filler"] * 70
            lines[line - 1] = "        " + call
            with open(path, "w", encoding="utf-8") as handle:
                handle.write("\n".join(lines) + "\n")

    def test_sites_map_to_the_tree_and_become_one_fixer_step_per_file(self):
        verdict = classify("clang_tidy_err33_constructed.log", tree=self.tree)
        self.assertEqual(verdict["class"], "cert-err33-c")
        self.assertTrue(verdict["fixable"], verdict["problems"])
        files = sorted(os.path.relpath(step["file"], self.tree) for step in verdict["steps"])
        self.assertEqual(files, ["tools/allocator_probe/allocator_probe.cpp", "tools/attach/gui_forms_attach.cpp"])
        attach = [step for step in verdict["steps"] if step["file"].endswith("gui_forms_attach.cpp")][0]
        self.assertIn("line 41", attach["fix"])
        self.assertIn("static_cast<void>(std::fprintf(stderr", attach["fix"])
        self.assertIn(sushici.ERR33_COMMENT, attach["fix"])

    def test_a_site_that_is_not_a_stderr_print_is_not_fixable(self):
        path = os.path.join(self.tree, "tools/attach/gui_forms_attach.cpp")
        lines = read_text(path).split("\n")
        lines[40] = "        std::fclose(handle);"
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
        verdict = classify("clang_tidy_err33_constructed.log", tree=self.tree)
        self.assertFalse(verdict["fixable"])
        self.assertIn("not a plain print to stderr", verdict["problems"][0])

    def test_a_missing_file_is_not_fixable(self):
        os.remove(os.path.join(self.tree, "tools/attach/gui_forms_attach.cpp"))
        self.assertFalse(classify("clang_tidy_err33_constructed.log", tree=self.tree)["fixable"])

    def test_local_path_takes_the_longest_existing_suffix(self):
        found = sushici.local_path("D:\\a\\gui_forms\\gui_forms\\gui_forms\\tools\\attach\\gui_forms_attach.cpp", self.tree)
        self.assertEqual(found, os.path.join(self.tree, "tools", "attach", "gui_forms_attach.cpp"))


# ---------------------------------------------------------------- durations and judging

class DurationTests(unittest.TestCase):
    def test_history_counts_only_successful_jobs(self):
        data = fixture()
        jobs = sushici.history_from_jobs(list(data["jobs"].values()))
        self.assertIn("house-style", jobs)
        self.assertEqual(jobs["house-style"]["n"], 1)
        self.assertEqual(jobs["house-style"]["median_s"], 294)
        self.assertNotIn("native (ubuntu-24.04, linux-x64, bash) / build", jobs)  # still running

    def test_stats_and_timeouts(self):
        stats = sushici.duration_stats([100, 300, 200, 400])
        self.assertEqual(stats, {"n": 4, "median_s": 250, "max_s": 400})
        config = sushici.DEFAULT_CONFIG
        self.assertEqual(sushici.job_timeout_s(stats, config), 400 + 600)          # +10 min beats x1.5
        self.assertEqual(sushici.job_timeout_s({"n": 3, "median_s": 1800, "max_s": 2400}, config), 3600)
        self.assertEqual(sushici.job_timeout_s(None, config), 3600)


class JudgeTests(unittest.TestCase):
    def setUp(self):
        self.data = fixture()
        self.pr = pr_from(self.data)
        self.durations = {"native (ubuntu-24.04, linux-x64, bash) / build": {"n": 5, "median_s": 1800, "max_s": 2100}}
        self.state = {"expected_sha": self.pr["head_sha"], "sha_seen_at": {self.pr["head_sha"]: NOW - 1800}}

    def judge(self, **changes):
        state = dict(self.state, **changes)
        return sushici.judge(self.pr, self.data["runs"], self.data["jobs"], self.durations, NOW,
                             sushici.DEFAULT_CONFIG, state)

    def test_recorded_pr_is_running_and_next_check_follows_the_typical_duration(self):
        judged = self.judge()
        self.assertEqual(judged["state"], "running")
        self.assertEqual(judged["counts"]["failed"], 0)
        self.assertGreater(judged["counts"]["running"], 0)
        linux = [job for job in judged["jobs"] if job["name"].startswith("native (ubuntu-24.04, linux-x64")][0]
        self.assertEqual(linux["expected_s"], 1800)
        self.assertGreaterEqual(judged["next_check_s"], 60)
        self.assertLessEqual(judged["next_check_s"], 540)
        line = sushici.status_line("gui_forms-500", {"repo": "malkuth-software/gui_forms", "number": 500}, judged)
        self.assertTrue(line.startswith("gui_forms#500 8bd3704 running:"), line)
        self.assertNotIn("\n", line)

    def test_a_failed_job_is_failing_until_every_other_job_has_finished(self):
        self.assertEqual(self.data["jobs"]["46367053084"][1]["name"], "house-style")
        self.data["jobs"]["46367053084"][1]["conclusion"] = "failure"
        judged = self.judge()
        self.assertEqual(judged["state"], "failing")
        self.assertEqual(judged["failed"][0]["name"], "house-style")
        line = sushici.status_line("gui_forms-500", {"repo": "malkuth-software/gui_forms", "number": 500}, judged)
        self.assertIn("FAILING: house-style failed", line)
        self.assertNotIn("triage", line.split("FAILING")[0])
        self.assertNotIn("\n", line)

    def test_a_settled_head_with_two_failed_jobs_is_failed_with_both(self):
        self.data = settled_fixture()
        fail_job(self.data, HOUSE_STYLE)
        fail_job(self.data, WINDOWS)
        judged = self.judge()
        self.assertEqual(judged["state"], "failed")
        self.assertEqual(sorted(job["name"] for job in judged["failed"]), sorted([HOUSE_STYLE, WINDOWS]))
        line = sushici.status_line("gui_forms-500", {"repo": "malkuth-software/gui_forms", "number": 500}, judged)
        self.assertIn("and 1 more", line)
        self.assertIn("triage --pr gui_forms-500", line)

    def test_failed_with_an_overdue_job_does_not_wait_for_it(self):
        self.data["jobs"]["46367053084"][1]["conclusion"] = "failure"
        self.durations["native (ubuntu-24.04, linux-x64, bash) / build"] = {"n": 5, "median_s": 300, "max_s": 400}
        judged = self.judge()
        self.assertEqual(judged["state"], "failed")
        self.assertTrue(judged["overdue"])

    def test_a_job_past_its_timeout_is_overdue(self):
        self.durations["native (ubuntu-24.04, linux-x64, bash) / build"] = {"n": 5, "median_s": 300, "max_s": 400}
        judged = self.judge()
        self.assertEqual(judged["state"], "overdue")
        self.assertIn("OVERDUE", sushici.status_line("k", {"repo": "o/r", "number": 1}, judged))

    def test_head_moved_and_closed(self):
        self.assertEqual(self.judge(expected_sha="0" * 40)["state"], "head-moved")
        self.pr["state"] = "closed"
        self.assertEqual(self.judge()["state"], "closed")

    def test_no_runs_waits_then_goes_overdue(self):
        self.data["runs"] = []
        self.assertEqual(self.judge(sha_seen_at={self.pr["head_sha"]: NOW - 30})["state"], "no-runs")
        self.assertEqual(self.judge(sha_seen_at={self.pr["head_sha"]: NOW - 3600})["state"], "overdue")

    def test_green_needs_every_run_and_job_done(self):
        for run in self.data["runs"]:
            run["status"], run["conclusion"] = "completed", "success"
        for jobs in self.data["jobs"].values():
            for job in jobs:
                if job["status"] != "completed":
                    job.update(status="completed", conclusion="success", completed_at="2026-11-30T07:04:00Z")
        self.assertEqual(self.judge()["state"], "green")
        # A workflow the previous head ran has not started yet: not green so soon.
        self.assertEqual(self.judge(previous_workflows=["999"], sha_seen_at={self.pr["head_sha"]: NOW - 30})["state"],
                         "running")

    def test_latest_run_per_workflow_wins(self):
        runs = [{"id": 1, "workflow_id": 7, "status": "completed"}, {"id": 2, "workflow_id": 7, "status": "in_progress"},
                {"id": 3, "workflow_id": 8, "status": "completed"}]
        self.assertEqual([run["id"] for run in sushici.latest_runs(runs)], [2, 3])

    def test_the_recorded_closing_head_fails_on_its_cancelled_jobs(self):
        data = recorded()
        judged = sushici.judge(pr_from(data), data["runs"], data["jobs"], self.durations, NOW,
                               sushici.DEFAULT_CONFIG, self.state)
        self.assertEqual(judged["state"], "failing")  # deployments were still running
        self.assertEqual(sorted(job["name"] for job in judged["failed"]),
                         ["cache-prune-pull-request", "deployment-linux-x64 / deployment",
                          "deployment-linux-x64 / prepare"])
        self.assertTrue(all(job["conclusion"] == "cancelled" for job in judged["failed"]))

    def test_a_run_failed_without_a_failed_job_waits_for_the_other_runs_then_fails(self):
        self.data["runs"][1].update(status="completed", conclusion="startup_failure")
        self.data["jobs"][str(self.data["runs"][1]["id"])] = []
        judged = self.judge()  # other runs still going
        self.assertEqual(judged["state"], "failing")
        self.assertIsNone(judged["failed"][0]["id"])
        startup_run = self.data["runs"][1]["id"]
        self.data = settled_fixture()
        for run in self.data["runs"]:
            if run["id"] == startup_run:
                run.update(status="completed", conclusion="startup_failure")
        self.data["jobs"][str(startup_run)] = []
        judged = self.judge()  # every run has ended
        self.assertEqual(judged["state"], "failed")
        self.assertEqual([job["run_id"] for job in judged["failed"]], [startup_run])

    def test_a_lone_startup_failure_with_nothing_running_is_failed_at_once(self):
        run = dict(self.data["runs"][0], status="completed", conclusion="startup_failure")
        judged = sushici.judge(self.pr, [run], {str(run["id"]): []}, self.durations, NOW, sushici.DEFAULT_CONFIG,
                               self.state)
        self.assertEqual(judged["state"], "failed")
        self.assertIsNone(judged["failed"][0]["id"])

    def test_triage_lists_a_startup_failure_as_its_own_unfixable_entry(self):
        entry = {"name": "ci", "workflow": "ci", "id": None, "run_id": 7, "status": "completed",
                 "conclusion": "startup_failure", "elapsed_s": 0}
        classified = sushici.classify_jobs("/nonexistent", "k", {"repo": "o/r", "tree": "/nonexistent"},
                                           sushici.DEFAULT_CONFIG, {"failed": [entry]})
        self.assertEqual(len(classified), 1)
        verdict = classified[0][1]
        self.assertEqual(verdict["class"], "run-failure")
        self.assertFalse(verdict["fixable"])
        self.assertIn("run failed before any job: workflow or startup", verdict["problems"][0])
        plan = sushici.build_plan(classified, {"tree": "/nonexistent", "fixes": []}, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "escalate")
        self.assertEqual(plan["jobs"][0]["class"], "run-failure")


# ---------------------------------------------------------------- plans

class PlanTests(unittest.TestCase):
    def setUp(self):
        self.tree = tempfile.mkdtemp(prefix="sushici-plan-")
        self.addCleanup(shutil.rmtree, self.tree, True)
        self.state = {"tree": self.tree, "fixes": []}
        self.stale = {"class": "stale-generated", "fixable": True, "problems": [], "summary": "",
                      "steps": [{"kind": "regen", "commands": ["python3 tools/a.py"]}], "message": "Regen", "key_lines": []}
        self.err33 = {"class": "cert-err33-c", "fixable": True, "problems": [], "summary": "", "message": "ERR33",
                      "steps": [{"kind": "fixer", "file": os.path.join(self.tree, "src/a.cpp"), "errors": ["e1"], "fix": "f1"}],
                      "key_lines": []}

    def test_fixable_jobs_merge_into_one_plan(self):
        plan = sushici.build_plan([({"name": "house-style", "id": 1}, self.stale), ({"name": "tidy", "id": 2}, self.err33)],
                                  self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "fix")
        self.assertEqual([step["kind"] for step in plan["steps"]], ["regen", "fixer"])
        self.assertEqual(plan["message"], "Regen; ERR33")

    def test_a_repeated_class_escalates(self):
        self.state["fixes"] = [{"classes": ["stale-generated"]}]
        plan = sushici.build_plan([({"name": "house-style", "id": 1}, self.stale)], self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "escalate")
        self.assertIn("again", plan["reason"])

    def test_the_fix_limit_escalates(self):
        self.state["fixes"] = [{"classes": ["x"]}, {"classes": ["y"]}, {"classes": ["z"]}]
        plan = sushici.build_plan([({"name": "house-style", "id": 1}, self.stale)], self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "escalate")
        self.assertIn("fix limit", plan["reason"])

    def test_a_protected_file_escalates(self):
        self.err33["steps"][0]["file"] = os.path.join(self.tree, "tests", "test_a.cpp")
        plan = sushici.build_plan([({"name": "tidy", "id": 2}, self.err33)], self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "escalate")
        self.assertIn("protected", plan["reason"])

    def test_fixable_jobs_are_fixed_in_the_round_and_the_rest_escalate_after(self):
        bad = {"class": "test-failure", "fixable": False, "problems": ["a test failed"], "summary": "", "steps": [],
               "key_lines": ["FAIL: test_x"]}
        plan = sushici.build_plan([({"name": "house-style", "id": 1}, self.stale), ({"name": "unit", "id": 3}, bad)],
                                  self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "fix")
        self.assertTrue(plan["escalate_after"])
        self.assertEqual([job["name"] for job in plan["jobs"]], ["house-style", "unit"])
        self.assertEqual([job["fixable"] for job in plan["jobs"]], [True, False])
        self.assertIn("unit (test-failure: a test failed)", plan["reason"])
        compact = sushici.compact_plan(plan)
        self.assertEqual(len(compact["jobs"]), 2)
        self.assertIn("push then escalates", compact["then"])

    def test_nothing_fixable_escalates_with_every_job(self):
        bad = {"class": "test-failure", "fixable": False, "problems": ["a test failed"], "summary": "", "steps": [],
               "key_lines": ["FAIL: test_x"]}
        compile_error = {"class": "compile-error", "fixable": False, "problems": ["a build error"], "summary": "",
                         "steps": [], "key_lines": ["a.cpp:1:1: error: x"]}
        plan = sushici.build_plan([({"name": "unit", "id": 3}, bad), ({"name": "windows", "id": 4}, compile_error)],
                                  self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "escalate")
        self.assertIn("2 of 2 failed jobs", plan["reason"])
        compact = sushici.compact_plan(plan)
        self.assertEqual(compact["key_lines"], {"unit": ["FAIL: test_x"], "windows": ["a.cpp:1:1: error: x"]})

    def test_a_repeated_class_blocks_only_that_job(self):
        self.state["fixes"] = [{"classes": ["stale-generated"]}]
        plan = sushici.build_plan([({"name": "house-style", "id": 1}, self.stale), ({"name": "tidy", "id": 2}, self.err33)],
                                  self.state, sushici.DEFAULT_CONFIG)
        self.assertEqual(plan["next"], "fix")
        self.assertEqual([step["kind"] for step in plan["steps"]], ["fixer"])
        self.assertTrue(plan["escalate_after"])
        self.assertIn("again", plan["jobs"][0]["problems"][0])


# ---------------------------------------------------------------- batch, locks, wait, flow

class BatchCase(unittest.TestCase):
    def setUp(self):
        self.base = tempfile.mkdtemp(prefix="sushici-batch-")
        self.addCleanup(shutil.rmtree, self.base, True)
        self.root = os.path.join(self.base, "batch")
        os.makedirs(os.path.join(self.root, ".sushi", "state", "sushici"))
        self.old_override = sushici.PROJECT_OVERRIDE
        sushici.PROJECT_OVERRIDE = self.root
        self.addCleanup(setattr, sushici, "PROJECT_OVERRIDE", self.old_override)
        self.old_gh = sushici.GH
        self.addCleanup(setattr, sushici, "GH", self.old_gh)

    def register(self, key="gui_forms-500", **extra):
        entry = {"repo": "malkuth-software/gui_forms", "number": 500, "tree": os.path.join(self.root, "pr500", "gui_forms"),
                 "head_ref": "checkpoint/x", "push": ["checkpoint/x"], "state": "watching", "fixes": [],
                 "expected_sha": fixture()["pr"]["head"]["sha"], "sha_seen_at": {}}
        entry.update(extra)
        batch = sushici.load_batch(self.root)
        batch.setdefault("prs", {})[key] = entry
        sushici.save_batch(self.root, batch)
        return entry

    def fake_from_fixture(self, data=None):
        data = data or fixture()
        repo = "repos/malkuth-software/gui_forms"
        pull = {"state": "open", "merged": False, "head": data["pr"]["head"], "base": data["pr"]["base"]}
        responses = {repo + "/pulls/500": pull,
                     repo + "/actions/runs": {"workflow_runs": data["runs"]}}
        for run_id, jobs in data["jobs"].items():
            responses[repo + "/actions/runs/%s/jobs" % run_id] = {"total_count": len(jobs), "jobs": jobs}
        for run in data["runs"]:
            responses[repo + "/actions/workflows/%s/runs" % run["workflow_id"]] = {"workflow_runs": []}
        return FakeGitHub(responses)


class LockTests(BatchCase):
    def test_lock_is_taken_released_and_refused_to_a_second_watching_batch(self):
        config = sushici.load_config(self.root)
        sushici.take_lock(self.root, "gui_forms-500", "malkuth-software/gui_forms", 500, config)
        path = sushici.lock_path_for(config, "malkuth-software/gui_forms", 500)
        self.assertTrue(path.startswith(ISOLATED_HOME))
        self.register()
        other = os.path.join(self.base, "other")
        os.makedirs(os.path.join(other, ".sushi"))
        with self.assertRaises(sushici.SushiError):
            sushici.take_lock(other, "gui_forms-500", "malkuth-software/gui_forms", 500, config)
        sushici.take_lock(other, "gui_forms-500", "malkuth-software/gui_forms", 500, config, takeover=True)
        self.assertEqual(sushici.read_json(path)["batch"], other)
        sushici.release_lock(self.root, "malkuth-software/gui_forms", 500, config)  # not ours any more
        self.assertTrue(os.path.exists(path))
        sushici.release_lock(other, "malkuth-software/gui_forms", 500, config)
        self.assertFalse(os.path.exists(path))

    def test_a_lock_from_a_finished_batch_does_not_block(self):
        config = sushici.load_config(self.root)
        sushici.take_lock(self.root, "gui_forms-500", "malkuth-software/gui_forms", 500, config)
        self.register(state="green")
        other = os.path.join(self.base, "other")
        os.makedirs(os.path.join(other, ".sushi"))
        sushici.take_lock(other, "gui_forms-500", "malkuth-software/gui_forms", 500, config)


class WaitTests(BatchCase):
    def test_wait_prints_one_line_and_returns_on_failure(self):
        data = settled_fixture()
        fail_job(data, HOUSE_STYLE)
        sushici.GH = self.fake_from_fixture(data)
        self.register()
        slept = []
        args = sushici.build_parser().parse_args(["wait", "--max", "300", "--until-change"])
        with mock.patch.object(sushici, "sleep", slept.append):
            code, out = quiet(sushici.cmd_wait, args)
        self.assertEqual(code, 0)
        self.assertEqual(out.count("\n"), 1, out)
        self.assertIn("FAILED: house-style", out)
        self.assertEqual(slept, [120.0])

    def test_a_failing_head_keeps_waiting_for_its_other_jobs(self):
        data = fixture()
        data["jobs"]["46367053084"][1]["conclusion"] = "failure"
        sushici.GH = self.fake_from_fixture(data)
        self.register(sha_seen_at={fixture()["pr"]["head"]["sha"]: NOW - 600})
        clock = [0.0]

        def fake_sleep(seconds):
            clock[0] += seconds
        args = sushici.build_parser().parse_args(["wait", "--max", "300", "--until-change"])
        with mock.patch.object(sushici, "sleep", fake_sleep), mock.patch.object(sushici, "wall", lambda: clock[0]):
            code, out = quiet(sushici.cmd_wait, args)
        self.assertEqual(clock[0], 300.0)  # did not return at the first check
        self.assertIn("FAILING: house-style", out)
        self.assertNotIn("FAILED", out)

    def test_wait_without_until_change_checks_once_at_the_end(self):
        sushici.GH = self.fake_from_fixture()
        self.register(sha_seen_at={fixture()["pr"]["head"]["sha"]: NOW - 600})
        clock = [0.0]
        slept = []

        def fake_sleep(seconds):
            slept.append(seconds)
            clock[0] += seconds
        args = sushici.build_parser().parse_args(["wait", "--max", "200"])
        with mock.patch.object(sushici, "sleep", fake_sleep), mock.patch.object(sushici, "wall", lambda: clock[0]):
            code, out = quiet(sushici.cmd_wait, args)
        self.assertEqual(slept, [200.0])
        self.assertTrue(out.startswith("waited 200s | gui_forms#500 8bd3704 running:"), out)


class SummaryTests(BatchCase):
    def test_summary_refuses_while_watching_then_renders_a_parsable_block(self):
        self.register()
        args = sushici.build_parser().parse_args(["summary"])
        code, out = quiet(sushici.cmd_summary, args)
        self.assertEqual(code, 2)
        self.register(state="green", job_times=[{"name": "deployment", "seconds": 3300}, {"name": "house-style", "seconds": 300},
                                                 {"name": "native", "seconds": 1900}],
                      fixes=[{"sha": "a" * 40, "classes": ["stale-generated"], "message": "Regen", "files": ["docs/m.md"]}])
        code, out = quiet(sushici.cmd_summary, args)
        self.assertEqual(code, 0)
        self.assertIn("deployment: 55m  OVER 50", out)
        self.assertIn("native: 32m  OVER 30", out)
        self.assertIn("house-style: 5m\n", out)
        parsed = sushici.parse_result_block(out)
        self.assertEqual(parsed["outcome"], "green")
        self.assertEqual(parsed["prs"][0]["fixes"], "1")
        code, out = quiet(sushici.cmd_result, sushici.build_parser().parse_args(["result"]))
        self.assertEqual(json.loads(out)["outcome"], "green")

    def test_an_escalated_pr_makes_the_outcome_escalated_with_key_lines(self):
        self.register()
        os.makedirs(sushici.pr_dir(self.root, "gui_forms-500"))
        sushici.write_json(sushici.plan_path(self.root, "gui_forms-500"), {
            "next": "escalate", "jobs": [{"name": "house-style", "id": 9, "class": "test-failure", "fixable": False,
                                          "problems": ["a test failed"], "key_lines": ["FAIL: test_x"], "log": "/l"}]})
        quiet(sushici.cmd_escalate, sushici.build_parser().parse_args(["escalate", "--pr", "500", "--reason", "a test failed"]))
        code, out = quiet(sushici.cmd_summary, sushici.build_parser().parse_args(["summary"]))
        self.assertIn("outcome: escalated", out)
        self.assertIn("        | FAIL: test_x", out)
        parsed = sushici.parse_result_block(out)["prs"][0]
        self.assertEqual(parsed["why"], "a test failed")
        self.assertEqual(parsed["jobs"], [{"job": "house-style (9)", "class": "test-failure", "verdict": "a test failed",
                                           "log": "/l"}])

    def test_an_escalation_recorded_before_job_lists_still_renders(self):
        self.register(state="escalated", escalation={"reason": "old", "job": "tidy", "job_id": 3, "class": "unknown",
                                                     "key_lines": ["x"]})
        code, out = quiet(sushici.cmd_summary, sushici.build_parser().parse_args(["summary"]))
        self.assertEqual(sushici.parse_result_block(out)["prs"][0]["job"], "tidy (3)")

    def test_a_malformed_block_is_rejected(self):
        with self.assertRaises(sushici.SushiError):
            sushici.parse_result_block("=== SUSHICI RESULT ===\noutcome: fine\n=== END SUSHICI ===\n")


class TriageTests(BatchCase):
    """Two failed jobs at one head, served with recorded GitHub logs: one triage call classifies both,
    and an escalation lists both with their classes and key lines."""

    def serve(self, data, logs):
        fake = self.fake_from_fixture(data)
        fake.logs = {str(job_id): read_text(os.path.join(LOGS, name)) for job_id, name in logs.items()}
        sushici.GH = fake
        self.register()

    def triage(self, data):
        sha = data["pr"]["head"]["sha"]
        with mock.patch.object(sushici, "git", lambda tree, *arguments, **options: sha + "\n"), \
                mock.patch.object(sushici, "changed_paths", lambda tree: []):
            code, out = quiet(sushici.cmd_triage, sushici.build_parser().parse_args(["triage", "--pr", "500"]))
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def test_one_fixable_and_one_unfixable_job_make_one_round_then_escalate(self):
        data = settled_fixture()
        house, windows = fail_job(data, HOUSE_STYLE), fail_job(data, WINDOWS)
        self.serve(data, {house: "gh_stale_members_render.log", windows: "gh_windows_compile_error.log"})
        out = self.triage(data)
        self.assertEqual(out["next"], "fix")
        self.assertEqual(len(out["jobs"]), 2)
        self.assertIn("push then escalates", out["then"])
        self.assertEqual(out["steps"][0]["commands"], ["python3 tools/control_registry.py render"])
        plan = sushici.read_json(sushici.plan_path(self.root, "gui_forms-500"))
        self.assertTrue(plan["escalate_after"])
        self.assertEqual({job["name"]: job["class"] for job in plan["jobs"]},
                         {HOUSE_STYLE: "stale-generated", WINDOWS: "compile-error"})
        self.assertTrue(all(os.path.isfile(job["log"]) for job in plan["jobs"]))
        self.assertIn(WINDOWS, plan["reason"])

    def test_two_unfixable_jobs_escalate_with_both_in_the_result(self):
        data = settled_fixture()
        house, windows = fail_job(data, HOUSE_STYLE), fail_job(data, WINDOWS)
        self.serve(data, {house: "gh_test_failure.log", windows: "gh_windows_compile_error.log"})
        out = self.triage(data)
        self.assertEqual(out["next"], "escalate")
        self.assertEqual(sorted(out["key_lines"]), sorted([HOUSE_STYLE, WINDOWS]))
        self.assertTrue(all(out["key_lines"].values()))
        code, line = quiet(sushici.cmd_escalate, sushici.build_parser().parse_args(
            ["escalate", "--pr", "500", "--reason", out["reason"]]))
        self.assertIn("with 2 failed job(s)", line)
        code, block = quiet(sushici.cmd_summary, sushici.build_parser().parse_args(["summary"]))
        self.assertIn("outcome: escalated", block)
        self.assertIn("    failed jobs: 2", block)
        parsed = sushici.parse_result_block(block)["prs"][0]
        self.assertEqual(sorted(job["class"] for job in parsed["jobs"]), ["compile-error", "test-failure"])
        self.assertEqual(block.count("      key lines:"), 2)

    def test_log_reads_a_job_log_through_the_script(self):
        data = settled_fixture()
        windows = fail_job(data, WINDOWS)
        self.serve(data, {windows: "gh_windows_compile_error.log"})
        args = sushici.build_parser().parse_args(["log", "--pr", "500", "--job", str(windows), "--grep", "error"])
        code, out = quiet(sushici.cmd_log, args)
        data = json.loads(out)
        self.assertEqual(code, 0)
        self.assertTrue(os.path.isfile(data["log"]))
        self.assertTrue(data["shown"])
        self.assertTrue(all("error" in line.lower() for line in data["shown"]))
        self.assertLessEqual(len(data["shown"]), 200)
        args = sushici.build_parser().parse_args(["log", "--pr", "500", "--job", str(windows), "--tail", "3"])
        code, out = quiet(sushici.cmd_log, args)
        self.assertEqual(len(json.loads(out)["shown"]), 3)

    def test_a_failing_head_is_not_triaged_yet(self):
        data = fixture()
        data["jobs"]["46367053084"][1]["conclusion"] = "failure"
        self.serve(data, {})
        out = self.triage(data)
        self.assertEqual(out["next"], "wait")
        self.assertIn("every job", out["reason"])

    def test_escalating_a_failing_head_still_classifies_its_failed_jobs(self):
        data = fixture()  # house-style failed, other jobs still running (as at a wall cap)
        house = fail_job(data, HOUSE_STYLE)
        self.serve(data, {house: "gh_test_failure.log"})
        quiet(sushici.cmd_status, sushici.build_parser().parse_args(["status"]))
        quiet(sushici.cmd_escalate, sushici.build_parser().parse_args(["escalate", "--pr", "500", "--reason", "WALL CAP"]))
        escalation = sushici.load_batch(self.root)["prs"]["gui_forms-500"]["escalation"]
        self.assertEqual([(job["name"], job["class"]) for job in escalation["jobs"]], [(HOUSE_STYLE, "test-failure")])
        self.assertTrue(escalation["jobs"][0]["key_lines"])


class FixFlowTests(BatchCase):
    """fixlock, fixunlock, gate and push against a real git repository and a bare remote."""

    def git(self, *arguments, cwd=None):
        return subprocess.run(["git"] + list(arguments), cwd=cwd, check=True, capture_output=True, text=True).stdout

    def setUp(self):
        super().setUp()
        remote = os.path.join(self.base, "remote.git")
        self.git("init", "-q", "--bare", remote)
        clone = os.path.join(self.base, "clone")
        self.git("clone", "-q", remote, clone)
        os.makedirs(os.path.join(clone, "src"))
        with open(os.path.join(clone, "src", "a.cpp"), "w", encoding="utf-8") as handle:
            handle.write('int main() {\n    std::fprintf(stderr, "x\\n");\n}\n')
        self.git("add", "-A", cwd=clone)
        self.git("commit", "-q", "-m", "init", cwd=clone)
        self.git("push", "-q", "origin", "HEAD:refs/heads/checkpoint/x", cwd=clone)
        self.head = self.git("rev-parse", "HEAD", cwd=clone).strip()
        self.tree = os.path.join(self.root, "pr500", "gui_forms")
        os.makedirs(os.path.dirname(self.tree))
        self.git("worktree", "add", "-q", "--detach", self.tree, self.head, cwd=clone)
        self.remote = remote
        self.register(tree=self.tree, expected_sha=self.head, clone=clone)
        with open(os.path.join(self.root, ".sushi", "sushici.json"), "w", encoding="utf-8") as handle:
            json.dump({"sushibuild_script": SUSHIBUILD, "gate_command": "echo 'house-style: 3 commands, 0 failed' {key}",
                       "gate_ok_regex": r"house-style: \d+ commands, 0 failed", "commit_trailer": "Co-Authored-By: T <t@x>"},
                      handle)
        self.file = os.path.join(self.tree, "src", "a.cpp")
        os.makedirs(sushici.pr_dir(self.root, "gui_forms-500"))
        sushici.write_json(sushici.plan_path(self.root, "gui_forms-500"), {
            "next": "fix", "classes": ["cert-err33-c"], "message": "ERR33: discard stderr print results",
            "steps": [{"kind": "fixer", "file": self.file, "errors": ["src/a.cpp:2:5: [cert-err33-c]"],
                       "fix": "line 2: wrap", "status": "pending"}], "jobs": [{"name": "tidy", "id": 5}]})
        pull = {"state": "open", "merged": False, "head": {"sha": self.head, "ref": "checkpoint/x",
                                                           "repo": {"full_name": "malkuth-software/gui_forms"}},
                "base": {"ref": "main"}}
        sushici.GH = FakeGitHub({"repos/malkuth-software/gui_forms/pulls/500": pull})
        self.cwd = os.getcwd()
        os.chdir(self.root)
        self.addCleanup(os.chdir, self.cwd)

    def run_cmd(self, *argv):
        return quiet(sushici.main, ["--project", self.root] + list(argv))

    @unittest.skipUnless(os.path.isfile(SUSHIBUILD), "sushibuild source not beside sushici")
    def test_lock_fix_gate_push(self):
        code, out = self.run_cmd("fixlock", "--pr", "500", "--file", self.file)
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        self.assertEqual(data["agent"], "sushibuild:sushi-fixer")
        self.assertIn("FILE: " + self.file, data["prompt"])
        lock = sushici.read_json(os.path.join(self.root, ".sushi", "state", "sushibuild", "fixlock.json"))
        self.assertEqual(os.path.realpath(lock["path"]), os.path.realpath(self.file))
        # The fixer's edit:
        with open(self.file, "w", encoding="utf-8") as handle:
            handle.write('int main() {\n    // Nowhere to report a failed write to standard error.\n'
                         '    static_cast<void>(std::fprintf(stderr, "x\\n"));\n}\n')
        code, out = self.run_cmd("fixunlock", "--pr", "500", "--file", self.file, "--status", "applied")
        data = json.loads(out)
        self.assertTrue(data["ok"], out)
        self.assertEqual(data["next"], "gate")
        self.assertFalse(os.path.exists(os.path.join(self.root, ".sushi", "state", "sushibuild", "fixlock.json")))
        code, out = self.run_cmd("push", "--pr", "500")
        self.assertIn("push=refused", out)  # no gate yet
        code, out = self.run_cmd("gate", "--pr", "500")
        self.assertTrue(out.startswith("gate=ok"), out)
        code, out = self.run_cmd("push", "--pr", "500")
        self.assertTrue(out.startswith("push=ok"), out)
        remote_head = self.git("rev-parse", "refs/heads/checkpoint/x", cwd=self.remote).strip()
        self.assertNotEqual(remote_head, self.head)
        message = self.git("log", "-1", "--format=%B", remote_head, cwd=self.remote)
        self.assertIn("ERR33", message)
        self.assertIn("Co-Authored-By: T <t@x>", message)
        batch = sushici.load_batch(self.root)
        self.assertEqual(batch["prs"]["gui_forms-500"]["expected_sha"], remote_head)
        self.assertEqual(batch["prs"]["gui_forms-500"]["fixes"][0]["classes"], ["cert-err33-c"])

    def test_a_change_after_the_gate_refuses_the_push(self):
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.write("// change\n")
        plan = sushici.read_json(sushici.plan_path(self.root, "gui_forms-500"))
        plan["steps"][0]["status"] = "applied"
        sushici.write_json(sushici.plan_path(self.root, "gui_forms-500"), plan)
        code, out = self.run_cmd("gate", "--pr", "500")
        self.assertTrue(out.startswith("gate=ok"), out)
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.write("// another\n")
        code, out = self.run_cmd("push", "--pr", "500")
        self.assertIn("push=refused", out)

    def test_a_failing_gate_says_escalate(self):
        with open(os.path.join(self.root, ".sushi", "sushici.json"), "w", encoding="utf-8") as handle:
            json.dump({"gate_command": "echo 'FAIL [3]: python3 x'; echo 'house-style: 3 commands, 1 failed'",
                       "gate_ok_regex": r"house-style: \d+ commands, 0 failed"}, handle)
        plan = sushici.read_json(sushici.plan_path(self.root, "gui_forms-500"))
        plan["steps"][0]["status"] = "applied"
        sushici.write_json(sushici.plan_path(self.root, "gui_forms-500"), plan)
        code, out = self.run_cmd("gate", "--pr", "500")
        self.assertTrue(out.startswith("gate=failed"), out)
        self.assertIn("FAIL [3]", out)

    def test_a_round_with_unfixable_jobs_is_pushed_then_escalated_with_every_job(self):
        plan = sushici.read_json(sushici.plan_path(self.root, "gui_forms-500"))
        plan["steps"][0]["status"] = "applied"
        plan.update(sha=self.head, escalate_after=True,
                    reason="1 of 2 failed jobs not fixable here: windows (compile-error: a build error)",
                    jobs=[{"name": "tidy", "id": 5, "class": "cert-err33-c", "fixable": True, "problems": [],
                           "key_lines": ["src/a.cpp:2:5: warning: [cert-err33-c]"]},
                          {"name": "windows", "id": 6, "class": "compile-error", "fixable": False,
                           "problems": ["a build error"], "key_lines": ["a.cpp(3): error C2065"]}])
        sushici.write_json(sushici.plan_path(self.root, "gui_forms-500"), plan)
        with open(self.file, "a", encoding="utf-8") as handle:
            handle.write("// fixed\n")
        code, out = self.run_cmd("gate", "--pr", "500")
        self.assertTrue(out.startswith("gate=ok"), out)
        code, out = self.run_cmd("push", "--pr", "500")
        self.assertTrue(out.startswith("push=ok"), out)
        self.assertIn("ESCALATED gui_forms-500", out)
        self.assertIn("next: summary", out)
        pr_state = sushici.load_batch(self.root)["prs"]["gui_forms-500"]
        self.assertEqual(pr_state["state"], "escalated")
        sha = pr_state["expected_sha"]
        code, block = self.run_cmd("summary")
        self.assertIn("verdict: fixed in %s" % sha[:7], block)
        self.assertIn("verdict: a build error", block)
        self.assertIn("  fixes: 1", block)

    def test_push_targets_must_be_plain_branch_names(self):
        for ref in ("+main", ":main", "a..b", "HEAD:refs/heads/x", "x.lock", ""):
            with self.assertRaises(sushici.SushiError, msg=ref):
                sushici.check_ref(ref)
        self.assertEqual(sushici.check_ref("claude/rollup-1"), "claude/rollup-1")

    def test_fixlock_refuses_a_file_outside_the_plan(self):
        code, out = self.run_cmd("fixlock", "--pr", "500", "--file", os.path.join(self.tree, "src", "other.cpp"))
        self.assertEqual(code, 1)
        self.assertIn("not a fixer file", out)


# ---------------------------------------------------------------- hook

class HookTests(BatchCase):
    """The `claude --agent` start: the supervisor's directory is the batch."""

    def setUp(self):
        super().setUp()
        self.register()

    def decide(self, tool, tool_input, agent_type="sushici:sushi-ci", agent_id=None, session="s1"):
        payload = {"tool_name": tool, "tool_input": tool_input, "agent_type": agent_type, "cwd": self.root,
                   "session_id": session}
        if agent_id:
            payload["agent_id"] = agent_id
        output = sushici.hook_decision(payload, env={})
        return None if output is None else output["hookSpecificOutput"]["permissionDecisionReason"]

    def test_supervisor_bash(self):
        allowed = ["python3 %s wait --max 300 --until-change" % SCRIPT,
                   "python3 %s log --pr 500 --job 1 --grep error | head -20" % SCRIPT,
                   "python3 %s status 2>&1" % SCRIPT, "python3 %s status > .sushi/state/sushici/out.txt" % SCRIPT,
                   "python3 %s --project %s status" % (SUSHIBUILD, self.root)]
        for command in allowed:
            self.assertIsNone(self.decide("Bash", {"command": command}), command)
        denied = ["gh run rerun 123", "gh run cancel 123", "gh pr merge 500", "gh api -X POST repos/o/r/actions/runs/1/rerun",
                  "gh api repos/o/r/actions/runs/1/rerun-failed-jobs -f x=1", "git -C t push origin HEAD:x",
                  "git commit -am x", "cd pr500/gui_forms", "sleep 300", "make -j8", "sed -i s/a/b/ f.cpp",
                  "echo x > pr500/gui_forms/src/a.cpp", "python3 -c 'open(\"f\",\"w\")'", "rm -rf pr500",
                  "gh run watch 123", "echo $(rm x)", "gh pr view 500", "gh api repos/o/r/actions/jobs/1/logs",
                  "git -C pr500/gui_forms status --porcelain", "cat x.log", "python3 %s lock f --fix x" % SUSHIBUILD]
        for command in denied:
            self.assertIsNotNone(self.decide("Bash", {"command": command}), command)

    def test_supervisor_edits_only_its_state(self):
        self.assertIsNotNone(self.decide("Edit", {"file_path": os.path.join(self.root, "pr500/gui_forms/src/a.cpp")}))
        self.assertIsNone(self.decide("Write", {"file_path": os.path.join(self.root, ".sushi/state/sushici/note.txt")}))

    def test_supervisor_agents(self):
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "general-purpose"}))
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer"}))  # no lock
        lock = os.path.join(self.root, ".sushi", "state", "sushibuild", "fixlock.json")
        sushici.write_json(lock, {"path": "x"})
        self.assertIsNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer"}))
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer", "run_in_background": True}))

    def test_others_pass_and_the_fixer_is_left_to_sushibuild(self):
        self.assertIsNone(self.decide("Bash", {"command": "gh run rerun 1"}, agent_type=None))
        self.assertIsNone(self.decide("Edit", {"file_path": "/x"}, agent_type="sushibuild:sushi-fixer", agent_id="a1"))

    def test_a_plain_session_becomes_the_supervisor_with_begin(self):
        self.assertIsNone(self.decide("Bash", {"command": "python3 %s begin" % SCRIPT}, agent_type=None, session="s9"))
        self.assertIsNotNone(self.decide("Bash", {"command": "gh run rerun 1"}, agent_type=None, session="s9"))
        self.assertIsNone(self.decide("Bash", {"command": "gh run rerun 1"}, agent_type=None, session="other"))
        # The supervisor's own fixer subagent shares the session id but is not the supervisor.
        self.assertIsNone(self.decide("Read", {"file_path": "/x"}, agent_type=None, agent_id="a2", session="s9"))

    def test_hook_cli_never_fails(self):
        process = subprocess.run([sys.executable, SCRIPT, "hook"], input="not json", capture_output=True, text=True,
                                 timeout=30)
        self.assertEqual(process.returncode, 0)
        self.assertEqual(process.stdout, "")


class ForegroundHookTests(BatchCase):
    """The Agent-tool start: the supervisor runs in the caller's tree (which has a .sushi/ of its own,
    as an integrator's SushiBuild workspace does), with the caller's permissions. The batch's
    settings.json never loads, so the hook alone enforces the denials."""

    DENIED = [
        # merge, in any form, and auto-merge
        "gh pr merge 500", "gh pr merge 500 --squash --admin", "gh pr merge --auto 500",
        "gh pr merge -R malkuth-software/gui_forms 500 --merge", "gh -R malkuth-software/gui_forms pr merge 500",
        "gh pr view 500 && gh pr merge 500", "gh api -X PUT repos/o/r/pulls/500/merge", "gh api repos/o/r/pulls/500/merge",
        "gh api graphql -f query='mutation{enablePullRequestAutoMerge}'", "gh api graphql --field query=x",
        # reruns and cancels
        "gh run rerun 46367053084", "gh run rerun --failed 1", "gh run cancel 1", "gh workflow run ci.yml",
        "gh api -X POST repos/o/r/actions/runs/1/rerun", "gh api repos/o/r/actions/runs/1/rerun -XPOST",
        "gh api repos/o/r/actions/runs/1/cancel",
        # non-GET gh api
        "gh api --method DELETE repos/o/r/git/refs/heads/x", "gh api --method=PATCH repos/o/r/pulls/500",
        "gh api repos/o/r/issues -f title=x", "gh api repos/o/r/issues -ftitle=x", "gh api repos/o/r/issues --field=title=x",
        "gh api repos/o/r/issues --raw-field title=x", "gh api repos/o/r/x --input body.json",
        # pushes of every kind (fixes are pushed by sushici.py push), and branch deletion
        "git push origin HEAD:refs/heads/checkpoint/x", "git push --force origin HEAD:refs/heads/x",
        "git -C pr500/gui_forms push origin +HEAD:refs/heads/x", "git push origin :refs/heads/x",
        "git push origin --delete x", "git push --mirror origin", "git push --prune origin", "git push --all origin",
        "git branch -D checkpoint/x", "git -C pr500/gui_forms branch --delete x", "git branch -d x", "git branch new",
        "git branch -m a b", "git tag -d v1", "git update-ref -d refs/heads/x", "git reset --hard",
        "git remote set-url origin x", "git diff --output=pr500/gui_forms/src/a.cpp", "gh pr close 500",
        "gh pr comment 500 -b x", "gh pr checks 500 --watch",
    ]
    # Direct gh and git are denied whole: every GitHub read goes through sushici.py.
    DENIED += ["gh pr view 500 -R malkuth-software/gui_forms --json headRefOid", "gh pr checks 500",
               "gh run list -R o/r -L 5", "gh run view 1 --log-failed", "gh api repos/o/r/actions/jobs/1/logs",
               "gh api -X GET repos/o/r/pulls/500", "git -C pr500/gui_forms status --porcelain", "git branch",
               "git log -1 --format=%H"]
    ALLOWED = [
        "python3 %s --project {batch} status" % SCRIPT,
        "python3 %s --project {batch} log --pr 500 --job 1 --grep error" % SCRIPT,
        "python3 %s --project {batch} log --pr 500 --job 1 --tail 40 | grep -n error | head -20" % SCRIPT,
        "python3 %s --project {batch} result" % SUSHIBUILD,
    ]

    def setUp(self):
        super().setUp()
        self.register()
        self.caller = os.path.join(self.base, "caller")
        os.makedirs(os.path.join(self.caller, ".sushi", "state", "sushibuild"))
        self.session = "fg-%s" % self.id()

    def decide(self, tool, tool_input, agent_id="agent-1"):
        payload = {"tool_name": tool, "tool_input": tool_input, "agent_type": "sushici:sushi-ci",
                   "agent_id": agent_id, "cwd": self.caller, "session_id": self.session}
        output = sushici.hook_decision(payload, env={})
        return None if output is None else output["hookSpecificOutput"]["permissionDecisionReason"]

    def begin(self):
        self.assertIsNone(self.decide("Bash", {"command": 'python3 "%s" --project %s begin' % (SCRIPT, self.root)}))

    def test_every_script_call_names_the_batch(self):
        self.assertIsNone(self.decide("Bash", {"command": "python3 %s --project %s playbook" % (SCRIPT, self.root)}))
        self.assertIn("--project", self.decide("Bash", {"command": "python3 %s status" % SCRIPT}))
        self.begin()
        self.assertIsNone(self.decide("Bash", {"command": "python3 %s --project %s wait --max 300 --until-change"
                                                          % (SCRIPT, self.root)}))
        other = os.path.join(self.base, "other")
        os.makedirs(os.path.join(other, ".sushi", "state", "sushici"))
        sushici.write_json(sushici.batch_path(other), {"prs": {}})
        self.assertIn("not your batch", self.decide("Bash", {"command": "python3 %s --project %s status" % (SCRIPT, other)}))
        self.assertIn("caller's step", self.decide("Bash", {"command": "python3 %s --project %s prepare --pr o/r#1 --clone x"
                                                                      % (SCRIPT, self.root)}))

    def test_the_owners_denials_hold_without_the_batch_settings(self):
        self.begin()
        for command in self.DENIED:
            self.assertIsNotNone(self.decide("Bash", {"command": command}), command)
        for command in self.ALLOWED:
            command = command.format(batch=self.root)
            self.assertIsNone(self.decide("Bash", {"command": command}), command)

    def test_the_fixer_needs_the_lock_in_the_batch_not_in_the_callers_tree(self):
        self.begin()
        sushici.write_json(os.path.join(self.caller, ".sushi", "state", "sushibuild", "fixlock.json"), {"path": "x"})
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer"}))
        sushici.write_json(os.path.join(self.root, ".sushi", "state", "sushibuild", "fixlock.json"), {"path": "x"})
        self.assertIsNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer"}))
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "sushibuild:sushi-fixer", "run_in_background": True}))
        self.assertIsNotNone(self.decide("Agent", {"subagent_type": "sushici:sushi-ci"}))

    def test_writes_and_redirects_only_into_the_batch_state(self):
        self.begin()
        state = os.path.join(self.root, ".sushi", "state", "sushici")
        self.assertIsNone(self.decide("Write", {"file_path": os.path.join(state, "note.txt")}))
        self.assertIsNotNone(self.decide("Write", {"file_path": os.path.join(self.caller, "src", "a.cpp")}))
        self.assertIsNone(self.decide("Bash", {"command": "python3 %s --project %s status > %s/out.txt"
                                                          % (SCRIPT, self.root, state)}))
        self.assertIsNotNone(self.decide("Bash", {"command": "python3 %s --project %s status > out.txt" % (SCRIPT, self.root)}))

    def test_the_callers_own_calls_pass(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "git push origin HEAD:refs/heads/x"},
                   "cwd": self.caller, "session_id": self.session}
        self.assertIsNone(sushici.hook_decision(payload, env={}))

    def test_a_denial_is_never_logged_into_the_callers_sushi(self):
        payload = {"tool_name": "Bash", "tool_input": {"command": "gh pr merge 500"}, "agent_type": "sushici:sushi-ci",
                   "agent_id": "a9", "cwd": self.caller, "session_id": self.session}
        process = subprocess.run([sys.executable, SCRIPT, "hook"], input=json.dumps(payload), capture_output=True,
                                 text=True, timeout=30)
        self.assertEqual(json.loads(process.stdout)["hookSpecificOutput"]["permissionDecision"], "deny")
        self.assertFalse(os.path.exists(os.path.join(self.caller, ".sushi", "logs")))


class HermeticTests(unittest.TestCase):
    def test_a_call_that_bypasses_the_fake_fails_loudly(self):
        client = sushici.GitHub()
        with self.assertRaises(sushici.SushiError) as caught:
            client.api("repos/malkuth-software/gui_forms/pulls/500")
        self.assertIn("network gh disabled", str(caught.exception))
        with self.assertRaises(sushici.SushiError):
            client.job_log("malkuth-software/gui_forms", 1)

    def test_the_cli_cannot_reach_github_either(self):
        root = tempfile.mkdtemp(prefix="sushici-hermetic-")
        self.addCleanup(shutil.rmtree, root, True)
        os.makedirs(os.path.join(root, ".sushi"))
        process = subprocess.run([sys.executable, SCRIPT, "--project", root, "prepare", "--pr",
                                  "malkuth-software/gui_forms#500", "--clone", root],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(process.returncode, 1)
        self.assertIn("network gh disabled", process.stdout)


class PlaybookTests(unittest.TestCase):
    def test_playbook_fills_the_script_path_and_drops_the_front_matter(self):
        process = subprocess.run([sys.executable, SCRIPT, "playbook"], capture_output=True, text=True, timeout=30)
        self.assertEqual(process.returncode, 0)
        self.assertNotIn("${CLAUDE_PLUGIN_ROOT}", process.stdout)
        self.assertNotIn("model: haiku", process.stdout)
        self.assertIn(SCRIPT, process.stdout)
        self.assertIn("Never rerun", process.stdout)

    def test_playbook_with_project_fills_the_batch_into_every_call(self):
        process = subprocess.run([sys.executable, SCRIPT, "--project", "/tmp/b500", "playbook"], capture_output=True,
                                 text=True, timeout=30)
        self.assertNotIn("<batch>", process.stdout)
        self.assertIn("python3 %s --project /tmp/b500 <subcommand>" % os.path.abspath(SCRIPT), process.stdout)

    @staticmethod
    def owner_rule_matches(command):
        # The caller's one rule, matched as Claude Code documents Bash rules (`*` is any text, whole command).
        import re
        body = sushici.CALLER_ALLOW_RULE[len("Bash("):-1]
        return re.fullmatch("".join(".*" if char == "*" else re.escape(char) for char in body), command, re.S) is not None

    def test_every_command_the_playbook_emits_matches_the_callers_one_rule(self):
        import re
        self.assertEqual(sushici.CALLER_ALLOW_RULE, "Bash(python3 *sushici/scripts/sushici.py *)")
        process = subprocess.run([sys.executable, SCRIPT, "--project", "/tmp/b500", "playbook"], capture_output=True,
                                 text=True, timeout=30)
        text = process.stdout
        prefix = "python3 %s --project /tmp/b500" % os.path.abspath(SCRIPT)
        self.assertIn("    %s <subcommand>" % prefix, text)
        commands = ["%s %s" % (prefix, body) for body in re.findall(r"`SC ([^`]+)`", text)]
        self.assertGreater(len(commands), 10)
        for command in commands:
            self.assertTrue(self.owner_rule_matches(command), command)
        self.assertNotIn("`gh ", text)
        for command in (sushici.supervisor_prompt("/tmp/b500").split("`")[1], sushici.start_info("/tmp/b500")["result"]):
            self.assertTrue(self.owner_rule_matches(command), command)
        self.assertFalse(self.owner_rule_matches('python3 "%s" --project /tmp/b500 begin' % os.path.abspath(SCRIPT)))

    def test_the_agent_definition_starts_it_only_in_the_background(self):
        text = read_text(os.path.join(os.path.dirname(HERE), "agents", "sushi-ci.md"))
        front = text.split("---")[1]
        self.assertIn("in the background (run_in_background: true)", front)
        self.assertIn("never in the foreground and never as a side session", front)
        self.assertIn("tools: Bash, Agent\n", front)
        skill = read_text(os.path.join(os.path.dirname(HERE), "skills", "sushici", "SKILL.md"))
        self.assertIn("`run_in_background`: `true`", skill)
        self.assertNotIn("Bash(gh", skill)

    def test_start_info_gives_a_background_agent_call_and_one_caller_rule(self):
        info = sushici.start_info("/tmp/b")
        self.assertEqual(info["model"], "haiku")
        self.assertEqual(info["agent"]["subagent_type"], "sushici:sushi-ci")
        self.assertIs(info["agent"]["run_in_background"], True)
        self.assertIn("--project /tmp/b", info["agent"]["prompt"])
        self.assertEqual(info["caller_allow"], ["Bash(python3 *sushici/scripts/sushici.py *)"])
        self.assertNotIn("cli", info)
        self.assertNotIn("desktop", info)

    def test_sushibuild_is_template_harness_copy_beside_sushici(self):
        os.environ.pop("SUSHIBUILD_SCRIPT", None)
        self.assertEqual(os.path.realpath(sushici.find_sushibuild({})), os.path.realpath(SUSHIBUILD))


class PermissionTests(unittest.TestCase):
    """The batch's .claude/settings.json, matched the way Claude Code documents Bash rules: `*` matches
    any text including spaces, the rule must match the whole command, and deny wins over allow."""

    ROOT = "/b/b500"

    def setUp(self):
        batch = {"prs": {"gui_forms-500": {"tree": self.ROOT + "/pr500/gui_forms", "clone": "/c/gui_forms",
                                           "push": ["checkpoint/x", "claude/rollup-1"]}}}
        rules = sushici.permission_rules(self.ROOT, batch)
        self.allow, self.deny = rules["allow"], rules["deny"]

    @staticmethod
    def matches(rule, command):
        import re
        body = rule[len("Bash("):-1]
        if body.endswith(":*"):  # Claude Code: a trailing ':*' is the same as a trailing ' *'
            body = body[:-2] + " *"
        pattern = "".join(".*" if char == "*" else re.escape(char) for char in body)
        return re.fullmatch(pattern, command, re.S) is not None

    def decision(self, command):
        if any(self.matches(rule, command) for rule in self.deny):
            return "deny"
        return "allow" if any(self.matches(rule, command) for rule in self.allow) else "ask"

    def test_denied_forms(self):
        tree = self.ROOT + "/pr500/gui_forms"
        for command in [
                "gh pr merge 500", "gh pr merge 500 --squash --admin", "gh pr merge --auto 500",
                "gh pr merge -R malkuth-software/gui_forms 500 --merge",
                "gh api -X PUT repos/o/r/pulls/500/merge", "gh api repos/o/r/pulls/500/merge",
                "gh api graphql -f query='mutation{enablePullRequestAutoMerge}'",
                "gh run rerun 46367053084", "gh run rerun --failed 1", "gh run cancel 1",
                "gh api -X POST repos/o/r/actions/runs/1/rerun", "gh api repos/o/r/actions/runs/1/rerun -XPOST",
                "gh api --method DELETE repos/o/r/git/refs/heads/x", "gh api repos/o/r/issues -f title=x",
                "gh api repos/o/r/x --input body.json",
                "git push --force origin HEAD:refs/heads/checkpoint/x",
                "git -C %s push origin HEAD:refs/heads/checkpoint/x --force" % tree,
                "git -C %s push origin HEAD:refs/heads/checkpoint/x -f" % tree,
                "git push --force-with-lease origin x", "git push origin +HEAD:refs/heads/checkpoint/x",
                "git push origin --delete checkpoint/x", "git push origin :refs/heads/checkpoint/x",
                "git push -d origin x", "git push origin :checkpoint/x",
                "git push --no-verify origin :refs/heads/checkpoint/x",
                "git -C %s push origin HEAD:refs/heads/checkpoint/x :refs/heads/claude/rollup-1" % tree,
                "git push origin ':refs/heads/checkpoint/x'", 'git push origin ":checkpoint/x"',
                "git -C %s push origin +HEAD:refs/heads/checkpoint/x" % tree,
                "git push -q origin HEAD:refs/heads/a +HEAD:refs/heads/checkpoint/x",
                "git push origin '+HEAD:refs/heads/checkpoint/x'", "git push origin HEAD:+refs/heads/x",
                "git push origin HEAD:refs/heads/checkpoint/x --force-if-includes",
                "git push --force-if-includes --force-with-lease origin x", "git push -uf origin x",
                "git push --mirror origin", "git push --prune origin refs/heads/*:refs/heads/*",
                "git push --all --prune origin", "git push --all origin",
                "git reset --hard origin/main", "git -C /elsewhere reset --hard",
                "git branch -D checkpoint/x", "git -C %s branch --delete x" % tree, "git tag -d v1",
                "git update-ref -d refs/heads/x"]:
            self.assertEqual(self.decision(command), "deny", command)

    def test_allowed_forms(self):
        tree = self.ROOT + "/pr500/gui_forms"
        for command in [
                "python3 %s wait --max 300 --until-change" % SCRIPT, "python3 %s --project %s lock f" % (SUSHIBUILD, self.ROOT),
                "gh pr view 500 -R malkuth-software/gui_forms --json headRefOid,mergeable", "gh pr checks 500",
                "gh run view 1 --log-failed", "gh run list -R o/r -L 5", "gh api repos/o/r/actions/jobs/1/logs",
                "git -C %s status --porcelain" % tree, "git -C %s diff --stat" % tree, "git log -1",
                "git -C %s add -A" % tree, "git -C %s commit -q -m fix" % tree,
                "git -C %s push origin HEAD:refs/heads/checkpoint/x" % tree,
                "git -C %s push origin HEAD:refs/heads/claude/rollup-1" % tree,
                "git -C /c/gui_forms worktree add -q --detach %s/pr500/gui_forms abc" % self.ROOT,
                "ssh -o BatchMode=yes m4mini 'cd /Volumes/Storage/sushici/gui_forms-500 && zsh .int/house-style.sh'",
                "rsync -rlpc --delete ./ m4mini:/Volumes/Storage/sushici/gui_forms-500/"]:
            self.assertEqual(self.decision(command), "allow", command)

    def test_no_deny_rule_ends_in_the_any_arguments_suffix(self):
        # A trailing ':*' means "any arguments" to Claude Code; on a push rule it would deny every push.
        self.assertEqual([rule for rule in self.deny + self.allow if rule.endswith(":*)")], [])

    def test_other_pushes_are_not_allowed(self):
        tree = self.ROOT + "/pr500/gui_forms"
        self.assertEqual(self.decision("git -C %s push origin HEAD:refs/heads/main" % tree), "ask")
        self.assertEqual(self.decision("rsync -a ./ m4mini:/Volumes/Storage/gui_forms_integration/x/"), "ask")

    def test_prepare_writes_the_settings_file(self):
        root = tempfile.mkdtemp(prefix="sushici-perm-")
        self.addCleanup(shutil.rmtree, root, True)
        path = sushici.write_permissions(root, {"prs": {}})
        self.assertEqual(path, os.path.join(root, ".claude", "settings.json"))
        settings = json.loads(read_text(path))
        self.assertIn("Bash(gh pr merge*)", settings["permissions"]["deny"])


if __name__ == "__main__":
    unittest.main()
