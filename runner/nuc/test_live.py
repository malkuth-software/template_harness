"""Tests for the live-job agent's pure parts and the routing editor.

Run on the runner box: python3 -B -m unittest -v test_live
(the container behaviour is livetest/run.sh's).
"""

import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("gf_live", os.path.join(HERE, "live", "gf_live.py"))
gf_live = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gf_live)
sys.path.insert(0, HERE)
import route_live  # noqa: E402

NINJA_TWO_ERRORS = """\
[1/4] Building CXX object CMakeFiles/demo.dir/a.cpp.o
FAILED: CMakeFiles/demo.dir/a.cpp.o
/usr/lib/llvm-23/bin/clang++ -c /w/src/a.cpp -o CMakeFiles/demo.dir/a.cpp.o
/w/src/a.cpp:3:12: error: use of undeclared identifier 'nope'
    3 |     return nope;
      |            ^
1 error generated.
[2/4] Building CXX object CMakeFiles/demo.dir/b.cpp.o
FAILED: [code=1] CMakeFiles/demo.dir/b.cpp.o
/usr/lib/llvm-23/bin/clang++ -c /w/src/b.cpp -o CMakeFiles/demo.dir/b.cpp.o
\x1b[1m/w/src/b.cpp:7:2: \x1b[0;1;31merror: \x1b[0mexpected ';' after expression\x1b[0m
/w/src/b.cpp:7:2: error: expected ';' after expression
1 error generated.
[3/4] Building CXX object CMakeFiles/demo.dir/c.cpp.o
ninja: build stopped: subcommands failed.
"""


class TestParserClass(unittest.TestCase):
    def parse(self, text, cwd="/w/build"):
        os.environ["GITHUB_WORKSPACE"] = "/w"
        p = gf_live.ErrorParser(cwd)
        for line in text.splitlines(keepends=True):
            p.feed(line)
        return p, p.finish()

    def test_two_compile_errors_two_files(self):
        p, errors = self.parse(NINJA_TWO_ERRORS)
        compile_ = [e for e in errors if e["kind"] == "compile"]
        self.assertEqual([(e["file"], e["line"], e["col"]) for e in compile_], [("src/a.cpp", 3, 12), ("src/b.cpp", 7, 2)])
        self.assertEqual(compile_[1]["target"], "CMakeFiles/demo.dir/b.cpp.o")
        self.assertEqual(len([e for e in errors if e["kind"] == "ninja"]), 2)
        self.assertEqual(len(p.edges), 3)

    def test_linker_error_keeps_references(self):
        _, errors = self.parse("ld.lld: error: undefined symbol: foo()\n>>> referenced by a.cpp:4\n"
                               ">>>               a.cpp.o:(main)\nclang++: error: linker command failed\n")
        self.assertEqual(errors[0]["kind"], "link")
        self.assertEqual(errors[0]["referenced_by"], ["a.cpp:4"])

    def test_cmake_error_with_message(self):
        _, errors = self.parse("CMake Error at CMakeLists.txt:12 (find_package):\n  Could not find Foo\n\n"
                               "-- Configuring incomplete\n", cwd="/w")
        self.assertEqual((errors[0]["kind"], errors[0]["file"], errors[0]["line"]), ("cmake", "CMakeLists.txt", 12))
        self.assertIn("Could not find Foo", errors[0]["message"])

    def test_ctest_failures(self):
        _, errors = self.parse("The following tests FAILED:\n\t  3 - vocab (Failed)\n\t 11 - tsan_a (Timeout)\n"
                               "Errors while running CTest\n")
        self.assertEqual([(e["test"], e["message"]) for e in errors], [("vocab", "Failed"), ("tsan_a", "Timeout")])


