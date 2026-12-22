import contextlib
import datetime
import hashlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

# The planner imports these modules; every test replaces them with stubs.
for _name in ("combos", "fingerprint", "registry", "resolver"):
    if importlib.util.find_spec(f"bpc.{_name}") is None:
        sys.modules[f"bpc.{_name}"] = types.ModuleType(f"bpc.{_name}")

import plan  # noqa: E402
from bpc import bioc, spec  # noqa: E402

VERSIONS = {"release": bioc.branch_info("release", "3.23"), "devel": bioc.branch_info("devel", "3.24")}
RELEASE_BASE = "ghcr.io/bioconductor/bioconductor:RELEASE_3_23"
DEVEL_BASE = "ghcr.io/bioconductor/bioconductor:devel"
BIOC2U_BASE = "ghcr.io/bioconductor/bioc2u-user:noble-bioc-3.23"
DIGESTS = {RELEASE_BASE: "sha256:" + "1" * 64, DEVEL_BASE: "sha256:" + "2" * 64,
           BIOC2U_BASE: "sha256:" + "3" * 64}
BIOC_VERSION = {DIGESTS[RELEASE_BASE]: "3.23", DIGESTS[DEVEL_BASE]: "3.24", DIGESTS[BIOC2U_BASE]: "3.23"}
BUILDER_HASH = "b" * 64
COMBO_SPEC = spec.normalize({"schema": 1, "packages": [
    {"name": "limma", "deps": True, "suggests": False},
    {"name": "DESeq2", "deps": True, "suggests": False}]})
COMBO_ID = spec.combo_id(COMBO_SPEC)
TODAY = datetime.date(2026, 10, 6)
BUILDER_SOURCE = "https://github.com/acme/biocpkgcontainers"


