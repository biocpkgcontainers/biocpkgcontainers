"""Project configuration (config/project.json)."""

import json
import re
from pathlib import Path

from . import spec

SCHEMA = 1
ROOT = Path(__file__).resolve().parents[2]
DEFAULT_PATH = ROOT / "config" / "project.json"
KINDS = ("combo", "package")
OWNER_RE = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9])){0,38}\Z")
REPO_NAME_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}\Z")
STAGING_RE = re.compile(r"^[a-z0-9]+(?:[._-][a-z0-9]+)*\Z")


class ConfigError(ValueError):
    pass


def load(path=DEFAULT_PATH):
    """Read and validate the project configuration; returns a plain dict."""
    try:
        with open(path, encoding="utf-8") as fh:
            config = json.load(fh)
    except (OSError, json.JSONDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    validate(config)
    return config


def validate(config):
    if not isinstance(config, dict) or config.get("schema") != SCHEMA:
        raise ConfigError(f"config schema must be {SCHEMA}")
    _github(config.get("github"))
    if config.get("registry") != "ghcr.io":
        raise ConfigError("registry must be ghcr.io")
    _images(config.get("images"))
    _staging(config.get("staging"), config["images"])
    _tags(config.get("tags"))
    _bases(config.get("bases"))
    _targets(config.get("package_targets"))
    repos = config.get("package_repos")
    if not isinstance(repos, list) or not repos or not all(
            isinstance(r, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9]*", r) for r in repos):
        raise ConfigError("package_repos must list repository names such as BioCsoft")
    skipped = config.get("package_skip")
    if not isinstance(skipped, list) or not all(
            isinstance(n, str) and spec.NAME_RE.fullmatch(n) for n in skipped):
        raise ConfigError("package_skip must list package names")
    own_layer = config.get("own_layer")
    if not isinstance(own_layer, list) or not all(
            isinstance(n, str) and spec.NAME_RE.fullmatch(n) for n in own_layer):
        raise ConfigError("own_layer must list package names")
    _positive_ints(config, "limits", ("max_selected", "max_install", "max_targets"))
    _positive_ints(config, "batching", ("max_weight", "max_items", "max_jobs", "retry_jobs", "max_parallel",
                                        "request_max_jobs", "request_max_parallel"))
    if config["batching"]["retry_jobs"] > config["batching"]["max_jobs"]:
        raise ConfigError("batching.retry_jobs must not exceed batching.max_jobs")
    for key in ("max_jobs", "request_max_jobs"):
        if config["batching"][key] > 256:
            raise ConfigError(f"batching.{key} must not exceed 256, the matrix limit")
    for key in ("max_parallel", "request_max_parallel"):
        if config["batching"][key] > 256:
            raise ConfigError(f"batching.{key} must not exceed 256")


def owner(config, override=None):
    """Registry owner: the override (a GitHub owner) lowercased, else the configured owner."""
    value = (override or config["github"]["owner"]).lower()
    if not OWNER_RE.match(value):
        raise ConfigError(f"invalid owner: {value!r}")
    return value


def _github(section):
    if not isinstance(section, dict):
        raise ConfigError("github must be an object")
    for key in ("owner", "builder_repo", "combos_repo", "state_branch"):
        value = section.get(key)
        if not isinstance(value, str) or not REPO_NAME_RE.match(value):
            raise ConfigError(f"github.{key} is missing or invalid")


def _images(section):
    if not isinstance(section, dict) or set(section) != set(KINDS):
        raise ConfigError(f"images must have exactly {KINDS}")
    for kind in KINDS:
        templates = section[kind]
        if not isinstance(templates, dict) or set(templates) != set(spec.VARIANTS):
            raise ConfigError(f"images.{kind} must have exactly {spec.VARIANTS}")
        names = [templates[v] for v in spec.VARIANTS]
        if not all(isinstance(t, str) and t.count("{lid}") == 1 for t in names):
            raise ConfigError(f"images.{kind} templates must contain {{lid}} once")
    every = [section[k][v] for k in KINDS for v in spec.VARIANTS]
    if len(set(every)) != len(every):
        raise ConfigError("image repository templates must be distinct")


def _staging(name, images):
    if not isinstance(name, str) or not STAGING_RE.fullmatch(name):
        raise ConfigError("staging must be a registry repository name such as build-staging")
    for kind in KINDS:
        for template in images[kind].values():
            prefix, _, suffix = template.partition("{lid}")
            if len(name) > len(prefix) + len(suffix) and name.startswith(prefix) and name.endswith(suffix):
                if _possible_id(kind, name[len(prefix):len(name) - len(suffix)]):
                    raise ConfigError(f"staging {name!r} can collide with image template {template!r}")


def _possible_id(kind, lid):
    """Whether some package name or combo id lowercases to lid."""
    if kind == "package":
        return 2 <= len(lid) <= 64 and spec.NAME_RE.fullmatch(lid) is not None
    if spec.ID_RE.fullmatch(lid):
        return True
    try:
        spec.validate_alias(lid)
    except spec.SpecError:
        return False
    return True


def _tags(section):
    if not isinstance(section, dict) or set(section) != set(spec.BRANCHES):
        raise ConfigError(f"tags must have exactly {spec.BRANCHES}")
    for branch, templates in section.items():
        if not isinstance(templates, list) or not templates or not all(
                isinstance(t, str) and t for t in templates):
            raise ConfigError(f"tags.{branch} must list tag templates")


def _bases(section):
    if not isinstance(section, dict) or set(section) != set(spec.VARIANTS):
        raise ConfigError(f"bases must have exactly {spec.VARIANTS}")
    for variant, refs in section.items():
        if not isinstance(refs, dict) or set(refs) != set(spec.BRANCHES):
            raise ConfigError(f"bases.{variant} must have exactly {spec.BRANCHES}")
        for branch, ref in refs.items():
            if not isinstance(ref, str) or ":" not in ref.rsplit("/", 1)[-1]:
                raise ConfigError(f"bases.{variant}.{branch} must be a tagged image reference")


def _targets(section):
    try:
        targets = spec.normalize_targets(section)
    except spec.SpecError as exc:
        raise ConfigError(f"package_targets: {exc}") from exc
    if len(targets) != len(section):
        raise ConfigError("package_targets must not repeat a target")


def _positive_ints(config, name, keys):
    section = config.get(name)
    if not isinstance(section, dict):
        raise ConfigError(f"{name} must be an object")
    for key in keys:
        value = section.get(key)
        if not isinstance(value, int) or isinstance(value, bool) or value < 1:
            raise ConfigError(f"{name}.{key} must be a positive integer")