class TestShimClass(unittest.TestCase):
    def test_what_is_a_phase(self):
        k = gf_live.phase_kind
        self.assertEqual(k("ninja", ["-C", "build"]), "compile")
        self.assertIsNone(k("ninja", ["-t", "compdb"]))
        self.assertEqual(k("cmake", ["-S", ".", "-B", "build", "-G", "Ninja"]), "configure")
        self.assertIsNone(k("cmake", ["--build", "build"]))
        self.assertIsNone(k("cmake", ["-E", "copy", "a", "b"]))
        self.assertEqual(k("ctest", ["--test-dir", "build"]), "test")
        self.assertIsNone(k("ctest", ["-N"]))

    def test_keep_going(self):
        self.assertEqual(gf_live.ninja_args(["-C", "b"]), ["-k", "0", "-C", "b"])
        self.assertEqual(gf_live.ninja_args(["-k", "3"]), ["-k", "3"])


class TestPhaseMapClass(unittest.TestCase):
    steps = [{"action": "setup", "env": {}}, {"action": "build", "env": {}}, {"action": "test", "env": {}}]

    def test_source_change_reruns_every_step_through_the_failed_one_without_configure(self):
        plan = gf_live.plan_for(["src/a.cpp"], self.steps, "build")
        self.assertEqual(([s["action"] for s in plan["steps"]], plan["configure"]), (["setup", "build"], False))

    def test_every_earlier_step_reruns_whatever_changed(self):
        # The class: a result for a new head is made of the job's own steps. Whatever the change (none,
        # sources, data, a script a step reads), every captured step up to the failed one reruns, so a
        # compile is never taken from the old head. The negative control: a step after the failed one is
        # not the plan's (the hold judges it), so the plan is not "everything" by accident.
        for paths in ([], ["src/a.cpp"], ["tests/data/x.bin"], ["tools/run_tests.py"], ["CMakeLists.txt"]):
            with self.subTest(paths=paths):
                plan = gf_live.plan_for(paths, self.steps, "test")
                self.assertEqual([s["action"] for s in plan["steps"]], ["setup", "build", "test"])
                plan = gf_live.plan_for(paths, self.steps, "build")
                self.assertNotIn("test", [s["action"] for s in plan["steps"]])

    def test_cmake_change_reruns_configure(self):
        self.assertTrue(gf_live.plan_for(["src/CMakeLists.txt"], self.steps, "build")["configure"])
        self.assertTrue(gf_live.plan_for(["cmake/llvm.cmake"], self.steps, "build")["configure"])
        self.assertTrue(gf_live.plan_for(["toolchain.lock"], self.steps, "build")["configure"])



class TestSmallClass(unittest.TestCase):
    """publish takes only SushiBuild's small class: one-file, in-place, short fixes, at most three."""

    def setUp(self):
        import subprocess
        self.run_ = lambda *a: subprocess.run(["git", "-C", self.repo, "-c", "user.name=t", "-c",
                                               "user.email=t@localhost"] + list(a), check=True,
                                              capture_output=True, text=True).stdout.strip()
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = self.tmp.name
        self.run_("init", "-q")
        for name in ("a.cpp", "b.cpp"):
            with open(os.path.join(self.repo, name), "w") as f:
                f.write("\n".join("line %d" % i for i in range(100)) + "\n")
        self.run_("add", "-A")
        self.run_("commit", "-qm", "base")
        self.base = self.run_("rev-parse", "HEAD")

    def tearDown(self):
        self.tmp.cleanup()

    def commit(self, edits, add=None):
        for name, (old, new) in edits.items():
            path = os.path.join(self.repo, name)
            with open(path) as f:
                text = f.read()
            with open(path, "w") as f:
                f.write(text.replace(old, new))
        if add:
            with open(os.path.join(self.repo, add), "w") as f:
                f.write("new\n")
            self.run_("add", add)
        self.run_("commit", "-qam", "fix")
        return {"sha": self.run_("rev-parse", "HEAD")}

    def test_one_file_fixes_pass(self):
        fixes = [self.commit({"a.cpp": ("line 3\n", "line three\n")}),
                 self.commit({"b.cpp": ("line 9\n", "line nine\n")})]
        self.assertEqual(gf_live.small_class(self.repo, self.base, fixes), [])

    def test_two_files_in_one_fix_refused(self):
        fixes = [self.commit({"a.cpp": ("line 3\n", "x\n"), "b.cpp": ("line 3\n", "x\n")})]
        self.assertIn("changes 2 files", gf_live.small_class(self.repo, self.base, fixes)[0])

    def test_long_or_new_file_refused(self):
        long_fix = self.commit({"a.cpp": ("line 1\n", "".join("n%d\n" % i for i in range(45)))})
        self.assertIn("lines", gf_live.small_class(self.repo, self.base, [long_fix])[0])
        added = self.commit({}, add="c.cpp")
        self.assertIn("adds", " ".join(gf_live.small_class(self.repo, self.base, [added])))

    def test_four_fixes_refused(self):
        fixes = [self.commit({"a.cpp": ("line %d\n" % i, "x%d\n" % i)}) for i in (1, 2, 3, 4)]
        self.assertIn("at most 3", gf_live.small_class(self.repo, self.base, fixes)[0])


