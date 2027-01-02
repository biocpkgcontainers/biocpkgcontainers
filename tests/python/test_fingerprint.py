import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import fingerprint, spec  # noqa: E402

SPEC = {"schema": 1, "packages": [{"name": "limma", "deps": True, "suggests": False},
                                  {"name": "DESeq2", "deps": True, "suggests": False}]}
DIGEST = "sha256:" + "a" * 64
SOURCE = "https://github.com/acme/DESeq2"
ROWS = [
    {"package": "BiocGenerics", "version": "0.56.0", "repo": "BioCsoft", "needs_compilation": False},
    {"package": "DESeq2", "version": "1.50.0", "repo": "BioCsoft", "needs_compilation": True},
    {"package": "Rcpp", "version": "1.1.0", "repo": "CRAN", "needs_compilation": True},
]


def write_builder(directory, dockerfile=b"FROM x\n", install=b"install\n", resolve=b"resolve\n",
                  sysreqs=b"sysreqs\n", holds=b"holds\n"):
    (directory / "Dockerfile").write_bytes(dockerfile)
    (directory / "install.R").write_bytes(install)
    (directory / "resolve.R").write_bytes(resolve)
    (directory / "sysreqs.sh").write_bytes(sysreqs)
    (directory / "holds.tsv").write_bytes(holds)


class BuilderHashTest(unittest.TestCase):
    def test_hash_of_concatenated_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_builder(Path(tmp))
            expected = hashlib.sha256(b"FROM x\ninstall\nresolve\nsysreqs\n").hexdigest()
            self.assertEqual(fingerprint.builder_hash(tmp), expected)

    def test_every_file_changes_the_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            write_builder(directory)
            original = fingerprint.builder_hash(directory)
            for name in fingerprint.BUILDER_FILES:
                write_builder(directory)
                (directory / name).write_bytes(b"changed\n")
                self.assertNotEqual(fingerprint.builder_hash(directory), original, name)

    def test_holds_do_not_change_the_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_builder(Path(tmp))
            original = fingerprint.builder_hash(tmp)
            write_builder(Path(tmp), holds=b"changed\n")
            self.assertEqual(fingerprint.builder_hash(tmp), original)

    def test_missing_file_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(FileNotFoundError):
                fingerprint.builder_hash(tmp)

    def test_repository_builder_directory(self):
        self.assertRegex(fingerprint.builder_hash(REPO / "builder"), r"^[0-9a-f]{64}$")


class FingerprintTest(unittest.TestCase):
    def expected(self, rows):
        lines = ["builder " + "b" * 64, "base " + DIGEST, "source " + SOURCE, "spec " + spec.canonical(SPEC)]
        lines += [f"{r['package']} {r['version']}" + (f" apt={r['apt']}" if r.get("apt") else "")
                  for r in rows]
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()

    def test_matches_formula(self):
        self.assertEqual(fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS, SOURCE), self.expected(ROWS))

    def test_known_value(self):
        value = fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS[:1], SOURCE)
        text = ("builder " + "b" * 64 + "\nbase " + DIGEST + "\nsource " + SOURCE + "\nspec "
                '{"packages":[{"deps":true,"name":"DESeq2","suggests":false},'
                '{"deps":true,"name":"limma","suggests":false}],"schema":1}'
                "\nBiocGenerics 0.56.0")
        self.assertEqual(value, hashlib.sha256(text.encode()).hexdigest())

    def test_apt_versions_are_included(self):
        rows = [dict(ROWS[0], apt="0.56.0-1.ca2404.1")]
        self.assertEqual(fingerprint.fingerprint("b" * 64, DIGEST, SPEC, rows, SOURCE), self.expected(rows))
        self.assertNotEqual(fingerprint.fingerprint("b" * 64, DIGEST, SPEC, rows, SOURCE),
                            fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS[:1], SOURCE))

    def test_empty_apt_version_is_ignored(self):
        rows = [dict(ROWS[0], apt="")]
        self.assertEqual(fingerprint.fingerprint("b" * 64, DIGEST, SPEC, rows, SOURCE),
                         fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS[:1], SOURCE))

    def test_spec_order_does_not_matter(self):
        reordered = {"schema": 1, "packages": list(reversed(SPEC["packages"]))}
        self.assertEqual(fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS, SOURCE),
                         fingerprint.fingerprint("b" * 64, DIGEST, reordered, ROWS, SOURCE))

    def test_every_input_changes_the_fingerprint(self):
        reference = fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS, SOURCE)
        variants = [
            fingerprint.fingerprint("c" * 64, DIGEST, SPEC, ROWS, SOURCE),
            fingerprint.fingerprint("b" * 64, "sha256:" + "f" * 64, SPEC, ROWS, SOURCE),
            fingerprint.fingerprint("b" * 64, DIGEST, spec.package_spec("limma"), ROWS, SOURCE),
            fingerprint.fingerprint("b" * 64, DIGEST, SPEC, [dict(ROWS[0], version="0.56.1")] + ROWS[1:], SOURCE),
            fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS[:2], SOURCE),
            fingerprint.fingerprint("b" * 64, DIGEST, SPEC, ROWS, "https://github.com/acme/biocpkgcontainers"),
        ]
        self.assertEqual(len(set(variants + [reference])), len(variants) + 1)

    def test_invalid_spec_raises(self):
        with self.assertRaises(spec.SpecError):
            fingerprint.fingerprint("b" * 64, DIGEST, {"schema": 1, "packages": []}, ROWS, SOURCE)


class WeightTest(unittest.TestCase):
    def test_weights(self):
        rows = [
            {"package": "a", "repo": "BioCcontainers", "needs_compilation": True},
            {"package": "b", "repo": "CRAN", "needs_compilation": True},
            {"package": "c", "repo": "BioCsoft", "needs_compilation": True, "apt": "1.0-1"},
            {"package": "d", "repo": "BioCsoft", "needs_compilation": True},
            {"package": "e", "repo": "BioCsoft", "needs_compilation": False},
            {"package": "f", "repo": "BioCann", "needs_compilation": False, "apt": ""},
        ]
        self.assertEqual([fingerprint.row_weight(r) for r in rows], [1, 1, 1, 8, 2, 2])
        self.assertEqual(fingerprint.weight(rows), 15)

    def test_empty_lock(self):
        self.assertEqual(fingerprint.weight([]), 0)


if __name__ == "__main__":
    unittest.main()
