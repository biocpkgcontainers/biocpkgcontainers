#!/usr/bin/env python3
"""Resolve, build and push the images of one batch file."""

import argparse
import contextlib
import json
import os
import re
import secrets
import shutil
import sys
import time
from pathlib import Path

from bpc import config as project_config
from bpc import fingerprint as fingerprints
from bpc import naming, resolver
from bpc import spec as specs
from bpc.registry import RegistryError, Registry, parse_ref
from bpc.resolver import Docker, ResolverError

TARGET_RE = re.compile(r"^(release|devel)/(bioconductor|bioc2u)\Z")
BIOC_BRANCH_RE = re.compile(r"^(devel|RELEASE_[0-9]+_[0-9]+)\Z")
BIOC_VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\Z")
SOURCE_RE = re.compile(r"^https://github\.com/[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}\Z")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}\Z")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}\Z")
KINDS = ("package", "combo")
PUSH_ATTEMPTS = 3
DESCRIPTION_LIMIT = 500
ERROR_LINES = 5
UNFINISHED = "the job ended before this image was finished"
MAX_TIME_BUDGET = 10 ** 6
BASE_LABEL = "org.biocpkgcontainers.base"
# Local tags of the images that the last build of an image with several package layers starts from.
LAYERS_REPOSITORY = "bpc-layers"
EMPTY_SPEC = '{"packages":[],"schema":1}'


class BatchError(ValueError):
    pass


class BuildError(RuntimeError):
    pass


def load_batch(path):
    try:
        with open(path, encoding="utf-8") as fh:
            batch = json.load(fh)
    except (OSError, ValueError) as exc:
        raise BatchError(f"cannot read {path}: {exc}") from None
    validate_batch(batch)
    return batch


def validate_batch(batch):
    if not isinstance(batch, dict):
        raise BatchError("batch must be an object")
    target = _string(batch, "target", TARGET_RE)
    branch = _string(batch, "branch", re.compile(r"^(release|devel)\Z"))
    variant = _string(batch, "variant", re.compile(r"^(bioconductor|bioc2u)\Z"))
    if target != f"{branch}/{variant}":
        raise BatchError(f"target {target} does not match branch {branch} and variant {variant}")
    _string(batch, "bioc_branch", BIOC_BRANCH_RE)
    _string(batch, "bioc_version", BIOC_VERSION_RE)
    base = batch.get("base")
    try:
        _, reference = parse_ref(base)
    except ValueError as exc:
        raise BatchError(f"base: {exc}") from None
    if "@" not in base or not reference.startswith("sha256:"):
        raise BatchError(f"base must be pinned by digest: {base}")
    items = batch.get("items")
    if not isinstance(items, list) or not items:
        raise BatchError("items must be a non-empty list")
    keys = set()
    for index, item in enumerate(items):
        _validate_item(item, index)
        if item["key"] in keys:
            raise BatchError(f"duplicate item key: {item['key']}")
        keys.add(item["key"])


def _validate_item(item, index):
    where = f"items[{index}]"
    if not isinstance(item, dict):
        raise BatchError(f"{where} must be an object")
    _string(item, "key", KEY_RE, where)
    kind = item.get("kind")
    if kind not in KINDS:
        raise BatchError(f"{where}.kind must be one of {KINDS}")
    try:
        spec = specs.normalize(item.get("spec"))
    except specs.SpecError as exc:
        raise BatchError(f"{where}.spec: {exc}") from None
    item_id = item.get("id")
    if kind == "package":
        if not _is_package_spec(spec, item_id):
            raise BatchError(f"{where}: spec is not the package spec of {item_id!r}")
    elif not isinstance(item_id, str) or not specs.ID_RE.fullmatch(item_id) \
            or specs.combo_id(spec) != item_id:
        raise BatchError(f"{where}: id {item_id!r} is not the id of its spec")
    _string(item, "source", SOURCE_RE, where)
    if "stage" in item:
        if kind != "package":
            raise BatchError(f"{where}.stage is only valid for package images")
        try:
            _, reference = parse_ref(item["stage"])
        except ValueError as exc:
            raise BatchError(f"{where}.stage: {exc}") from None
        if "@" in item["stage"] or reference.startswith("sha256:"):
            raise BatchError(f"{where}.stage must be a tagged reference")
    refs = item.get("refs")
    if not isinstance(refs, list) or not refs or len(set(refs)) != len(refs):
        raise BatchError(f"{where}.refs must be a non-empty list of unique references")
    for ref in refs:
        try:
            _, reference = parse_ref(ref)
        except ValueError as exc:
            raise BatchError(f"{where}.refs: {exc}") from None
        if "@" in ref or reference.startswith("sha256:"):
            raise BatchError(f"{where}.refs: {ref} must be a tag")
    planned = item.get("planned_fingerprint")
    if planned is not None and not (isinstance(planned, str) and FINGERPRINT_RE.fullmatch(planned)):
        raise BatchError(f"{where}.planned_fingerprint is not a sha256 hex digest")


