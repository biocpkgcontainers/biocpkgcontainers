#!/usr/bin/env python3
"""Copy staged package images to their published references.

Build jobs push a package image linked to its own repository to a staging
reference. This step copies it to every published reference with a token that
can write those packages, and leaves images whose published fingerprint is
already current.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import config as project_config  # noqa: E402
from bpc import naming  # noqa: E402
from bpc.fingerprint import LABEL  # noqa: E402
from bpc.registry import Registry, RegistryError, parse_ref  # noqa: E402
from build_batch import BatchError, annotation, load_batch, write_atomically  # noqa: E402

PUBLISHABLE = frozenset({"built", "staged"})
COPY_ATTEMPTS = 3


class PublishError(RuntimeError):
    pass


def main(argv=None, registry=None, run=subprocess.run, sleep=time.sleep):
    args = parse_args(argv)
    try:
        config = project_config.load(args.config)
        owner = project_config.owner(config, args.owner)
        batch = load_batch(args.batch)
        results = load_results(args.results)
    except (project_config.ConfigError, BatchError, PublishError) as exc:
        print(annotation("error", str(exc)), flush=True)
        return 2
    registry = registry or Registry(os.environ.get("PUBLISH_TOKEN") or None)
    publisher = Publisher(config, owner, registry, args.registry_config, run=run, sleep=sleep)
    outcomes = publisher.publish(batch, results)
    if args.out:
        write_atomically(args.out, json.dumps(outcomes, indent=2) + "\n")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as fh:
            fh.write(summary_markdown(batch, outcomes))
    return 1 if any(o["status"] == "failed" for o in outcomes) else 0


def parse_args(argv):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--batch", type=Path, required=True, help="batch file of the build job")
    parser.add_argument("--results", type=Path, required=True, help="results file of the build job")
    parser.add_argument("--registry-config", type=Path, required=True,
                        help="oras credentials file that reads the staging package and writes "
                             "the published packages")
    parser.add_argument("--out", type=Path, help="write the outcome of every staged image here")
    parser.add_argument("--owner", help="registry owner (default: github.owner in the configuration)")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    return parser.parse_args(argv)


def load_results(path):
    try:
        results = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PublishError(f"cannot read {path}: {exc}") from None
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        raise PublishError(f"{path} must hold a list of results")
    return results


class Publisher:
    def __init__(self, config, owner, registry, registry_config, *, run=subprocess.run, sleep=time.sleep):
        self.prefix = f"{config['registry']}/{owner}/"
        self.registry = registry
        self.registry_config = registry_config
        self.run = run
        self.sleep = sleep

    def publish(self, batch, results):
        items = {item["key"]: item for item in batch["items"]}
        outcomes = []
        for result in results:
            item = items.get(result.get("key"))
            if item is None or not item.get("stage") or result.get("status") not in PUBLISHABLE:
                continue
            outcomes.append(self._publish(item, result.get("fingerprint")))
        return outcomes

    def _publish(self, item, fingerprint):
        outcome = {"key": item["key"], "stage": item["stage"], "refs": item["refs"],
                   "status": "failed", "error": None}
        try:
            self._check_owner(item)
            staged = self._fingerprint(item["stage"])
            if staged is None or staged != fingerprint:
                raise PublishError(f"{item['stage']} has fingerprint {staged}, expected {fingerprint}")
            checked = naming.checked_refs(item["refs"])
            if all(self._fingerprint(ref) == fingerprint for ref in checked):
                print(f"{item['key']}: published image is current", flush=True)
                outcome["status"] = "current"
                return outcome
            for repository, tags in _by_repository(item["refs"]).items():
                self._copy(item["stage"], f"{repository}:{','.join(tags)}")
            outcome["status"] = "published"
            print(f"{item['key']}: published {', '.join(item['refs'])}", flush=True)
        except (PublishError, RegistryError, OSError) as exc:
            outcome["error"] = str(exc)
            print(annotation("error", f"{item['key']}: {exc}"), flush=True)
        return outcome

    def _check_owner(self, item):
        for ref in [item["stage"], *item["refs"]]:
            if not ref.startswith(self.prefix):
                raise PublishError(f"{ref} is outside {self.prefix}")

    def _fingerprint(self, ref):
        labels = self.registry.labels(ref)
        return None if labels is None else labels.get(LABEL)

    def _copy(self, source, destination):
        config = str(self.registry_config)
        command = ["oras", "cp", "--from-registry-config", config, "--to-registry-config", config,
                   source, destination]
        error = ""
        for attempt in range(COPY_ATTEMPTS):
            if attempt:
                self.sleep(20 * attempt)
            completed = self.run(command, capture_output=True, text=True, check=False)
            if completed.returncode == 0:
                return
            error = (completed.stderr or completed.stdout or "").strip().splitlines()[-1:] or [""]
            error = error[0][:300]
        raise PublishError(f"oras cp to {destination} failed: {error}")


def _by_repository(refs):
    grouped = {}
    for ref in refs:
        repository, tag = parse_ref(ref)
        grouped.setdefault(f"ghcr.io/{repository}", []).append(tag)
    return grouped


def summary_markdown(batch, outcomes):
    if not outcomes:
        return ""
    lines = [f"\n### Published images ({batch['target']})\n", "| Image | Status | Error |", "|---|---|---|"]
    for outcome in outcomes:
        error = (outcome["error"] or "").replace("|", "\\|").replace("\n", " ")
        lines.append(f"| `{outcome['key']}` | {outcome['status']} | {error} |")
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    sys.exit(main())
