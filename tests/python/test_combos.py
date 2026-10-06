import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "scripts"
sys.path.insert(0, str(SCRIPTS))

from bpc import combos  # noqa: E402
from bpc.spec import SpecError, combo_id, normalize  # noqa: E402

VECTORS = json.loads((REPO / "tests" / "vectors" / "combo-id.json").read_text())
CLI = [sys.executable, str(SCRIPTS / "combos.py")]
GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.org",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.org",
}

DESEQ2 = {"schema": 1, "packages": [{"name": "DESeq2", "deps": True, "suggests": False}]}
DESEQ2_ID = "e9378fa271a8061d"
TWO = {"schema": 1, "packages": [
    {"name": "limma", "deps": True, "suggests": True},
    {"name": "DESeq2", "deps": True, "suggests": False},
]}
TWO_ID = "434da92b86a4178f"
RELEASE = [{"branch": "release", "variant": "bioconductor"}]

DESEQ2_FILE = """\
{
  "packages": [
    {
      "deps": true,
      "name": "DESeq2",
      "suggests": false
    }
  ],
  "schema": 1,
  "targets": [
    {
      "branch": "release",
      "variant": "bioconductor"
    }
  ]
}
"""


class ComboRepo:
    """A combos repository in a temporary directory."""

    def __init__(self, test):
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "specs").mkdir()
        (self.root / "aliases").mkdir()
        (self.root / "specs" / ".gitkeep").touch()
        (self.root / "aliases" / ".gitkeep").touch()

    def write(self, rel, text):
        path = self.root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8", newline="")
        return path

    def spec(self, spec, targets=RELEASE, name=None):
        return self.write(f"specs/{name or combo_id(spec)}.json", combos.format_spec_file(spec, targets))

    def raw_spec(self, obj, name):
        return self.write(f"specs/{name}.json", json.dumps(obj, indent=2, sort_keys=True) + "\n")

    def alias(self, alias, combo):
        return self.write(f"aliases/{alias}.json", combos.format_alias_file(combo))


class FormatTest(unittest.TestCase):
    def test_spec_file_text(self):
        self.assertEqual(combos.format_spec_file(DESEQ2, RELEASE), DESEQ2_FILE)

    def test_spec_file_sorts_packages_and_targets(self):
        targets = [{"branch": "release", "variant": "bioconductor"},
                   {"branch": "devel", "variant": "bioconductor"}]
        obj = json.loads(combos.format_spec_file(TWO, targets))
        self.assertEqual([p["name"] for p in obj["packages"]], ["DESeq2", "limma"])
        self.assertEqual([t["branch"] for t in obj["targets"]], ["devel", "release"])

    def test_spec_file_rejects_invalid(self):
        with self.assertRaises(SpecError):
            combos.format_spec_file({"schema": 1, "packages": []}, RELEASE)
        with self.assertRaises(SpecError):
            combos.format_spec_file(DESEQ2, [])

    def test_alias_file_text(self):
        self.assertEqual(combos.format_alias_file(DESEQ2_ID), '{\n  "combo": "e9378fa271a8061d"\n}\n')

    def test_alias_file_rejects_invalid_id(self):
        for bad in ("E9378FA271A8061D", "e9378fa271a8061", "e9378fa271a8", "e9378fa271a8061d\n", 12, None):
            with self.subTest(bad=bad), self.assertRaises(SpecError):
                combos.format_alias_file(bad)


