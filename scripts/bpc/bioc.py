"""Bioconductor release and devel versions, and the base image of each target."""

import re
import time
import urllib.error
import urllib.request

CONFIG_URL = "https://bioconductor.org/config.yaml"
VERSION_RE = re.compile(r"^(\d+)\.(\d+)\Z")
_KEY_RE = re.compile(r"""^(release_version|devel_version):\s*["']?([^"'\s#]+)["']?\s*(?:#.*)?$""")


class BiocError(RuntimeError):
    pass


def versions(url=CONFIG_URL, attempts=3, timeout=30):
    """Branch info for 'release' and 'devel' from the Bioconductor site configuration."""
    return parse_versions(_fetch(url, attempts, timeout))


def parse_versions(text):
    found = {}
    for line in text.splitlines():
        match = _KEY_RE.match(line)
        if match:
            found.setdefault(match.group(1), match.group(2))
    try:
        release = branch_info("release", found["release_version"])
        devel = branch_info("devel", found["devel_version"])
    except KeyError as exc:
        raise BiocError(f"config.yaml has no {exc.args[0]}") from None
    if _numeric(devel["version"]) <= _numeric(release["version"]):
        raise BiocError(f"devel {devel['version']} is not newer than release {release['version']}")
    return {"release": release, "devel": devel}


def branch_info(branch, version):
    """{'branch', 'version', 'bioc_branch'} for a symbolic branch at a Bioconductor version."""
    match = VERSION_RE.match(version or "")
    if not match:
        raise BiocError(f"invalid Bioconductor version: {version!r}")
    if branch == "release":
        bioc_branch = f"RELEASE_{match.group(1)}_{match.group(2)}"
    elif branch == "devel":
        bioc_branch = "devel"
    else:
        raise BiocError(f"unknown branch: {branch!r}")
    return {"branch": branch, "version": version, "bioc_branch": bioc_branch}


def base_ref(config, variant, info):
    """Tagged base image reference of a target, from config.bases."""
    template = config["bases"][variant][info["branch"]]
    return template.format_map({"version": info["version"], "bioc_branch": info["bioc_branch"]})


def target_name(branch, variant):
    return f"{branch}/{variant}"


def _numeric(version):
    return tuple(int(part) for part in version.split("."))


def _fetch(url, attempts, timeout):
    request = urllib.request.Request(url, headers={"User-Agent": "biocpkgcontainers"})
    error = None
    for attempt in range(attempts):
        if attempt:
            time.sleep(2 ** attempt)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read().decode("utf-8")
        except (urllib.error.URLError, TimeoutError) as exc:
            error = exc
    raise BiocError(f"cannot fetch {url}: {error}")
