import contextlib
import datetime
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import record_failures  # noqa: E402
from bpc import failures  # noqa: E402

BUILDER = "b" * 64
DAY = datetime.date(2026, 10, 6)
TARGET = "release/bioconductor"


def record(count, last, builder=BUILDER):
    return {"failures": count, "last": last, "builder": builder}


class PolicyTest(unittest.TestCase):
    def test_wait_doubles_up_to_the_maximum(self):
        self.assertEqual([failures.wait_days(n) for n in (1, 2, 3, 4, 5, 6, 40)],
                         [1, 2, 4, 8, 16, 16, 16])

    def test_due(self):
        self.assertFalse(failures.due(record(1, "2026-10-06"), BUILDER, DAY))
        self.assertTrue(failures.due(record(1, "2026-10-05"), BUILDER, DAY))
        self.assertFalse(failures.due(record(3, "2026-10-03"), BUILDER, DAY))
        self.assertTrue(failures.due(record(3, "2026-10-02"), BUILDER, DAY))

    def test_builder_change_is_due_at_once(self):
        self.assertTrue(failures.due(record(9, "2026-10-06"), "c" * 64, DAY))


class RecordTest(unittest.TestCase):
    def test_failures_are_counted_and_successes_clear(self):
        state = failures.empty()
        failures.record(state, TARGET, [{"key": "package:a", "status": "failed"},
                                        {"key": "package:b", "status": "failed"}], BUILDER, DAY)
        later = DAY + datetime.timedelta(days=1)
        failures.record(state, TARGET, [{"key": "package:a", "status": "failed"},
                                        {"key": "package:b", "status": "built"},
                                        {"key": "package:c", "status": "unresolved"},
                                        {"key": "bad key\n", "status": "failed"}], BUILDER, later)
        self.assertEqual(state["targets"], {TARGET: {"package:a": record(2, "2026-10-07")}})
        failures.record(state, TARGET, [{"key": "package:a", "status": "copied"}], BUILDER, later)
        self.assertEqual(state["targets"], {})

    def test_deferred_items_keep_their_record(self):
        state = {"schema": 1, "targets": {TARGET: {"package:a": record(1, "2026-10-05")}}}
        failures.record(state, TARGET, [{"key": "package:a", "status": "deferred"},
                                        {"key": "package:b", "status": "deferred"}], BUILDER, DAY)
        self.assertEqual(state["targets"], {TARGET: {"package:a": record(1, "2026-10-05")}})

    def test_prune_drops_old_records(self):
        state = {"schema": 1, "targets": {TARGET: {"package:a": record(5, "2026-07-01"),
                                                   "package:b": record(5, "2026-09-01")}}}
        failures.prune(state, DAY)
        self.assertEqual(list(state["targets"][TARGET]), ["package:b"])

    def test_round_trip(self):
        state = {"schema": 1, "targets": {TARGET: {"combo:434da92b86a4178f": record(1, "2026-10-06")}}}
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "failures.json"
            path.write_text(failures.dump(state))
            self.assertEqual(failures.load(path), state)
            self.assertEqual(failures.load(Path(tmp) / "absent.json"), failures.empty())

    def test_invalid_files(self):
        cases = [
            [],
            {"schema": 2, "targets": {}},
            {"schema": 1, "targets": {"release/conda": {}}},
            {"schema": 1, "targets": {TARGET: {"../x": record(1, "2026-10-06")}}},
            {"schema": 1, "targets": {TARGET: {"package:a": record(0, "2026-10-06")}}},
            {"schema": 1, "targets": {TARGET: {"package:a": record(1, "yesterday")}}},
            {"schema": 1, "targets": {TARGET: {"package:a": record(1, "2026-10-06", "x")}}},
            {"schema": 1, "targets": {TARGET: {"package:a": {**record(1, "2026-10-06"), "extra": 1}}}},
        ]
        for raw in cases:
            with self.subTest(raw=raw), self.assertRaises(failures.FailuresError):
                failures.parse(raw)


class RecordFailuresScriptTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "plan").mkdir()
        (self.tmp / "plan" / "plan.json").write_text(json.dumps({
            "matrix": [{"batch": 1, "target": TARGET}, {"batch": 2, "target": "devel/bioconductor"}],
            "summary": {"builder": BUILDER}}))
        (self.tmp / "results").mkdir()
        self.state = self.tmp / "state" / "failures.json"
        self.state.parent.mkdir()

    def run_script(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), mock.patch.object(failures, "today", return_value=DAY):
            code = record_failures.main(["--state", str(self.state), "--plan", str(self.tmp / "plan"),
                                         "--results", str(self.tmp / "results")])
        return code, stderr.getvalue()

    def test_records_failures_per_target(self):
        self.state.write_text(failures.dump({"schema": 1, "targets": {
            TARGET: {"package:limma": record(1, "2026-10-05")}}}))
        (self.tmp / "results" / "results-1.json").write_text(json.dumps([
            {"key": "package:limma", "status": "failed"}, {"key": "package:DESeq2", "status": "built"}]))
        (self.tmp / "results" / "results-2.json").write_text(json.dumps([
            {"key": "package:limma", "status": "failed"}]))
        (self.tmp / "results" / "results-9.json").write_text("[]")
        code, stderr = self.run_script()
        self.assertEqual(code, 0, stderr)
        self.assertIn("ignoring results-9.json", stderr)
        self.assertEqual(failures.load(self.state)["targets"], {
            TARGET: {"package:limma": record(2, "2026-10-06")},
            "devel/bioconductor": {"package:limma": record(1, "2026-10-06")},
        })

    def test_deferred_results_are_neither_failures_nor_successes(self):
        self.state.write_text(failures.dump({"schema": 1, "targets": {
            TARGET: {"package:edgeR": record(2, "2026-10-01")}}}))
        (self.tmp / "results" / "results-1.json").write_text(json.dumps([
            {"key": "package:limma", "status": "built"}, {"key": "package:DESeq2", "status": "failed"},
            {"key": "package:edgeR", "status": "deferred"}, {"key": "package:Rsamtools", "status": "deferred"}]))
        code, stderr = self.run_script()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(failures.load(self.state)["targets"], {TARGET: {
            "package:DESeq2": record(1, "2026-10-06"), "package:edgeR": record(2, "2026-10-01")}})

    def test_without_results(self):
        (self.tmp / "results").rmdir()
        code, stderr = self.run_script()
        self.assertEqual(code, 0, stderr)
        self.assertEqual(failures.load(self.state), failures.empty())

    def test_invalid_state_is_replaced(self):
        self.state.write_text("{}")
        (self.tmp / "results" / "results-1.json").write_text(json.dumps([
            {"key": "package:limma", "status": "failed"}]))
        code, stderr = self.run_script()
        self.assertEqual(code, 0, stderr)
        self.assertIn("starting a new state", stderr)
        self.assertEqual(failures.load(self.state)["targets"], {TARGET: {"package:limma": record(1, "2026-10-06")}})

    def test_invalid_results_are_an_error(self):
        (self.tmp / "results" / "results-1.json").write_text("{}")
        code, stderr = self.run_script()
        self.assertEqual(code, 1)
        self.assertIn("error:", stderr)


if __name__ == "__main__":
    unittest.main()