class ValidRepoTest(unittest.TestCase):
    def test_empty_repo(self):
        repo = ComboRepo(self)
        self.assertEqual(combos.validate(repo.root), [])
        self.assertEqual(combos.load(repo.root), ({}, {}))

    def test_missing_directories_are_empty(self):
        repo = ComboRepo(self)
        (repo.root / "specs" / ".gitkeep").unlink()
        (repo.root / "specs").rmdir()
        self.assertEqual(combos.validate(repo.root), [])
        self.assertEqual(combos.load(repo.root / "absent"), ({}, {}))

    def test_missing_root_is_an_error(self):
        errors = combos.validate("/nonexistent/combos")
        self.assertEqual(len(errors), 1)
        self.assertIn("not a directory", errors[0])

    def test_load_returns_normalized_specs_and_aliases(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2)
        repo.spec(TWO, targets=[{"branch": "devel", "variant": "bioconductor"},
                                {"branch": "release", "variant": "bioc2u"}])
        repo.alias("deseq-only", DESEQ2_ID)
        repo.alias("rnaseq-2026", TWO_ID)
        self.assertEqual(combos.validate(repo.root), [])
        specs, aliases = combos.load(repo.root)
        self.assertEqual(set(specs), {DESEQ2_ID, TWO_ID})
        self.assertEqual(specs[DESEQ2_ID], {"spec": DESEQ2, "targets": RELEASE})
        self.assertEqual([p["name"] for p in specs[TWO_ID]["spec"]["packages"]], ["DESeq2", "limma"])
        self.assertEqual(specs[TWO_ID]["targets"], [{"branch": "devel", "variant": "bioconductor"},
                                                    {"branch": "release", "variant": "bioc2u"}])
        self.assertEqual(aliases, {"deseq-only": DESEQ2_ID, "rnaseq-2026": TWO_ID})

    def test_every_vector_validates(self):
        repo = ComboRepo(self)
        for vector in VECTORS:
            path = repo.spec(vector["spec"])
            self.assertEqual(path.stem, vector["id"])
        self.assertEqual(combos.validate(repo.root), [])
        self.assertEqual(set(combos.load(repo.root)[0]), {v["id"] for v in VECTORS})


class InvalidSpecTest(unittest.TestCase):
    def assertSpecError(self, obj, fragment, name=None):
        repo = ComboRepo(self)
        path = repo.raw_spec(obj, name or "0123456789abcdef")
        errors = combos.validate(repo.root)
        self.assertEqual(len(errors), 1, errors)
        self.assertTrue(errors[0].startswith(f"specs/{path.name}: "), errors)
        self.assertIn(fragment, errors[0])
        with self.assertLogs("bpc.combos", "WARNING"):
            self.assertEqual(combos.load(repo.root)[0], {})

    def with_spec(self, **changes):
        obj = {**DESEQ2, "targets": RELEASE, **changes}
        return {k: v for k, v in obj.items() if v is not None}

    def test_unknown_top_level_key(self):
        self.assertSpecError(self.with_spec(extra=1), "unknown keys: ['extra']")

    def test_missing_targets(self):
        self.assertSpecError(self.with_spec(targets=None), "missing keys: ['targets']")

    def test_not_an_object(self):
        self.assertSpecError([DESEQ2], "JSON object")

    def test_schema(self):
        for schema in (2, True, 1.0, "1"):
            with self.subTest(schema=schema):
                self.assertSpecError(self.with_spec(schema=schema), "schema must be 1")

    def test_packages(self):
        cases = [
            ([], "packages must list"),
            ([{"name": "x", "deps": True, "suggests": False}], "not a valid R package name"),
            ([{"name": "DESeq2\n", "deps": True, "suggests": False}], "not a valid R package name"),
            ([{"name": "1abc", "deps": True, "suggests": False}], "not a valid R package name"),
            ([{"name": "DESeq2", "deps": 1, "suggests": False}], "deps must be true or false"),
            ([{"name": "DESeq2", "deps": True}], "suggests must be true or false"),
            ([{"name": "DESeq2", "deps": True, "suggests": False, "version": "1"}], "unknown keys"),
            ([{"name": "DESeq2", "deps": True, "suggests": False}] * 2, "duplicate packages"),
            ([{"name": f"pkg{i:03d}", "deps": True, "suggests": False} for i in range(101)],
             "packages must list"),
        ]
        for packages, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assertSpecError(self.with_spec(packages=packages), fragment)

    def test_targets(self):
        cases = [
            ([], "targets must list"),
            ([{"branch": "main", "variant": "bioconductor"}], "not a known branch/variant"),
            ([{"branch": "release", "variant": "rocker"}], "not a known branch/variant"),
            ([{"branch": "release"}], "exactly 'branch' and 'variant'"),
            ([{"branch": b, "variant": v} for b in ("release", "devel")
              for v in ("bioconductor", "bioc2u")] * 2, "targets must list"),
        ]
        for targets, fragment in cases:
            with self.subTest(fragment=fragment):
                self.assertSpecError(self.with_spec(targets=targets), fragment)

    def test_duplicate_targets(self):
        repo = ComboRepo(self)
        obj = {**DESEQ2, "targets": RELEASE * 2}
        repo.raw_spec(obj, DESEQ2_ID)
        errors = combos.validate(repo.root)
        self.assertIn(f"specs/{DESEQ2_ID}.json: targets must be unique", errors)

    def test_filename_id_mismatch(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2, name=TWO_ID)
        self.assertEqual(combos.validate(repo.root),
                         [f"specs/{TWO_ID}.json: the combo id of this spec is {DESEQ2_ID}"])
        with self.assertLogs("bpc.combos", "WARNING"):
            self.assertEqual(combos.load(repo.root), ({}, {}))

    def test_invalid_json(self):
        repo = ComboRepo(self)
        repo.write(f"specs/{DESEQ2_ID}.json", "{")
        [error] = combos.validate(repo.root)
        self.assertIn("invalid JSON", error)

    def test_duplicate_json_key(self):
        repo = ComboRepo(self)
        text = DESEQ2_FILE.replace('"schema": 1,', '"schema": 1,\n  "schema": 1,')
        repo.write(f"specs/{DESEQ2_ID}.json", text)
        [error] = combos.validate(repo.root)
        self.assertIn("duplicate key 'schema'", error)

    def test_not_utf8(self):
        repo = ComboRepo(self)
        repo.write(f"specs/{DESEQ2_ID}.json", b'{"schema": "\xff"}')
        [error] = combos.validate(repo.root)
        self.assertIn("not valid UTF-8", error)

    def test_too_large(self):
        repo = ComboRepo(self)
        repo.write(f"specs/{DESEQ2_ID}.json", DESEQ2_FILE + " " * combos.MAX_FILE_BYTES)
        [error] = combos.validate(repo.root)
        self.assertIn("larger than 64 KiB", error)