def fake_fingerprint(builder_hash, base_digest, spec_, lock_rows, source):
    payload = json.dumps([builder_hash, base_digest, source, spec.canonical(spec_), lock_rows], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def lock_for(names):
    rows = [{"package": n, "version": "1.0", "repo": "BioCsoft", "needs_compilation": n == "DESeq2"}
            for n in names]
    return sorted(rows + [{"package": "Rcpp", "version": "1.1", "repo": "CRAN",
                           "needs_compilation": True}], key=lambda r: r["package"])


class ResolverError(RuntimeError):
    pass


class RegistryError(RuntimeError):
    pass


class FakeResolver:
    ResolverError = ResolverError

    def __init__(self, packages, version_override=None):
        self.packages = packages
        self.version_override = version_override or {}
        self.pulled = []
        self.resolved = {}

    def _version(self, base_ref):
        digest = base_ref.split("@", 1)[1]
        return self.version_override.get(digest, BIOC_VERSION[digest])

    def pull(self, base_ref):
        self.pulled.append(base_ref)

    def list_packages(self, base_ref, repos, builder_dir, workdir):
        assert repos == ["BioCsoft"]
        assert Path(workdir).is_dir()
        return {"bioc_version": self._version(base_ref),
                "packages": [{"package": p, "version": "1.0"} for p in self.packages]}

    def resolve(self, base_ref, items, builder_dir, workdir, max_install=2500):
        assert max_install == 2500
        self.resolved[base_ref] = [i["key"] for i in items]
        results = {}
        for item in items:
            names = [e["name"] for e in item["spec"]["packages"]]
            if "Broken" in names:
                results[item["key"]] = {"ok": False, "error": "unknown package Broken",
                                        "lock": [], "dropped": []}
            else:
                results[item["key"]] = {"ok": True, "error": None, "lock": lock_for(names),
                                        "dropped": ["NotThere"]}
        return {"r_version": "4.6.1", "bioc_version": self._version(base_ref), "repos": {},
                "items": results}


class FakeRegistry:
    def __init__(self, existing, failing=(), failing_bases=()):
        self.existing = existing
        self.failing = set(failing)
        self.failing_bases = set(failing_bases)
        self.queried = []

    def index_digest(self, ref):
        if ref in self.failing_bases:
            raise RegistryError(f"HEAD {ref} returned 503")
        return DIGESTS.get(ref)

    def fingerprints(self, refs, workers=16, errors=None):
        self.queried.extend(refs)
        found = {}
        for ref in refs:
            if ref not in self.failing:
                found[ref] = self.existing.get(ref)
            elif errors is None:
                raise RegistryError(f"GET {ref} failed")
            else:
                errors[ref] = f"GET {ref} failed"
        return found


class PlanTestCase(unittest.TestCase):
    packages = ["DESeq2", "limma", "Broken"]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.out = self.tmp / "out"
        self.combos_dir = self.tmp / "combos"
        (self.combos_dir / "specs").mkdir(parents=True)
        self.combo_targets = [{"branch": "devel", "variant": "bioc2u"},
                              {"branch": "release", "variant": "bioconductor"}]
        self.resolver = FakeResolver(self.packages)
        self.existing = {}
        self.failing = set()
        self.failing_bases = set()
        self.removed = []

    def run_plan(self, *args, resolver=None):
        resolver = resolver or self.resolver
        self.registry = FakeRegistry(self.existing, self.failing, self.failing_bases)
        stubs = {
            "fingerprint": types.SimpleNamespace(builder_hash=lambda d: BUILDER_HASH,
                                                 fingerprint=fake_fingerprint,
                                                 weight=lambda rows: 2 * len(rows)),
            "registry": types.SimpleNamespace(Registry=lambda token: self.registry,
                                              RegistryError=RegistryError),
            "resolver": resolver,
            "combos": types.SimpleNamespace(
                load=lambda root: ({COMBO_ID: {"spec": COMBO_SPEC, "targets": self.combo_targets}},
                                   {"rnaseq": COMBO_ID}),
                CombosError=RuntimeError),
        }
        argv = ["--out", str(self.out), "--owner", "Acme", "--combos-dir", str(self.combos_dir), *args]
        stderr = io.StringIO()
        with mock.patch.multiple(plan, **stubs), \
                mock.patch.object(plan.bioc, "versions", return_value=VERSIONS), \
                mock.patch.object(plan.failures, "today", return_value=TODAY), \
                mock.patch.object(plan, "remove_image", side_effect=self.removed.append), \
                mock.patch.dict("os.environ", {"GITHUB_ACTIONS": ""}), \
                contextlib.redirect_stderr(stderr):
            code = plan.main(argv)
        self.stderr = stderr.getvalue()
        return code

    def read(self, name):
        return json.loads((self.out / name).read_text())

    def batches(self):
        return [self.read(f"batches/{m['batch']}.json") for m in self.read("plan.json")["matrix"]]

    def planned(self):
        return {(b["target"], i["key"]): i for b in self.batches() for i in b["items"]}

    def expected_fingerprint(self, base, spec_, names, source=BUILDER_SOURCE):
        return fake_fingerprint(BUILDER_HASH, DIGESTS[base], spec_, lock_for(names), source)

    def statuses(self, target="release/bioconductor"):
        return {k: v["status"] for k, v in self.read("resolution.json")[target]["items"].items()}

    def targets(self):
        return {t["target"]: t for t in self.read("plan.json")["summary"]["targets"]}

    def write_failures(self, records, target="release/bioconductor"):
        path = self.tmp / "failures.json"
        path.write_text(json.dumps({"schema": 1, "targets": {target: records}}))
        return str(path)


class EndToEndTest(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.existing = {
            "ghcr.io/acme/deseq2:3.23":
                self.expected_fingerprint(RELEASE_BASE, spec.package_spec("DESeq2"), ["DESeq2"]),
            "ghcr.io/acme/limma:3.23": "0" * 64,
        }
        self.assertEqual(self.run_plan(), 0, self.stderr)

    def test_up_to_date_images_are_skipped(self):
        planned = self.planned()
        self.assertNotIn(("release/bioconductor", "package:DESeq2"), planned)
        self.assertIn(("release/bioconductor", "package:limma"), planned)
        self.assertIn(("devel/bioconductor", "package:DESeq2"), planned)
        self.assertIn(("release/bioc2u", "package:DESeq2"), planned)

    def test_registry_is_queried_with_the_first_ref(self):
        self.assertIn("ghcr.io/acme/deseq2:3.23", self.registry.queried)
        self.assertNotIn("ghcr.io/acme/deseq2:release", self.registry.queried)

    def test_unresolved_items_are_reported_not_planned(self):
        self.assertFalse([k for k in self.planned() if k[1] == "package:Broken"])
        resolution = self.read("resolution.json")
        self.assertEqual(resolution["release/bioconductor"]["items"]["package:Broken"],
                         {"status": "unresolved", "n_install": None, "error": "unknown package Broken"})
        self.assertIn("unknown package Broken", (self.out / "summary.md").read_text())

    def test_resolution_statuses(self):
        items = self.read("resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(items["package:DESeq2"]["status"], "current")
        self.assertEqual(items["package:limma"]["status"], "outdated")
        self.assertEqual(items[f"combo:{COMBO_ID}"]["status"], "missing")
        self.assertEqual(items["package:limma"]["n_install"], 2)
        self.assertEqual(items["package:limma"]["dropped"], ["NotThere"])

    def test_batch_file(self):
        batch = next(b for b in self.batches() if b["target"] == "release/bioc2u")
        self.assertEqual(batch["branch"], "release")
        self.assertEqual(batch["bioc_branch"], "RELEASE_3_23")
        self.assertEqual(batch["bioc_version"], "3.23")
        self.assertEqual(batch["variant"], "bioc2u")
        self.assertEqual(batch["base"], f"ghcr.io/bioconductor/bioc2u-user@{DIGESTS[BIOC2U_BASE]}")
        self.assertNotIn("source_repo", batch)
        item = next(i for i in batch["items"] if i["key"] == "package:DESeq2")
        self.assertEqual(item["kind"], "package")
        self.assertEqual(item["id"], "DESeq2")
        self.assertEqual(item["refs"], ["ghcr.io/acme/bioc2u-deseq2:3.23",
                                        "ghcr.io/acme/bioc2u-deseq2:RELEASE_3_23",
                                        "ghcr.io/acme/bioc2u-deseq2:release"])
        self.assertEqual(item["spec"], spec.package_spec("DESeq2"))
        self.assertEqual(item["planned_fingerprint"],
                         self.expected_fingerprint(BIOC2U_BASE, spec.package_spec("DESeq2"), ["DESeq2"]))
        self.assertEqual(item["source"], BUILDER_SOURCE)
        self.assertEqual(set(item), {"key", "kind", "id", "refs", "source", "spec", "planned_fingerprint"})

    def test_package_images_link_to_their_repository(self):
        repos = self.tmp / "repos.txt"
        repos.write_text("biocpkgcontainers\ndeseq2\ncombos\n.github\n")
        self.out = self.tmp / "linked"
        self.assertEqual(self.run_plan("--package-repos", str(repos)), 0, self.stderr)
        planned = self.planned()
        deseq2 = planned[("release/bioc2u", "package:DESeq2")]
        self.assertEqual(deseq2["source"], "https://github.com/acme/deseq2")
        self.assertEqual(deseq2["planned_fingerprint"],
                         self.expected_fingerprint(BIOC2U_BASE, spec.package_spec("DESeq2"), ["DESeq2"],
                                                   "https://github.com/acme/deseq2"))
        self.assertEqual(deseq2["stage"], "ghcr.io/acme/build-staging:release-bioc2u-package-deseq2")
        self.assertEqual(planned[("release/bioc2u", "package:limma")]["source"], BUILDER_SOURCE)
        self.assertNotIn("stage", planned[("release/bioc2u", "package:limma")])
        self.assertNotIn("stage", planned[("release/bioconductor", f"combo:{COMBO_ID}")])
        self.assertEqual(planned[("release/bioconductor", f"combo:{COMBO_ID}")]["source"], BUILDER_SOURCE)

    def test_unreadable_package_repos_link_to_the_builder(self):
        self.out = self.tmp / "unlinked"
        self.assertEqual(self.run_plan("--package-repos", str(self.tmp / "missing.txt")), 0, self.stderr)
        self.assertIn("ignoring the package repositories", self.stderr)
        self.assertEqual({i["source"] for i in self.planned().values()}, {BUILDER_SOURCE})

    def test_combo_refs_include_aliases(self):
        item = self.planned()[("release/bioconductor", f"combo:{COMBO_ID}")]
        self.assertEqual(item["refs"], [
            f"ghcr.io/acme/combo-{COMBO_ID}:3.23",
            f"ghcr.io/acme/combo-{COMBO_ID}:RELEASE_3_23",
            f"ghcr.io/acme/combo-{COMBO_ID}:release",
            "ghcr.io/acme/combo-rnaseq:3.23",
            "ghcr.io/acme/combo-rnaseq:RELEASE_3_23",
            "ghcr.io/acme/combo-rnaseq:release",
        ])
        self.assertEqual(item["spec"], COMBO_SPEC)

    def test_combos_only_on_their_targets(self):
        targets = {t for t, key in self.planned() if key.startswith("combo:")}
        self.assertEqual(targets, {"release/bioconductor"})

    def test_unavailable_target_is_skipped(self):
        summary = {t["target"]: t for t in self.read("plan.json")["summary"]["targets"]}
        self.assertEqual(summary["devel/bioc2u"]["status"], "unavailable")
        self.assertIn("noble-bioc-3.24", summary["devel/bioc2u"]["reason"])
        self.assertIn("noble-bioc-3.24", self.stderr)
        self.assertEqual(len(self.resolver.pulled), 3)

    def test_matrix_and_summary(self):
        data = self.read("plan.json")
        matrix = data["matrix"]
        self.assertEqual([m["batch"] for m in matrix], list(range(1, len(matrix) + 1)))
        for entry, batch in zip(matrix, self.batches()):
            self.assertEqual(entry["target"], batch["target"])
            self.assertEqual(entry["count"], len(batch["items"]))
        summary = data["summary"]
        # release/bioconductor: limma + combo; devel: DESeq2, limma; release/bioc2u: DESeq2, limma
        self.assertEqual(summary["items"], 6)
        self.assertEqual(summary["deferred_items"], 0)
        self.assertEqual(summary["versions"], {"release": "3.23", "devel": "3.24"})
        by_target = {t["target"]: t for t in summary["targets"]}
        self.assertEqual(by_target["release/bioconductor"]["candidates"], 4)
        self.assertEqual(by_target["release/bioconductor"]["current"], 1)
        self.assertEqual(by_target["release/bioconductor"]["unresolved"], 1)
        self.assertEqual(by_target["release/bioconductor"]["planned"], 2)
        self.assertTrue((self.out / "summary.md").read_text().startswith("## Build plan"))


class OptionsTest(PlanTestCase):
    def test_force_plans_current_images(self):
        self.existing = {"ghcr.io/acme/deseq2:3.23":
                         self.expected_fingerprint(RELEASE_BASE, spec.package_spec("DESeq2"), ["DESeq2"])}
        self.assertEqual(self.run_plan("--force"), 0, self.stderr)
        self.assertIn(("release/bioconductor", "package:DESeq2"), self.planned())
        items = self.read("resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(items["package:DESeq2"]["status"], "forced")

    def skip_limma(self):
        config = json.loads(plan.project_config.DEFAULT_PATH.read_text(encoding="utf-8"))
        config["package_skip"] = ["LIMMA"]
        path = self.tmp / "project.json"
        path.write_text(json.dumps(config), encoding="utf-8")
        return str(path)

    def test_skipped_packages_are_not_planned(self):
        self.assertEqual(self.run_plan("--config", self.skip_limma()), 0, self.stderr)
        self.assertNotIn("package:limma", self.statuses())
        self.assertIn("package:DESeq2", self.statuses())

    def test_skipped_packages_are_planned_when_named(self):
        self.assertEqual(self.run_plan("--config", self.skip_limma(), "--ids", '["limma"]'), 0, self.stderr)
        self.assertEqual(self.statuses()["package:limma"], "missing")

    def test_ids_filter_packages(self):
        code = self.run_plan("--scope", "packages", "--ids", '["deseq2", "Missing"]',
                             "--branches", "release", "--variants", "bioconductor")
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(set(self.planned()), {("release/bioconductor", "package:DESeq2")})
        self.assertEqual(self.read("plan.json")["summary"]["unmatched_ids"], ["missing"])

    def test_combo_dispatch_pulls_only_its_bases(self):
        code = self.run_plan("--scope", "combos", "--ids", json.dumps([COMBO_ID]))
        self.assertEqual(code, 0, self.stderr)
        self.assertEqual(set(self.planned()), {("release/bioconductor", f"combo:{COMBO_ID}")})
        self.assertEqual(self.resolver.pulled, [f"ghcr.io/bioconductor/bioconductor@{DIGESTS[RELEASE_BASE]}"])
        self.assertEqual(self.read("plan.json")["summary"]["unmatched_ids"], [])

    def test_packages_scope_ignores_combos(self):
        self.assertEqual(self.run_plan("--scope", "packages"), 0, self.stderr)
        self.assertFalse([k for k in self.planned() if k[1].startswith("combo:")])

    def test_missing_combos_checkout(self):
        (self.combos_dir / "specs").rmdir()
        self.assertEqual(self.run_plan("--scope", "combos"), 0, self.stderr)
        self.assertEqual(self.read("plan.json")["matrix"], [])
        self.assertEqual(self.resolver.pulled, [])

    def test_max_jobs_defers_rebuilds_first(self):
        self.existing = {"ghcr.io/acme/limma:3.23": "0" * 64}
        code = self.run_plan("--scope", "packages", "--max-items", "1", "--max-jobs", "4")
        self.assertEqual(code, 0, self.stderr)
        data = self.read("plan.json")
        self.assertEqual(len(data["matrix"]), 4)
        self.assertEqual(data["summary"]["deferred_batches"], 2)
        self.assertEqual(data["summary"]["deferred_items"], 2)
        self.assertNotIn(("release/bioconductor", "package:limma"), self.planned())
        self.assertIn("deferred", self.stderr)
        deferred = sum(t["deferred"] for t in data["summary"]["targets"])
        self.assertEqual(deferred, 2)

    def test_batches_respect_weight_and_count(self):
        self.assertEqual(self.run_plan("--max-weight", "4", "--max-items", "1"), 0, self.stderr)
        for entry in self.read("plan.json")["matrix"]:
            self.assertEqual(entry["count"], 1)

    def test_version_mismatch_fails_the_target(self):
        resolver = FakeResolver(self.packages, version_override={DIGESTS[DEVEL_BASE]: "3.23"})
        self.assertEqual(self.run_plan(resolver=resolver), 0, self.stderr)
        summary = {t["target"]: t for t in self.read("plan.json")["summary"]["targets"]}
        self.assertEqual(summary["devel/bioconductor"]["status"], "failed")
        self.assertFalse([k for k in self.planned() if k[0] == "devel/bioconductor"])
        self.assertIn(("release/bioconductor", "package:DESeq2"), self.planned())

    def test_resolver_failure_fails_only_that_target(self):
        resolver = FakeResolver(self.packages)
        original = resolver.resolve

        def resolve(base_ref, *args, **kwargs):
            if DIGESTS[DEVEL_BASE] in base_ref:
                raise ResolverError("Rscript exited with status 1")
            return original(base_ref, *args, **kwargs)
        resolver.resolve = resolve
        self.assertEqual(self.run_plan(resolver=resolver), 0, self.stderr)
        summary = {t["target"]: t for t in self.read("plan.json")["summary"]["targets"]}
        self.assertEqual(summary["devel/bioconductor"]["status"], "failed")
        self.assertIn("status 1", summary["devel/bioconductor"]["reason"])
        self.assertEqual(summary["release/bioconductor"]["status"], "planned")

    def test_prune_bases(self):
        self.assertEqual(self.run_plan("--prune-bases"), 0, self.stderr)
        self.assertEqual(self.removed, self.resolver.pulled)

    def test_bases_are_kept_by_default(self):
        self.assertEqual(self.run_plan(), 0, self.stderr)
        self.assertEqual(self.removed, [])

    def test_case_collision_is_an_error(self):
        resolver = FakeResolver(["Foo", "foo"])
        self.assertEqual(self.run_plan("--scope", "packages", resolver=resolver), 1)
        self.assertIn("same image repository", self.stderr)

    def test_existing_output_is_not_overwritten(self):
        (self.out / "batches").mkdir(parents=True)
        (self.out / "batches" / "1.json").write_text("{}")
        self.assertEqual(self.run_plan(), 1)
        self.assertEqual((self.out / "batches" / "1.json").read_text(), "{}")


class AliasTest(PlanTestCase):
    def setUp(self):
        super().setUp()
        self.combo = self.expected_fingerprint(RELEASE_BASE, COMBO_SPEC, ["DESeq2", "limma"])
        self.id_ref = f"ghcr.io/acme/combo-{COMBO_ID}:3.23"
        self.alias_ref = "ghcr.io/acme/combo-rnaseq:3.23"

    def test_alias_without_images_is_planned(self):
        self.existing = {self.id_ref: self.combo}
        self.assertEqual(self.run_plan("--scope", "combos"), 0, self.stderr)
        self.assertEqual(self.statuses()[f"combo:{COMBO_ID}"], "incomplete")
        self.assertIn(("release/bioconductor", f"combo:{COMBO_ID}"), self.planned())
        self.assertIn(self.alias_ref, self.registry.queried)

    def test_alias_with_an_older_image_is_planned(self):
        self.existing = {self.id_ref: self.combo, self.alias_ref: "0" * 64}
        self.assertEqual(self.run_plan("--scope", "combos"), 0, self.stderr)
        self.assertEqual(self.statuses()[f"combo:{COMBO_ID}"], "incomplete")

    def test_published_alias_is_current(self):
        self.existing = {self.id_ref: self.combo, self.alias_ref: self.combo}
        self.assertEqual(self.run_plan("--scope", "combos"), 0, self.stderr)
        self.assertEqual(self.statuses()[f"combo:{COMBO_ID}"], "current")
        self.assertEqual(self.planned(), {})


class RegistryErrorTest(PlanTestCase):
    def test_unreadable_label_plans_the_image(self):
        self.failing = {"ghcr.io/acme/limma:3.23"}
        self.assertEqual(self.run_plan(), 0, self.stderr)
        self.assertEqual(self.statuses()["package:limma"], "unknown")
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())
        self.assertIn("cannot read the labels of 1 images", self.stderr)

    def test_mostly_unreadable_labels_fail_only_that_target(self):
        self.failing = {"ghcr.io/acme/limma:3.23", "ghcr.io/acme/deseq2:3.23",
                        f"ghcr.io/acme/combo-{COMBO_ID}:3.23"}
        self.assertEqual(self.run_plan(), 0, self.stderr)
        targets = self.targets()
        self.assertEqual(targets["release/bioconductor"]["status"], "failed")
        self.assertIn("3 of 4 lookups failed", targets["release/bioconductor"]["reason"])
        self.assertEqual(targets["devel/bioconductor"]["status"], "planned")
        self.assertFalse([k for k in self.planned() if k[0] == "release/bioconductor"])

    def test_base_lookup_error_fails_only_that_target(self):
        self.failing_bases = {DEVEL_BASE}
        self.assertEqual(self.run_plan(), 0, self.stderr)
        targets = self.targets()
        self.assertEqual(targets["devel/bioconductor"]["status"], "failed")
        self.assertIn("503", targets["devel/bioconductor"]["reason"])
        self.assertEqual(targets["release/bioconductor"]["status"], "planned")


class FailureTest(PlanTestCase):
    def record(self, last, failures=3, builder=BUILDER_HASH):
        return {"failures": failures, "last": last, "builder": builder}

    def test_recent_failure_waits(self):
        path = self.write_failures({"package:limma": self.record("2026-10-04")})
        self.assertEqual(self.run_plan("--failures", path), 0, self.stderr)
        self.assertEqual(self.statuses()["package:limma"], "failing")
        self.assertNotIn(("release/bioconductor", "package:limma"), self.planned())
        self.assertIn(("devel/bioconductor", "package:limma"), self.planned())
        self.assertEqual(self.targets()["release/bioconductor"]["failing"], 1)
        self.assertIn("1 images whose last builds failed", (self.out / "summary.md").read_text())
        entry = self.read("resolution.json")["release/bioconductor"]["items"]["package:limma"]
        self.assertEqual((entry["failures"], entry["last_failure"]), (3, "2026-10-04"))

    def test_due_failure_is_retried_last(self):
        path = self.write_failures({"package:limma": self.record("2026-10-02")})
        self.assertEqual(self.run_plan("--failures", path, "--max-items", "1"), 0, self.stderr)
        order = [(b["target"], b["items"][0]["key"]) for b in self.batches()]
        self.assertEqual(order[-2:], [("release/bioconductor", "package:limma"),
                                      ("release/bioconductor", f"combo:{COMBO_ID}")])

    def test_due_failure_has_reserved_jobs(self):
        path = self.write_failures({"package:limma": self.record("2026-10-02")})
        arguments = ("--scope", "packages", "--failures", path, "--max-items", "1", "--max-jobs", "2")
        self.assertEqual(self.run_plan(*arguments), 0, self.stderr)
        self.assertEqual(len(self.planned()), 2)
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())

    def test_builder_change_retries_at_once(self):
        path = self.write_failures({"package:limma": self.record("2026-10-06", builder="c" * 64)})
        self.assertEqual(self.run_plan("--failures", path), 0, self.stderr)
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())

    def test_requested_ids_are_retried(self):
        path = self.write_failures({"package:limma": self.record("2026-10-06")})
        code = self.run_plan("--failures", path, "--scope", "packages", "--ids", '["limma"]')
        self.assertEqual(code, 0, self.stderr)
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())

    def test_missing_file_has_no_failures(self):
        self.assertEqual(self.run_plan("--failures", str(self.tmp / "absent.json")), 0, self.stderr)
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())

    def test_invalid_file_is_ignored(self):
        path = self.tmp / "failures.json"
        path.write_text('{"schema": 1, "targets": {"release/bioconductor": {"package:limma": {}}}}')
        self.assertEqual(self.run_plan("--failures", str(path)), 0, self.stderr)
        self.assertIn("ignoring the failure records", self.stderr)
        self.assertIn(("release/bioconductor", "package:limma"), self.planned())