def _is_package_spec(spec, name):
    try:
        return isinstance(name, str) and spec == specs.package_spec(name)
    except specs.SpecError:
        return False


def _string(obj, key, pattern, where="batch"):
    value = obj.get(key)
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise BatchError(f"{where}.{key} is missing or invalid: {value!r}")
    return value


def describe(batch, item):
    where = f"Bioconductor {batch['bioc_version']}, {batch['variant']} base"
    if item["kind"] == "package":
        text = f"{item['id']} with its dependencies and suggested packages ({where})"
    else:
        names = [entry["name"] for entry in item["spec"]["packages"]]
        shown = ", ".join(names[:8])
        if len(names) > 8:
            shown += f" and {len(names) - 8} more"
        text = f"Package combination {item['id']}: {shown} ({where})"
    return text[:DESCRIPTION_LIMIT]


def layer_locks(rows, own_layer):
    """Lock of each build of an image: the packages in `own_layer` come last, one per build."""
    large = [row["package"] for row in rows if row["package"] in own_layer]
    return [[row for row in rows if row["package"] not in large[count:]]
            for count in range(len(large) + 1)]


def repository_of(ref):
    return ref.rsplit(":", 1)[0]


def annotation(level, message):
    """A workflow command; the message is escaped so it cannot start another command."""
    escaped = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    return f"::{level}::{escaped}"