class CanonicalFormTest(unittest.TestCase):
    def check(self, text):
        repo = ComboRepo(self)
        repo.write(f"specs/{TWO_ID}.json", text)
        self.assertEqual(combos.validate(repo.root),
                         [f"specs/{TWO_ID}.json: {combos.NOT_CANONICAL}"])
        with self.assertLogs("bpc.combos", "WARNING"):
            specs, _ = combos.load(repo.root)
        self.assertEqual(set(specs), {TWO_ID})

    def canonical(self):
        return combos.format_spec_file(TWO, RELEASE)

    def test_canonical_passes(self):
        repo = ComboRepo(self)
        repo.write(f"specs/{TWO_ID}.json", self.canonical())
        self.assertEqual(combos.validate(repo.root), [])

    def test_compact_json(self):
        self.check(json.dumps({**TWO, "targets": RELEASE}, sort_keys=True))

    def test_unsorted_packages(self):
        self.check(json.dumps({**TWO, "targets": RELEASE}, indent=2, sort_keys=True) + "\n")

    def test_unsorted_keys(self):
        obj = {"targets": RELEASE, "schema": 1, "packages": normalize(TWO)["packages"]}
        self.check(json.dumps(obj, indent=2) + "\n")

    def test_unsorted_targets(self):
        targets = [{"branch": "release", "variant": "bioconductor"},
                   {"branch": "devel", "variant": "bioconductor"}]
        obj = {**normalize(TWO), "targets": targets}
        self.check(json.dumps(obj, indent=2, sort_keys=True) + "\n")

    def test_missing_trailing_newline(self):
        self.check(self.canonical().rstrip("\n"))

    def test_crlf(self):
        self.check(self.canonical().replace("\n", "\r\n"))

    def test_four_space_indent(self):
        self.check(json.dumps(json.loads(self.canonical()), indent=4, sort_keys=True) + "\n")

    def test_alias_not_canonical(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2)
        repo.write("aliases/deseq-only.json", '{"combo": "%s"}' % DESEQ2_ID)
        self.assertEqual(combos.validate(repo.root),
                         [f"aliases/deseq-only.json: {combos.NOT_CANONICAL}"])


