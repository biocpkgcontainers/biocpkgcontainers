import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import build_batch  # noqa: E402
from bpc import fingerprint, spec  # noqa: E402
from bpc.registry import RegistryError  # noqa: E402
from bpc.resolver import CommandResult  # noqa: E402

BUILDER = REPO / "builder"
DIGEST = "sha256:" + "d" * 64
BASE = f"ghcr.io/bioconductor/bioconductor@{DIGEST}"
COMBO_SPEC = spec.normalize({"schema": 1, "packages": [
    {"name": "limma", "deps": True, "suggests": False},
    {"name": "DESeq2", "deps": True, "suggests": False}]})
COMBO_ID = spec.combo_id(COMBO_SPEC)
PACKAGE_REFS = ["ghcr.io/acme/deseq2:RELEASE_3_23", "ghcr.io/acme/deseq2:release"]
COMBO_REFS = [f"ghcr.io/acme/combo-{COMBO_ID}:RELEASE_3_23",
              f"ghcr.io/acme/combo-{COMBO_ID}:release",
              "ghcr.io/acme/combo-my-combo:RELEASE_3_23",
              "ghcr.io/acme/combo-my-combo:release"]
LOCK = [
    {"package": "BiocGenerics", "version": "0.56.0", "repo": "BioCcontainers", "needs_compilation": False},
    {"package": "DESeq2", "version": "1.50.0", "repo": "BioCsoft", "needs_compilation": True},
]
PACKAGE_SOURCE = "https://github.com/acme/DESeq2"
STAGE = "ghcr.io/acme/build-staging:release-bioconductor-package-deseq2"
BUILDER_SOURCE = "https://github.com/acme/biocpkgcontainers"


def make_batch():
    return {
        "target": "release/bioconductor", "branch": "release", "bioc_branch": "RELEASE_3_23",
        "bioc_version": "3.23", "variant": "bioconductor", "base": BASE,
        "items": [
            {"key": "package:DESeq2", "kind": "package", "id": "DESeq2", "refs": list(PACKAGE_REFS),
             "source": PACKAGE_SOURCE, "spec": spec.package_spec("DESeq2"), "planned_fingerprint": "e" * 64},
            {"key": f"combo:{COMBO_ID}", "kind": "combo", "id": COMBO_ID, "refs": list(COMBO_REFS),
             "source": BUILDER_SOURCE, "spec": COMBO_SPEC, "planned_fingerprint": "e" * 64},
        ],
    }


def locks(**overrides):
    items = {
        "package:DESeq2": {"ok": True, "error": None, "lock": LOCK, "dropped": []},
        f"combo:{COMBO_ID}": {"ok": True, "error": None, "lock": LOCK[1:], "dropped": []},
    }
    items.update(overrides)
    return {"r_version": "4.6.1", "bioc_version": "3.23", "repos": {}, "items": items}


def expected_fingerprint(item_spec, rows, source=PACKAGE_SOURCE):
    return fingerprint.fingerprint(fingerprint.builder_hash(BUILDER), DIGEST, item_spec, rows, source)


class FakeDocker:
    def __init__(self, resolved, fail_build=(), push_failures=None, resolve_status=0):
        self.resolved = resolved
        self.fail_build = set(fail_build)
        self.push_failures = dict(push_failures or {})
        self.resolve_status = resolve_status
        self.calls = []
        self.contexts = {}
        self.on_build = None

    def run(self, args, *, timeout=None, quiet=False):
        self.calls.append(list(args))
        command = args[0]
        if command == "run":
            if self.resolve_status:
                return CommandResult(self.resolve_status, "Error: cannot open URL\n")
            work = next(Path(a.split(":")[0]) for a in args if a.endswith(":/work"))
            (work / "locks.json").write_text(json.dumps(self.resolved))
        elif command == "build":
            context = Path(args[-1])
            tags = [args[i + 1] for i, a in enumerate(args) if a == "--tag"]
            self.contexts[tags[0]] = {p.name: p.read_text() for p in context.iterdir()}
            if self.on_build:
                self.on_build(tags[0])
            if tags[0] in self.fail_build:
                return CommandResult(1, "step 3/3\nERROR: install.R failed\n")
        elif command == "push":
            if self.push_failures.get(args[1], 0) > 0:
                self.push_failures[args[1]] -= 1
                return CommandResult(1, "denied\n")
        return CommandResult(0, "")

    def commands(self, name):
        return [c for c in self.calls if c[0] == name]

    def build_args(self, first_tag):
        for call in self.commands("build"):
            if call[call.index("--tag") + 1] == first_tag:
                return dict(call[i + 1].split("=", 1) for i, a in enumerate(call) if a == "--build-arg")
        raise AssertionError(f"no build for {first_tag}")


