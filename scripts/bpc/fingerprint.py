"""Image fingerprints and build weights."""

import hashlib
from pathlib import Path

from .spec import canonical

LABEL = "org.biocpkgcontainers.fingerprint"
# holds.tsv is left out: the held versions are part of the resolved packages of an image.
BUILDER_FILES = ("Dockerfile", "install.R", "resolve.R", "sysreqs.sh")
BINARY_REPOS = ("BioCcontainers", "CRAN")


def builder_hash(builder_dir):
    """sha256 of the builder files that shape an image, in BUILDER_FILES order."""
    digest = hashlib.sha256()
    for name in BUILDER_FILES:
        digest.update((Path(builder_dir) / name).read_bytes())
    return digest.hexdigest()


def fingerprint(builder_hash, base_digest, spec, lock_rows, source):
    lines = [f"builder {builder_hash}", f"base {base_digest}", f"source {source}", f"spec {canonical(spec)}"]
    for row in lock_rows:
        line = f"{row['package']} {row['version']}"
        if row.get("apt"):
            line += f" apt={row['apt']}"
        lines.append(line)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def row_weight(row):
    """Relative build cost of one package: binaries 1, sources 2, compiled sources 8."""
    if row.get("repo") in BINARY_REPOS or row.get("apt"):
        return 1
    return 8 if row.get("needs_compilation") else 2


def weight(lock_rows):
    return sum(row_weight(row) for row in lock_rows)