class AliasTest(unittest.TestCase):
    def test_alias_to_missing_spec(self):
        repo = ComboRepo(self)
        repo.alias("orphan", DESEQ2_ID)
        self.assertEqual(combos.validate(repo.root),
                         [f"aliases/orphan.json: combo {DESEQ2_ID} has no file specs/{DESEQ2_ID}.json"])
        with self.assertLogs("bpc.combos", "WARNING"):
            self.assertEqual(combos.load(repo.root), ({}, {}))

    def test_alias_to_invalid_spec_reports_the_spec_only(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2, name=TWO_ID)
        repo.alias("mismatch", TWO_ID)
        errors = combos.validate(repo.root)
        self.assertEqual(len(errors), 1)
        self.assertTrue(errors[0].startswith(f"specs/{TWO_ID}.json"))
        with self.assertLogs("bpc.combos", "WARNING"):
            self.assertEqual(combos.load(repo.root)[1], {})

    def test_invalid_alias_names(self):
        names = {
            "ab": "3-40 lowercase",
            "a" * 41: "3-40 lowercase",
            "My-Combo": "3-40 lowercase",
            "my--combo": "3-40 lowercase",
            "-combo": "3-40 lowercase",
            "combo-": "3-40 lowercase",
            "my_combo": "3-40 lowercase",
            "my.combo": "3-40 lowercase",
            "0123456789abcdef": "look like a combo id",
            "release": "reserved",
            "devel": "reserved",
            "latest": "reserved",
            "bioc2u": "reserved",
            "bioc2u-rnaseq": "must not start with 'bioc2u-'",
            "rnaseq\n": "3-40 lowercase",
        }
        for name, fragment in names.items():
            with self.subTest(name=name):
                repo = ComboRepo(self)
                repo.spec(DESEQ2)
                repo.alias(name, DESEQ2_ID)
                errors = combos.validate(repo.root)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn(fragment, errors[0])
                with self.assertLogs("bpc.combos", "WARNING"):
                    self.assertEqual(combos.load(repo.root)[1], {})

    def test_invalid_alias_content(self):
        cases = {
            '{\n  "combo": "E9378FA271A8061D"\n}\n': "16-character lowercase hexadecimal id",
            '{\n  "combo": "e9378fa271a8"\n}\n': "16-character lowercase hexadecimal id",
            '{\n  "combo": 1\n}\n': "16-character lowercase hexadecimal id",
            '{\n  "combo": "e9378fa271a8061d",\n  "note": "x"\n}\n': 'exactly {"combo": "<id>"}',
            '[\n  "e9378fa271a8061d"\n]\n': 'exactly {"combo": "<id>"}',
            '"e9378fa271a8061d"\n': 'exactly {"combo": "<id>"}',
        }
        for text, fragment in cases.items():
            with self.subTest(text=text):
                repo = ComboRepo(self)
                repo.spec(DESEQ2)
                repo.write("aliases/deseq-only.json", text)
                [error] = combos.validate(repo.root)
                self.assertIn(fragment, error)

    def test_several_aliases_for_one_combo(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2)
        repo.alias("first-name", DESEQ2_ID)
        repo.alias("second-name", DESEQ2_ID)
        self.assertEqual(combos.validate(repo.root), [])
        self.assertEqual(combos.load(repo.root)[1], {"first-name": DESEQ2_ID, "second-name": DESEQ2_ID})


