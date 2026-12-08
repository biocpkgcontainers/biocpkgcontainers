"""Planner to builder, with only the docker CLI, the registry and config.yaml replaced."""

import contextlib
import io
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import build_batch  # noqa: E402
import plan  # noqa: E402
from bpc import bioc, combos, fingerprint, resolver, spec  # noqa: E402
from bpc.resolver import CommandResult  # noqa: E402

BUILDER = REPO / "builder"
VERSIONS = {"release": bioc.branch_info("release", "3.23"), "devel": bioc.branch_info("devel", "3.24")}
DIGESTS = {
    "ghcr.io/bioconductor/bioconductor:RELEASE_3_23": "sha256:" + "1" * 64,
    "ghcr.io/bioconductor/bioconductor:devel": "sha256:" + "2" * 64,
    "ghcr.io/bioconductor/bioc2u-user:noble-bioc-3.23": "sha256:" + "3" * 64,
}
BIOC_VERSIONS = {"1" * 64: "3.23", "2" * 64: "3.24", "3" * 64: "3.23"}
BIOC2U_DIGEST = "3" * 64

# package: (version, repository, needs compilation, strong dependencies, suggests)
DB = {
    "BiocGenerics": ("0.56.0", "BioCcontainers", False, ["methods"], []),
    "Broken": ("1.0.0", "BioCsoft", False, ["Missing"], []),
    "DESeq2": ("1.50.0", "BioCsoft", True, ["S4Vectors", "Rcpp", "stats"], ["testthat", "NotInRepos"]),
    "Rcpp": ("1.1.0", "CRAN", True, [], []),
    "S4Vectors": ("0.48.0", "BioCsoft", True, ["BiocGenerics"], []),
    "limma": ("3.66.0", "BioCsoft", True, ["stats"], ["BiocGenerics"]),
    "testthat": ("3.2.3", "CRAN", True, [], []),
}
BASE_PACKAGES = {"methods", "stats", "utils"}

COMBO_SPEC = spec.normalize({"schema": 1, "packages": [
    {"name": "limma", "deps": True, "suggests": False},
    {"name": "DESeq2", "deps": True, "suggests": False}]})
COMBO_ID = spec.combo_id(COMBO_SPEC)
COMBO_TARGETS = [{"branch": "release", "variant": "bioconductor"},
                 {"branch": "release", "variant": "bioc2u"},
                 {"branch": "devel", "variant": "bioc2u"}]


def strong_closure(name, seen=None):
    seen = set() if seen is None else seen
    for dep in DB[name][3]:
        if dep in BASE_PACKAGES or dep in seen:
            continue
        if dep not in DB:
            raise LookupError(f"unresolvable dependency {dep} of {name}")
        seen.add(dep)
        strong_closure(dep, seen)
    return seen


def resolve_spec(item_spec, bioc2u):
    """What builder/resolve.R reports for one spec."""
    wanted, bare, dropped = set(), [], []
    try:
        for entry in item_spec["packages"]:
            name = entry["name"]
            if name not in DB:
                return {"ok": False, "error": f"unknown package {name}", "lock": [], "dropped": []}
            wanted.add(name)
            if entry["deps"]:
                wanted |= strong_closure(name)
            else:
                bare.append(name)
            if entry["suggests"]:
                for suggested in DB[name][4]:
                    if suggested in DB:
                        wanted |= {suggested} | strong_closure(suggested)
                    else:
                        dropped.append(suggested)
    except LookupError as exc:
        return {"ok": False, "error": str(exc), "lock": [], "dropped": []}
    for name in bare:
        unmet = [d for d in DB[name][3] if d not in wanted and d not in BASE_PACKAGES]
        if unmet:
            return {"ok": False, "lock": [], "dropped": [],
                    "error": f"dependencies of {name} are off, but it needs {unmet[0]}, "
                             "which is not in the base image"}
    lock = []
    for name in sorted(wanted - BASE_PACKAGES):
        version, repo, compiled, _, _ = DB[name]
        row = {"package": name, "version": version, "repo": repo, "needs_compilation": compiled}
        if bioc2u:
            row["apt"] = f"{version}-1.ca2404.1"
        lock.append(row)
    return {"ok": True, "error": None, "lock": lock, "dropped": sorted(dropped)}


