import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import bioc, config, naming  # noqa: E402

RELEASE = bioc.branch_info("release", "3.23")
DEVEL = bioc.branch_info("devel", "3.24")
DIGEST = "sha256:" + "a" * 64


class NamingTest(unittest.TestCase):
    def setUp(self):
        self.config = config.load()

    def test_package_repositories_are_lowercased(self):
        self.assertEqual(naming.repository(self.config, "acme", "package", "bioconductor", "DESeq2"),
                         "ghcr.io/acme/biocpkg-deseq2")
        self.assertEqual(naming.repository(self.config, "acme", "package", "bioc2u", "DESeq2"),
                         "ghcr.io/acme/biocpkg-bioc2u-deseq2")

    def test_dotted_package_name(self):
        self.assertEqual(naming.repository_name(self.config, "package", "bioconductor", "data.table"),
                         "biocpkg-data.table")

    def test_combo_repositories(self):
        self.assertEqual(naming.repository_name(self.config, "combo", "bioconductor", "434da92b86a4178f"),
                         "biocpkg-combo-434da92b86a4178f")
        self.assertEqual(naming.repository_name(self.config, "combo", "bioc2u", "rnaseq-basics"),
                         "biocpkg-combo-bioc2u-rnaseq-basics")

    def test_release_tags(self):
        self.assertEqual(naming.tags(self.config, RELEASE), ["RELEASE_3_23", "release"])
        self.assertEqual(naming.refs(self.config, "acme", "package", "bioconductor", "limma", RELEASE),
                         ["ghcr.io/acme/biocpkg-limma:RELEASE_3_23", "ghcr.io/acme/biocpkg-limma:release"])

    def test_devel_tags(self):
        self.assertEqual(naming.tags(self.config, DEVEL), ["devel"])
        self.assertEqual(naming.refs(self.config, "acme", "combo", "bioconductor", "434da92b86a4178f", DEVEL),
                         ["ghcr.io/acme/biocpkg-combo-434da92b86a4178f:devel"])

    def test_tag_template_with_version(self):
        self.config["tags"]["devel"] = ["devel", "{version}", "devel"]
        self.assertEqual(naming.tags(self.config, DEVEL), ["devel", "3.24"])

    def test_invalid_tag_template(self):
        self.config["tags"]["devel"] = ["{unknown}"]
        with self.assertRaises(naming.NamingError):
            naming.tags(self.config, DEVEL)
        self.config["tags"]["devel"] = ["bad tag"]
        with self.assertRaises(naming.NamingError):
            naming.tags(self.config, DEVEL)

    def test_rejects_invalid_owner(self):
        for owner in ("Acme", "", "a/b", "-a"):
            with self.subTest(owner=owner), self.assertRaises(naming.NamingError):
                naming.repository(self.config, owner, "package", "bioconductor", "limma")

    def test_rejects_names_outside_the_registry_grammar(self):
        with self.assertRaises(naming.NamingError):
            naming.repository_name(self.config, "package", "bioconductor", "a..b")

    def test_unknown_kind_or_variant(self):
        with self.assertRaises(naming.NamingError):
            naming.repository_name(self.config, "tool", "bioconductor", "limma")
        with self.assertRaises(naming.NamingError):
            naming.repository_name(self.config, "package", "conda", "limma")


class StageRefTest(unittest.TestCase):
    def test_stage_ref(self):
        cfg = config.load()
        self.assertEqual(naming.stage_ref(cfg, "acme", "package", "bioc2u", "DESeq2", {"branch": "release"}),
                         "ghcr.io/acme/staging:release-bioc2u-package-deseq2")
        with self.assertRaises(naming.NamingError):
            naming.stage_ref(cfg, "Acme", "package", "bioc2u", "DESeq2", {"branch": "release"})
        with self.assertRaises(naming.NamingError):
            naming.stage_ref(cfg, "acme", "package", "bioc2u", "bad name", {"branch": "release"})


class ValidateIdTest(unittest.TestCase):
    def test_package_names(self):
        for name in ("DESeq2", "data.table", "R6", "BiocGenerics"):
            with self.subTest(name=name):
                self.assertEqual(naming.validate_id("package", name), name)
        for name in ("x", "2pkg", "pkg.", "pkg-x", "pkg/../x", "a" * 65, None, "", "DESeq2\n"):
            with self.subTest(name=name), self.assertRaises(naming.NamingError):
                naming.validate_id("package", name)

    def test_combo_ids_and_aliases(self):
        for value in ("434da92b86a4178f", "rnaseq-basics", "abc", "0123456789abcde", "434da92b86a4"):
            with self.subTest(value=value):
                self.assertEqual(naming.validate_id("combo", value), value)
        for value in ("434DA92B86A4178F", "release", "a--b", "-ab", "x", 12, "../etc",
                      "434da92b86a4178f\n", "rnaseq\n", "bioc2u-rnaseq"):
            with self.subTest(value=value), self.assertRaises(naming.NamingError):
                naming.validate_id("combo", value)


class RefTest(unittest.TestCase):
    def test_split(self):
        self.assertEqual(naming.split_ref("ghcr.io/a/b:tag"), ("ghcr.io/a/b", "tag"))
        self.assertEqual(naming.split_ref(f"ghcr.io/a/b@{DIGEST}"), ("ghcr.io/a/b", DIGEST))
        self.assertEqual(naming.split_ref("localhost:5000/a/b:tag"), ("localhost:5000/a/b", "tag"))
        with self.assertRaises(naming.NamingError):
            naming.split_ref("localhost:5000/a/b")

    def test_checked_refs(self):
        refs = ["ghcr.io/a/combo-x:RELEASE_3_23", "ghcr.io/a/combo-x:release",
                "ghcr.io/a/combo-alias:RELEASE_3_23", "ghcr.io/a/combo-alias:release"]
        self.assertEqual(naming.checked_refs(refs), [refs[0], refs[2]])
        self.assertEqual(naming.checked_refs(["ghcr.io/a/b:devel"]), ["ghcr.io/a/b:devel"])

    def test_pinned(self):
        self.assertEqual(naming.pinned("ghcr.io/bioconductor/bioconductor:devel", DIGEST),
                         f"ghcr.io/bioconductor/bioconductor@{DIGEST}")
        with self.assertRaises(naming.NamingError):
            naming.pinned("ghcr.io/bioconductor/bioconductor:devel", "sha256:short")


if __name__ == "__main__":
    unittest.main()
