#!/usr/bin/env python3
"""Copy Bioconductor conda packages into one registry package per conda package.

Each `bioconductor-<name>` file of the source channel registry becomes a tag of
ghcr.io/<owner>/bioconductor-<name>, linked to the repository named after the
package, so that the repository lists it next to its container images.
Files already present are left unchanged.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import config as project_config  # noqa: E402
from build_batch import annotation, write_atomically  # noqa: E402

TAG_RE = re.compile(r"^(?P<subdir>linux-64|linux-aarch64|osx-64|osx-arm64|win-64|noarch)_"
                    r"(?P<file>(?P<name>bioconductor-[a-z0-9][a-z0-9._-]*?)-[^-]+-[^-]+\.conda)\Z")
SOURCE_RE = re.compile(r"^ghcr\.io/[a-z0-9][a-z0-9-]{0,38}/[a-z0-9][a-z0-9._/-]*\Z")
PACKAGE_MEDIA_TYPE = "application/vnd.conda.package.v2"
INDEX_MEDIA_TYPE = "application/vnd.conda.info.index.v1+json"
CHANNEL = "https://conda.biocpkgcontainers.org"


class CopyError(RuntimeError):
    pass


def main(argv=None, run=subprocess.run):
    args = parse_args(argv)
    try:
        config = project_config.load(args.config)
        owner = project_config.owner(config, args.owner)
        if not SOURCE_RE.fullmatch(args.source):
            raise CopyError(f"invalid source repository: {args.source}")
        repos = load_repos(args.package_repos)
        wanted = parse_packages(args.packages)
    except (project_config.ConfigError, CopyError) as exc:
        print(annotation("error", str(exc)), flush=True)
        return 2
    with tempfile.TemporaryDirectory(prefix="conda-copy-") as tmp:
        copier = Copier(owner, args.source, args.registry_config, Path(tmp), run=run, dry_run=args.dry_run)
        try:
            outcome = copier.copy(repos, wanted, args.max_copies, args.workers)
        except CopyError as exc:
            print(annotation("error", str(exc)), flush=True)
            return 2
    if args.out:
        write_atomically(args.out, json.dumps(outcome, indent=2) + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(summary_markdown(outcome))
    return 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", required=True, help="source channel registry, such as ghcr.io/owner/channel")
    parser.add_argument("--registry-config", type=Path, required=True,
                        help="oras credentials file with write access to the owner's packages")
    parser.add_argument("--package-repos", type=Path, required=True,
                        help="repository names of the owner, one per line")
    parser.add_argument("--packages", default="[]", help="JSON list of package names; [] for all")
    parser.add_argument("--max-copies", type=int, default=5000, help="copy at most this many files")
    parser.add_argument("--workers", type=int, default=8)
    parser.add_argument("--dry-run", action="store_true", help="list the files to copy without copying")
    parser.add_argument("--out", type=Path, help="write the outcome here")
    parser.add_argument("--owner", help="registry owner (default: github.owner in the configuration)")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    return parser.parse_args(argv)


def load_repos(path):
    """{lowercase name: name} of the owner's repositories."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise CopyError(f"cannot read {path}: {exc}") from None
    return {line.strip().lower(): line.strip() for line in lines if line.strip()}


def parse_packages(text):
    try:
        value = json.loads(text)
    except ValueError:
        value = None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise CopyError("--packages must be a JSON list of package names")
    return {v.lower() for v in value}


