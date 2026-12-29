"""Tests for the live-job registry (gf_jobs, served by gf_cache_server at /jobs).

Run on the runner box: python3 -B -m unittest -v test_gf_jobs
"""

import http.client
import json
import shutil
import tempfile
import threading
import time
import unittest

import gf_cache_server as gcs
import gf_jobs

SECRET = b"0123456789abcdef-test"


class JobsCase(unittest.TestCase):
    max_held = 2

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="gfjobs-")
        cfg = gcs.Config(root=self.tmp, cap=1 << 30, secret=SECRET, upstream="http://127.0.0.1:9",
                         default_branch="refs/heads/main", hold_minutes=20, max_held=self.max_held)
        self.srv = gcs.make_server("127.0.0.1:0", cfg)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def call(self, method, path, body=None, job=None, admin=False, raw=False):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        headers = {"Content-Type": "application/json"}
        if job:
            headers["X-GF-Job-Token"] = gf_jobs.job_token(SECRET, job)
        if admin:
            headers["X-GF-Admin"] = gf_jobs.admin_token(SECRET)
        conn.request(method, "/jobs" + path, None if body is None else json.dumps(body), headers)
        r = conn.getresponse()
        data = r.read().decode()
        conn.close()
        if raw:
            return r.status, data
        return r.status, (json.loads(data) if data else {})

    def start(self, job, head="h1", pr=7, matrix='{"leg":"debug"}'):
        meta = {"repo": "org/stxlib", "pr": pr, "head": head, "workflow": ".github/workflows/ci.yml",
                "job": "linux", "matrix": matrix}
        self.assertEqual(self.call("POST", "/%s/report" % job, {"type": "start", "meta": meta}, job=job)[0], 200)
        return meta

    def fail_phase(self, job, errors):
        self.call("POST", "/%s/report" % job, {"type": "phase-begin", "seq": 1, "kind": "compile",
                                               "name": "compile build"}, job=job)
        self.call("POST", "/%s/report" % job, {"type": "phase-end", "seq": 1, "kind": "compile",
                                               "name": "compile build", "rc": 1, "errors": errors}, job=job)

    def events(self, since=0, kind=None):
        q = "?once=1&since=%d" % since + ("&type=" + kind if kind else "")
        status, data = self.call("GET", "/events" + q, raw=True)
        self.assertEqual(status, 200)
        return [json.loads(l) for l in data.splitlines() if l]


class TestHoldClass(JobsCase):
    """A failed job holds, appears in /jobs, is released."""

    def test_failed_job_holds_lists_and_releases(self):
        self.start("nuc-1-a")
        self.fail_phase("nuc-1-a", [{"kind": "compile", "file": "a.cpp", "line": 3, "message": "x"}])
        before = time.time()
        st, got = self.call("POST", "/nuc-1-a/hold", {"failed_step": "build"}, job="nuc-1-a")
        after = time.time()
        self.assertTrue(got["granted"])
        # 20 minutes from when the hold was granted: between the request's start and end,
        # however long it took (a +-5 s window around the check's own time was a time bound).
        self.assertGreaterEqual(got["deadline"], before + 20 * 60 - 1)
        self.assertLessEqual(got["deadline"], after + 20 * 60 + 1)
        st, listing = self.call("GET", "")
        (j,) = listing["jobs"]
        self.assertEqual((j["id"], j["state"], j["errors"], j["failed_step"]), ("nuc-1-a", "holding", 1, "build"))
        self.assertEqual(listing["held"], 1)
        # The hold loop's long poll wakes on the release.
        out = {}
        t = threading.Thread(target=lambda: out.update(self.call("GET", "/nuc-1-a/poll?wait=10", job="nuc-1-a")[1]))
        t.start()
        time.sleep(0.3)
        self.assertEqual(self.call("POST", "/nuc-1-a/command", {"cmd": "release"}, admin=True)[0], 200)
        t.join(5)
        self.assertEqual([c["cmd"] for c in out["commands"]], ["release"])
        self.assertEqual(self.call("GET", "")[1]["held"], 0)

    def test_writes_need_the_jobs_own_token(self):
        self.start("nuc-1-a")
        st, _ = self.call("POST", "/nuc-1-a/report", {"type": "log", "lines": ["x"]}, job="nuc-2-b")
        self.assertEqual(st, 403)
        st, _ = self.call("POST", "/nuc-1-a/command", {"cmd": "release"}, job="nuc-1-a")
        self.assertEqual(st, 403)

    def test_host_limit_refuses_a_third_hold(self):
        for n in "abc":
            self.start("nuc-1-" + n)
        self.assertTrue(self.call("POST", "/nuc-1-a/hold", {}, job="nuc-1-a")[1]["granted"])
        self.assertTrue(self.call("POST", "/nuc-1-b/hold", {}, job="nuc-1-b")[1]["granted"])
        got = self.call("POST", "/nuc-1-c/hold", {}, job="nuc-1-c")[1]
        self.assertFalse(got["granted"])
        self.assertIn("limit", got["reason"])

    def test_hold_times_out(self):
        self.start("nuc-1-a")
        self.call("POST", "/nuc-1-a/hold", {}, job="nuc-1-a")
        self.srv.jobs.jobs["nuc-1-a"]["hold"]["deadline"] = time.time() - 1
        st, listing = self.call("GET", "")
        self.assertEqual(listing["jobs"][0]["state"], "released")
        self.assertEqual(self.events(kind="released")[0]["reason"], "hold timeout")