class FakeRegistry:
    def __init__(self, labels=None, private=(), fail_labels=False):
        self.label_map = labels or {}
        self.private = set(private)
        self.fail_labels = fail_labels
        self.probed = []
        self.queried = []

    def labels(self, ref, platform="linux/amd64"):
        self.queried.append(ref)
        if self.fail_labels:
            raise RegistryError("unavailable")
        return self.label_map.get(ref)

    def is_public(self, repository):
        self.probed.append(repository)
        return repository not in self.private


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


def on_resolve(docker, action):
    """Calls `action` before the resolution container of `docker` runs."""
    run = docker.run

    def wrapped(args, **kwargs):
        if args[0] == "run":
            action()
        return run(args, **kwargs)

    docker.run = wrapped


class BuildBatchTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.batch_file = self.tmp / "batch.json"
        self.batch_file.write_text(json.dumps(make_batch()))
        self.results_file = self.tmp / "results.json"
        self.summary_file = self.tmp / "summary.md"
        self.stdout = ""

    def run_batch(self, docker, registry, *flags, batch=None, clock=None):
        if batch is not None:
            self.batch_file.write_text(json.dumps(batch))
        argv = ["--batch", str(self.batch_file), "--builder-dir", str(BUILDER),
                "--workdir", str(self.tmp / "work"), "--results", str(self.results_file), *flags]
        out, err = io.StringIO(), io.StringIO()
        env = {"GITHUB_STEP_SUMMARY": str(self.summary_file), "REGISTRY_TOKEN": "top-secret"}
        with mock.patch.dict(os.environ, env), redirect_stdout(out), redirect_stderr(err), \
                mock.patch("time.sleep") as sleep:
            status = build_batch.main(argv, docker=docker, registry=registry, clock=clock)
        self.stdout = out.getvalue() + err.getvalue()
        self.sleeps = [c.args[0] for c in sleep.call_args_list]
        return status

    def results(self):
        return {r["key"]: r for r in json.loads(self.results_file.read_text())}

    def test_builds_and_pushes_every_item(self):
        docker, registry = FakeDocker(locks()), FakeRegistry()
        self.assertEqual(self.run_batch(docker, registry, "--push", "--strict"), 0, self.stdout)
        results = self.results()
        self.assertEqual({k: r["status"] for k, r in results.items()},
                         {"package:DESeq2": "built", f"combo:{COMBO_ID}": "built"})
        package = results["package:DESeq2"]
        self.assertEqual(package["fingerprint"], expected_fingerprint(spec.package_spec("DESeq2"), LOCK))
        self.assertEqual(package["n_install"], 2)
        self.assertEqual(package["refs"], PACKAGE_REFS)
        self.assertIsNone(package["error"])
        self.assertEqual(set(package), {"key", "status", "fingerprint", "refs", "n_install", "seconds", "error"})
        self.assertEqual(docker.calls[0], ["pull", "--quiet", BASE])
        self.assertEqual(len(docker.commands("run")), 1)
        self.assertEqual([c[1] for c in docker.commands("push")],
                         list(reversed(PACKAGE_REFS)) + list(reversed(COMBO_REFS)))
        self.assertEqual(registry.probed, ["ghcr.io/acme/deseq2",
                                           "ghcr.io/acme/combo-my-combo",
                                           f"ghcr.io/acme/combo-{COMBO_ID}"])
        self.assertEqual(registry.queried, [PACKAGE_REFS[0], COMBO_REFS[0]])
        self.assertEqual(len(docker.commands("image")), 2)
        self.assertEqual(docker.commands("builder"), [["builder", "prune", "--force"]] * 2)
        self.assertFalse((self.tmp / "work" / "context" / "0").exists())

    def test_build_command(self):
        docker = FakeDocker(locks())
        self.run_batch(docker, FakeRegistry(), "--strict")
        call = docker.commands("build")[0]
        self.assertEqual(call[:4], ["build", "--progress=plain", "--file", str(BUILDER / "Dockerfile")])
        self.assertEqual([call[i + 1] for i, a in enumerate(call) if a == "--tag"], PACKAGE_REFS)
        self.assertEqual(docker.build_args(PACKAGE_REFS[0]), {
            "BASE_IMAGE": BASE,
            "BPC_SOURCE": PACKAGE_SOURCE,
            "BPC_DESCRIPTION": "DESeq2 with its dependencies and suggested packages "
                               "(Bioconductor 3.23, bioconductor base)",
            "BPC_FINGERPRINT": expected_fingerprint(spec.package_spec("DESeq2"), LOCK),
            "BPC_ID": "DESeq2",
            "BPC_KIND": "package",
            "BPC_SPEC": spec.canonical(spec.package_spec("DESeq2")),
            "BPC_BRANCH": "RELEASE_3_23",
            "BPC_BIOC_VERSION": "3.23",
            "BPC_VARIANT": "bioconductor",
            "STRICT": "1",
        })
        combo_args = docker.build_args(COMBO_REFS[0])
        self.assertEqual(combo_args["BPC_DESCRIPTION"],
                         f"Package combination {COMBO_ID}: DESeq2, limma (Bioconductor 3.23, bioconductor base)")
        self.assertEqual(combo_args["BPC_KIND"], "combo")
        flat = " ".join(" ".join(c) for c in docker.calls)
        self.assertNotIn("top-secret", flat)

    def test_context_files(self):
        docker = FakeDocker(locks())
        self.run_batch(docker, FakeRegistry())
        context = docker.contexts[PACKAGE_REFS[0]]
        self.assertEqual(set(context), {"install.R", "sysreqs.sh", "holds.tsv", "lock.tsv", "spec.json"})
        self.assertEqual(context["lock.tsv"], "package\tversion\nBiocGenerics\t0.56.0\nDESeq2\t1.50.0\n")
        self.assertEqual(context["spec.json"], spec.canonical(spec.package_spec("DESeq2")) + "\n")
        self.assertEqual(context["install.R"], (BUILDER / "install.R").read_text())
        self.assertEqual(context["sysreqs.sh"], (BUILDER / "sysreqs.sh").read_text())
        self.assertEqual(context["holds.tsv"], (BUILDER / "holds.tsv").read_text())

    def test_large_packages_get_their_own_layers(self):
        large = [{"package": name, "version": "0.99.24", "repo": "BioCann", "needs_compilation": False}
                 for name in ("SNPlocs.Hsapiens.dbSNP155.GRCh37", "SNPlocs.Hsapiens.dbSNP155.GRCh38")]
        rows = [LOCK[0], *large, LOCK[1]]
        batch = make_batch()
        del batch["items"][1]
        docker = FakeDocker(locks(**{"package:DESeq2": {"ok": True, "error": None, "lock": rows, "dropped": []}}))
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push", "--strict", batch=batch), 0, self.stdout)

        tags = [[c[i + 1] for i, a in enumerate(c) if a == "--tag"] for c in docker.commands("build")]
        self.assertEqual(tags, [["bpc-layers:0"], ["bpc-layers:1"], PACKAGE_REFS])
        args = [docker.build_args(t[0]) for t in tags]
        self.assertEqual([a["BASE_IMAGE"] for a in args], [BASE, "bpc-layers:0", "bpc-layers:1"])
        self.assertEqual([a["STRICT"] for a in args], ["0", "0", "1"])
        labels = [[c[i + 1] for i, a in enumerate(c) if a == "--label"] for c in docker.commands("build")]
        base_label = [f"org.biocpkgcontainers.base={BASE}"]
        self.assertEqual(labels, [[], base_label, base_label])

        installed = [[line.split("\t")[0] for line in docker.contexts[t[0]]["lock.tsv"].splitlines()[1:]]
                     for t in tags]
        self.assertEqual(installed, [["BiocGenerics", "DESeq2"],
                                     ["BiocGenerics", large[0]["package"], "DESeq2"],
                                     [row["package"] for row in rows]])
        specs = [json.loads(docker.contexts[t[0]]["spec.json"]) for t in tags]
        self.assertEqual([s["packages"] for s in specs], [[], [], spec.package_spec("DESeq2")["packages"]])

        result = self.results()["package:DESeq2"]
        self.assertEqual(result["fingerprint"], expected_fingerprint(spec.package_spec("DESeq2"), rows))
        self.assertEqual([c[1] for c in docker.commands("push")], list(reversed(PACKAGE_REFS)))
        self.assertEqual(docker.commands("image"),
                         [["image", "rm", "--force", *PACKAGE_REFS, "bpc-layers:0", "bpc-layers:1"]])

    def test_failed_layer_stops_the_build(self):
        large = {"package": "SNPlocs.Hsapiens.dbSNP155.GRCh38", "version": "0.99.24", "repo": "BioCann",
                 "needs_compilation": False}
        docker = FakeDocker(locks(**{"package:DESeq2": {"ok": True, "error": None, "lock": [*LOCK, large],
                                                        "dropped": []}}), fail_build=["bpc-layers:0"])
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 1)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "failed")
        self.assertFalse(set(PACKAGE_REFS) & {c[1] for c in docker.commands("push")})

    def test_not_strict(self):
        docker = FakeDocker(locks())
        self.run_batch(docker, FakeRegistry())
        self.assertEqual(docker.build_args(PACKAGE_REFS[0])["STRICT"], "0")

    def test_up_to_date_items_are_skipped(self):
        current = expected_fingerprint(spec.package_spec("DESeq2"), LOCK)
        registry = FakeRegistry({PACKAGE_REFS[0]: {fingerprint.LABEL: current}})
        docker = FakeDocker(locks())
        self.assertEqual(self.run_batch(docker, registry, "--push"), 0)
        results = self.results()
        self.assertEqual(results["package:DESeq2"]["status"], "skipped")
        self.assertEqual(results["package:DESeq2"]["fingerprint"], current)
        self.assertEqual(results[f"combo:{COMBO_ID}"]["status"], "built")
        self.assertEqual(len(docker.commands("build")), 1)

    def staged_batch(self):
        batch = make_batch()
        batch["items"][0]["stage"] = STAGE
        return batch

    def test_staged_item_is_built_and_pushed_to_its_stage_only(self):
        docker = FakeDocker(locks())
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push", batch=self.staged_batch()), 0, self.stdout)
        result = self.results()["package:DESeq2"]
        self.assertEqual((result["status"], result["stage"]), ("built", STAGE))
        builds = [[c[i + 1] for i, a in enumerate(c) if a == "--tag"] for c in docker.commands("build")]
        self.assertEqual(builds[0], [STAGE])
        pushed = [c[1] for c in docker.commands("push")]
        self.assertIn(STAGE, pushed)
        self.assertFalse(set(PACKAGE_REFS) & set(pushed))

    def test_staged_item_with_a_current_stage_is_not_rebuilt(self):
        current = expected_fingerprint(spec.package_spec("DESeq2"), LOCK)
        registry = FakeRegistry({STAGE: {fingerprint.LABEL: current}})
        docker = FakeDocker(locks())
        self.assertEqual(self.run_batch(docker, registry, "--push", batch=self.staged_batch()), 0, self.stdout)
        result = self.results()["package:DESeq2"]
        self.assertEqual((result["status"], result["fingerprint"]), ("staged", current))
        self.assertNotIn(PACKAGE_REFS[0], registry.queried)
        self.assertEqual(len(docker.commands("build")), 1)

    def test_stage_is_only_valid_for_tagged_package_references(self):
        for change in (lambda b: b["items"][1].update(stage=STAGE),
                       lambda b: b["items"][0].update(stage=STAGE.split(":")[0] + "@" + DIGEST)):
            batch = make_batch()
            change(batch)
            with self.assertRaises(build_batch.BatchError):
                build_batch.validate_batch(batch)

    def test_alias_repository_without_the_image_gets_a_copy(self):
        combo = expected_fingerprint(COMBO_SPEC, LOCK[1:], BUILDER_SOURCE)
        registry = FakeRegistry({COMBO_REFS[0]: {fingerprint.LABEL: combo},
                                 COMBO_REFS[2]: {fingerprint.LABEL: "0" * 64}})
        docker = FakeDocker(locks())
        self.assertEqual(self.run_batch(docker, registry, "--push"), 0, self.stdout)
        result = self.results()[f"combo:{COMBO_ID}"]
        self.assertEqual((result["status"], result["fingerprint"]), ("copied", combo))
        self.assertEqual([c[c.index("--tag") + 1] for c in docker.commands("build")], [PACKAGE_REFS[0]])
        self.assertIn(["pull", "--quiet", COMBO_REFS[0]], docker.calls)
        self.assertEqual(docker.commands("tag"), [["tag", COMBO_REFS[0], COMBO_REFS[2]],
                                                  ["tag", COMBO_REFS[0], COMBO_REFS[3]]])
        self.assertEqual([c[1] for c in docker.commands("push")][-2:], [COMBO_REFS[3], COMBO_REFS[2]])
        self.assertEqual(docker.commands("image")[-1], ["image", "rm", "--force", COMBO_REFS[0],
                                                        COMBO_REFS[2], COMBO_REFS[3]])
        self.assertIn("ghcr.io/acme/combo-my-combo", registry.probed)

    def test_published_alias_is_up_to_date(self):
        combo = expected_fingerprint(COMBO_SPEC, LOCK[1:], BUILDER_SOURCE)
        registry = FakeRegistry({COMBO_REFS[0]: {fingerprint.LABEL: combo},
                                 COMBO_REFS[2]: {fingerprint.LABEL: combo}})
        docker = FakeDocker(locks())
        self.assertEqual(self.run_batch(docker, registry, "--push"), 0, self.stdout)
        self.assertEqual(self.results()[f"combo:{COMBO_ID}"]["status"], "skipped")
        self.assertEqual(docker.commands("tag"), [])
        self.assertEqual(registry.queried, [PACKAGE_REFS[0], COMBO_REFS[0], COMBO_REFS[2]])

    def test_results_are_recorded_before_each_build(self):
        docker = FakeDocker(locks())
        seen = {}
        docker.on_build = lambda tag: seen.setdefault(tag, json.loads(self.results_file.read_text()))
        self.run_batch(docker, FakeRegistry(), "--push")
        first = seen[PACKAGE_REFS[0]]
        self.assertEqual([(r["key"], r["status"]) for r in first],
                         [("package:DESeq2", "failed"), (f"combo:{COMBO_ID}", "deferred")])
        during = seen[COMBO_REFS[0]]
        self.assertEqual([(r["key"], r["status"]) for r in during],
                         [("package:DESeq2", "built"), (f"combo:{COMBO_ID}", "failed")])
        self.assertEqual(during[1]["error"], build_batch.UNFINISHED)
        self.assertEqual({r["status"] for r in self.results().values()}, {"built"})
        self.assertFalse(Path(str(self.results_file) + ".partial").exists())

    def test_items_are_deferred_while_resolving(self):
        docker = FakeDocker(locks())
        seen = []
        on_resolve(docker, lambda: seen.append(json.loads(self.results_file.read_text())))
        self.run_batch(docker, FakeRegistry())
        self.assertEqual(seen[0][0], {"key": "package:DESeq2", "status": "deferred", "fingerprint": None,
                                      "refs": PACKAGE_REFS, "n_install": None, "seconds": 0.0,
                                      "error": None})
        self.assertEqual(seen[0][1]["status"], "deferred")

    def test_step_summary_is_written_before_each_build(self):
        self.summary_file.write_text("earlier output\n")
        docker = FakeDocker(locks())
        seen = {}
        docker.on_build = lambda tag: seen.setdefault(tag, self.summary_file.read_text())
        self.run_batch(docker, FakeRegistry())
        first = seen[PACKAGE_REFS[0]]
        self.assertTrue(first.startswith("earlier output\n### release/bioconductor (1 deferred, 1 failed)"))
        self.assertIn(f"| `package:DESeq2` | failed |  | 0.0 | {build_batch.UNFINISHED} |", first)
        self.assertIn(f"| `combo:{COMBO_ID}` | deferred |  |  |  |", first)
        summary = self.summary_file.read_text()
        self.assertTrue(summary.startswith("earlier output\n### release/bioconductor (2 built)\n"))
        self.assertEqual(summary.count("###"), 1)
        self.assertFalse(Path(str(self.summary_file) + ".partial").exists())

    def test_unwritable_step_summary_does_not_stop_builds(self):
        self.summary_file = self.tmp / "missing" / "summary.md"
        self.assertEqual(self.run_batch(FakeDocker(locks()), FakeRegistry()), 0)
        self.assertEqual({r["status"] for r in self.results().values()}, {"built"})
        self.assertEqual(self.stdout.count("::warning::cannot write the step summary"), 1)

    def test_time_budget_defers_the_items_not_started(self):
        clock = FakeClock()
        docker = FakeDocker(locks())
        docker.on_build = lambda tag: clock.advance(600)
        status = self.run_batch(docker, FakeRegistry(), "--push", "--time-budget", "300", clock=clock)
        self.assertEqual(status, 0, self.stdout)
        results = self.results()
        self.assertEqual((results["package:DESeq2"]["status"], results["package:DESeq2"]["seconds"]),
                         ("built", 600.0))
        combo = results[f"combo:{COMBO_ID}"]
        self.assertEqual((combo["status"], combo["fingerprint"], combo["n_install"], combo["error"]),
                         ("deferred", None, None, None))
        self.assertEqual([c[c.index("--tag") + 1] for c in docker.commands("build")], [PACKAGE_REFS[0]])
        self.assertNotIn(COMBO_REFS[0], [c[1] for c in docker.commands("push")])
        self.assertIn("::warning::time budget of 300 s reached; deferring 1 of 2 images to a later run",
                      self.stdout)
        summary = self.summary_file.read_text()
        self.assertTrue(summary.startswith("### release/bioconductor (1 built, 1 deferred)"))
        self.assertIn(f"| `combo:{COMBO_ID}` | deferred |  |  |  |", summary)

    def test_items_started_within_the_time_budget_are_built(self):
        clock = FakeClock()
        docker = FakeDocker(locks())
        docker.on_build = lambda tag: clock.advance(600)
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--time-budget", "600", clock=clock), 0)
        self.assertEqual({r["status"] for r in self.results().values()}, {"built"})
        self.assertNotIn("time budget", self.stdout)

    def test_resolution_counts_against_the_time_budget(self):
        clock = FakeClock()
        docker = FakeDocker(locks())
        on_resolve(docker, lambda: clock.advance(1000))
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--time-budget", "900", clock=clock), 0)
        self.assertEqual({r["status"] for r in self.results().values()}, {"deferred"})
        self.assertEqual(docker.commands("build"), [])
        self.assertIn("deferring 2 of 2 images", self.stdout)

    def test_failures_still_fail_a_batch_with_deferred_items(self):
        clock = FakeClock()
        docker = FakeDocker(locks(), fail_build=[PACKAGE_REFS[0]])
        docker.on_build = lambda tag: clock.advance(600)
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--time-budget", "300", clock=clock), 1)
        self.assertEqual([r["status"] for r in self.results().values()], ["failed", "deferred"])

    def test_force_rebuilds(self):
        current = expected_fingerprint(spec.package_spec("DESeq2"), LOCK)
        registry = FakeRegistry({PACKAGE_REFS[0]: {fingerprint.LABEL: current}})
        docker = FakeDocker(locks())
        self.run_batch(docker, registry, "--force")
        self.assertEqual(self.results()["package:DESeq2"]["status"], "built")
        self.assertEqual(registry.queried, [])

    def test_stale_label_rebuilds(self):
        registry = FakeRegistry({PACKAGE_REFS[0]: {fingerprint.LABEL: "0" * 64}})
        self.run_batch(FakeDocker(locks()), registry)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "built")

    def test_registry_errors_do_not_stop_builds(self):
        self.assertEqual(self.run_batch(FakeDocker(locks()), FakeRegistry(fail_labels=True)), 0)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "built")
        self.assertIn("::warning::cannot read labels", self.stdout)

    def test_unresolved_item(self):
        resolved = locks(**{"package:DESeq2": {"ok": False, "error": "unknown package DESeq2",
                                               "lock": [], "dropped": []}})
        docker = FakeDocker(resolved)
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 0)
        result = self.results()["package:DESeq2"]
        self.assertEqual((result["status"], result["error"], result["fingerprint"], result["n_install"]),
                         ("unresolved", "unknown package DESeq2", None, None))
        self.assertEqual(len(docker.commands("build")), 1)

    def test_missing_resolution_fails_the_item(self):
        resolved = locks()
        del resolved["items"]["package:DESeq2"]
        self.assertEqual(self.run_batch(FakeDocker(resolved), FakeRegistry()), 1)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "failed")

    def test_build_failure_continues(self):
        docker = FakeDocker(locks(), fail_build=[PACKAGE_REFS[0]])
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 1)
        results = self.results()
        self.assertEqual(results["package:DESeq2"]["status"], "failed")
        self.assertIn("ERROR: install.R failed", results["package:DESeq2"]["error"])
        self.assertEqual(results[f"combo:{COMBO_ID}"]["status"], "built")
        self.assertNotIn(PACKAGE_REFS[0], [c[1] for c in docker.commands("push")])
        self.assertEqual(len(docker.commands("image")), 2)
        self.assertIn("::error::package:DESeq2: docker build exited with status 1", self.stdout)

    def test_push_is_retried(self):
        docker = FakeDocker(locks(), push_failures={PACKAGE_REFS[1]: 1})
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 0)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "built")
        self.assertEqual([c[1] for c in docker.commands("push")][:3],
                         [PACKAGE_REFS[1], PACKAGE_REFS[1], PACKAGE_REFS[0]])
        self.assertEqual(self.sleeps, [20])

    def test_push_failure_keeps_first_ref_unpushed(self):
        docker = FakeDocker(locks(), push_failures={PACKAGE_REFS[1]: 99})
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 1)
        self.assertEqual(self.results()["package:DESeq2"]["status"], "failed")
        self.assertNotIn(PACKAGE_REFS[0], [c[1] for c in docker.commands("push")])

    def test_without_push(self):
        docker, registry = FakeDocker(locks()), FakeRegistry()
        self.assertEqual(self.run_batch(docker, registry), 0)
        self.assertEqual(docker.commands("push"), [])
        self.assertEqual(registry.probed, [])

    def test_private_repository_warns_once(self):
        registry = FakeRegistry(private={"ghcr.io/acme/deseq2"})
        self.run_batch(FakeDocker(locks()), registry, "--push")
        self.assertEqual(self.stdout.count("::warning::ghcr.io/acme/deseq2 is not public"), 1)
        self.assertEqual(registry.probed.count("ghcr.io/acme/deseq2"), 1)

    def test_resolver_failure_fails_every_item(self):
        docker = FakeDocker(locks(), resolve_status=1)
        self.assertEqual(self.run_batch(docker, FakeRegistry(), "--push"), 1)
        results = self.results()
        self.assertEqual({r["status"] for r in results.values()}, {"failed"})
        self.assertIn("cannot open URL", results["package:DESeq2"]["error"])
        self.assertEqual(docker.commands("build"), [])

    def test_workflow_commands_are_paused_during_docker_output(self):
        self.run_batch(FakeDocker(locks()), FakeRegistry())
        lines = self.stdout.splitlines()
        starts = [i for i, line in enumerate(lines) if line.startswith("::stop-commands::")]
        self.assertEqual(len(starts), 3)
        for i in starts:
            token = lines[i].split("::")[2]
            self.assertRegex(token, r"^[0-9a-f]{32}$")
            self.assertIn(f"::{token}::", lines[i + 1:])

    def test_step_summary(self):
        docker = FakeDocker(locks(), fail_build=[COMBO_REFS[0]])
        self.run_batch(docker, FakeRegistry())
        summary = self.summary_file.read_text()
        self.assertTrue(summary.startswith("### release/bioconductor (1 built, 1 failed)"))
        self.assertIn("| `package:DESeq2` | built | 2 |", summary)
        self.assertIn(f"| `combo:{COMBO_ID}` | failed | 1 |", summary)
        self.assertIn("step 3/3 \\| ERROR: install.R failed", summary)