class PriorityTest(PlanTestCase):
    def test_combos_are_deferred_before_packages(self):
        self.assertEqual(self.run_plan("--max-items", "1", "--max-jobs", "6"), 0, self.stderr)
        self.assertNotIn(("release/bioconductor", f"combo:{COMBO_ID}"), self.planned())
        self.assertEqual(len(self.planned()), 6)
        self.assertEqual(self.read("plan.json")["summary"]["deferred_items"], 1)


class OnlyMissingTest(PlanTestCase):
    def setUp(self):
        super().setUp()
        combo = self.expected_fingerprint(RELEASE_BASE, COMBO_SPEC, ["DESeq2", "limma"])
        self.existing = {
            "ghcr.io/acme/deseq2:3.23": "0" * 64,
            "ghcr.io/acme/limma:3.23": "0" * 64,
            f"ghcr.io/acme/combo-{COMBO_ID}:3.23": combo,
        }

    def test_published_combos_pull_no_base(self):
        self.existing["ghcr.io/acme/combo-rnaseq:3.23"] = "0" * 64
        self.assertEqual(self.run_plan("--scope", "combos", "--only-missing"), 0, self.stderr)
        self.assertEqual(self.read("plan.json")["matrix"], [])
        self.assertEqual(self.resolver.pulled, [])

    def test_only_unpublished_images_are_planned(self):
        self.assertEqual(self.run_plan("--only-missing"), 0, self.stderr)
        planned = self.planned()
        self.assertNotIn(("release/bioconductor", "package:limma"), planned)
        self.assertNotIn(("release/bioconductor", "package:DESeq2"), planned)
        self.assertIn(("release/bioconductor", f"combo:{COMBO_ID}"), planned)
        self.assertIn(("devel/bioconductor", "package:limma"), planned)
        self.assertTrue(self.read("plan.json")["summary"]["only_missing"])


