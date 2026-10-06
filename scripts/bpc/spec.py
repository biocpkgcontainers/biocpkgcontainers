"""Spec validation, canonical form and combo ids."""

import hashlib
import json
import re

SCHEMA = 1
NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9.]*[A-Za-z0-9]\Z")
ALIAS_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,38}[a-z0-9]\Z")
ID_RE = re.compile(r"^[0-9a-f]{16}\Z")
RESERVED_ALIASES = frozenset({"release", "devel", "latest", "combo", "biocpkg", "bioc2u"})
BRANCHES = ("devel", "release")
VARIANTS = ("bioc2u", "bioconductor")
MAX_PACKAGES = 100
MAX_TARGETS = 4


class SpecError(ValueError):
    pass


def _entry(raw, index):
    if not isinstance(raw, dict):
        raise SpecError(f"packages[{index}] must be an object")
    extra = set(raw) - {"name", "deps", "suggests"}
    if extra:
        raise SpecError(f"packages[{index}] has unknown keys: {sorted(extra)}")
    name = raw.get("name")
    if not isinstance(name, str) or not 2 <= len(name) <= 64 or not NAME_RE.fullmatch(name):
        raise SpecError(f"packages[{index}].name is not a valid R package name: {name!r}")
    for flag in ("deps", "suggests"):
        if not isinstance(raw.get(flag), bool):
            raise SpecError(f"packages[{index}].{flag} must be true or false")
    return {"name": name, "deps": raw["deps"], "suggests": raw["suggests"]}


def normalize(raw):
    """Validate a spec and return it with packages sorted by name."""
    if not isinstance(raw, dict):
        raise SpecError("spec must be an object")
    if type(raw.get("schema")) is not int or raw["schema"] != SCHEMA:
        raise SpecError(f"schema must be {SCHEMA}")
    packages = raw.get("packages")
    if not isinstance(packages, list) or not 1 <= len(packages) <= MAX_PACKAGES:
        raise SpecError(f"packages must list 1 to {MAX_PACKAGES} entries")
    entries = [_entry(p, i) for i, p in enumerate(packages)]
    names = [e["name"] for e in entries]
    duplicates = sorted({n for n in names if names.count(n) > 1})
    if duplicates:
        raise SpecError(f"duplicate packages: {duplicates}")
    return {"schema": SCHEMA, "packages": sorted(entries, key=lambda e: e["name"])}


def canonical(spec):
    """Canonical JSON text of a spec; the input is validated first."""
    return json.dumps(normalize(spec), sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def combo_id(spec):
    return hashlib.sha256(canonical(spec).encode("utf-8")).hexdigest()[:16]


def package_spec(name):
    """Spec of a per-package image: the package with dependencies and Suggests."""
    return normalize({"schema": SCHEMA, "packages": [{"name": name, "deps": True, "suggests": True}]})


def normalize_targets(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_TARGETS:
        raise SpecError(f"targets must list 1 to {MAX_TARGETS} entries")
    seen = set()
    for i, t in enumerate(raw):
        if not isinstance(t, dict) or set(t) != {"branch", "variant"}:
            raise SpecError(f"targets[{i}] must have exactly 'branch' and 'variant'")
        if t["branch"] not in BRANCHES or t["variant"] not in VARIANTS:
            raise SpecError(f"targets[{i}] is not a known branch/variant: {t}")
        seen.add((t["branch"], t["variant"]))
    return [{"branch": b, "variant": v} for b, v in sorted(seen)]


def validate_alias(alias):
    if not isinstance(alias, str) or not ALIAS_RE.fullmatch(alias) or "--" in alias:
        raise SpecError("alias must be 3-40 lowercase letters, digits or single hyphens, "
                        "starting and ending with a letter or digit")
    if ID_RE.fullmatch(alias):
        raise SpecError("alias must not look like a combo id")
    if alias in RESERVED_ALIASES:
        raise SpecError(f"alias '{alias}' is reserved")
    if alias.startswith("bioc2u-"):
        # biocpkg-combo-bioc2u-<x> is also the bioc2u image of alias <x>.
        raise SpecError("alias must not start with 'bioc2u-'")
    return alias
