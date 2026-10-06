#!/usr/bin/env python3
"""Copy every image of a combo to the repositories of an approved alias."""

import argparse
import os
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import combos, naming, registry, spec  # noqa: E402
from bpc import config as project_config  # noqa: E402

TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\Z")
# The Bioconductor branch tag carries the up-to-date check of a repository, so it is pushed last.
CHECKED_TAG_RE = re.compile(r"^(devel|RELEASE_[0-9]+_[0-9]+)\Z")


class AliasError(RuntimeError):
    pass


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--alias", required=True)
    parser.add_argument("--id", required=True, help="combo id")
    parser.add_argument("--combos-dir", type=Path, required=True,
                        help="checkout of the combos repository")
    parser.add_argument("--owner", help="registry owner (default: github.owner in the configuration)")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    options = parser.parse_args(argv)
    try:
        config = project_config.load(options.config)
        owner = project_config.owner(config, options.owner)
        check_approved(options.alias, options.id, options.combos_dir)
        reg = registry.Registry(os.environ.get("REGISTRY_TOKEN") or None)
        found, pushed = publish(config, owner, options.alias, options.id, reg)
    except (AliasError, spec.SpecError, project_config.ConfigError, naming.NamingError,
            registry.RegistryError, subprocess.CalledProcessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not found:
        print(f"combo {options.id} has no images yet; its next build pushes them under "
              f"{options.alias} as well", file=sys.stderr)
    elif not pushed:
        print(f"every image of combo {options.id} is already published under {options.alias}",
              file=sys.stderr)
    return 0


def check_approved(alias, combo, combos_dir):
    spec.validate_alias(alias)
    if not spec.ID_RE.fullmatch(combo or ""):
        raise AliasError(f"invalid combo id: {combo!r}")
    specs, aliases = combos.load(combos_dir)
    if combo not in specs:
        raise AliasError(f"combo {combo} does not exist")
    if aliases.get(alias) != combo:
        raise AliasError(f"alias {alias} is not approved for combo {combo}")


def publish(config, owner, alias, combo, reg, run=subprocess.run):
    """Copies every tag of the combo repositories to the alias repositories.

    Each image is pulled once, by digest, and removed before the next one.
    Returns the number of tags found and the references pushed.
    """
    found, pushed = 0, []
    for variant in spec.VARIANTS:
        source = naming.repository(config, owner, "combo", variant, combo)
        target = naming.repository(config, owner, "combo", variant, alias)
        tags = [t for t in reg.tags(source) if TAG_RE.fullmatch(t)]
        found += len(tags)
        images = {}
        for tag in sorted(tags):
            digest = reg.index_digest(f"{source}:{tag}")
            if digest is not None and reg.index_digest(f"{target}:{tag}") != digest:
                images.setdefault(digest, []).append(tag)
        for digest in sorted(images, key=lambda d: images[d]):
            pushed += copy_image(source, target, digest, images[digest], run)
        if tags and not reg.is_public(target):
            warn(f"{target} is not publicly readable")
    return found, pushed


def copy_image(source, target, digest, tags, run):
    """Pushes one image of the source repository under each tag; returns the references pushed."""
    pinned = f"{source}@{digest}"
    ordered = sorted(tags, key=lambda t: (bool(CHECKED_TAG_RE.fullmatch(t)), t))
    refs = [f"{target}:{tag}" for tag in ordered]
    local = [pinned]
    try:
        run(["docker", "pull", pinned], check=True)
        for ref in refs:
            run(["docker", "tag", pinned, ref], check=True)
            local.append(ref)
        for ref in refs:
            run(["docker", "push", ref], check=True)
    finally:
        run(["docker", "image", "rm", *local], check=False)
    return refs


def warn(message):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(prefix + message, file=sys.stderr)


if __name__ == "__main__":
    sys.exit(main())