class FakeRegistry:
    """Registry state shared by the planner and the builder; pushes publish labels."""

    def __init__(self):
        self.published = {}
        self.queried = []

    def index_digest(self, ref):
        return DIGESTS.get(ref)

    def labels(self, ref, platform="linux/amd64"):
        self.queried.append(ref)
        return self.published.get(ref)

    def fingerprints(self, refs, workers=16, errors=None):
        return {ref: (self.labels(ref) or {}).get(fingerprint.LABEL) for ref in refs}

    def is_public(self, repository):
        return True


class FakeDocker:
    """The docker CLI: runs resolve.R from the fake database and records builds and pushes."""

    def __init__(self, registry):
        self.registry = registry
        self.calls = []
        self.builds = {}

    def __call__(self):
        return self

    def run(self, args, *, timeout=None, quiet=False):
        self.calls.append(list(args))
        handler = getattr(self, f"_{args[0]}", None)
        return handler(args) if handler else CommandResult(0, "")

    def commands(self, name):
        return [call for call in self.calls if call[0] == name]

    def _run(self, args):
        assert args[:2] == ["run", "--rm"], args
        assert "-e" not in args and "--env" not in args, "no environment reaches the resolver"
        mounts = [args[i + 1] for i, a in enumerate(args) if a == "-v"]
        assert mounts[0] == f"{BUILDER.resolve()}:/builder:ro", mounts
        work = Path(mounts[1].removesuffix(":/work"))
        image = args[2 + 2 * len(mounts)]
        assert re.fullmatch(r"ghcr\.io/bioconductor/[a-z0-9-]+@sha256:[0-9a-f]{64}", image), image
        command = args[3 + 2 * len(mounts):]
        assert command[:2] == ["Rscript", "/builder/resolve.R"], command
        options = dict(a.removeprefix("--").split("=", 1) for a in command[2:])
        digest = image.split("@sha256:")[1]
        version = BIOC_VERSIONS[digest]
        if "list" in options:
            repos = options["list"].split(",")
            packages = [{"package": n, "version": DB[n][0]} for n in sorted(DB) if DB[n][1] in repos]
            payload = {"bioc_version": version, "packages": packages}
        else:
            assert options["in"] == "/work/items.json" and int(options["max-install"]) >= 1
            items = json.loads((work / "items.json").read_text())["items"]
            payload = {"r_version": "4.6.1", "bioc_version": version, "repos": {},
                       "items": {i["key"]: resolve_spec(i["spec"], digest == BIOC2U_DIGEST)
                                 for i in items}}
        (work / options["out"].removeprefix("/work/")).write_text(json.dumps(payload))
        return CommandResult(0, "")

    def _build(self, args):
        build_args = dict(args[i + 1].split("=", 1) for i, a in enumerate(args) if a == "--build-arg")
        tags = [args[i + 1] for i, a in enumerate(args) if a == "--tag"]
        context = Path(args[-1])
        files = {p.name: p.read_text() for p in context.iterdir()}
        for tag in tags:
            self.builds[tag] = {"args": build_args, "tags": tags, "files": files,
                                "dockerfile": args[args.index("--file") + 1]}
        return CommandResult(0, "")

    def _tag(self, args):
        self.builds[args[2]] = self.builds[args[1]]
        return CommandResult(0, "")

    def _push(self, args):
        build = self.builds[args[1]]
        self.registry.published[args[1]] = dockerfile_labels(build["args"])
        return CommandResult(0, "")


def dockerfile_declarations():
    """ARG names and {label: ARG} of the builder Dockerfile."""
    text = (BUILDER / "Dockerfile").read_text()
    args = set(re.findall(r"^ARG (\w+)", text, re.MULTILINE))
    labels = dict(re.findall(r'([\w.-]+)="\$\{(\w+)\}"', text))
    return args, labels


def dockerfile_labels(build_args):
    _, labels = dockerfile_declarations()
    return {label: build_args.get(arg, "") for label, arg in labels.items()}


def write_combos(root):
    (root / combos.SPECS_DIR).mkdir(parents=True)
    (root / combos.ALIASES_DIR).mkdir()
    (root / combos.SPECS_DIR / f"{COMBO_ID}.json").write_text(
        combos.format_spec_file(COMBO_SPEC, COMBO_TARGETS))
    (root / combos.ALIASES_DIR / "rnaseq.json").write_text(combos.format_alias_file(COMBO_ID))


class PlanToBuildTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.combos_dir = self.tmp / "combos"
        write_combos(self.combos_dir)
        self.registry = FakeRegistry()
        self.docker = FakeDocker(self.registry)
        environ = {k: v for k, v in os.environ.items()
                   if k not in ("GITHUB_ACTIONS", "GITHUB_STEP_SUMMARY", "REGISTRY_TOKEN")}
        patches = [mock.patch.dict(os.environ, environ, clear=True),
                   mock.patch.object(resolver, "Docker", self.docker),
                   mock.patch.object(plan.registry, "Registry", lambda token: self.registry),
                   mock.patch.object(plan.bioc, "versions", return_value=VERSIONS)]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_plan(self, name):
        out = self.tmp / name
        argv = ["--out", str(out), "--owner", "Acme", "--combos-dir", str(self.combos_dir),
                "--builder-dir", str(BUILDER)]
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            code = plan.main(argv)
        self.assertEqual(code, 0, stderr.getvalue())
        return out

    def run_build(self, out, number):
        results = self.tmp / f"results-{number}.json"
        argv = ["--batch", str(out / "batches" / f"{number}.json"), "--builder-dir", str(BUILDER),
                "--workdir", str(self.tmp / f"work-{number}"), "--results", str(results),
                "--push", "--strict"]
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = build_batch.main(argv, docker=self.docker, registry=self.registry)
        return code, json.loads(results.read_text()), stdout.getvalue()

    @staticmethod
    def read(path):
        return json.loads(Path(path).read_text())

    def batch_number(self, out, target):
        return next(m["batch"] for m in self.read(out / "plan.json")["matrix"] if m["target"] == target)

    def batch_numbers(self, out, target):
        return [m["batch"] for m in self.read(out / "plan.json")["matrix"] if m["target"] == target]

    def target_items(self, out, target):
        return {i["key"]: i for n in self.batch_numbers(out, target)
                for i in self.read(out / "batches" / f"{n}.json")["items"]}

    def build_target(self, out, target):
        """Builds every batch of a target; returns the highest exit status and all results."""
        codes, results = [0], []
        for number in self.batch_numbers(out, target):
            code, rows, _ = self.run_build(out, number)
            codes.append(code)
            results += rows
        return max(codes), results

    def test_plan_targets_and_batches(self):
        out = self.run_plan("plan")
        summary = self.read(out / "plan.json")["summary"]
        targets = {t["target"]: t for t in summary["targets"]}
        self.assertEqual(targets["devel/bioc2u"]["status"], "unavailable")
        for name in ("release/bioconductor", "release/bioc2u", "devel/bioconductor"):
            self.assertEqual(targets[name]["status"], "planned", name)
            self.assertEqual(targets[name]["unresolved"], 1, name)
        self.assertEqual(targets["release/bioconductor"]["planned"], 4)
        self.assertEqual(targets["devel/bioconductor"]["planned"], 3)
        matrix = self.read(out / "plan.json")["matrix"]
        self.assertEqual(sorted(m["batch"] for m in matrix), list(range(1, len(matrix) + 1)))
        self.assertEqual({p.name for p in (out / "batches").iterdir()},
                         {f"{m['batch']}.json" for m in matrix})
        for entry in matrix:
            batch = build_batch.load_batch(out / "batches" / f"{entry['batch']}.json")
            self.assertEqual(batch["target"], entry["target"])
            self.assertEqual(len(batch["items"]), entry["count"])
        resolution = self.read(out / "resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(resolution["package:Broken"]["error"], "unresolvable dependency Missing of Broken")
        self.assertEqual(resolution["package:DESeq2"]["dropped"], ["NotInRepos"])

    def test_batch_items_carry_refs_of_ids_and_aliases(self):
        out = self.run_plan("plan")
        batch = self.read(out / "batches" / f"{self.batch_number(out, 'release/bioc2u')}.json")
        self.assertEqual(batch["base"], f"ghcr.io/bioconductor/bioc2u-user@sha256:{BIOC2U_DIGEST}")
        self.assertEqual({i["source"] for i in batch["items"]}, {"https://github.com/acme/biocpkgcontainers"})
        items = self.target_items(out, "release/bioc2u")
        self.assertEqual(set(items), {"package:DESeq2", "package:limma", "package:S4Vectors",
                                      f"combo:{COMBO_ID}"})
        self.assertEqual(items["package:DESeq2"]["refs"], [
            "ghcr.io/acme/bioc2u-deseq2:3.23",
            "ghcr.io/acme/bioc2u-deseq2:RELEASE_3_23",
            "ghcr.io/acme/bioc2u-deseq2:release"])
        self.assertEqual(items[f"combo:{COMBO_ID}"]["refs"], [
            f"ghcr.io/acme/combo-bioc2u-{COMBO_ID}:3.23",
            f"ghcr.io/acme/combo-bioc2u-{COMBO_ID}:RELEASE_3_23",
            f"ghcr.io/acme/combo-bioc2u-{COMBO_ID}:release",
            "ghcr.io/acme/combo-bioc2u-rnaseq:3.23",
            "ghcr.io/acme/combo-bioc2u-rnaseq:RELEASE_3_23",
            "ghcr.io/acme/combo-bioc2u-rnaseq:release"])
        devel = self.read(out / "batches" / f"{self.batch_number(out, 'devel/bioconductor')}.json")
        self.assertEqual(devel["bioc_branch"], "devel")
        self.assertEqual({tuple(i["refs"]) for i in devel["items"] if i["id"] == "limma"},
                         {("ghcr.io/acme/limma:devel",)})

    def test_builder_builds_what_was_planned(self):
        out = self.run_plan("plan")
        number = self.batch_number(out, "release/bioconductor")
        batch = self.read(out / "batches" / f"{number}.json")
        code, results, _ = self.run_build(out, number)
        self.assertEqual(code, 0)
        planned = {i["key"]: i for i in batch["items"]}
        self.assertEqual([r["key"] for r in results], [i["key"] for i in batch["items"]])
        for result in results:
            item = planned[result["key"]]
            self.assertEqual(result["status"], "built", result)
            self.assertEqual(result["fingerprint"], item["planned_fingerprint"])
            self.assertEqual(result["refs"], item["refs"])
            self.assertIsNone(result["error"])
        deseq2 = next(r for r in results if r["key"] == "package:DESeq2")
        self.assertEqual(deseq2["n_install"], 5)

    def test_build_arguments_labels_and_context(self):
        out = self.run_plan("plan")
        number = next(n for n in self.batch_numbers(out, "release/bioconductor")
                      if self.read(out / "batches" / f"{n}.json")["items"][0]["kind"] == "combo")
        batch = self.read(out / "batches" / f"{number}.json")
        self.run_build(out, number)
        declared, labels = dockerfile_declarations()
        combo = next(i for i in batch["items"] if i["kind"] == "combo")
        build = self.docker.builds[combo["refs"][0]]
        self.assertEqual(build["tags"], combo["refs"])
        self.assertEqual(build["dockerfile"], str(BUILDER.resolve() / "Dockerfile"))
        self.assertLessEqual(set(build["args"]), declared)
        self.assertLessEqual(set(labels.values()), set(build["args"]))
        published = self.registry.published[combo["refs"][0]]
        self.assertEqual(published, {
            "org.opencontainers.image.source": "https://github.com/acme/biocpkgcontainers",
            "org.opencontainers.image.description": build_batch.describe(batch, combo),
            fingerprint.LABEL: combo["planned_fingerprint"],
            "org.biocpkgcontainers.id": COMBO_ID,
            "org.biocpkgcontainers.kind": "combo",
            "org.biocpkgcontainers.spec": spec.canonical(COMBO_SPEC),
            "org.biocpkgcontainers.branch": "RELEASE_3_23",
            "org.biocpkgcontainers.bioc-version": "3.23",
            "org.biocpkgcontainers.variant": "bioconductor",
            "org.biocpkgcontainers.base": batch["base"],
        })
        self.assertEqual(build["files"]["spec.json"], spec.canonical(COMBO_SPEC) + "\n")
        self.assertEqual(build["files"]["install.R"], (BUILDER / "install.R").read_text())
        self.assertEqual(build["files"]["lock.tsv"].splitlines(), [
            "package\tversion", "BiocGenerics\t0.56.0", "DESeq2\t1.50.0", "Rcpp\t1.1.0",
            "S4Vectors\t0.48.0", "limma\t3.66.0"])
        pushes = [call[1] for call in self.docker.commands("push") if call[1] in combo["refs"]]
        self.assertEqual(pushes, list(reversed(combo["refs"])))

    def test_combos_are_batched_after_packages(self):
        out = self.run_plan("plan")
        kinds = [{i["kind"] for i in self.read(out / "batches" / f"{n}.json")["items"]}
                 for n in self.batch_numbers(out, "release/bioconductor")]
        self.assertEqual(kinds, [{"package"}, {"combo"}])

    def test_published_images_are_current_in_the_next_plan(self):
        out = self.run_plan("plan")
        number = self.batch_number(out, "release/bioconductor")
        self.build_target(out, "release/bioconductor")
        again = self.run_plan("plan-again")
        targets = {t["target"]: t for t in self.read(again / "plan.json")["summary"]["targets"]}
        self.assertEqual(targets["release/bioconductor"]["current"], 4)
        self.assertEqual(targets["release/bioconductor"]["planned"], 0)
        self.assertEqual(targets["release/bioc2u"]["planned"], 4)
        statuses = self.read(again / "resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(statuses[f"combo:{COMBO_ID}"]["status"], "current")

        builds = len(self.docker.commands("build"))
        code, results, _ = self.run_build(out, number)
        self.assertEqual(code, 0)
        self.assertEqual({r["status"] for r in results}, {"skipped"})
        self.assertEqual(len(self.docker.commands("build")), builds)

    def test_alias_approved_after_the_build_is_copied_by_the_next_one(self):
        (self.combos_dir / combos.ALIASES_DIR / "rnaseq.json").unlink()
        out = self.run_plan("plan")
        self.build_target(out, "release/bioconductor")
        (self.combos_dir / combos.ALIASES_DIR / "rnaseq.json").write_text(combos.format_alias_file(COMBO_ID))

        again = self.run_plan("plan-again")
        statuses = self.read(again / "resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(statuses[f"combo:{COMBO_ID}"]["status"], "incomplete")
        builds = len(self.docker.commands("build"))
        code, results = self.build_target(again, "release/bioconductor")
        self.assertEqual(code, 0)
        self.assertEqual({r["key"]: r["status"] for r in results}, {f"combo:{COMBO_ID}": "copied"})
        self.assertEqual(len(self.docker.commands("build")), builds)
        alias_refs = ["ghcr.io/acme/combo-rnaseq:3.23", "ghcr.io/acme/combo-rnaseq:RELEASE_3_23", "ghcr.io/acme/combo-rnaseq:release"]
        self.assertEqual([c[1] for c in self.docker.commands("push")][-3:], list(reversed(alias_refs)))
        planned = results[0]["fingerprint"]
        for ref in alias_refs:
            self.assertEqual(self.registry.published[ref][fingerprint.LABEL], planned)

        final = self.run_plan("plan-final")
        statuses = self.read(final / "resolution.json")["release/bioconductor"]["items"]
        self.assertEqual(statuses[f"combo:{COMBO_ID}"]["status"], "current")

    def test_bioc2u_apt_versions_reach_the_fingerprint(self):
        out = self.run_plan("plan")
        number = self.batch_number(out, "release/bioc2u")
        batch = self.read(out / "batches" / f"{number}.json")
        item = next(i for i in batch["items"] if i["key"] == "package:limma")
        lock = resolve_spec(item["spec"], bioc2u=True)["lock"]
        builder_hash = fingerprint.builder_hash(BUILDER)
        self.assertEqual(item["planned_fingerprint"],
                         fingerprint.fingerprint(builder_hash, f"sha256:{BIOC2U_DIGEST}", item["spec"], lock,
                                                 item["source"]))
        without_apt = [{k: v for k, v in row.items() if k != "apt"} for row in lock]
        self.assertNotEqual(item["planned_fingerprint"],
                            fingerprint.fingerprint(builder_hash, f"sha256:{BIOC2U_DIGEST}",
                                                    item["spec"], without_apt, item["source"]))
        code, results, _ = self.run_build(out, number)
        self.assertEqual(code, 0)
        self.assertEqual({r["status"] for r in results}, {"built"})


class WorkerFormatTest(unittest.TestCase):
    """Files in the Worker's format fixture pass the combos validator."""

    def test_fixture_files_validate(self):
        fixture = json.loads((REPO / "site/src/worker/test/python-format.json").read_text())
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / combos.SPECS_DIR).mkdir()
            (root / combos.ALIASES_DIR).mkdir()
            for entry in fixture["specs"]:
                (root / combos.SPECS_DIR / f"{entry['id']}.json").write_text(entry["text"])
            ids = {entry["id"] for entry in fixture["specs"]}
            for number, entry in enumerate(a for a in fixture["aliases"] if a["combo"] in ids):
                (root / combos.ALIASES_DIR / f"alias-{number}.json").write_text(entry["text"])
            self.assertEqual(combos.validate(root), [])
            specs, aliases = combos.load(root)
        self.assertEqual(set(specs), ids)
        self.assertTrue(aliases)


if __name__ == "__main__":
    unittest.main()