class StrayFileTest(unittest.TestCase):
    def test_stray_files(self):
        cases = {
            "specs/notes.txt": "unexpected file; spec files",
            "specs/.DS_Store": "unexpected file; spec files",
            "specs/E9378FA271A8061D.json": "unexpected file; spec files",
            "specs/e9378fa271a8061d.JSON": "unexpected file; spec files",
            "specs/e9378fa271a8.json": "unexpected file; spec files",
            "aliases/README.md": "unexpected file; alias files",
            "aliases/deseq-only.yaml": "unexpected file; alias files",
        }
        for rel, fragment in cases.items():
            with self.subTest(rel=rel):
                repo = ComboRepo(self)
                repo.write(rel, "{}")
                [error] = combos.validate(repo.root)
                self.assertTrue(error.startswith(f"{rel}: {fragment}"), error)

    def test_subdirectory(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2, name=f"nested/{DESEQ2_ID}")
        self.assertEqual(combos.validate(repo.root), ["specs/nested: unexpected directory"])

    def test_symlink(self):
        repo = ComboRepo(self)
        target = repo.write("outside.json", combos.format_spec_file(DESEQ2, RELEASE))
        (repo.root / "specs" / f"{DESEQ2_ID}.json").symlink_to(target)
        self.assertEqual(combos.validate(repo.root),
                         [f"specs/{DESEQ2_ID}.json: symbolic links are not allowed"])
        with self.assertLogs("bpc.combos", "WARNING"):
            self.assertEqual(combos.load(repo.root)[0], {})

    def test_directory_replaced_by_file(self):
        repo = ComboRepo(self)
        (repo.root / "aliases" / ".gitkeep").unlink()
        (repo.root / "aliases").rmdir()
        repo.write("aliases", "")
        self.assertEqual(combos.validate(repo.root), ["aliases: must be a directory"])

    def test_control_characters_in_names_are_escaped(self):
        repo = ComboRepo(self)
        repo.write("specs/x\n::error::y", "")
        [error] = combos.validate(repo.root)
        self.assertNotIn("\n", error)
        self.assertTrue(error.startswith("'specs/x\\n::error::y'"), error)

    def test_other_top_level_files_are_ignored(self):
        repo = ComboRepo(self)
        repo.write("README.md", "# combos\n")
        repo.write(".github/workflows/validate.yml", "name: validate\n")
        self.assertEqual(combos.validate(repo.root), [])


class CliTest(unittest.TestCase):
    def run_cli(self, *args, stdin=None, env=None):
        return subprocess.run([*CLI, *args], capture_output=True, text=True, input=stdin,
                              env=env, check=False)

    def test_validate_ok(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2)
        repo.alias("deseq-only", DESEQ2_ID)
        result = self.run_cli("validate", "--root", str(repo.root))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "1 combos, 1 aliases\n")
        self.assertEqual(result.stderr, "")

    def test_validate_errors_one_per_line(self):
        repo = ComboRepo(self)
        repo.spec(DESEQ2, name=TWO_ID)
        repo.alias("orphan", "a" * 16)
        repo.write("specs/notes.txt", "")
        result = self.run_cli("validate", "--root", str(repo.root))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stderr.splitlines(), combos.validate(repo.root))
        self.assertEqual(len(result.stderr.splitlines()), 3)

    def test_id(self):
        with tempfile.TemporaryDirectory() as tmp:
            for vector in VECTORS:
                path = Path(tmp) / "spec.json"
                path.write_text(json.dumps(vector["spec"]))
                result = self.run_cli("id", "--spec", str(path))
                self.assertEqual(result.stdout, vector["id"] + "\n", result.stderr)

    def test_id_of_spec_file_ignores_targets(self):
        result = self.run_cli("id", "--spec", "-", stdin=DESEQ2_FILE)
        self.assertEqual(result.stdout, DESEQ2_ID + "\n")

    def test_id_invalid(self):
        result = self.run_cli("id", "--spec", "-", stdin='{"schema": 1, "packages": []}')
        self.assertEqual(result.returncode, 1)
        self.assertIn("packages must list", result.stderr)
        result = self.run_cli("id", "--spec", "/nonexistent/spec.json")
        self.assertEqual(result.returncode, 1)


