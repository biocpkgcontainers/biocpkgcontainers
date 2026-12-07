import io
import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import conda_copy  # noqa: E402

SOURCE = "ghcr.io/someone/channel"
DNACOPY_LINUX = "linux-64_bioconductor-dnacopy-1.88.0-r46h8996eb6_0.conda"
DNACOPY_MAC = "osx-arm64_bioconductor-dnacopy-1.88.0-r46h1413625_0.conda"
LIMMA = "noarch_bioconductor-limma-3.66.0-r46hdfd78af_0.conda"
CRAN = "linux-64_r-rcpp-1.1.0-r46h1_0.conda"
FAILURE = "failure_linux-64_bioconductor-dnacopy-1.88.0"


class FakeOras:
    def __init__(self, tags, fail_push=()):
        self.tags = {k: list(v) for k, v in tags.items()}
        self.fail_push = set(fail_push)
        self.commands = []
        self.annotations = {}

    def __call__(self, command, cwd=None, **kwargs):
        self.commands.append((command, cwd))
        action = command[1]
        if action == "repo":
            repository = command[-1]
            if repository not in self.tags:
                return subprocess.CompletedProcess(command, 1, "", "Error: repository name not known: not found")
            return subprocess.CompletedProcess(command, 0, "\n".join(self.tags[repository]) + "\n", "")
        if action == "pull":
            out = Path(command[command.index("--output") + 1])
            tag = command[-1].rsplit(":", 1)[1]
            (out / tag.split("_", 1)[1]).write_bytes(b"conda bytes")
            (out / "index.json").write_text("{}")
            return subprocess.CompletedProcess(command, 0, "", "")
        if action == "push":
            ref = command[command.index("v1.0") + 1]
            self.annotations[ref] = json.loads((Path(cwd) / "annotations.json").read_text())
            if ref in self.fail_push:
                return subprocess.CompletedProcess(command, 1, "", "Error: denied")
            self.tags.setdefault(ref.rsplit(":", 1)[0], []).append(ref.rsplit(":", 1)[1])
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(command)


class CondaCopyTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / "repos.txt").write_text("biocpkgcontainers\nDNAcopy\nlimma\n")

    def run_copy(self, oras, *flags):
        out = self.tmp / "out.json"
        argv = ["--source", SOURCE, "--registry-config", str(self.tmp / "auth.json"),
                "--package-repos", str(self.tmp / "repos.txt"), "--out", str(out), "--workers", "1", *flags]
        with redirect_stdout(io.StringIO()) as stdout, \
                mock.patch.dict("os.environ", {"GITHUB_STEP_SUMMARY": str(self.tmp / "summary.md")}):
            code = conda_copy.main(argv, run=oras)
        self.stdout = stdout.getvalue()
        return code, (json.loads(out.read_text()) if out.exists() else None)

    def oras(self, **kwargs):
        tags = {SOURCE: [DNACOPY_LINUX, DNACOPY_MAC, LIMMA, CRAN, FAILURE],
                "ghcr.io/biocpkgcontainers/bioconductor-limma": [LIMMA]}
        return FakeOras(tags, **kwargs)

    def test_missing_files_are_copied_with_a_link_to_the_package_repository(self):
        oras = self.oras()
        code, outcome = self.run_copy(oras)
        self.assertEqual(code, 0)
        self.assertEqual(sorted(outcome["copied"]), [f"bioconductor-dnacopy:{DNACOPY_LINUX}",
                                                     f"bioconductor-dnacopy:{DNACOPY_MAC}"])
        self.assertEqual(outcome["present"], 1)
        annotations = oras.annotations[f"ghcr.io/biocpkgcontainers/bioconductor-dnacopy:{DNACOPY_LINUX}"]
        manifest = annotations["$manifest"]
        self.assertEqual(manifest["org.opencontainers.image.source"], "https://github.com/biocpkgcontainers/DNAcopy")
        self.assertEqual(manifest["org.conda.subdir"], "linux-64")
        self.assertEqual(manifest["org.conda.filename"], DNACOPY_LINUX.split("_", 1)[1])
        self.assertIn("not a container image", manifest["org.opencontainers.image.description"])
        self.assertEqual(len(annotations[DNACOPY_LINUX.split("_", 1)[1]]["org.conda.md5"]), 32)

    def test_source_is_read_anonymously_and_written_never(self):
        oras = self.oras()
        self.run_copy(oras)
        for command, _ in oras.commands:
            target = command[-1] if command[1] in ("repo", "pull") else command[command.index("v1.0") + 1]
            config = command[command.index("--registry-config") + 1]
            if target.startswith(SOURCE):
                self.assertTrue(config.endswith("anonymous.json"), command)
                self.assertNotEqual(command[1], "push")
            else:
                self.assertTrue(target.startswith("ghcr.io/biocpkgcontainers/"), command)
                self.assertEqual(config, str(self.tmp / "auth.json"))

    def test_files_without_a_package_repository_are_skipped(self):
        (self.tmp / "repos.txt").write_text("limma\n")
        _, outcome = self.run_copy(self.oras())
        self.assertEqual(outcome["copied"], [])
        self.assertEqual({s["tag"] for s in outcome["skipped"]}, {DNACOPY_LINUX, DNACOPY_MAC})

    def test_package_filter_and_cap(self):
        _, outcome = self.run_copy(self.oras(), "--packages", '["DNAcopy"]', "--max-copies", "1")
        self.assertEqual(len(outcome["copied"]), 1)
        self.assertEqual(len(outcome["deferred"]), 1)

    def test_dry_run_copies_nothing(self):
        oras = self.oras()
        _, outcome = self.run_copy(oras, "--dry-run")
        self.assertTrue(outcome["dry_run"])
        self.assertEqual(len(outcome["copied"]), 2)
        self.assertFalse([c for c, _ in oras.commands if c[1] in ("pull", "push")])

    def test_push_failure_is_reported_without_failing_the_run(self):
        oras = self.oras(fail_push={f"ghcr.io/biocpkgcontainers/bioconductor-dnacopy:{DNACOPY_MAC}"})
        code, outcome = self.run_copy(oras)
        self.assertEqual(code, 0)
        self.assertEqual([f["file"] for f in outcome["failed"]], [f"bioconductor-dnacopy:{DNACOPY_MAC}"])
        self.assertIn("::warning::", self.stdout)

    def test_files_of_one_package_are_never_pushed_concurrently(self):
        oras = self.oras()
        lock, in_flight, overlaps = threading.Lock(), set(), []
        fake = oras.__call__

        def run(command, cwd=None, **kwargs):
            if command[1] != "push":
                return fake(command, cwd=cwd, **kwargs)
            destination = command[command.index("v1.0") + 1].rsplit(":", 1)[0]
            with lock:
                if destination in in_flight:
                    overlaps.append(destination)
                in_flight.add(destination)
            time.sleep(0.05)
            try:
                return fake(command, cwd=cwd, **kwargs)
            finally:
                with lock:
                    in_flight.discard(destination)

        code, outcome = self.run_copy(run, "--workers", "8")
        self.assertEqual(code, 0)
        self.assertEqual(len(outcome["copied"]), 2)
        self.assertEqual(overlaps, [])

    def test_invalid_source_and_packages_are_configuration_errors(self):
        code, _ = self.run_copy(self.oras(), "--packages", "DNAcopy")
        self.assertEqual(code, 2)
        out = self.tmp / "out.json"
        argv = ["--source", "docker.io/x/y", "--registry-config", "a", "--package-repos", str(self.tmp / "repos.txt"),
                "--out", str(out)]
        with redirect_stdout(io.StringIO()):
            self.assertEqual(conda_copy.main(argv, run=self.oras()), 2)


if __name__ == "__main__":
    unittest.main()
