#!/usr/bin/env python3
"""Update the build failure state with the results of a build run."""

import argparse
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import failures  # noqa: E402

RESULTS_RE = re.compile(r"^results-([1-9][0-9]{0,2})\.json\Z")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--state", type=Path, required=True,
                        help="failures.json to update; created when it does not exist")
    parser.add_argument("--plan", type=Path, required=True, help="directory with the run's plan.json")
    parser.add_argument("--results", type=Path, required=True,
                        help="directory with the run's results-<batch>.json files")
    options = parser.parse_args(argv)
    try:
        state = failures.load(options.state)
    except failures.FailuresError as exc:
        print(f"warning: starting a new state: {exc}", file=sys.stderr)
        state = failures.empty()
    try:
        state = update(state, options.plan, options.results, failures.today())
        options.state.write_text(failures.dump(state), encoding="utf-8")
    except (failures.FailuresError, OSError, ValueError, KeyError, TypeError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


def update(state, plan_dir, results_dir, day):
    plan = json.loads((plan_dir / "plan.json").read_text(encoding="utf-8"))
    builder_hash = plan["summary"]["builder"]
    target_of = {entry["batch"]: entry["target"] for entry in plan["matrix"]}
    paths = sorted(results_dir.iterdir()) if results_dir.is_dir() else []
    for path in paths:
        match = RESULTS_RE.fullmatch(path.name)
        target = target_of.get(int(match.group(1))) if match else None
        if target is None:
            print(f"warning: ignoring {path.name}", file=sys.stderr)
            continue
        rows = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(rows, list):
            raise ValueError(f"{path.name} is not a list of results")
        failures.record(state, target, rows, builder_hash, day)
    return failures.prune(state, day)


if __name__ == "__main__":
    sys.exit(main())
