#!/usr/bin/env python3
"""Plan image builds.

Resolves every candidate image inside its pinned base, compares the resulting
fingerprints with the labels in the registry and groups stale images into
batches for the build matrix.
"""

import argparse
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import batching, bioc, combos, failures, fingerprint, naming, registry, resolver, spec  # noqa: E402
from bpc import config as project_config  # noqa: E402

SCOPES = ("all", "packages", "combos")
MAX_IDS = 5000
MATRIX_LIMIT = 256
# Batch priority, lowest first: per-package images before combinations and, within
# each kind, never-built images, then outdated ones, then those whose last build failed.
NEW, OUTDATED, FAILED = range(3)
KIND_OFFSET = {"package": 0, "combo": 3}


class PlanError(RuntimeError):
    pass


class TargetError(RuntimeError):
    pass


def main(argv=None):
    options = parse_args(argv)
    logging.basicConfig(level=logging.WARNING, format=_warning_prefix() + "%(message)s")
    try:
        result = plan(options, token=os.environ.get("REGISTRY_TOKEN") or None)
        write(options.out, result)
    except (PlanError, project_config.ConfigError, bioc.BiocError, naming.NamingError,
            spec.SpecError, registry.RegistryError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    summary = result["summary"]
    log(f"planned {summary['items']} items in {summary['batches']} batches")
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--scope", choices=SCOPES, default="all")
    parser.add_argument("--ids", type=parse_ids, default=frozenset(),
                        help="JSON list of package names or combo ids to restrict the plan to")
    parser.add_argument("--branches", type=_subset(spec.BRANCHES), default=["release", "devel"],
                        help="comma-separated branches")
    parser.add_argument("--variants", type=_subset(spec.VARIANTS), default=["bioconductor", "bioc2u"],
                        help="comma-separated variants")
    parser.add_argument("--force", action="store_true", help="rebuild images that are up to date")
    parser.add_argument("--only-missing", action="store_true",
                        help="plan only images missing from one of their repositories")
    parser.add_argument("--failures", type=Path,
                        help="failures.json of earlier runs; images that keep failing are retried less often")
    parser.add_argument("--combos-dir", type=Path, help="checkout of the combos repository")
    parser.add_argument("--package-repos", type=Path,
                        help="repository names of the owner, one per line; a package image is linked to "
                             "the repository named after its package")
    parser.add_argument("--out", type=Path, required=True, help="output directory")
    parser.add_argument("--max-jobs", type=_bounded(1, MATRIX_LIMIT))
    parser.add_argument("--max-weight", type=_bounded(1, 10 ** 6))
    parser.add_argument("--max-items", type=_bounded(1, 10 ** 4))
    parser.add_argument("--owner", help="registry owner (default: github.owner in the configuration)")
    parser.add_argument("--builder-dir", type=Path, default=project_config.ROOT / "builder")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    parser.add_argument("--prune-bases", action="store_true",
                        help="remove each base image once its target is planned")
    return parser.parse_args(argv)


def parse_ids(text):
    """A JSON list of package names and combo ids; returned lowercased."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise argparse.ArgumentTypeError("must be a JSON list of strings") from None
    if not isinstance(value, list) or len(value) > MAX_IDS:
        raise argparse.ArgumentTypeError(f"must be a JSON list of at most {MAX_IDS} strings")
    for item in value:
        if not isinstance(item, str) or not (spec.ID_RE.fullmatch(item) or _is_package_name(item)):
            raise argparse.ArgumentTypeError(f"not a package name or combo id: {item!r}")
    return frozenset(item.lower() for item in value)


def plan(options, token=None):
    config = project_config.load(options.config)
    planner = Planner(config, options, registry.Registry(token))
    with tempfile.TemporaryDirectory(prefix="bpc-plan-", ignore_cleanup_errors=True) as workdir:
        return planner.run(Path(workdir))


class Planner:
    def __init__(self, config, options, reg):
        self.config = config
        self.options = options
        self.registry = reg
        self.owner = project_config.owner(config, options.owner)
        batching_config = config["batching"]
        self.max_jobs = options.max_jobs or batching_config["max_jobs"]
        self.max_weight = options.max_weight or batching_config["max_weight"]
        self.max_items = options.max_items or batching_config["max_items"]
        self.builder_dir = options.builder_dir.resolve()
        self.package_targets = {(t["branch"], t["variant"]) for t in config["package_targets"]}
        self.package_skip = {name.lower() for name in config["package_skip"]}
        self.specs, self.aliases = ({}, {}) if options.scope == "packages" else load_combos(options.combos_dir)
        self.failed = load_failures(options.failures)
        self.builder_source = f"https://github.com/{self.owner}/{config['github']['builder_repo']}"
        self.package_repos = load_package_repos(options.package_repos)
        self.today = failures.today()
        self.matched_ids = set()
        self.versions = None
        self.builder_hash = None

    def run(self, workdir):
        self.versions = bioc.versions()
        self.builder_hash = fingerprint.builder_hash(self.builder_dir)
        targets = []
        for branch in self.options.branches:
            for variant in self.options.variants:
                targets.append(self.plan_target(branch, variant, workdir))
        batches = []
        for target in targets:
            for items in batching.pack(target.pop("stale"), self.max_weight, self.max_items):
                batches.append({"target": target, "items": items})
        kept, deferred = batching.cap(batching.prioritise(batches), self.max_jobs,
                                      self.config["batching"]["retry_jobs"], _is_retry)
        for batch in deferred:
            batch["target"]["deferred"] += len(batch["items"])
        if deferred:
            warn(f"{sum(len(b['items']) for b in deferred)} items in {len(deferred)} batches "
                 f"exceed max_jobs={self.max_jobs} and are deferred to a later run")
        return self.result(targets, kept, deferred)

    def plan_target(self, branch, variant, workdir):
        info = self.versions[branch]
        target = {"target": bioc.target_name(branch, variant), "branch": branch, "variant": variant,
                  "info": info, "base": None, "status": "skipped", "reason": None, "candidates": 0,
                  "unresolved": 0, "current": 0, "failing": 0, "deferred": 0, "stale": [],
                  "resolution": {}}
        combo_items = self.combo_candidates(branch, variant, info)
        if self.options.only_missing:
            combo_items = self.unpublished(combo_items)
        with_packages = self.options.scope != "combos" and (branch, variant) in self.package_targets
        if not combo_items and not with_packages:
            target["reason"] = "no images to plan for this target"
            return target

        base = None
        tagged = bioc.base_ref(self.config, variant, info)
        try:
            digest = self.registry.index_digest(tagged)
            if digest is None:
                warn(f"{target['target']}: base image {tagged} does not exist; target skipped")
                target.update(status="unavailable", reason=f"base image {tagged} does not exist")
                return target
            base = naming.pinned(tagged, digest)
            target["base"] = base

            target_dir = workdir / f"{branch}-{variant}"
            target_dir.mkdir()
            # The base image may run R as a non-root user that writes the lock file here.
            target_dir.chmod(0o777)
            resolver.pull(base)
            items = combo_items
            if with_packages:
                packages = self.package_candidates(base, variant, info, target_dir)
                items = items + (self.unpublished(packages) if self.options.only_missing else packages)
            target["candidates"] = len(items)
            if items:
                locks = resolver.resolve(base, [{"key": i["key"], "spec": i["spec"]} for i in items],
                                         self.builder_dir, target_dir,
                                         max_install=self.config["limits"]["max_install"])
                _check_version(locks, info)
                self.evaluate(target, items, locks, digest)
            target["status"] = "planned"
        except (TargetError, registry.RegistryError, resolver.ResolverError,
                subprocess.CalledProcessError) as exc:
            warn(f"{target['target']}: {exc}")
            target.update(status="failed", reason=str(exc))
        finally:
            if self.options.prune_bases and base:
                remove_image(base)
        return target

    def combo_candidates(self, branch, variant, info):
        wanted = {"branch": branch, "variant": variant}
        items = []
        for cid in sorted(self.specs):
            entry = self.specs[cid]
            if wanted not in entry["targets"] or not self.selected(cid):
                continue
            refs = naming.refs(self.config, self.owner, "combo", variant, cid, info)
            for alias in sorted(a for a, combo in self.aliases.items() if combo == cid):
                refs += naming.refs(self.config, self.owner, "combo", variant, alias, info)
            items.append({"key": f"combo:{cid}", "kind": "combo", "id": cid,
                          "spec": spec.normalize(entry["spec"]), "refs": refs, "source": self.builder_source})
        return items

    def package_candidates(self, base, variant, info, workdir):
        listing = resolver.list_packages(base, self.config["package_repos"], self.builder_dir, workdir)
        _check_version(listing, info)
        names = {}
        for row in listing.get("packages", []):
            name = row.get("package") if isinstance(row, dict) else None
            if _is_package_name(name):
                names[name] = True
            else:
                warn(f"ignoring invalid package name {name!r} from {base}")
        assert_unique_lids(names)
        items = []
        for name in sorted(n for n in names if self.selected(n)):
            if name.lower() in self.package_skip and not self.options.ids:
                continue
            try:
                refs = naming.refs(self.config, self.owner, "package", variant, name, info)
            except naming.NamingError as exc:
                warn(f"skipping {name}: {exc}")
                continue
            repo = self.package_repos.get(name.lower())
            item = {"key": f"package:{name}", "kind": "package", "id": name,
                    "spec": spec.package_spec(name), "refs": refs, "source": self.builder_source}
            if repo:
                # A package linked to another repository is published by the publish job.
                item["source"] = f"https://github.com/{self.owner}/{repo}"
                item["stage"] = naming.stage_ref(self.config, self.owner, "package", variant, name, info)
            items.append(item)
        return items

    def unpublished(self, items):
        """Items with a repository that has no image, or whose label cannot be read."""
        checked = {i["key"]: naming.checked_refs(i["refs"]) for i in items}
        refs = list(dict.fromkeys(r for refs in checked.values() for r in refs))
        found = self.registry.fingerprints(refs, errors={}) if refs else {}
        return [i for i in items if any(found.get(r) is None for r in checked[i["key"]])]

    def selected(self, name):
        if not self.options.ids:
            return True
        if name.lower() in self.options.ids:
            self.matched_ids.add(name.lower())
            return True
        return False

    def evaluate(self, target, items, locks, digest):
        results = locks.get("items") or {}
        resolved = []
        for item in items:
            outcome = results.get(item["key"]) or {}
            if not outcome.get("ok"):
                error = outcome.get("error") or "no resolution result"
                target["resolution"][item["key"]] = {"status": "unresolved", "n_install": None, "error": error}
                target["unresolved"] += 1
                continue
            lock = outcome.get("lock") or []
            item["fingerprint"] = fingerprint.fingerprint(self.builder_hash, digest, item["spec"], lock,
                                                          item["source"])
            item["weight"] = fingerprint.weight(lock)
            target["resolution"][item["key"]] = {"status": None, "n_install": len(lock), "error": None,
                                                 "dropped": outcome.get("dropped") or []}
            resolved.append(item)
        checked = {i["key"]: naming.checked_refs(i["refs"]) for i in resolved}
        refs = list(dict.fromkeys(r for i in resolved for r in checked[i["key"]]))
        errors = {}
        existing = self.registry.fingerprints(refs, errors=errors) if refs else {}
        if errors:
            first = next(iter(errors.values()))
            # Most lookups failing means the registry is unavailable; planning every
            # image would rebuild the ones that are up to date.
            if 2 * len(errors) > len(refs):
                raise TargetError(f"cannot read image labels: {len(errors)} of {len(refs)} "
                                  f"lookups failed: {first}")
            warn(f"{target['target']}: cannot read the labels of {len(errors)} images, "
                 f"which are planned: {first}")
        failed = self.failed.get(target["target"], {})
        for item in resolved:
            entry = target["resolution"][item["key"]]
            if any(r in errors for r in checked[item["key"]]):
                status = "unknown"
            else:
                status = _staleness([existing[r] for r in checked[item["key"]]], item["fingerprint"],
                                    self.options.force)
            entry["status"] = status
            if status == "current":
                target["current"] += 1
                continue
            record = failed.get(item["key"])
            if record:
                entry.update(failures=record["failures"], last_failure=record["last"])
                if not self.retry(record):
                    entry["status"] = "failing"
                    target["failing"] += 1
                    continue
            tier = FAILED if record else NEW if status == "missing" else OUTDATED
            item["priority"] = KIND_OFFSET[item["kind"]] + tier
            target["stale"].append(item)

    def retry(self, record):
        """Whether an image whose last build failed is built in this run."""
        return bool(self.options.force or self.options.ids
                    or failures.due(record, self.builder_hash, self.today))

    def result(self, targets, kept, deferred):
        matrix, batch_files = [], {}
        for number, batch in enumerate(kept, start=1):
            target = batch["target"]
            weight = sum(i["weight"] for i in batch["items"])
            matrix.append({"batch": number, "target": target["target"],
                           "count": len(batch["items"]), "weight": weight})
            batch_files[number] = self.batch_file(target, batch["items"])
        planned = {}
        for batch in kept:
            name = batch["target"]["target"]
            planned[name] = planned.get(name, 0) + len(batch["items"])
        summary = {
            "versions": {b: info["version"] for b, info in self.versions.items()},
            "builder": self.builder_hash,
            "scope": self.options.scope,
            "force": self.options.force,
            "only_missing": self.options.only_missing,
            "targets": [_target_summary(t, planned.get(t["target"], 0)) for t in targets],
            "batches": len(kept),
            "items": sum(m["count"] for m in matrix),
            "weight": sum(m["weight"] for m in matrix),
            "deferred_batches": len(deferred),
            "deferred_items": sum(len(b["items"]) for b in deferred),
            "unmatched_ids": sorted(set(self.options.ids) - self.matched_ids),
        }
        resolution = {t["target"]: {"base": t["base"], "items": t["resolution"]}
                      for t in targets if t["resolution"]}
        return {"matrix": matrix, "batches": batch_files, "summary": summary,
                "resolution": resolution, "markdown": render_summary(summary, targets)}

    def batch_file(self, target, items):
        info = target["info"]
        return {
            "target": target["target"],
            "branch": target["branch"],
            "bioc_branch": info["bioc_branch"],
            "bioc_version": info["version"],
            "variant": target["variant"],
            "base": target["base"],
            "items": [{"key": i["key"], "kind": i["kind"], "id": i["id"], "refs": i["refs"], "source": i["source"],
                       **({"stage": i["stage"]} if "stage" in i else {}),
                       "spec": i["spec"], "planned_fingerprint": i["fingerprint"]} for i in items],
        }


def load_combos(root):
    if root is None or not (Path(root) / "specs").is_dir():
        log("no combos repository checkout; planning without combos")
        return {}, {}
    try:
        specs, aliases = combos.load(Path(root))
    except (combos.CombosError, ValueError, OSError) as exc:
        raise PlanError(f"cannot load combos from {root}: {exc}") from exc
    return specs, {alias: cid for alias, cid in aliases.items() if cid in specs}


def load_package_repos(path):
    """{lowercase name: name} of the owner's repositories that can hold a package's images."""
    if path is None:
        return {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        warn(f"ignoring the package repositories: {exc}")
        return {}
    return {name.lower(): name for name in (line.strip() for line in lines) if _is_package_name(name)}


def load_failures(path):
    """{target: {item key: failure record}} of earlier runs; an unreadable file is ignored."""
    if path is None:
        return {}
    try:
        return failures.load(path)["targets"]
    except failures.FailuresError as exc:
        warn(f"ignoring the failure records: {exc}")
        return {}


def assert_unique_lids(names):
    seen = {}
    for name in names:
        other = seen.setdefault(name.lower(), name)
        if other != name:
            raise PlanError(f"package names {other} and {name} map to the same image repository")


def write(out, result):
    out = Path(out)
    batches_dir = out / "batches"
    if batches_dir.exists() and any(batches_dir.iterdir()):
        raise PlanError(f"{batches_dir} is not empty")
    batches_dir.mkdir(parents=True, exist_ok=True)
    for number, batch in result["batches"].items():
        _write_json(batches_dir / f"{number}.json", batch)
    _write_json(out / "plan.json", {"matrix": result["matrix"], "summary": result["summary"]})
    _write_json(out / "resolution.json", result["resolution"])
    (out / "summary.md").write_text(result["markdown"], encoding="utf-8")


def render_summary(summary, targets):
    lines = ["## Build plan", "",
             "| target | base | candidates | unresolved | up to date | failing | planned | deferred "
             "| status |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |"]
    for t in summary["targets"]:
        base = f"`{t['base']}`" if t["base"] else ""
        status = t["status"] if not t["reason"] else f"{t['status']}: {_cell(t['reason'])}"
        lines.append(f"| {t['target']} | {base} | {t['candidates']} | {t['unresolved']} | "
                     f"{t['current']} | {t['failing']} | {t['planned']} | {t['deferred']} | {status} |")
    lines += ["", f"{summary['items']} items in {summary['batches']} batches."]
    failing = sum(t["failing"] for t in summary["targets"])
    if failing:
        lines.append(f"{failing} images whose last builds failed wait for a later run.")
    if summary["deferred_items"]:
        lines.append(f"{summary['deferred_items']} items in {summary['deferred_batches']} batches "
                     "are deferred to a later run.")
    if summary["unmatched_ids"]:
        lines.append("Not found: " + ", ".join(f"`{i}`" for i in summary["unmatched_ids"]) + ".")
    unresolved = [(t["target"], key, entry["error"]) for t in targets
                  for key, entry in sorted(t["resolution"].items()) if entry["status"] == "unresolved"]
    if unresolved:
        lines += ["", "### Unresolved", "", "| target | item | error |", "| --- | --- | --- |"]
        lines += [f"| {t} | {_cell(k)} | {_cell(e)} |" for t, k, e in unresolved[:100]]
        if len(unresolved) > 100:
            lines.append(f"\n{len(unresolved) - 100} more in resolution.json.")
    return "\n".join(lines) + "\n"


def remove_image(ref):
    subprocess.run(["docker", "image", "rm", ref], check=False,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def log(message):
    print(message, file=sys.stderr)


def warn(message):
    print(_warning_prefix() + message.replace("\n", " "), file=sys.stderr)


def _warning_prefix():
    return "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "


def _is_retry(batch):
    """Whether a batch holds images whose last build failed; batches never mix priorities."""
    return batch["items"][0]["priority"] % KIND_OFFSET["combo"] == FAILED


def _staleness(found, planned, force):
    """Status from the fingerprints of an item's checked references, its first reference first."""
    if found[0] is None:
        return "missing"
    if found[0] != planned:
        return "outdated"
    if force:
        return "forced"
    if any(f != planned for f in found[1:]):
        return "incomplete"
    return "current"


def _check_version(payload, info):
    reported = payload.get("bioc_version")
    if reported != info["version"]:
        raise TargetError(f"base reports Bioconductor {reported}, expected {info['version']}")


def _target_summary(target, planned):
    keys = ("target", "base", "status", "reason", "candidates", "unresolved", "current", "failing",
            "deferred")
    return {**{k: target[k] for k in keys}, "planned": planned}


def _is_package_name(name):
    return isinstance(name, str) and 2 <= len(name) <= 64 and bool(spec.NAME_RE.fullmatch(name))


def _subset(allowed):
    def parse(text):
        values = [v.strip() for v in text.split(",") if v.strip()]
        unknown = [v for v in values if v not in allowed]
        if not values or unknown or len(set(values)) != len(values):
            raise argparse.ArgumentTypeError(f"expected distinct values from {', '.join(allowed)}")
        return values
    return parse


def _bounded(low, high):
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value
    return parse


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")[:300]


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    sys.exit(main())
