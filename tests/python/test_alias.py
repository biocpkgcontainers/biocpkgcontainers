import contextlib
import importlib.util
import io
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

for _name in ("combos", "registry"):
    if importlib.util.find_spec(f"bpc.{_name}") is None:
        sys.modules[f"bpc.{_name}"] = types.ModuleType(f"bpc.{_name}")

import alias  # noqa: E402
from bpc import config  # noqa: E402

COMBO = "434da92b86a4178f"
SOURCE = f"ghcr.io/acme/biocpkg-combo-{COMBO}"
TARGET = "ghcr.io/acme/biocpkg-combo-rnaseq"
RELEASE = "sha256:" + "1" * 64
DEVEL = "sha256:" + "2" * 64
OLD = "sha256:" + "3" * 64


class FakeRegistry:
    def __init__(self, digests, public=True):
        self.digests = digests
        self.public = public

    def tags(self, repository):
        return [ref.rsplit(":", 1)[1] for ref in self.digests if ref.rsplit(":", 1)[0] == repository] \
            + (["bad tag"] if repository == SOURCE else [])

    def index_digest(self, ref):
        return self.digests.get(ref)

    def is_public(self, repository):
        return self.public


class PublishTest(unittest.TestCase):
    def setUp(self):
        self.config = config.load()
        self.commands = []

    def run_command(self, args, check):
        self.commands.append(args)

    def publish(self, reg):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}):
            found, pushed = alias.publish(self.config, "acme", "rnaseq", COMBO, reg, run=self.run_command)
        return found, pushed, stderr.getvalue()

    def test_copies_one_image_at_a_time(self):
        reg = FakeRegistry({f"{SOURCE}:release": RELEASE, f"{SOURCE}:RELEASE_3_23": RELEASE,
                            f"{SOURCE}:devel": DEVEL})
        found, pushed, _ = self.publish(reg)
        self.assertEqual(found, 3)
        self.assertEqual(pushed, [f"{TARGET}:release", f"{TARGET}:RELEASE_3_23", f"{TARGET}:devel"])
        self.assertEqual(self.commands, [
            ["docker", "pull", f"{SOURCE}@{RELEASE}"],
            ["docker", "tag", f"{SOURCE}@{RELEASE}", f"{TARGET}:release"],
            ["docker", "tag", f"{SOURCE}@{RELEASE}", f"{TARGET}:RELEASE_3_23"],
            ["docker", "push", f"{TARGET}:release"],
            ["docker", "push", f"{TARGET}:RELEASE_3_23"],
            ["docker", "image", "rm", f"{SOURCE}@{RELEASE}", f"{TARGET}:release", f"{TARGET}:RELEASE_3_23"],
            ["docker", "pull", f"{SOURCE}@{DEVEL}"],
            ["docker", "tag", f"{SOURCE}@{DEVEL}", f"{TARGET}:devel"],
            ["docker", "push", f"{TARGET}:devel"],
            ["docker", "image", "rm", f"{SOURCE}@{DEVEL}", f"{TARGET}:devel"],
        ])

    def test_tags_already_copied_are_skipped(self):
        reg = FakeRegistry({f"{SOURCE}:devel": DEVEL, f"{SOURCE}:RELEASE_3_22": OLD,
                            f"{TARGET}:devel": DEVEL, f"{TARGET}:RELEASE_3_22": RELEASE})
        _, pushed, _ = self.publish(reg)
        self.assertEqual(pushed, [f"{TARGET}:RELEASE_3_22"])
        self.assertEqual(self.commands[0], ["docker", "pull", f"{SOURCE}@{OLD}"])

    def test_bioc2u_variant(self):
        reg = FakeRegistry({f"ghcr.io/acme/biocpkg-combo-bioc2u-{COMBO}:release": RELEASE})
        _, pushed, _ = self.publish(reg)
        self.assertEqual(pushed, ["ghcr.io/acme/biocpkg-combo-bioc2u-rnaseq:release"])

    def test_warns_when_private(self):
        reg = FakeRegistry({f"{SOURCE}:devel": DEVEL}, public=False)
        _, _, stderr = self.publish(reg)
        self.assertIn(f"{TARGET} is not publicly readable", stderr)

    def test_failed_copy_removes_the_image(self):
        def fail_push(args, check):
            self.commands.append(args)
            if args[1] == "push":
                raise alias.subprocess.CalledProcessError(1, args)
        reg = FakeRegistry({f"{SOURCE}:devel": DEVEL})
        with self.assertRaises(alias.subprocess.CalledProcessError):
            alias.publish(self.config, "acme", "rnaseq", COMBO, reg, run=fail_push)
        self.assertEqual(self.commands[-1], ["docker", "image", "rm", f"{SOURCE}@{DEVEL}", f"{TARGET}:devel"])

    def test_nothing_to_copy(self):
        found, pushed, _ = self.publish(FakeRegistry({}))
        self.assertEqual((found, pushed), (0, []))
        self.assertEqual(self.commands, [])


class ApprovalTest(unittest.TestCase):
    def check(self, alias_name, combo, specs, aliases):
        stub = types.SimpleNamespace(load=lambda root: (specs, aliases))
        with mock.patch.object(alias, "combos", stub):
            alias.check_approved(alias_name, combo, Path("combos"))

    def test_approved(self):
        self.check("rnaseq", COMBO, {COMBO: {}}, {"rnaseq": COMBO})

    def test_rejections(self):
        cases = [
            ("rnaseq", COMBO, {}, {"rnaseq": COMBO}, alias.AliasError),
            ("rnaseq", COMBO, {COMBO: {}}, {}, alias.AliasError),
            ("rnaseq", COMBO, {COMBO: {}, "0" * 16: {}}, {"rnaseq": "0" * 16}, alias.AliasError),
            ("rnaseq", "not-an-id", {}, {}, alias.AliasError),
            ("rnaseq", "434da92b86a4", {}, {}, alias.AliasError),
            ("release", COMBO, {COMBO: {}}, {"release": COMBO}, alias.spec.SpecError),
            ("Bad--Alias", COMBO, {COMBO: {}}, {}, alias.spec.SpecError),
        ]
        for name, combo, specs, aliases, error in cases:
            with self.subTest(name=name, combo=combo), self.assertRaises(error):
                self.check(name, combo, specs, aliases)


if __name__ == "__main__":
    unittest.main()
