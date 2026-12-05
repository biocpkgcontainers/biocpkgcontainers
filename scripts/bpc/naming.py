"""Image repository names, tags and references."""

import re

from . import spec
from .config import OWNER_RE

# OCI distribution grammar for one path component, and for a tag.
_COMPONENT_RE = re.compile(r"^[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*\Z")
_TAG_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}\Z")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")


class NamingError(ValueError):
    pass


def validate_id(kind, id):
    """Package names follow R's rules; combo ids are 16 hex characters or approved aliases."""
    if kind == "package":
        if not isinstance(id, str) or not 2 <= len(id) <= 64 or not spec.NAME_RE.fullmatch(id):
            raise NamingError(f"invalid package name: {id!r}")
    elif kind == "combo":
        if not isinstance(id, str):
            raise NamingError(f"invalid combo id: {id!r}")
        if not spec.ID_RE.fullmatch(id):
            try:
                spec.validate_alias(id)
            except spec.SpecError as exc:
                raise NamingError(f"invalid combo id or alias {id!r}: {exc}") from None
    else:
        raise NamingError(f"unknown image kind: {kind!r}")
    return id


def repository_name(config, kind, variant, id):
    """Repository name without registry and owner, for example 'biocpkg-deseq2'."""
    validate_id(kind, id)
    try:
        template = config["images"][kind][variant]
    except KeyError:
        raise NamingError(f"no image template for {kind}/{variant}") from None
    name = template.replace("{lid}", id.lower())
    if not _COMPONENT_RE.fullmatch(name):
        raise NamingError(f"{name!r} is not a valid registry repository name")
    return name


def repository(config, owner, kind, variant, id):
    """Full repository, for example 'ghcr.io/<owner>/biocpkg-deseq2'."""
    if not OWNER_RE.fullmatch(owner or ""):
        raise NamingError(f"invalid registry owner: {owner!r}")
    return f"{config['registry']}/{owner}/{repository_name(config, kind, variant, id)}"


def tags(config, branch_info):
    """Tags pushed for a branch, for example ['RELEASE_3_23', 'release']."""
    values = {"branch": branch_info["branch"], "version": branch_info["version"],
              "bioc_branch": branch_info["bioc_branch"]}
    result = []
    for template in config["tags"][branch_info["branch"]]:
        try:
            tag = template.format_map(values)
        except (KeyError, ValueError) as exc:
            raise NamingError(f"invalid tag template {template!r}: {exc}") from None
        if not _TAG_RE.fullmatch(tag):
            raise NamingError(f"{tag!r} is not a valid tag")
        if tag not in result:
            result.append(tag)
    return result


def refs(config, owner, kind, variant, id, branch_info):
    """Every reference an image is pushed to; the first one carries the fingerprint check."""
    repo = repository(config, owner, kind, variant, id)
    return [f"{repo}:{tag}" for tag in tags(config, branch_info)]


def stage_ref(config, owner, kind, variant, id, branch_info):
    """Staging reference of an image published by a separate job, for example
    'ghcr.io/<owner>/staging:release-bioconductor-deseq2'."""
    validate_id(kind, id)
    if not OWNER_RE.fullmatch(owner or ""):
        raise NamingError(f"invalid registry owner: {owner!r}")
    tag = f"{branch_info['branch']}-{variant}-{kind}-{id.lower()}"
    if not _TAG_RE.fullmatch(tag):
        raise NamingError(f"{tag!r} is not a valid tag")
    return f"{config['registry']}/{owner}/{config['staging']}:{tag}"


def checked_refs(refs):
    """The first reference of each repository, in order.

    An image is pushed to that reference last, so its fingerprint label tells
    whether the whole repository is up to date.
    """
    seen, result = set(), []
    for ref in refs:
        repository = split_ref(ref)[0]
        if repository not in seen:
            seen.add(repository)
            result.append(ref)
    return result


def split_ref(ref):
    """Split 'name:tag' or 'name@digest' into (name, tag_or_digest)."""
    if "@" in ref:
        name, digest = ref.split("@", 1)
        return name, digest
    head, sep, tail = ref.rpartition(":")
    if not sep or "/" in tail:
        raise NamingError(f"image reference has no tag: {ref!r}")
    return head, tail


def pinned(ref, digest):
    """Reference by digest of the repository named in ref."""
    if not _DIGEST_RE.fullmatch(digest or ""):
        raise NamingError(f"invalid digest: {digest!r}")
    return f"{split_ref(ref)[0]}@{digest}"