class BatchValidationTest(unittest.TestCase):
    def assert_invalid(self, mutate):
        batch = make_batch()
        mutate(batch)
        with self.assertRaises(build_batch.BatchError):
            build_batch.validate_batch(batch)

    def test_valid(self):
        build_batch.validate_batch(make_batch())

    def test_invalid_batches(self):
        cases = [
            lambda b: b.update(target="release/other"),
            lambda b: b.update(branch="devel"),
            lambda b: b.update(bioc_branch="RELEASE_3_23; rm -rf /"),
            lambda b: b.update(bioc_version="3.x"),
            lambda b: b["items"][0].update(source="https://example.com/acme/x"),
            lambda b: b["items"][0].pop("source"),
            lambda b: b.update(base="ghcr.io/bioconductor/bioconductor:RELEASE_3_23"),
            lambda b: b.update(base="docker.io/library/r-base@" + DIGEST),
            lambda b: b.update(items=[]),
            lambda b: b["items"].append(dict(b["items"][0])),
            lambda b: b["items"][0].update(key="package:DESeq2\n::error::x"),
            lambda b: b["items"][0].update(kind="other"),
            lambda b: b["items"][0].update(id="limma"),
            lambda b: b["items"][0].update(spec={"schema": 1, "packages": []}),
            lambda b: b["items"][1].update(id="0" * 16),
            lambda b: b["items"][0].update(refs=[]),
            lambda b: b["items"][0].update(refs=[PACKAGE_REFS[0], PACKAGE_REFS[0]]),
            lambda b: b["items"][0].update(refs=["ghcr.io/acme/deseq2@" + DIGEST]),
            lambda b: b["items"][0].update(refs=["ghcr.io/acme/deseq2:release --push"]),
            lambda b: b["items"][0].update(planned_fingerprint="xyz"),
        ]
        for i, mutate in enumerate(cases):
            with self.subTest(case=i):
                self.assert_invalid(mutate)

    def test_invalid_batch_exits_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "batch.json"
            batch = make_batch()
            batch["base"] = "ghcr.io/bioconductor/bioconductor:devel"
            path.write_text(json.dumps(batch))
            err = io.StringIO()
            with redirect_stderr(err):
                status = build_batch.main(["--batch", str(path), "--builder-dir", str(BUILDER),
                                           "--workdir", tmp, "--results", str(Path(tmp) / "r.json")],
                                          docker=FakeDocker(locks()), registry=FakeRegistry())
            self.assertEqual(status, 2)
            self.assertIn("::error::", err.getvalue())
            self.assertFalse((Path(tmp) / "r.json").exists())

    def test_missing_builder_files_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "batch.json"
            path.write_text(json.dumps(make_batch()))
            with redirect_stderr(io.StringIO()):
                status = build_batch.main(["--batch", str(path), "--builder-dir", tmp,
                                           "--workdir", tmp, "--results", str(Path(tmp) / "r.json")],
                                          docker=FakeDocker(locks()), registry=FakeRegistry())
            self.assertEqual(status, 2)


class HelpersTest(unittest.TestCase):
    def test_annotation_escapes_newlines(self):
        self.assertEqual(build_batch.annotation("warning", "a\n::error::b 100%"),
                         "::warning::a%0A::error::b 100%25")

    def test_long_combo_description(self):
        names = [f"pkg{i:02d}" for i in range(20)]
        item = {"kind": "combo", "id": "a" * 16,
                "spec": {"packages": [{"name": n} for n in names]}}
        text = build_batch.describe(make_batch(), item)
        self.assertIn("pkg07 and 12 more", text)
        self.assertLessEqual(len(text), build_batch.DESCRIPTION_LIMIT)

    def test_time_budget_must_be_a_positive_integer(self):
        argv = ["--batch", "b.json", "--builder-dir", "builder", "--workdir", "w", "--results", "r.json"]
        self.assertIsNone(build_batch.parse_args(argv).time_budget)
        self.assertEqual(build_batch.parse_args(argv + ["--time-budget", "18000"]).time_budget, 18000)
        for value in ("0", "-1", "1.5", "soon", str(build_batch.MAX_TIME_BUDGET + 1)):
            with self.subTest(value=value), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                build_batch.parse_args(argv + ["--time-budget", value])


if __name__ == "__main__":
    unittest.main()