WORKFLOW = """\
name: ci
on: [pull_request]
jobs:
  hosted:
    runs-on: ubuntu-24.04
    steps:
      - run: echo hosted
  linux:
    runs-on: ${{ (github.event_name != 'pull_request') && vars.LINUX_X64_RUNNER || 'ubuntu-24.04' }}
    strategy:
      matrix:
        leg: [debug, asan]
    steps:
      - uses: actions/checkout@v7
      # the build
      - name: Build
        id: build
        run: |
          cmake -S . -B build -G Ninja
          ninja -C build
      - if: matrix.leg == 'asan'
        run: echo asan only
      - name: Upload
        if: >-
          always() &&
          github.event_name == 'push'
        uses: actions/upload-artifact@v4
        with:
          name: logs
    timeout-minutes: 30
  after:
    needs: linux
    runs-on: ubuntu-24.04
    steps:
      - run: echo after
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"), "needs bash and jq")
class TestForeignPullRequestClass(unittest.TestCase):
    """The job-started hook refuses every pull-request event whose head is
    another repository's, whatever the event's name, and lets the rest run."""

    REPO = "org/demo"

    def start(self, event_name, event):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "event.json")
            if event is not None:
                with open(path, "w") as f:
                    json.dump(event, f)
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GITHUB_EVENT_NAME": event_name,
                   "GITHUB_EVENT_PATH": path, "GITHUB_REPOSITORY": self.REPO}
            return subprocess.run(["bash", os.path.join(HERE, "live", "job-started.sh")], env=env,
                                  capture_output=True, text=True).returncode

    @staticmethod
    def pull(head):
        return {"pull_request": {"number": 5, "head": {"repo": {"full_name": head}}}}

    def test_every_pull_request_event_from_a_fork_is_refused(self):
        for name in ("pull_request", "pull_request_target", "pull_request_review", "pull_request_review_comment"):
            with self.subTest(event=name):
                self.assertEqual(self.start(name, self.pull("fork/demo")), 1)
                self.assertEqual(self.start(name, {"pull_request": {"head": {}}}), 1)
                self.assertEqual(self.start(name, None), 1)

    def test_own_pull_requests_and_other_events_run(self):
        self.assertEqual(self.start("pull_request", self.pull(self.REPO)), 0)
        for name in ("push", "workflow_dispatch", "schedule", "merge_group"):
            with self.subTest(event=name):
                self.assertEqual(self.start(name, {}), 0)


class TestRouteClass(unittest.TestCase):
    def test_routed_job_gets_handoff_ids_guards_and_hold(self):
        new, routed = route_live.route(WORKFLOW)
        self.assertEqual(routed, ["linux"])
        try:
            import yaml
        except ImportError:
            self.skipTest("no PyYAML")
        doc = yaml.safe_load(new)
        old = yaml.safe_load(WORKFLOW)
        self.assertEqual(doc["jobs"]["hosted"], old["jobs"]["hosted"])
        self.assertEqual(doc["jobs"]["after"], old["jobs"]["after"])
        self.assertEqual(doc["jobs"]["linux"]["timeout-minutes"], 30)
        steps = doc["jobs"]["linux"]["steps"]
        self.assertEqual(steps[0]["id"], "gf-live")
        self.assertEqual(steps[-1]["run"], "gf-hold")
        self.assertEqual([s.get("id") for s in steps[1:-1]], ["gf-s1", "build", "gf-s3", "gf-s4"])
        guard = route_live.GUARD
        self.assertEqual(steps[1]["if"], guard)
        self.assertEqual(steps[3]["if"].strip(), "%s && (matrix.leg == 'asan')" % guard)
        self.assertEqual(steps[4]["if"].strip(), "%s && (always() && github.event_name == 'push')" % guard)
        self.assertEqual(steps[2]["run"], old["jobs"]["linux"]["steps"][1]["run"])
        self.assertEqual(steps[4]["with"], {"name": "logs"})
        env = steps[-1]["env"]
        self.assertEqual(env["GF_LIVE_ALL"], "gf-s1 build gf-s3 gf-s4")
        # Gates under a matrix condition and under always() with more are work; nothing else is.
        self.assertEqual(env["GF_LIVE_ORDER"], "gf-s1 build gf-s3 gf-s4")
        self.assertIn("# the build", new)

    def test_only_failure_cancel_and_bare_always_steps_are_not_work(self):
        # The class: a step a green job would have run counts as work after the failed one, so a held
        # job's green rerun never stands for gates it skipped. The negative control: steps that run only
        # for a failure or a cancel, or under always() alone, are not work.
        work = ["matrix.leg == 'asan'", "!cancelled() && steps.build.outcome == 'success'",
                "success()", "always() && steps.build.outcome == 'success'", "github.event_name == 'push'"]
        not_work = ["failure()", "failure() && runner.environment == 'self-hosted'", "cancelled()", "always()",
                    " always() "]
        for condition in work:
            with self.subTest(condition=condition):
                self.assertTrue(route_live.work_condition(condition))
        for condition in not_work:
            with self.subTest(condition=condition):
                self.assertFalse(route_live.work_condition(condition))

    def test_idempotent(self):
        once, _ = route_live.route(WORKFLOW)
        twice, routed = route_live.route(once)
        self.assertEqual((twice, routed), (once, []))

    def test_every_routed_workflow_still_parses(self):
        """GF_ROUTE_SAMPLES: a directory of the repositories' routed workflows (the class: no edit breaks YAML)."""
        root = os.environ.get("GF_ROUTE_SAMPLES")
        if not root:
            self.skipTest("GF_ROUTE_SAMPLES not set")
        import yaml
        count = 0
        for dirpath, _dirs, files in os.walk(root):
            for f in files:
                if not f.endswith(".yml"):
                    continue
                with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                    text = fh.read()
                new, routed = route_live.route(text)
                if not routed:
                    continue
                old_doc, doc = yaml.safe_load(text), yaml.safe_load(new)
                for name in routed:
                    count += 1
                    a, b = old_doc["jobs"][name], doc["jobs"][name]
                    self.assertEqual({k: v for k, v in a.items() if k != "steps"},
                                     {k: v for k, v in b.items() if k != "steps"}, (f, name))
                    self.assertEqual(len(b["steps"]), len(a["steps"]) + 2, (f, name))
                    for sa, sb in zip(a["steps"], b["steps"][1:-1]):
                        self.assertEqual({k: v for k, v in sa.items() if k not in ("id", "if")},
                                         {k: v for k, v in sb.items() if k not in ("id", "if")}, (f, name))
                        self.assertIn(route_live.GUARD, sb["if"], (f, name))
                        if "id" in sa:
                            self.assertEqual(sa["id"], sb["id"])
                    self.assertEqual(route_live.route(new)[1], [], (f, name))
        print("routed jobs checked:", count)


