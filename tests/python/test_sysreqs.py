import os
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "builder" / "sysreqs.sh"


def run(*args):
    return subprocess.run(["sh", str(SCRIPT), *args], capture_output=True, text=True, check=False)


class SysreqsListTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def lock(self, *packages):
        path = Path(self.tmp.name) / "lock.tsv"
        rows = ["package\tversion"] + [f"{name}\t1.0.0" for name in packages]
        path.write_text("\n".join(rows) + "\n", encoding="utf-8")
        return str(path)

    def steps(self, *packages):
        result = run("--list", self.lock(*packages))
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.split()

    def test_no_steps(self):
        self.assertEqual(self.steps("BiocGenerics", "DESeq2"), [])
        self.assertEqual(self.steps(), [])

    def test_each_step(self):
        self.assertEqual(self.steps("rsvg"), ["rsvg"])
        for package in ("cellchatr", "eulerr", "fru", "WebGestaltR", "yaml12"):
            self.assertEqual(self.steps(package), ["rust"], package)
        self.assertEqual(self.steps("R2jags", "rjags"), ["jags"])
        self.assertEqual(self.steps("RBioFormats"), ["bioformats"])

    def test_steps_in_fixed_order(self):
        self.assertEqual(self.steps("RBioFormats", "rjags", "eulerr", "rsvg"),
                         ["rsvg", "rust", "jags", "bioformats"])

    def test_whole_names_only(self):
        self.assertEqual(self.steps("rsvgx", "myrjags", "Eulerr"), [])

    def test_header_is_not_a_package(self):
        path = Path(self.tmp.name) / "lock.tsv"
        path.write_text("rsvg\tversion\nlimma\t3.0.0\n", encoding="utf-8")
        self.assertEqual(run("--list", str(path)).stdout.split(), [])

    def test_usage(self):
        self.assertEqual(run().returncode, 2)
        self.assertEqual(run("--list").returncode, 2)
        self.assertEqual(run("--list", str(Path(self.tmp.name) / "missing.tsv")).returncode, 2)
        self.assertEqual(run(self.lock(), self.lock()).returncode, 2)


class AptUpdateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.calls = self.tmp / "calls"
        self.lock = self.tmp / "lock.tsv"
        self.lock.write_text("package\tversion\nrsvg\t2.7.0\n", encoding="utf-8")
        self.stub("sleep", "exit 0")

    def stub(self, name, body):
        path = self.tmp / "bin" / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(f'#!/bin/sh\necho "{name} $*" >> "{self.calls}"\n{body}\n', encoding="utf-8")
        path.chmod(0o755)

    def install(self, failures):
        """Runs the rsvg step with an apt-get whose first updates fail; returns the result and the calls."""
        self.stub("apt-get", f'[ "$1" != update ] || [ "$(grep -c "^apt-get update" "{self.calls}")" -gt {failures} ]'
                             " || exit 100")
        env = {**os.environ, "PATH": f"{self.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}"}
        result = subprocess.run(["sh", str(SCRIPT), str(self.lock)], capture_output=True, text=True,
                                check=False, env=env)
        return result, [c.split()[1] for c in self.calls.read_text(encoding="utf-8").splitlines()]

    def test_update_succeeds(self):
        result, calls = self.install(failures=0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["update", "install"])

    def test_failed_updates_are_retried(self):
        result, calls = self.install(failures=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["update", "30", "update", "60", "update", "install"])

    def test_gives_up(self):
        result, calls = self.install(failures=5)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(calls.count("update"), 5)
        self.assertNotIn("install", calls)


if __name__ == "__main__":
    unittest.main()
