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

    def test_steps_in_fixed_order(self):
        self.assertEqual(self.steps("rjags", "eulerr", "rsvg"), ["rsvg", "rust", "jags"])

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


if __name__ == "__main__":
    unittest.main()
