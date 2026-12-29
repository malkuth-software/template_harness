"""Unit tests for check_loop_branches.py: the classes, once per AST reader backend, and decisions.

The class tests run once per backend that is available (json needs clang++
on PATH, libclang the pinned LLVM's bindings); with
HARNESS_AST_READER=libclang a missing libclang fails the run instead of
skipping it, as in test_clang_ast.py.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import tempfile
import unittest

import harness_testing
import check_loop_branches as branches
import clang_ast_libclang

CLANG: str | None = shutil.which("clang++")
LIBCLANG_REQUIRED: bool = os.environ.get("HARNESS_AST_READER", "") == "libclang"
LIBCLANG_PROBLEM: str = clang_ast_libclang.load_problem() if CLANG is not None or LIBCLANG_REQUIRED else "no clang++"

SAMPLE: str = """
struct Buffer {
    int* values;
    int count;
    int size() const { return count; }
};
bool accept(int value);

int sum(Buffer& buffer, bool scaled, int limit) {
    int total = 0;
    for (int index = 0; index < buffer.size(); ++index) {
        if (scaled) total += 2;
        if (index == 0) continue;
        if (index % 2 == 1) total += 1;
        if (buffer.values[index] > limit) return -1;
        if (buffer.values[index] == 7) break;
        total += buffer.values[index] > 3 ? 1 : 0;
        bool ok = total > 2 && buffer.values[index] < 9;
        switch (buffer.values[index]) { case 1: total += 1; break; default: break; }
        if (accept(index)) total += 1;
        if (ok) total += 1;
    }
    int at = 0;
    while (at < limit) {
        if (at + 1 == limit) total += 1;
        ++at;
    }
    int items[3] = {1, 2, 3};
    for (int value : items) {
        if (value == limit) total += value;
    }
    return total;
}
"""


EXPECTED: dict[str, str] = {
    "scaled": "invariant",
    "index == 0": "edge",
    "index % 2 == 1": "edge",
    "buffer.values[index] > limit": "validation",
    "buffer.values[index] == 7": "control",
    "buffer.values[index] > 3": "data",
    "total > 2 && buffer.values[index] < 9": "data",
    "buffer.values[index]": "data",
    "accept(index)": "data",
    "ok": "data",
    "at + 1 == limit": "edge",
    "value == limit": "data",
}


class ClassChecks:
    """The classes of SAMPLE's branches through one backend (`reader`)."""
    reader: str = ""

    def test_each_class(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory).resolve()
            (root / "src").mkdir()
            source: Path = root / "src" / "sample.cpp"
            source.write_text(SAMPLE, encoding="utf-8")
            entry: dict = {"directory": str(root), "file": "src/sample.cpp",
                           "command": f"{CLANG or 'clang++'} -std=c++20 -c src/sample.cpp"}
            job: branches.UnitJob = branches.UnitJob(entry, root.as_posix(), ("src",), self.reader)
            branches.DONE.clear()
            records: list[dict] = branches.analyse_unit(job)
        found: dict[str, str] = {}
        reasons: dict[str, str] = {}
        record: dict
        for record in records:
            found[record["condition"]] = record["cls"]
            reasons[record["condition"]] = record["reason"]
            self.assertEqual(record["path"], "src/sample.cpp")
            self.assertEqual(record["function"], "sum")
        self.assertEqual(found, EXPECTED)
        self.assertIn("stride", reasons["index % 2 == 1"])
        self.assertIn("fixed bounds", reasons["index == 0"])


@unittest.skipIf(CLANG is None, "needs clang++ on PATH")
class JsonClassTests(ClassChecks, unittest.TestCase):
    reader = "json"


@unittest.skipIf(bool(LIBCLANG_PROBLEM) and not LIBCLANG_REQUIRED, "libclang: " + LIBCLANG_PROBLEM)
class LibclangClassTests(ClassChecks, unittest.TestCase):
    reader = "libclang"


class PseudoFileTests(unittest.TestCase):
    """Entries and nodes that name no file on disk are skipped, never opened; real ones are kept."""

    def test_unit_jobs_skip_pseudo_and_missing_files(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory).resolve()
            first: str = branches.hunt.FIRST_PARTY[0]
            (root / first).mkdir()
            (root / first / "real.cpp").write_text("int f() { return 0; }\n", encoding="utf-8")
            entries: list[dict] = [
                {"directory": str(root), "file": "<built-in>", "command": "clang++ -c <built-in>"},
                {"directory": str(root / first), "file": "<command line>", "command": "clang++"},
                {"directory": str(root), "file": first + "/missing.cpp", "command": "clang++ -c missing.cpp"},
                {"directory": str(root), "file": first + "/real.cpp", "command": "clang++ -c real.cpp"},
            ]
            jobs: list[branches.UnitJob] = branches.unit_jobs(entries, root, [])
        self.assertEqual([job.entry["file"] for job in jobs], [first + "/real.cpp"])

    def test_nodes_of_pseudo_files_are_not_read(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory).resolve()
            real: Path = root / "real.cpp"
            real.write_text("for (;;) {}\n", encoding="utf-8")
            analysis: branches.UnitAnalysis = branches.UnitAnalysis(root, branches.clang_ast.SourceText())
            name: str
            for name in ("<built-in>", "<command line>", "<scratch space>", "gone.cpp"):
                loop: branches.Node = branches.Node("ForStmt", (root / name).as_posix(), 0, 3, False)
                analysis.visit(loop, [])
            self.assertEqual((analysis.loop_stack, analysis.files, analysis.findings), ([], set(), []))
            # The control: a loop in a real file is taken.
            analysis.visit(branches.Node("ForStmt", real.as_posix(), 0, 3, False), [])
            self.assertEqual(len(analysis.loop_stack), 1)
            self.assertEqual(analysis.files, {real.as_posix()})

    def test_source_text_of_pseudo_files_is_empty(self) -> None:
        # Every reader of node text (the AST converter's literals included) goes through
        # SourceText: a pseudo-file joined to the build directory reads as empty, never opened.
        with tempfile.TemporaryDirectory() as directory:
            root: Path = Path(directory).resolve()
            real: Path = root / "real.cpp"
            real.write_text("int x = 42;\n", encoding="utf-8")
            source: branches.clang_ast.SourceText = branches.clang_ast.SourceText()
            name: str
            for name in ("<built-in>", "<command line>", "<scratch space>", "gone.cpp"):
                self.assertEqual(source.text((root / name).as_posix(), 0, 4), "")
            # The control: a real file's text is read.
            self.assertEqual(source.text(real.as_posix(), 8, 10), "42")


class DecisionTests(unittest.TestCase):
    def test_decisions_match_by_path_function_and_condition(self) -> None:
        decisions: list[branches.Decision] = [branches.Decision("src/a.cpp", "f", "x > 0", "keep", "the point")]
        record: dict = {"path": "src/a.cpp", "function": "f", "condition": "x  >  0"}
        self.assertIsNotNone(branches.decided(record, decisions))
        record["condition"] = "x > 1"
        self.assertIsNone(branches.decided(record, decisions))


if __name__ == "__main__":
    unittest.main()