class ArgumentTest(unittest.TestCase):
    def parse(self, *args):
        with contextlib.redirect_stderr(io.StringIO()):
            return plan.parse_args(["--out", "x", *args])

    def test_defaults(self):
        options = self.parse()
        self.assertEqual(options.scope, "all")
        self.assertEqual(options.ids, frozenset())
        self.assertEqual(options.branches, ["release", "devel"])
        self.assertEqual(options.variants, ["bioconductor", "bioc2u"])
        self.assertIsNone(options.max_jobs)

    def test_ids(self):
        self.assertEqual(self.parse("--ids", '["DESeq2", "434da92b86a4178f"]').ids,
                         frozenset({"deseq2", "434da92b86a4178f"}))
        for bad in ("not json", '{"a": 1}', '["../etc"]', '["x"]', "[1]", '["a b"]', '["434da92b86a4"]',
                    json.dumps(["ab"] * (plan.MAX_IDS + 1))):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.parse("--ids", bad)

    def test_lists(self):
        self.assertEqual(self.parse("--branches", "devel").branches, ["devel"])
        for flag, bad in (("--branches", "release,release"), ("--branches", "stable"),
                          ("--variants", ""), ("--variants", "conda")):
            with self.subTest(flag=flag, bad=bad), self.assertRaises(SystemExit):
                self.parse(flag, bad)

    def test_bounds(self):
        self.assertEqual(self.parse("--max-jobs", "256").max_jobs, 256)
        for bad in ("0", "257", "ten"):
            with self.subTest(bad=bad), self.assertRaises(SystemExit):
                self.parse("--max-jobs", bad)
        with self.assertRaises(SystemExit):
            self.parse("--scope", "everything")


if __name__ == "__main__":
    unittest.main()