class TestHilltopClass(JobsCase):
    """Errors accumulate to the end of a phase and arrive as one event."""

    def test_two_errors_one_event(self):
        self.start("nuc-1-a")
        errors = [{"kind": "compile", "file": "src/a.cpp", "line": 3, "message": "use of undeclared identifier"},
                  {"kind": "compile", "file": "src/b.cpp", "line": 9, "message": "expected ';'"}]
        self.fail_phase("nuc-1-a", errors)
        (ev,) = self.events(kind="hilltop")
        self.assertEqual([e["file"] for e in ev["errors"]], ["src/a.cpp", "src/b.cpp"])
        self.assertEqual((ev["job"], ev["phase"], ev["rc"]), ("nuc-1-a", "compile build", 1))

    def test_sse_stream_pushes_the_hilltop(self):
        self.start("nuc-1-a")
        got = []

        def listen():
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", "/jobs/events?type=hilltop")
            r = conn.getresponse()
            for raw in r:
                line = raw.decode().strip()
                if line.startswith("data: "):
                    got.append(json.loads(line[6:]))
                    return
        t = threading.Thread(target=listen, daemon=True)
        t.start()
        time.sleep(0.3)
        self.fail_phase("nuc-1-a", [{"kind": "compile", "file": "a.cpp", "line": 1, "message": "m"}])
        t.join(5)
        self.assertEqual(got[0]["type"], "hilltop")

    def test_green_phase_is_no_hilltop(self):
        self.start("nuc-1-a")
        self.call("POST", "/nuc-1-a/report", {"type": "phase-end", "seq": 1, "name": "compile", "rc": 0,
                                              "errors": []}, job="nuc-1-a")
        self.assertEqual(self.events(kind="hilltop"), [])


class TestHandoffClass(JobsCase):
    """A new run's job takes the held job's result for its head instead of building."""

    def test_no_live_job_builds(self):
        meta = self.start("nuc-2-new", head="h2")
        got = self.call("POST", "/handoff", {"job_id": "nuc-2-new", "meta": meta, "head": "h2"}, job="nuc-2-new")[1]
        self.assertEqual(got["action"], "build")

    def test_held_job_adopts_then_reports(self):
        self.start("nuc-1-old", head="h1")
        self.call("POST", "/nuc-1-old/hold", {"complete_if_green": True}, job="nuc-1-old")
        meta = self.start("nuc-2-new", head="h2")
        ask = lambda: self.call("POST", "/handoff", {"job_id": "nuc-2-new", "meta": meta, "head": "h2"},
                                job="nuc-2-new")[1]
        self.assertEqual(ask()["action"], "wait")
        self.assertEqual(ask()["action"], "wait")
        poll = self.call("GET", "/nuc-1-old/poll", job="nuc-1-old")[1]
        self.assertEqual([(c["cmd"], c["sha"]) for c in poll["commands"]], [("adopt", "h2")])  # queued once
        self.call("POST", "/nuc-1-old/report", {"type": "state", "state": "adopting"}, job="nuc-1-old")
        self.assertEqual(ask()["action"], "wait")
        self.call("POST", "/nuc-1-old/report", {"type": "result", "head": "h2", "result": "success",
                                                "complete": True, "rebuilt": ["b.o"]}, job="nuc-1-old")
        got = ask()
        self.assertEqual((got["action"], got["result"], got["live"]), ("report", "success", "nuc-1-old"))
        self.assertEqual(self.srv.jobs.jobs["nuc-1-old"]["state"], "released")

    def test_green_but_partial_builds(self):
        self.start("nuc-1-old", head="h1")
        self.call("POST", "/nuc-1-old/hold", {}, job="nuc-1-old")
        self.call("POST", "/nuc-1-old/report", {"type": "result", "head": "h2", "result": "success",
                                                "complete": False}, job="nuc-1-old")
        meta = self.start("nuc-2-new", head="h2")
        got = self.call("POST", "/handoff", {"job_id": "nuc-2-new", "meta": meta, "head": "h2"}, job="nuc-2-new")[1]
        self.assertEqual(got["action"], "build")

    def test_other_matrix_leg_is_another_key(self):
        self.start("nuc-1-old", head="h1", matrix='{"leg":"asan"}')
        self.call("POST", "/nuc-1-old/hold", {}, job="nuc-1-old")
        meta = self.start("nuc-2-new", head="h2", matrix='{"leg":"debug"}')
        got = self.call("POST", "/handoff", {"job_id": "nuc-2-new", "meta": meta, "head": "h2"}, job="nuc-2-new")[1]
        self.assertEqual(got["action"], "build")

    def test_failure_is_reported_with_errors(self):
        self.start("nuc-1-old", head="h1")
        self.call("POST", "/nuc-1-old/hold", {}, job="nuc-1-old")
        self.fail_phase("nuc-1-old", [{"kind": "compile", "file": "a.cpp", "line": 2, "message": "bad"}])
        self.call("POST", "/nuc-1-old/report", {"type": "result", "head": "h2", "result": "failure"}, job="nuc-1-old")
        meta = self.start("nuc-2-new", head="h2")
        got = self.call("POST", "/handoff", {"job_id": "nuc-2-new", "meta": meta, "head": "h2"}, job="nuc-2-new")[1]
        self.assertEqual((got["action"], got["result"], got["errors"][0]["file"]), ("report", "failure", "a.cpp"))


class TestRestartClass(JobsCase):
    def test_unknown_job_is_404_so_the_agent_registers_again(self):
        st, got = self.call("POST", "/nuc-9-x/report", {"type": "log", "lines": []}, job="nuc-9-x")
        self.assertEqual(st, 404)

    def test_cache_routes_still_served(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", "/twirp/github.actions.results.api.v1.CacheService/Nope", "{}")
        self.assertEqual(conn.getresponse().status, 404)


if __name__ == "__main__":
    unittest.main()