class BatchBuilder:
    def __init__(self, batch, builder_dir, workdir, *, docker, registry, push=False,
                 strict=False, force=False, max_install=resolver.DEFAULT_MAX_INSTALL,
                 own_layer=(), time_budget=None, clock=time.monotonic, sleep=None, out=None):
        self.batch = batch
        self.builder_dir = Path(builder_dir).resolve()
        self.workdir = Path(workdir).resolve()
        self.docker = docker
        self.registry = registry
        self.push = push
        self.strict = strict
        self.force = force
        self.max_install = max_install
        self.own_layer = frozenset(own_layer)
        self.time_budget = time_budget
        self.clock = clock
        self.sleep = sleep or time.sleep
        self.out = out or sys.stdout
        self.probed = set()

    def run(self, record=None):
        """Results of every item; once `time_budget` seconds have passed, the rest are deferred.

        Before each item starts, `record` receives the results so far, that item as failed and
        the items after it as deferred: the results of a job killed during the item.
        """
        record = record or (lambda results: None)
        started = self.clock()
        items = self.batch["items"]
        base = self.batch["base"]
        record([self._result(item, "deferred") for item in items])
        try:
            with self._commands_paused():
                resolver.pull(base, docker=self.docker, sleep=self.sleep)
                locks = resolver.resolve(
                    base, [{"key": item["key"], "spec": item["spec"]} for item in items],
                    self.builder_dir, self.workdir / "resolve", max_install=self.max_install,
                    docker=self.docker)
        except (ResolverError, OSError) as exc:
            self._print(annotation("error", f"resolution failed: {exc}"))
            return [self._result(item, "failed", error=_short(str(exc))) for item in items]
        builder_hash = fingerprints.builder_hash(self.builder_dir)
        resolved = locks.get("items") or {}
        results = []
        for index, item in enumerate(items):
            later = [self._result(other, "deferred") for other in items[index + 1:]]
            if self.time_budget is not None and self.clock() - started > self.time_budget:
                self._print(annotation(
                    "warning", f"time budget of {self.time_budget} s reached; deferring "
                               f"{len(items) - index} of {len(items)} images to a later run"))
                return results + [self._result(item, "deferred")] + later
            record(results + [self._result(item, "failed", error=UNFINISHED)] + later)
            results.append(self._item(index, item, resolved.get(item["key"]), builder_hash))
        return results

    def _item(self, index, item, entry, builder_hash):
        started = self.clock()
        if not isinstance(entry, dict):
            return self._result(item, "failed", error="resolve.R returned no result")
        if not entry.get("ok"):
            return self._result(item, "unresolved", error=entry.get("error") or "unresolved")
        rows = entry.get("lock") or []
        base_digest = self.batch["base"].split("@", 1)[1]
        fingerprint = fingerprints.fingerprint(builder_hash, base_digest, item["spec"], rows, item["source"])
        stage = item.get("stage")
        if stage and not self.force and self._published_fingerprint(stage) == fingerprint:
            self._print(f"{item['key']}: staged image is up to date")
            return self._result(item, "staged", fingerprint, rows)
        if not stage and not self.force and self._published_fingerprint(item["refs"][0]) == fingerprint:
            outdated = [ref for ref in naming.checked_refs(item["refs"])[1:]
                        if self._published_fingerprint(ref) != fingerprint]
            if not outdated:
                self._print(f"{item['key']}: up to date")
                return self._result(item, "skipped", fingerprint, rows)
            status, error = self._copy(item, outdated)
            return self._result(item, status, fingerprint, rows, error, self.clock() - started)
        context = self.workdir / "context" / str(index)
        *early, lock = layer_locks(rows, self.own_layer)
        early_tags = [f"{LAYERS_REPOSITORY}:{number}" for number in range(len(early))]
        self._print(f"::group::{item['key']}: {len(rows)} packages")
        try:
            base = self.batch["base"]
            with self._commands_paused():
                for tag, part in zip(early_tags, early):
                    self._write_context(context, EMPTY_SPEC, part)
                    # The last build installs what is missing and checks the whole lock.
                    self._build(context, item, fingerprint, base, [tag], strict=False)
                    base = tag
                self._write_context(context, specs.canonical(item["spec"]), lock)
                self._build(context, item, fingerprint, base, _built_refs(item), strict=self.strict)
            if self.push:
                self._push(_built_refs(item))
            status, error = "built", None
        except (BuildError, OSError) as exc:
            status, error = "failed", str(exc)
        finally:
            self._cleanup(context, _built_refs(item) + early_tags)
            self._print("::endgroup::")
        if error:
            self._print(annotation("error", f"{item['key']}: {error}"))
        return self._result(item, status, fingerprint, rows, error, self.clock() - started)

    def _copy(self, item, outdated):
        """Pushes the image of the first reference to the repositories of the outdated references."""
        source = item["refs"][0]
        repositories = {repository_of(ref) for ref in outdated}
        refs = [ref for ref in item["refs"] if repository_of(ref) in repositories]
        self._print(f"{item['key']}: copying {source} to {', '.join(sorted(repositories))}")
        try:
            result = self.docker.run(["pull", "--quiet", source])
            if result.returncode != 0:
                raise BuildError(f"docker pull {source} failed: {_short(result.tail)}")
            for ref in refs:
                result = self.docker.run(["tag", source, ref])
                if result.returncode != 0:
                    raise BuildError(f"docker tag {ref} failed: {_short(result.tail)}")
            if self.push:
                self._push(refs)
            status, error = "copied", None
        except (BuildError, OSError) as exc:
            status, error = "failed", str(exc)
            self._print(annotation("error", f"{item['key']}: {error}"))
        finally:
            try:
                self.docker.run(["image", "rm", "--force", source, *refs], quiet=True)
            except OSError as exc:
                self._print(annotation("warning", f"cleanup failed: {exc}"))
        return status, error

    @contextlib.contextmanager
    def _commands_paused(self):
        """Keeps the runner from acting on workflow commands printed by package builds."""
        token = secrets.token_hex(16)
        self._print(f"::stop-commands::{token}")
        try:
            yield
        finally:
            self._print(f"::{token}::")

    def _published_fingerprint(self, ref):
        try:
            labels = self.registry.labels(ref)
        except (RegistryError, OSError) as exc:
            self._print(annotation("warning", f"cannot read labels of {ref}: {exc}"))
            return None
        return (labels or {}).get(fingerprints.LABEL)

    def _write_context(self, context, spec, rows):
        shutil.rmtree(context, ignore_errors=True)
        context.mkdir(parents=True)
        for name in ("install.R", "sysreqs.sh", "holds.tsv"):
            shutil.copyfile(self.builder_dir / name, context / name)
        lines = ["package\tversion"] + [f"{row['package']}\t{row['version']}" for row in rows]
        (context / "lock.tsv").write_text("\n".join(lines) + "\n", encoding="utf-8")
        (context / "spec.json").write_text(spec + "\n", encoding="utf-8")

    def build_args(self, item, fingerprint, base, strict):
        batch = self.batch
        return {
            "BASE_IMAGE": base,
            "BPC_SOURCE": item["source"],
            "BPC_DESCRIPTION": describe(batch, item),
            "BPC_FINGERPRINT": fingerprint,
            "BPC_ID": item["id"],
            "BPC_KIND": item["kind"],
            "BPC_SPEC": specs.canonical(item["spec"]),
            "BPC_BRANCH": batch["bioc_branch"],
            "BPC_BIOC_VERSION": batch["bioc_version"],
            "BPC_VARIANT": batch["variant"],
            "STRICT": "1" if strict else "0",
        }

    def _build(self, context, item, fingerprint, base, tags, *, strict):
        args = ["build", "--progress=plain", "--file", str(self.builder_dir / "Dockerfile")]
        for key, value in self.build_args(item, fingerprint, base, strict).items():
            args += ["--build-arg", f"{key}={value}"]
        if base != self.batch["base"]:
            args += ["--label", f"{BASE_LABEL}={self.batch['base']}"]
        for tag in tags:
            args += ["--tag", tag]
        args.append(str(context))
        result = self.docker.run(args)
        if result.returncode != 0:
            raise BuildError(f"docker build exited with status {result.returncode}: "
                             f"{_short(result.tail)}")

    def _push(self, refs):
        # The first ref carries the up-to-date check, so it is pushed last.
        for ref in reversed(refs):
            self._push_one(ref)
            repository = repository_of(ref)
            if repository not in self.probed:
                self._probe(repository)

    def _push_one(self, ref):
        result = None
        for attempt in range(PUSH_ATTEMPTS):
            if attempt:
                self.sleep(20 * attempt)
            result = self.docker.run(["push", ref])
            if result.returncode == 0:
                return
        raise BuildError(f"docker push {ref} failed: {_short(result.tail)}")

    def _probe(self, repository):
        self.probed.add(repository)
        try:
            public = self.registry.is_public(repository)
        except (RegistryError, OSError) as exc:
            self._print(annotation("warning", f"cannot check the visibility of {repository}: {exc}"))
            return
        if not public:
            self._print(annotation(
                "warning", f"{repository} is not public; anonymous pulls of it will fail"))

    def _cleanup(self, context, refs):
        try:
            self.docker.run(["image", "rm", "--force", *refs], quiet=True)
            self.docker.run(["builder", "prune", "--force"], quiet=True)
        except OSError as exc:
            self._print(annotation("warning", f"cleanup failed: {exc}"))
        shutil.rmtree(context, ignore_errors=True)

    def _result(self, item, status, fingerprint=None, rows=None, error=None, seconds=0.0):
        result = {
            "key": item["key"],
            "status": status,
            "fingerprint": fingerprint,
            "refs": item["refs"],
            "n_install": None if rows is None else len(rows),
            "seconds": round(seconds, 1),
            "error": error,
        }
        if item.get("stage"):
            result["stage"] = item["stage"]
        return result

    def _print(self, line):
        print(line, file=self.out, flush=True)


