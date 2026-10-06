"""The combos repository: requested combination specs and their aliases."""

import json
import logging
import re
import subprocess
from pathlib import Path

from .spec import (
    ID_RE,
    SCHEMA,
    SpecError,
    combo_id,
    normalize,
    normalize_targets,
    validate_alias,
)

SPECS_DIR = "specs"
ALIASES_DIR = "aliases"
KEEP_FILE = ".gitkeep"
MAX_FILE_BYTES = 64 * 1024
SPEC_KEYS = frozenset({"schema", "packages", "targets"})
SPEC_FILE_RE = re.compile(r"[0-9a-f]{16}\.json")
SHA_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
ALIAS_PATH_RE = re.compile(rf"{ALIASES_DIR}/([^/]+)\.json")
NOT_CANONICAL = ("not in canonical form: 2-space indent, sorted keys, packages sorted "
                 "by name, targets sorted, trailing newline")

log = logging.getLogger(__name__)


class CombosError(RuntimeError):
    pass


class _FileError(ValueError):
    pass


def _dump(obj):
    return json.dumps(obj, indent=2, sort_keys=True) + "\n"


def format_spec_file(spec, targets):
    """Canonical text of specs/<id>.json."""
    return _dump({**normalize(spec), "targets": normalize_targets(targets)})


def format_alias_file(combo):
    """Canonical text of aliases/<alias>.json."""
    _check_id(combo)
    return _dump({"combo": combo})


def _check_id(combo):
    if not isinstance(combo, str) or not ID_RE.fullmatch(combo):
        raise SpecError("combo must be a 16-character lowercase hexadecimal id")


def _reject_duplicate_keys(pairs):
    keys = [key for key, _ in pairs]
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        raise _FileError(f"duplicate key {duplicates[0]!r}")
    return dict(pairs)


def _read(path):
    """Return the text and parsed JSON of a file."""
    if path.stat().st_size > MAX_FILE_BYTES:
        raise _FileError(f"larger than {MAX_FILE_BYTES // 1024} KiB")
    try:
        text = path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        raise _FileError("not valid UTF-8") from None
    try:
        return text, json.loads(text, object_pairs_hook=_reject_duplicate_keys)
    except json.JSONDecodeError as e:
        raise _FileError(f"invalid JSON: {e.msg} at line {e.lineno} column {e.colno}") from None


def _spec_content(raw):
    if not isinstance(raw, dict):
        raise SpecError("must contain a JSON object")
    missing = sorted(SPEC_KEYS - set(raw))
    if missing:
        raise SpecError(f"missing keys: {missing}")
    unknown = sorted(set(raw) - SPEC_KEYS)
    if unknown:
        raise SpecError(f"unknown keys: {unknown}")
    if type(raw["schema"]) is not int or raw["schema"] != SCHEMA:
        raise SpecError(f"schema must be {SCHEMA}")
    return normalize(raw), normalize_targets(raw["targets"])


def _alias_content(raw):
    if not isinstance(raw, dict) or set(raw) != {"combo"}:
        raise SpecError('must contain exactly {"combo": "<id>"}')
    _check_id(raw["combo"])
    return raw["combo"]


def _check_spec(path, rel):
    """Return the combo entry (None if unusable) and the problems of one spec file."""
    try:
        text, raw = _read(path)
        spec, targets = _spec_content(raw)
    except (_FileError, SpecError) as e:
        return None, [f"{rel}: {e}"]
    computed = combo_id(spec)
    if computed != path.name.removesuffix(".json"):
        return None, [f"{rel}: the combo id of this spec is {computed}"]
    errors = []
    if len(targets) != len(raw["targets"]):
        errors.append(f"{rel}: targets must be unique")
    if text != format_spec_file(spec, targets):
        errors.append(f"{rel}: {NOT_CANONICAL}")
    return {"spec": spec, "targets": targets}, errors


def _check_alias(path, rel):
    """Return the combo id (None if unusable) and the problems of one alias file."""
    try:
        validate_alias(path.name.removesuffix(".json"))
        text, raw = _read(path)
        combo = _alias_content(raw)
    except (_FileError, SpecError) as e:
        return None, [f"{rel}: {e}"]
    errors = []
    if text != format_alias_file(combo):
        errors.append(f"{rel}: {NOT_CANONICAL}")
    return combo, errors


