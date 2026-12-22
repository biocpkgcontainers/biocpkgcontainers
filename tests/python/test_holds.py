import csv
import re
import unittest
from collections import defaultdict
from pathlib import Path

HOLDS = Path(__file__).resolve().parents[2] / "builder" / "holds.tsv"
NAME = re.compile(r"[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]")
VERSION = re.compile(r"[0-9]+([.-][0-9]+)+")


class HoldsTest(unittest.TestCase):
    def setUp(self):
        with HOLDS.open(encoding="utf-8", newline="") as fh:
            self.rows = list(csv.DictReader(fh, delimiter="\t", quoting=csv.QUOTE_NONE))

    def test_fields(self):
        for row in self.rows:
            for name in (row["package"], row["used_by"], *row["requires"].split()):
                self.assertRegex(name, rf"^{NAME.pattern}\Z")
            for version in (row["version"], row["used_by_version"]):
                self.assertRegex(version, rf"^{VERSION.pattern}\Z")
            self.assertRegex(row["sha256"], r"^[0-9a-f]{64}\Z")

    def test_one_version_and_checksum_per_package(self):
        found = defaultdict(set)
        for row in self.rows:
            found[row["package"]].add((row["version"], row["sha256"]))
        self.assertEqual([p for p, versions in found.items() if len(versions) > 1], [])

    def test_no_duplicates(self):
        keys = [(r["package"], r["used_by"], r["used_by_version"]) for r in self.rows]
        self.assertEqual(len(keys), len(set(keys)))


if __name__ == "__main__":
    unittest.main()
