import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import config  # noqa: E402


def project():
    return config.load(config.DEFAULT_PATH)


class LoadTest(unittest.TestCase):
    def test_repository_config_is_valid(self):
        loaded = project()
        self.assertEqual(loaded["registry"], "ghcr.io")
        self.assertIn({"branch": "release", "variant": "bioc2u"}, loaded["package_targets"])

    def test_missing_file(self):
        with self.assertRaises(config.ConfigError):
            config.load(REPO / "config" / "absent.json")

    def test_invalid_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.json"
            path.write_text("{", encoding="utf-8")
            with self.assertRaises(config.ConfigError):
                config.load(path)


class ValidateTest(unittest.TestCase):
    def setUp(self):
        self.base = project()

    def assertInvalid(self, mutate):
        broken = copy.deepcopy(self.base)
        mutate(broken)
        with self.assertRaises(config.ConfigError):
            config.validate(broken)

    def test_schema(self):
        self.assertInvalid(lambda c: c.update(schema=2))

    def test_template_without_lid(self):
        self.assertInvalid(lambda c: c["images"]["package"].update(bioconductor="biocpkg"))

    def test_package_skip(self):
        self.assertInvalid(lambda c: c.pop("package_skip"))
        self.assertInvalid(lambda c: c.update(package_skip="RbowtieCuda"))
        self.assertInvalid(lambda c: c.update(package_skip=["not a name"]))
        config.validate({**self.base, "package_skip": []})

    def test_own_layer(self):
        self.assertInvalid(lambda c: c.pop("own_layer"))
        self.assertInvalid(lambda c: c.update(own_layer="limma"))
        self.assertInvalid(lambda c: c.update(own_layer=["not a name"]))
        config.validate({**self.base, "own_layer": []})

    def test_staging(self):
        self.assertInvalid(lambda c: c.pop("staging"))
        self.assertInvalid(lambda c: c.update(staging="Staging"))
        self.assertInvalid(lambda c: c.update(staging="staging"))
        self.assertInvalid(lambda c: c.update(staging="bioc2u-deseq2"))
        self.assertInvalid(lambda c: c.update(staging="combo-shared"))
        self.assertInvalid(lambda c: c.update(staging="combo-0123456789abcdef"))

    def test_duplicate_templates(self):
        self.assertInvalid(lambda c: c["images"]["combo"].update(bioconductor="{lid}"))

    def test_missing_variant(self):
        self.assertInvalid(lambda c: c["images"]["combo"].pop("bioc2u"))

    def test_untagged_base(self):
        self.assertInvalid(lambda c: c["bases"]["bioconductor"].update(devel="ghcr.io/bioconductor/bioconductor"))

    def test_unknown_target(self):
        self.assertInvalid(lambda c: c["package_targets"].append({"branch": "old", "variant": "bioc2u"}))

    def test_repeated_target(self):
        self.assertInvalid(lambda c: c["package_targets"].append(dict(c["package_targets"][0])))

    def test_package_repos(self):
        self.assertInvalid(lambda c: c.update(package_repos=[]))
        self.assertInvalid(lambda c: c.update(package_repos=["Bio Csoft"]))

    def test_limits_must_be_positive_integers(self):
        self.assertInvalid(lambda c: c["limits"].update(max_install=0))
        self.assertInvalid(lambda c: c["batching"].update(max_items=True))
        self.assertInvalid(lambda c: c["batching"].update(max_weight="2000"))

    def test_max_jobs_within_matrix_limit(self):
        self.assertInvalid(lambda c: c["batching"].update(max_jobs=257))
        self.assertInvalid(lambda c: c["batching"].update(request_max_jobs=257))
        self.assertInvalid(lambda c: c["batching"].pop("request_max_parallel"))

    def test_retry_jobs_within_max_jobs(self):
        self.assertInvalid(lambda c: c["batching"].pop("retry_jobs"))
        self.assertInvalid(lambda c: c["batching"].update(retry_jobs=c["batching"]["max_jobs"] + 1))

    def test_state_branch(self):
        self.assertInvalid(lambda c: c["github"].update(state_branch="state branch"))
        self.assertInvalid(lambda c: c["github"].pop("state_branch"))

    def test_owner_name(self):
        self.assertInvalid(lambda c: c["github"].update(owner="a/b"))

    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "project.json"
            path.write_text(json.dumps(self.base), encoding="utf-8")
            self.assertEqual(config.load(path), self.base)


class OwnerTest(unittest.TestCase):
    def test_default_and_override(self):
        loaded = project()
        self.assertEqual(config.owner(loaded), loaded["github"]["owner"].lower())
        self.assertEqual(config.owner(loaded, "Some-Org"), "some-org")

    def test_rejects_invalid_owner(self):
        for bad in ("-org", "org-", "a--b", "a_b", "a" * 40, "a/b"):
            with self.subTest(bad=bad), self.assertRaises(config.ConfigError):
                config.owner(project(), bad)


if __name__ == "__main__":
    unittest.main()