class ChangedAliasesTest(unittest.TestCase):
    NULL = "0" * 40

    def setUp(self):
        self.repo = ComboRepo(self)
        self.git("init", "-q", "-b", "main")
        self.repo.spec(DESEQ2)
        self.repo.spec(TWO)

    def git(self, *args):
        result = subprocess.run(["git", "-C", str(self.repo.root), *args], capture_output=True,
                                text=True, env=GIT_ENV, check=True)
        return result.stdout.strip()

    def commit(self, message):
        self.git("add", "-A")
        self.git("commit", "-q", "--no-gpg-sign", "-m", message)
        return self.git("rev-parse", "HEAD")

    def changed(self, before, after):
        result = subprocess.run([*CLI, "changed-aliases", "--root", str(self.repo.root),
                                 "--before", before, "--after", after],
                                capture_output=True, text=True, env=GIT_ENV, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        return result.stdout.splitlines()

    def test_changes_between_commits(self):
        self.repo.alias("kept", DESEQ2_ID)
        self.repo.alias("modified", DESEQ2_ID)
        self.repo.alias("removed", DESEQ2_ID)
        first = self.commit("first")
        self.assertEqual(self.changed(self.NULL, first), ["kept", "modified", "removed"])

        self.repo.alias("modified", TWO_ID)
        (self.repo.root / "aliases" / "removed.json").unlink()
        self.repo.alias("added", TWO_ID)
        self.repo.spec(DESEQ2, targets=[{"branch": "devel", "variant": "bioconductor"}])
        second = self.commit("second")
        self.assertEqual(self.changed(first, second), ["added", "modified"])
        self.assertEqual(combos.changed_aliases(self.repo.root, first, second), ["added", "modified"])

    def test_rename_counts_as_added(self):
        self.repo.alias("old-name", DESEQ2_ID)
        first = self.commit("first")
        (self.repo.root / "aliases" / "old-name.json").rename(self.repo.root / "aliases" / "new-name.json")
        second = self.commit("second")
        self.assertEqual(self.changed(first, second), ["new-name"])

    def test_no_alias_changes(self):
        self.repo.alias("kept", DESEQ2_ID)
        first = self.commit("first")
        self.repo.spec(TWO, targets=[{"branch": "devel", "variant": "bioconductor"}])
        second = self.commit("second")
        self.assertEqual(self.changed(first, second), [])

    def test_unknown_before_lists_every_alias(self):
        self.repo.alias("one", DESEQ2_ID)
        self.repo.alias("two", TWO_ID)
        head = self.commit("first")
        with self.assertLogs("bpc.combos", "WARNING"):
            names = combos.changed_aliases(self.repo.root, "f" * 40, head)
        self.assertEqual(names, ["one", "two"])

    def test_deleted_branch(self):
        head = self.commit("first")
        self.assertEqual(self.changed(head, self.NULL), [])

    def test_invalid_input(self):
        head = self.commit("first")
        for before, after in (("HEAD", head), (head, "main"), (head, head + "\n"), (head, "a" * 40)):
            with self.subTest(before=before, after=after), self.assertRaises(combos.CombosError):
                combos.changed_aliases(self.repo.root, before, after)

    def test_invalid_alias_name_fails(self):
        self.repo.write("aliases/Bad_Name.json", combos.format_alias_file(DESEQ2_ID))
        head = self.commit("first")
        with self.assertRaises(combos.CombosError):
            combos.changed_aliases(self.repo.root, self.NULL, head)
        result = subprocess.run([*CLI, "changed-aliases", "--root", str(self.repo.root),
                                 "--before", self.NULL, "--after", head],
                                capture_output=True, text=True, env=GIT_ENV, check=False)
        self.assertEqual(result.returncode, 1)
        self.assertEqual(result.stdout, "")


if __name__ == "__main__":
    unittest.main()
