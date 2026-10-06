import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import bioc, config  # noqa: E402

CONFIG_YAML = """\
---
## comment
r_version_associated_with_release: "4.6.1"
release_version: "3.23"
release_dates:
  "3.23": "4/29/2026"
devel_version: "3.24"
devel_repos:
  - BioCsoft
"""


class ParseVersionsTest(unittest.TestCase):
    def test_release_and_devel(self):
        self.assertEqual(bioc.parse_versions(CONFIG_YAML), {
            "release": {"branch": "release", "version": "3.23", "bioc_branch": "RELEASE_3_23"},
            "devel": {"branch": "devel", "version": "3.24", "bioc_branch": "devel"},
        })

    def test_unquoted_values_and_comments(self):
        text = "release_version: 3.23  # current\ndevel_version: '3.24'\n"
        result = bioc.parse_versions(text)
        self.assertEqual(result["release"]["version"], "3.23")
        self.assertEqual(result["devel"]["version"], "3.24")

    def test_two_digit_minor(self):
        text = 'release_version: "3.9"\ndevel_version: "3.10"\n'
        self.assertEqual(bioc.parse_versions(text)["release"]["bioc_branch"], "RELEASE_3_9")

    def test_indented_keys_are_ignored(self):
        text = 'nested:\n  release_version: "9.9"\nrelease_version: "3.23"\ndevel_version: "3.24"\n'
        self.assertEqual(bioc.parse_versions(text)["release"]["version"], "3.23")

    def test_missing_key(self):
        with self.assertRaises(bioc.BiocError):
            bioc.parse_versions('release_version: "3.23"\n')

    def test_malformed_version(self):
        with self.assertRaises(bioc.BiocError):
            bioc.parse_versions('release_version: "3.23; rm"\ndevel_version: "3.24"\n')

    def test_devel_must_be_newer(self):
        with self.assertRaises(bioc.BiocError):
            bioc.parse_versions('release_version: "3.24"\ndevel_version: "3.23"\n')


class BranchInfoTest(unittest.TestCase):
    def test_unknown_branch(self):
        with self.assertRaises(bioc.BiocError):
            bioc.branch_info("stable", "3.23")

    def test_base_refs(self):
        cfg = config.load()
        info = bioc.parse_versions(CONFIG_YAML)
        self.assertEqual(bioc.base_ref(cfg, "bioconductor", info["release"]),
                         "ghcr.io/bioconductor/bioconductor:RELEASE_3_23")
        self.assertEqual(bioc.base_ref(cfg, "bioconductor", info["devel"]),
                         "ghcr.io/bioconductor/bioconductor:devel")
        self.assertEqual(bioc.base_ref(cfg, "bioc2u", info["release"]),
                         "ghcr.io/bioconductor/bioc2u-user:noble-bioc-3.23")
        self.assertEqual(bioc.base_ref(cfg, "bioc2u", info["devel"]),
                         "ghcr.io/bioconductor/bioc2u-user:noble-bioc-3.24")

    def test_target_name(self):
        self.assertEqual(bioc.target_name("release", "bioc2u"), "release/bioc2u")


class FetchTest(unittest.TestCase):
    def test_versions_fetches_config(self):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = CONFIG_YAML.encode()
        with mock.patch("urllib.request.urlopen", return_value=response) as urlopen:
            result = bioc.versions()
        self.assertEqual(result["devel"]["version"], "3.24")
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, bioc.CONFIG_URL)

    def test_retries_then_fails(self):
        error = urllib.error.URLError("offline")
        with mock.patch("urllib.request.urlopen", side_effect=error) as urlopen, \
                mock.patch("time.sleep") as sleep:
            with self.assertRaises(bioc.BiocError):
                bioc.versions(attempts=3)
        self.assertEqual(urlopen.call_count, 3)
        self.assertEqual(sleep.call_count, 2)


if __name__ == "__main__":
    unittest.main()