class TestSlotCpusetClass(unittest.TestCase):
    """gf-runner-slot's CPU shares over core topologies: every slot gets whole cores (all their hardware
    threads), the shares are equal and disjoint, and a slot outside the count gets none."""

    def cpuset(self, topology, slot, count):
        """topology: (cpu, socket, core) rows as lscpu -p prints them; the slot's CPUs, or None."""
        script = open(os.path.join(HERE, "gf-runner-slot")).read()
        start = script.index("slot_cpuset() {")
        function = script[start:script.index("\n}\n", start) + 3]
        with tempfile.TemporaryDirectory() as directory:
            lscpu = os.path.join(directory, "lscpu")
            with open(lscpu, "w") as out:
                out.write("#!/bin/sh\necho '# CPU,Socket,Core'\n")
                for row in topology:
                    out.write("echo '%d,%d,%d'\n" % row)
            os.chmod(lscpu, 0o755)
            env = dict(os.environ, PATH=directory + os.pathsep + os.environ["PATH"])
            done = subprocess.run(["bash", "-c", function + 'slot_cpuset "$1" "$2"', "-", str(slot), str(count)],
                                  capture_output=True, text=True, env=env)
        if done.returncode != 0:
            return None
        return [int(cpu) for cpu in done.stdout.strip().split(",")]

    TOPOLOGIES = {
        "nuc, siblings n and n+4": [(cpu, 0, cpu % 4) for cpu in range(8)],
        "siblings adjacent": [(cpu, 0, cpu // 2) for cpu in range(8)],
        "no hyperthreads": [(cpu, 0, cpu) for cpu in range(6)],
        "two sockets, core ids repeat": [(cpu, cpu // 8, (cpu % 8) % 4) for cpu in range(16)],
    }

    def test_the_nuc_split(self):
        nuc = self.TOPOLOGIES["nuc, siblings n and n+4"]
        self.assertEqual(self.cpuset(nuc, 1, 2), [0, 1, 4, 5])
        self.assertEqual(self.cpuset(nuc, 2, 2), [2, 3, 6, 7])

    def test_shares_are_whole_equal_and_disjoint(self):
        for name, topology in self.TOPOLOGIES.items():
            core_of = {cpu: (socket, core) for cpu, socket, core in topology}
            cores = len(set(core_of.values()))
            for count in range(1, cores + 1):
                taken = set()
                sizes = set()
                for slot in range(1, count + 1):
                    cpus = self.cpuset(topology, slot, count)
                    self.assertIsNotNone(cpus, (name, slot, count))
                    mine = {core_of[cpu] for cpu in cpus}
                    whole = {cpu for cpu, socket, core in topology if (socket, core) in mine}
                    self.assertEqual(set(cpus), whole, (name, slot, count))
                    self.assertFalse(taken & set(cpus), (name, slot, count))
                    taken |= set(cpus)
                    sizes.add(len(mine))
                self.assertEqual(len(sizes), 1, (name, count))

    def test_the_small_slot(self):
        t = self.TOPOLOGIES
        # The NUC: no core left over, so the last core, shared with slot 2.
        self.assertEqual(self.cpuset(t["nuc, siblings n and n+4"], "small", 2), [3, 7])
        self.assertEqual(self.cpuset(t["siblings adjacent"], "small", 2), [6, 7])
        # Six cores in two slots leave none; in four slots, two cores over go to it alone.
        self.assertEqual(self.cpuset(t["no hyperthreads"], "small", 2), [5])
        self.assertEqual(self.cpuset(t["no hyperthreads"], "small", 4), [4, 5])
        # Eight cores on two sockets in three slots: the two cores over, every thread of each.
        two = t["two sockets, core ids repeat"]
        small = self.cpuset(two, "small", 3)
        numbered = set().union(*(self.cpuset(two, slot, 3) for slot in (1, 2, 3)))
        self.assertEqual(len(small), 4)
        self.assertFalse(set(small) & numbered)

    def test_a_slot_outside_the_count_is_not_pinned(self):
        nuc = self.TOPOLOGIES["nuc, siblings n and n+4"]
        self.assertIsNone(self.cpuset(nuc, 3, 2))
        self.assertIsNone(self.cpuset(nuc, 0, 2))
        self.assertIsNone(self.cpuset(nuc, 1, 5))



if __name__ == "__main__":
    unittest.main()