def _built_refs(item):
    """References a build is tagged and pushed with: the staging reference when there is one."""
    return [item["stage"]] if item.get("stage") else item["refs"]


def _short(text):
    lines = [line.strip() for line in (text or "").splitlines() if line.strip()]
    return " | ".join(lines[-ERROR_LINES:])[:2000]


def write_atomically(path, text):
    """Replaces a file in one step, so that a job killed while writing leaves the last copy."""
    path = Path(path)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)


def write_results(path, results):
    write_atomically(path, json.dumps(results, indent=2) + "\n")


class Report:
    """Writes the results so far to the results file and to the step summary, if there is one."""

    def __init__(self, batch, results_path, summary_path=None):
        self.batch = batch
        self.results_path = results_path
        self.summary_path = summary_path
        self.preamble = ""
        if summary_path:
            with contextlib.suppress(FileNotFoundError):
                self.preamble = Path(summary_path).read_text(encoding="utf-8")

    def __call__(self, results):
        write_results(self.results_path, results)
        if not self.summary_path:
            return
        try:
            write_atomically(self.summary_path, self.preamble + summary_markdown(self.batch, results))
        except OSError as exc:
            self.summary_path = None
            print(annotation("warning", f"cannot write the step summary: {exc}"), flush=True)


def summary_markdown(batch, results):
    counts = {}
    for result in results:
        counts[result["status"]] = counts.get(result["status"], 0) + 1
    totals = ", ".join(f"{count} {status}" for status, count in sorted(counts.items()))
    lines = [f"### {batch['target']} ({totals})", "",
             "| item | status | packages | minutes | error |",
             "| --- | --- | ---: | ---: | --- |"]
    for r in results:
        packages = "" if r["n_install"] is None else str(r["n_install"])
        minutes = f"{r['seconds'] / 60:.1f}" if r["status"] in ("built", "copied", "failed") else ""
        error = _cell(r["error"] or "")
        lines.append(f"| `{r['key']}` | {r['status']} | {packages} | {minutes} | {error} |")
    return "\n".join(lines) + "\n"