class Copier:
    def __init__(self, owner, source, registry_config, workdir, *, run=subprocess.run, dry_run=False):
        self.owner = owner
        self.source = source
        self.registry_config = Path(registry_config)
        self.workdir = workdir
        self.run = run
        self.dry_run = dry_run
        # Reads of the source are anonymous: an empty credentials file keeps any stored login out.
        self.anonymous = workdir / "anonymous.json"
        self.anonymous.write_text("{}", encoding="utf-8")

    def copy(self, repos, wanted, max_copies, workers):
        planned, skipped = {}, []
        for tag in self._tags(self.source, self.anonymous):
            match = TAG_RE.fullmatch(tag)
            if not match:
                continue
            lid = match["name"].removeprefix("bioconductor-")
            if wanted and lid not in wanted:
                continue
            repo = repos.get(lid)
            if repo is None:
                skipped.append({"tag": tag, "reason": "no repository named after the package"})
                continue
            planned.setdefault(match["name"], []).append((tag, match["subdir"], match["file"], repo))
        todo = []
        for name, entries in sorted(planned.items()):
            existing = set(self._tags(self._destination(name), self.registry_config))
            todo += [(name, *entry) for entry in entries if entry[0] not in existing]
        deferred = todo[max_copies:]
        todo = todo[:max_copies]
        outcome = {"copied": [], "failed": [], "skipped": skipped,
                   "deferred": [f"{name}:{tag}" for name, tag, *_ in deferred],
                   "present": sum(len(e) for e in planned.values()) - len(todo) - len(deferred)}
        if self.dry_run:
            outcome["copied"] = [f"{name}:{tag}" for name, tag, *_ in todo]
            outcome["dry_run"] = True
            return outcome
        # GHCR denies concurrent pushes that would create the same package, so the files of
        # one package are pushed one after another.
        by_package = {}
        for entry in todo:
            by_package.setdefault(entry[0], []).append(entry)
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for entries, errors in zip(by_package.values(), pool.map(self._copy_package, by_package.values())):
                for (name, tag, *_), error in zip(entries, errors):
                    if error is None:
                        outcome["copied"].append(f"{name}:{tag}")
                    else:
                        outcome["failed"].append({"file": f"{name}:{tag}", "error": error})
                        print(annotation("warning", f"{name}:{tag}: {error}"), flush=True)
        return outcome

    def _copy_package(self, entries):
        return [self._copy_one(entry) for entry in entries]

    def _destination(self, name):
        return f"ghcr.io/{self.owner}/{name}"

    def _tags(self, repository, registry_config):
        completed = self.run(["oras", "repo", "tags", "--registry-config", str(registry_config), repository],
                             capture_output=True, text=True, check=False)
        if completed.returncode != 0:
            message = (completed.stderr or "").strip()
            if "not found" in message.lower() or "name unknown" in message.lower():
                return []
            raise CopyError(f"cannot list the tags of {repository}: {message[-300:]}")
        return [line.strip() for line in completed.stdout.splitlines() if line.strip()]

    def _copy_one(self, entry):
        name, tag, subdir, file, repo = entry
        directory = Path(tempfile.mkdtemp(dir=self.workdir))
        try:
            self._oras(["pull", "--registry-config", str(self.anonymous), "--output", str(directory),
                        f"{self.source}:{tag}"])
            package = directory / file
            if not package.is_file() or not (directory / "index.json").is_file():
                return f"{self.source}:{tag} does not hold {file} and index.json"
            annotations = {
                file: {"org.conda.md5": _md5(package)},
                "$manifest": {
                    "org.opencontainers.image.source": f"https://github.com/{self.owner}/{repo}",
                    "org.opencontainers.image.description":
                        f"Conda package {name} for {subdir}. Install it with conda or pixi from the "
                        f"{CHANNEL} channel; it is not a container image.",
                    "org.conda.subdir": subdir,
                    "org.conda.filename": file,
                },
            }
            (directory / "annotations.json").write_text(json.dumps(annotations), encoding="utf-8")
            self._oras(["push", "--registry-config", str(self.registry_config), "--image-spec", "v1.0",
                        f"{self._destination(name)}:{tag}", f"{file}:{PACKAGE_MEDIA_TYPE}",
                        f"index.json:{INDEX_MEDIA_TYPE}", "--annotation-file", "annotations.json"],
                       cwd=directory)
            return None
        except CopyError as exc:
            return str(exc)
        finally:
            shutil.rmtree(directory, ignore_errors=True)

    def _oras(self, args, cwd=None):
        completed = self.run(["oras", *args], capture_output=True, text=True, check=False, cwd=cwd)
        if completed.returncode != 0:
            message = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or [""]
            raise CopyError(f"oras {args[0]} failed: {message[0][:300]}")


def _md5(path):
    digest = hashlib.md5(usedforsecurity=False)
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def summary_markdown(outcome):
    lines = ["## Conda packages", "",
             f"Copied {len(outcome['copied'])}, failed {len(outcome['failed'])}, "
             f"already present {outcome['present']}, deferred {len(outcome['deferred'])}, "
             f"skipped {len(outcome['skipped'])}.", ""]
    if outcome.get("dry_run"):
        lines.insert(2, "Dry run: nothing was copied.")
    for failure in outcome["failed"][:100]:
        lines.append(f"- `{failure['file']}`: {failure['error']}")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
