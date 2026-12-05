"""Images whose builds failed, kept between runs so that they are retried less often.

State file (failures.json on the state branch):

  {"schema": 1, "targets": {"<target>": {"<item key>": {"failures": n, "last": "YYYY-MM-DD",
                                                          "builder": "<builder hash>"}}}}

After n consecutive failures an image waits 2^(n-1) days, at most MAX_WAIT_DAYS,
before it is built again. A change of the builder code retries it at once.
"""

import datetime
import json
import re
from pathlib import Path

SCHEMA = 1
MAX_WAIT_DAYS = 16
KEEP_DAYS = 4 * MAX_WAIT_DAYS
CLEARING_STATUSES = frozenset({"built", "copied", "skipped", "staged"})
TARGET_RE = re.compile(r"^(release|devel)/(bioconductor|bioc2u)\Z")
KEY_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9:._-]{0,99}\Z")
HASH_RE = re.compile(r"^[0-9a-f]{64}\Z")


class FailuresError(ValueError):
    pass


def today():
    return datetime.datetime.now(datetime.timezone.utc).date()


def empty():
    return {"schema": SCHEMA, "targets": {}}


def load(path):
    """The state in a file; a missing file has no failures."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except FileNotFoundError:
        return empty()
    except (OSError, UnicodeDecodeError) as exc:
        raise FailuresError(f"cannot read {path}: {exc}") from None
    try:
        return parse(json.loads(text))
    except ValueError as exc:
        raise FailuresError(f"{path}: {exc}") from None


def parse(raw):
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA or not isinstance(raw.get("targets"), dict):
        raise FailuresError(f"not a schema {SCHEMA} failures file")
    targets = {}
    for target, items in raw["targets"].items():
        if not TARGET_RE.fullmatch(target) or not isinstance(items, dict):
            raise FailuresError(f"invalid target {target!r}")
        targets[target] = {}
        for key, record in items.items():
            if not KEY_RE.fullmatch(key):
                raise FailuresError(f"invalid item key {key!r}")
            targets[target][key] = _record(record, key)
    return {"schema": SCHEMA, "targets": targets}


def _record(raw, key):
    if not isinstance(raw, dict) or set(raw) != {"failures", "last", "builder"}:
        raise FailuresError(f"invalid record for {key}")
    count, last, builder = raw["failures"], raw["last"], raw["builder"]
    if not isinstance(count, int) or isinstance(count, bool) or count < 1:
        raise FailuresError(f"invalid failure count for {key}")
    if not isinstance(builder, str) or not HASH_RE.fullmatch(builder):
        raise FailuresError(f"invalid builder hash for {key}")
    try:
        datetime.date.fromisoformat(last)
    except (TypeError, ValueError):
        raise FailuresError(f"invalid date for {key}: {last!r}") from None
    return {"failures": count, "last": last, "builder": builder}


def wait_days(count):
    return min(2 ** (min(count, 16) - 1), MAX_WAIT_DAYS)


def due(record, builder_hash, day):
    """Whether an image with this failure record is built on the given day."""
    if record["builder"] != builder_hash:
        return True
    elapsed = (day - datetime.date.fromisoformat(record["last"])).days
    return elapsed >= wait_days(record["failures"])


def record(state, target, results, builder_hash, day):
    """Counts the failed results of a target and clears the records of images that succeeded.

    Other statuses, such as unresolved and deferred, leave the record as it is.
    """
    if not TARGET_RE.fullmatch(target or ""):
        raise FailuresError(f"invalid target {target!r}")
    if not HASH_RE.fullmatch(builder_hash or ""):
        raise FailuresError(f"invalid builder hash {builder_hash!r}")
    items = state["targets"].setdefault(target, {})
    for row in results:
        key = row.get("key") if isinstance(row, dict) else None
        if not isinstance(key, str) or not KEY_RE.fullmatch(key):
            continue
        status = row.get("status")
        if status == "failed":
            previous = items.get(key)
            count = previous["failures"] + 1 if previous else 1
            items[key] = {"failures": count, "last": day.isoformat(), "builder": builder_hash}
        elif status in CLEARING_STATUSES:
            items.pop(key, None)
    if not items:
        del state["targets"][target]
    return state


def prune(state, day):
    """Drops records not updated for KEEP_DAYS: those images are no longer planned."""
    for target in list(state["targets"]):
        items = state["targets"][target]
        for key in [k for k, r in items.items()
                    if (day - datetime.date.fromisoformat(r["last"])).days > KEEP_DAYS]:
            del items[key]
        if not items:
            del state["targets"][target]
    return state


def dump(state):
    return json.dumps(state, indent=2, sort_keys=True) + "\n"
