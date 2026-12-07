import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import publish  # noqa: E402
from bpc import spec  # noqa: E402
from bpc.fingerprint import LABEL  # noqa: E402

DIGEST = "sha256:" + "d" * 64
STAGE = "ghcr.io/biocpkgcontainers/staging:release-bioconductor-package-dnacopy"
REFS = ["ghcr.io/biocpkgcontainers/biocpkg-dnacopy:RELEASE_3_24",
        "ghcr.io/biocpkgcontainers/biocpkg-dnacopy:release"]
NEW = "a" * 64
OLD = "b" * 64


def make_batch(**item_overrides):
    item = {"key": "package:DNAcopy", "kind": "package", "id": "DNAcopy", "refs": list(REFS),
            "source": "https://github.com/biocpkgcontainers/DNAcopy", "stage": STAGE,
            "spec": spec.package_spec("DNAcopy"), "planned_fingerprint": NEW}
    item.update(item_overrides)
    combo = {"key": "package:limma", "kind": "package", "id": "limma",
             "refs": ["ghcr.io/biocpkgcontainers/biocpkg-limma:release"],
             "source": "https://github.com/biocpkgcontainers/biocpkgcontainers",
             "spec": spec.package_spec("limma"), "planned_fingerprint": NEW}
    return {"target": "release/bioconductor", "branch": "release", "bioc_branch": "RELEASE_3_24",
            "bioc_version": "3.24", "variant": "bioconductor", "base": f"ghcr.io/bioconductor/bioconductor@{DIGEST}",
            "items": [item, combo]}


def result(key="package:DNAcopy", status="built", fingerprint=NEW):
    return {"key": key, "status": status, "fingerprint": fingerprint, "refs": [], "n_install": 1,
            "seconds": 1.0, "error": None}


class FakeRegistry:
    def __init__(self, fingerprints):
        self.fingerprints = fingerprints
        self.read = []

    def labels(self, ref):
        self.read.append(ref)
        value = self.fingerprints.get(ref)
        return None if value is None else {LABEL: value}


class FakeRun:
    def __init__(self, codes=()):
        self.codes = list(codes)
        self.commands = []

    def __call__(self, command, **kwargs):
        self.commands.append(command)
        code = self.codes.pop(0) if self.codes else 0
        return subprocess.CompletedProcess(command, code, stdout="", stderr="denied: permission" if code else "")


class PublishTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.sleeps = []

    def run_publish(self, batch, results, registry, run):
        (self.tmp / "batch.json").write_text(json.dumps(batch))
        (self.tmp / "results.json").write_text(json.dumps(results))
        out = self.tmp / "out.json"
        summary = self.tmp / "summary.md"
        argv = ["--batch", str(self.tmp / "batch.json"), "--results", str(self.tmp / "results.json"),
                "--registry-config", str(self.tmp / "auth.json"), "--out", str(out)]
        stdout = io.StringIO()
        with redirect_stdout(stdout), mock.patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(summary)}):
            code = publish.main(argv, registry=registry, run=run, sleep=self.sleeps.append)
        self.stdout = stdout.getvalue()
        self.summary = summary.read_text() if summary.exists() else ""
        return code, json.loads(out.read_text())

    def test_stale_image_is_copied_with_every_tag(self):
        run = FakeRun()
        code, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({STAGE: NEW, REFS[0]: OLD}), run)
        self.assertEqual(code, 0)
        self.assertEqual([o["status"] for o in outcomes], ["published"])
        self.assertEqual(run.commands, [[
            "oras", "cp", "--from-registry-config", str(self.tmp / "auth.json"),
            "--to-registry-config", str(self.tmp / "auth.json"), STAGE,
            "ghcr.io/biocpkgcontainers/biocpkg-dnacopy:RELEASE_3_24,release"]])
        self.assertIn("published", self.summary)

    def test_staged_status_is_published_too(self):
        run = FakeRun()
        _, outcomes = self.run_publish(make_batch(), [result(status="staged")], FakeRegistry({STAGE: NEW}), run)
        self.assertEqual([o["status"] for o in outcomes], ["published"])

    def test_current_image_is_left(self):
        run = FakeRun()
        code, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({STAGE: NEW, REFS[0]: NEW}), run)
        self.assertEqual(code, 0)
        self.assertEqual([o["status"] for o in outcomes], ["current"])
        self.assertEqual(run.commands, [])

    def test_staging_with_another_fingerprint_fails(self):
        run = FakeRun()
        code, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({STAGE: OLD}), run)
        self.assertEqual(code, 1)
        self.assertEqual(outcomes[0]["status"], "failed")
        self.assertIn("expected", outcomes[0]["error"])
        self.assertEqual(run.commands, [])

    def test_missing_staging_image_fails(self):
        code, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({}), FakeRun())
        self.assertEqual(code, 1)
        self.assertEqual(outcomes[0]["status"], "failed")

    def test_items_without_stage_or_not_built_are_ignored(self):
        results = [result("package:limma"), result(status="failed"), result(status="deferred")]
        code, outcomes = self.run_publish(make_batch(), results, FakeRegistry({STAGE: NEW}), FakeRun())
        self.assertEqual(code, 0)
        self.assertEqual(outcomes, [])
        self.assertEqual(self.summary, "")

    def test_copy_is_retried(self):
        run = FakeRun(codes=[1, 0])
        _, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({STAGE: NEW}), run)
        self.assertEqual(outcomes[0]["status"], "published")
        self.assertEqual(len(run.commands), 2)
        self.assertEqual(self.sleeps, [20])

    def test_copy_failure_is_reported(self):
        run = FakeRun(codes=[1, 1, 1])
        code, outcomes = self.run_publish(make_batch(), [result()], FakeRegistry({STAGE: NEW}), run)
        self.assertEqual(code, 1)
        self.assertIn("denied: permission", outcomes[0]["error"])
        self.assertIn("::error::package:DNAcopy", self.stdout)

    def test_references_outside_the_owner_are_refused(self):
        batch = make_batch(stage="ghcr.io/biocpkgcontainers/staging:x")
        batch["items"][0]["refs"] = ["ghcr.io/other/biocpkg-dnacopy:release"]
        run = FakeRun()
        code, outcomes = self.run_publish(batch, [result()], FakeRegistry({}), run)
        self.assertEqual(code, 1)
        self.assertIn("outside ghcr.io/biocpkgcontainers/", outcomes[0]["error"])
        self.assertEqual(run.commands, [])

    def test_unreadable_results_exit_with_configuration_error(self):
        (self.tmp / "batch.json").write_text(json.dumps(make_batch()))
        (self.tmp / "results.json").write_text("{")
        argv = ["--batch", str(self.tmp / "batch.json"), "--results", str(self.tmp / "results.json"),
                "--registry-config", str(self.tmp / "auth.json")]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(publish.main(argv, registry=FakeRegistry({}), run=FakeRun()), 2)


if __name__ == "__main__":
    unittest.main()