def _cell(text):
    text = " ".join(text.split()).replace("|", "\\|")
    return text[:300] + ("…" if len(text) > 300 else "")


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--batch", required=True, help="batch JSON file")
    parser.add_argument("--builder-dir", required=True, help="directory with the Dockerfile and R scripts")
    parser.add_argument("--workdir", required=True, help="scratch directory")
    parser.add_argument("--results", required=True, help="results JSON file to write")
    parser.add_argument("--push", action="store_true", help="push every reference")
    parser.add_argument("--strict", action="store_true",
                        help="fail a build when a package is missing or does not load")
    parser.add_argument("--force", action="store_true", help="rebuild up-to-date images")
    parser.add_argument("--time-budget", type=_seconds, metavar="SECONDS",
                        help="start no further image after this many seconds; the rest are deferred")
    parser.add_argument("--config", default=project_config.DEFAULT_PATH,
                        help="project configuration; limits.max_install caps each lock")
    return parser.parse_args(argv)


def _seconds(text):
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer") from None
    if not 1 <= value <= MAX_TIME_BUDGET:
        raise argparse.ArgumentTypeError(f"must be between 1 and {MAX_TIME_BUDGET}")
    return value


def main(argv=None, docker=None, registry=None, clock=None):
    args = parse_args(argv)
    try:
        batch = load_batch(args.batch)
        builder_dir = Path(args.builder_dir)
        for name in (*fingerprints.BUILDER_FILES, "holds.tsv"):
            if not (builder_dir / name).is_file():
                raise BatchError(f"{builder_dir / name} does not exist")
        config = project_config.load(args.config)
    except (BatchError, project_config.ConfigError) as exc:
        print(annotation("error", str(exc)), file=sys.stderr)
        return 2
    builder = BatchBuilder(
        batch, builder_dir, args.workdir,
        docker=docker or Docker(),
        registry=registry or Registry(os.environ.get("REGISTRY_TOKEN") or None),
        push=args.push, strict=args.strict, force=args.force,
        max_install=config["limits"]["max_install"], own_layer=config["own_layer"],
        time_budget=args.time_budget, clock=clock or time.monotonic,
    )
    report = Report(batch, args.results, os.environ.get("GITHUB_STEP_SUMMARY") or None)
    results = builder.run(record=report)
    report(results)
    return 1 if any(r["status"] == "failed" for r in results) else 0


if __name__ == "__main__":
    sys.exit(main())