def _display(rel):
    return rel if rel.isprintable() else repr(rel)


def _files(root, dirname, errors):
    """Regular files of a directory other than .gitkeep; anything else is an error."""
    directory = root / dirname
    if directory.is_symlink() or (directory.exists() and not directory.is_dir()):
        errors.append(f"{dirname}: must be a directory")
        return []
    if not directory.exists():
        return []
    files = []
    for path in sorted(directory.iterdir()):
        rel = _display(f"{dirname}/{path.name}")
        if path.is_symlink():
            errors.append(f"{rel}: symbolic links are not allowed")
        elif path.is_dir():
            errors.append(f"{rel}: unexpected directory")
        elif not path.is_file():
            errors.append(f"{rel}: unexpected entry")
        elif path.name != KEEP_FILE:
            files.append((path, rel))
    return files


def _scan(root):
    specs, aliases, errors = {}, {}, []
    spec_files = set()
    for path, rel in _files(root, SPECS_DIR, errors):
        if not SPEC_FILE_RE.fullmatch(path.name):
            errors.append(f"{rel}: unexpected file; spec files are named <id>.json, "
                          f"where <id> is 16 lowercase hexadecimal characters")
            continue
        spec_files.add(path.name.removesuffix(".json"))
        entry, problems = _check_spec(path, rel)
        errors.extend(problems)
        if entry is not None:
            specs[path.name.removesuffix(".json")] = entry
    for path, rel in _files(root, ALIASES_DIR, errors):
        if not path.name.endswith(".json"):
            errors.append(f"{rel}: unexpected file; alias files are named <alias>.json")
            continue
        combo, problems = _check_alias(path, rel)
        errors.extend(problems)
        if combo is None:
            continue
        if combo not in spec_files:
            errors.append(f"{rel}: combo {combo} has no file {SPECS_DIR}/{combo}.json")
        elif combo in specs:
            aliases[path.name.removesuffix(".json")] = combo
    return specs, aliases, errors


def load(root):
    """Read the combos repository at root.

    Returns ({id: {"spec": spec, "targets": targets}}, {alias: id}). A missing
    directory has no combos. Unusable files are skipped and every problem is
    logged as a warning.
    """
    specs, aliases, errors = _scan(Path(root))
    for message in errors:
        log.warning("%s", message)
    return specs, aliases


def validate(root):
    """Return every problem of the combos repository at root, one string each."""
    root = Path(root)
    if not root.is_dir():
        return [f"{_display(str(root))}: not a directory"]
    return _scan(root)[2]


def _git(root, *args):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True, check=False)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise CombosError(f"git {args[0]} failed: {detail}")
    return result.stdout


def _has_commit(root, sha):
    result = subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{sha}^{{commit}}"],
                            capture_output=True, check=False)
    return result.returncode == 0


def _is_null(sha):
    return set(sha) == {"0"}


def changed_aliases(root, before, after):
    """Names of the aliases added or modified between two commits, sorted.

    A null or unknown `before` (first push, force push) lists every alias at `after`.
    """
    for sha in (before, after):
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise CombosError(f"not a commit SHA: {sha!r}")
    if _is_null(after):
        return []
    if not _has_commit(root, after):
        raise CombosError(f"commit {after} not found")
    if _is_null(before) or not _has_commit(root, before):
        if not _is_null(before):
            log.warning("commit %s not found; listing every alias", before)
        out = _git(root, "ls-tree", "-r", "-z", "--name-only", after, f"{ALIASES_DIR}/")
    else:
        out = _git(root, "diff", "-z", "--name-only", "--no-renames", "--diff-filter=AM",
                   before, after, "--", f"{ALIASES_DIR}/")
    names = set()
    for raw in out.split(b"\0"):
        match = ALIAS_PATH_RE.fullmatch(raw.decode("utf-8", "surrogateescape"))
        if not match:
            continue
        try:
            validate_alias(match.group(1))
        except SpecError as e:
            raise CombosError(f"{_display(match.group(0))}: {e}") from None
        names.add(match.group(1))
    return sorted(names)
