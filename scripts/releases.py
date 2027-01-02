#!/usr/bin/env python3
"""Publish r-universe builds of Bioconductor packages as GitHub Releases.

Every package repository of the owner gets one release for the current
Bioconductor release and one pre-release for devel. Each holds the source
tarball and the binary packages r-universe built for that version's R.
"""

import argparse
import collections
import hashlib
import json
import os
import re
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.client import HTTPException
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import bioc, spec  # noqa: E402
from bpc import config as project_config  # noqa: E402

API = "https://api.github.com"
UPLOADS = "https://uploads.github.com"
UNIVERSES = {"release": "https://bioc-release.r-universe.dev", "devel": "https://bioc.r-universe.dev"}
UNIVERSE_FIELDS = "Package,Version,RemoteRef,RemoteSha,_binaries,_distro,_fileid,_sha256"
BIOC_PACKAGES = "https://bioconductor.org/packages/{version}/bioc/src/contrib/PACKAGES"
BRANCHES = ("release", "devel")
UBUNTU = {"jammy": "22.04", "noble": "24.04", "resolute": "26.04"}
MARKER = "Copied from r-universe by biocpkgcontainers, an independent project not maintained by Bioconductor."
USER_AGENT = "biocpkgcontainers"
TIMEOUT = 60
ATTEMPTS = 5
UPLOAD_ATTEMPTS = 3
MAX_BODY = 64 * 1024 * 1024
MAX_ERROR_BODY = 64 * 1024
MAX_DESCRIPTION = 1024 * 1024
# GitHub rejects release assets of 2 GiB or more.
MAX_ASSET = 2 * 1024 ** 3 - 1
MAX_PAGES = 100
MAX_PACKAGES = 5000
# GitHub's content creation limits: 80 a minute and 500 an hour.
WRITE_WINDOWS = ((60, 80), (3600, 500))
WRITE_INTERVAL = 1.0
SHORT_WAIT = 60
# The first request waits for the hourly API limit, which other workflows with the same account use too.
HOURLY_WAIT = 3660
VERSION_RE = re.compile(r"^[0-9]+(?:[.-][0-9]+){1,4}\Z")
SHA_RE = re.compile(r"^[0-9a-f]{40}\Z")
SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
BLOB_RE = re.compile(r"^https://r2\.ropensci\.org/([0-9a-f]{64})\Z")
MINOR_RE = re.compile(r"^([0-9]+\.[0-9]+)(?:\.[0-9]+)?\Z")
_R_MAP_START = re.compile(r"^r_ver_for_bioc_ver:\s*(?:#.*)?$")
_R_MAP_ENTRY = re.compile(r"""^\s+["']?([0-9]+\.[0-9]+)["']?\s*:\s*["']?([0-9]+\.[0-9]+)["']?\s*(?:#.*)?$""")
_UNIVERSE_VERSION = re.compile(r"""^r_universe_(release|devel)_version:\s*["']?([^"'\s#]+)""", re.M)
OS_ORDER = {"windows": 0, "macos": 1, "linux": 2, "source": 3}
# The first binary of each system is the one shown in the install example.
ARCH_ORDER = {"windows": ("x86_64", "aarch64"), "macos": ("aarch64", "x86_64"), "linux": ("x86_64", "aarch64")}


class ReleasesError(RuntimeError):
    pass


class HttpError(ReleasesError):
    pass


class AssetError(ReleasesError):
    pass


class Unavailable(AssetError):
    pass


class RateLimited(ReleasesError):
    def __init__(self, message, resume_at):
        super().__init__(message)
        self.resume_at = resume_at


class WritesStopped(ReleasesError):
    pass


@dataclass(frozen=True)
class Asset:
    name: str
    url: str
    os: str
    label: str
    content_type: str
    binary: bool
    sha256: str = None
    rank: int = 0


@dataclass
class Plan:
    package: str
    branch: str
    bioc: str
    r: str
    universe: str
    version: str
    remote_sha: str
    fallback_ref: str
    source_sha256: str
    assets: list = field(default_factory=list)

    @property
    def tag(self):
        return f"v{self.version}"

    @property
    def title(self):
        return f"{self.package} {self.version} (Bioconductor {self.bioc}, R {self.r})"


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def json(self):
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise HttpError(f"invalid JSON: {exc}") from None


def main(argv=None, urlopen=urllib.request.urlopen, sleep=time.sleep, clock=time.monotonic, now=time.time):
    options = parse_args(argv)
    try:
        config = project_config.load(options.config)
        owner = check_owner(config, options.owner)
    except (project_config.ConfigError, ReleasesError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    token = os.environ.get("MIRROR_TOKEN") or None
    if token is None and not options.dry_run:
        print("error: MIRROR_TOKEN is not set", file=sys.stderr)
        return 1
    if token is None:
        warn("MIRROR_TOKEN is not set; GitHub requests are anonymous")
    http = Http(urlopen=urlopen, sleep=sleep)
    pacer = Pacer(options.max_writes, options.time_budget, clock=clock, sleep=sleep, simulate=options.dry_run)
    github = GitHub(owner, token, http, pacer, dry_run=options.dry_run, sleep=sleep, now=now)
    try:
        summary = run(options, owner, http, github, pacer)
    except (ReleasesError, bioc.BiocError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if options.out:
        write_json(options.out, summary)
    summary_path = options.summary or os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_path:
        with open(summary_path, "a", encoding="utf-8") as fh:
            fh.write(markdown(summary))
    log(f"{len(summary['published'])} releases created, {len(summary['assets_uploaded'])} assets uploaded, "
        f"{len(summary['deferred'])} deferred, {len(summary['failed'])} failed")
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--owner", required=True, help="GitHub owner; must match github.owner in the configuration")
    parser.add_argument("--packages", type=parse_packages_arg, default=None,
                        help="JSON list of package names to restrict the run to; [] for every package")
    parser.add_argument("--branches", type=_subset(BRANCHES), default=list(BRANCHES),
                        help="comma-separated Bioconductor branches (default: release,devel)")
    parser.add_argument("--max-writes", type=_bounded(0, 100000), default=450,
                        help="maximum releases, uploads and deletions in this run (default: 450)")
    parser.add_argument("--time-budget", type=_bounded(60, 86400), default=19800,
                        help="seconds after which no new write starts (default: 19800)")
    parser.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    parser.add_argument("--out", type=Path, help="JSON summary file")
    parser.add_argument("--summary", type=Path,
                        help="Markdown summary file to append to (default: $GITHUB_STEP_SUMMARY)")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    return parser.parse_args(argv)


def parse_packages_arg(text):
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise argparse.ArgumentTypeError("must be a JSON list of package names") from None
    if not isinstance(value, list) or len(value) > MAX_PACKAGES:
        raise argparse.ArgumentTypeError(f"must be a JSON list of at most {MAX_PACKAGES} package names")
    for item in value:
        if not _is_package_name(item):
            raise argparse.ArgumentTypeError(f"not a package name: {item!r}")
    return value or None


def check_owner(config, requested):
    configured = project_config.owner(config)
    if (requested or "").lower() != configured:
        raise ReleasesError(f"owner {requested!r} does not match github.owner {configured!r} in the configuration")
    return configured


def run(options, owner, http, github, pacer):
    text = http.text(bioc.CONFIG_URL)
    targets = load_targets(text, options.branches)
    sources = {}
    for branch, target in targets.items():
        if target.get("error"):
            warn(f"{branch}: {target['error']}")
            continue
        try:
            sources[branch] = (
                parse_universe(http.json(f"{target['universe']}/api/packages?limit=10000&fields={UNIVERSE_FIELDS}")),
                parse_packages(http.text(BIOC_PACKAGES.format(version=target["bioc"]))),
            )
        except ReleasesError as exc:
            target["error"] = str(exc)
            warn(f"{branch}: {exc}")
    if not sources:
        raise ReleasesError("no branch has usable r-universe and Bioconductor data")
    summary = new_summary(owner, options, targets)

    repositories = github.repositories()
    known = set().union(*(set(bioc_versions) for _, bioc_versions in sources.values()))
    names = sorted((n for n in repositories if n in known), key=str.lower)
    if options.packages is not None:
        wanted = {p.lower(): p for p in options.packages}
        names = [n for n in names if n.lower() in wanted]
        found = {n.lower() for n in names}
        for key, name in sorted(wanted.items()):
            if key not in found:
                reason = "no repository" if name in known else "not a Bioconductor software package"
                summary["skipped"].append({"package": name, "branch": None, "reason": reason})
                warn(f"{name}: {reason}")

    publisher = Publisher(owner, github, http, pacer, summary, dry_run=options.dry_run)
    for name in names:
        if repositories[name].get("archived"):
            summary["skipped"].append({"package": name, "branch": None, "reason": "repository is archived"})
            continue
        plans = []
        for branch in options.branches:
            if branch not in sources:
                continue
            records, bioc_versions = sources[branch]
            try:
                plan = plan_target(name, targets[branch], records.get(name), bioc_versions.get(name))
            except AssetError as exc:
                summary["skipped"].append({"package": name, "branch": branch, "reason": str(exc)})
                (log if isinstance(exc, Unavailable) else warn)(f"{name} ({branch}): {exc}")
                continue
            plans.append(plan)
        if len(plans) == 2 and plans[0].tag == plans[1].tag:
            devel = next(p for p in plans if p.branch == "devel")
            plans.remove(devel)
            reason = f"devel has the release version {devel.version}"
            summary["skipped"].append({"package": name, "branch": "devel", "reason": reason})
            warn(f"{name} (devel): {reason}")
        if plans:
            publisher.package(name, plans)
    summary["writes"] = pacer.writes
    summary["stopped"] = pacer.stopped
    return summary


def load_targets(text, branches):
    """{branch: target} with the Bioconductor version, R version and universe of each branch."""
    versions = bioc.parse_versions(text)
    r_versions = parse_r_versions(text)
    universe_versions = dict(_UNIVERSE_VERSION.findall(text))
    targets = {}
    for branch in branches:
        info = versions[branch]
        r = r_versions.get(info["version"])
        if r is None:
            raise ReleasesError(f"config.yaml has no R version for Bioconductor {info['version']}")
        target = {"branch": branch, "bioc": info["version"], "bioc_branch": info["bioc_branch"], "r": r,
                  "universe": UNIVERSES[branch], "error": None}
        built = universe_versions.get(branch)
        if built and built != info["version"]:
            target["error"] = f"r-universe builds Bioconductor {built}, not {info['version']}"
        targets[branch] = target
    return targets


def parse_r_versions(text):
    """{Bioconductor version: R version} from the r_ver_for_bioc_ver map of config.yaml."""
    found = {}
    inside = False
    for line in text.splitlines():
        if not inside:
            inside = bool(_R_MAP_START.match(line))
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        match = _R_MAP_ENTRY.match(line)
        if match:
            found[match.group(1)] = match.group(2)
        elif not line[0].isspace():
            break
    return found


def parse_packages(text):
    """{package: version} from a PACKAGES file."""
    versions = {}
    for block in re.split(r"\n[ \t]*\n", text.replace("\r\n", "\n")):
        fields = dict(re.findall(r"^(Package|Version):[ \t]*(\S+)[ \t]*$", block, re.M))
        if "Package" in fields and "Version" in fields:
            versions.setdefault(fields["Package"], fields["Version"])
    return versions


def parse_universe(payload):
    """{package: record} of the packages r-universe built from source."""
    if not isinstance(payload, list):
        raise ReleasesError("r-universe package listing is not a list")
    records = {}
    for record in payload:
        if isinstance(record, dict) and isinstance(record.get("Package"), str) \
                and isinstance(record.get("Version"), str):
            records.setdefault(record["Package"], record)
    return records


def plan_target(package, target, record, bioc_version):
    """The release of one package for one branch; AssetError gives the reason to skip it."""
    if not _is_package_name(package):
        raise AssetError(f"invalid package name {package!r}")
    if bioc_version is None:
        raise Unavailable(f"not in Bioconductor {target['bioc']}")
    if record is None:
        raise Unavailable("not built by r-universe")
    version = record["Version"]
    if not VERSION_RE.match(version):
        raise AssetError(f"invalid version {version!r}")
    if version != bioc_version:
        raise AssetError(f"r-universe has {version}, Bioconductor {target['bioc']} has {bioc_version}")
    ref = record.get("RemoteRef")
    if target["branch"] == "release" and isinstance(ref, str) and ref.startswith("RELEASE_") \
            and ref != target["bioc_branch"]:
        raise AssetError(f"r-universe builds {ref}, not {target['bioc_branch']}")
    remote_sha = record.get("RemoteSha")
    universe = target["universe"]
    plan = Plan(
        package=package, branch=target["branch"], bioc=target["bioc"], r=target["r"], universe=universe,
        version=version, remote_sha=remote_sha if isinstance(remote_sha, str) and SHA_RE.match(remote_sha) else None,
        fallback_ref=target["bioc_branch"], source_sha256=_sha256_of(record.get("_sha256")),
    )
    chosen = {}
    for binary in record.get("_binaries") or []:
        if not isinstance(binary, dict) or binary.get("status") != "success" or binary.get("version") != version:
            continue
        r_full = binary.get("r")
        match = MINOR_RE.match(r_full) if isinstance(r_full, str) else None
        if not match or match.group(1) != target["r"]:
            continue
        try:
            asset = binary_asset(package, version, target["r"], universe, binary, record.get("_distro"))
        except AssetError as exc:
            warn(f"{package} ({target['branch']}): {exc}")
            continue
        if asset is None:
            continue
        rank = tuple(int(p) for p in r_full.split("."))
        if asset.name not in chosen or rank > chosen[asset.name][0]:
            chosen[asset.name] = (rank, asset)
    plan.assets = sorted((a for _, a in chosen.values()), key=lambda a: (OS_ORDER[a.os], a.rank, a.name))
    plan.assets.append(Asset(
        name=f"{package}_{version}.tar.gz", url=f"{universe}/src/contrib/{package}_{version}.tar.gz",
        os="source", label="Source", content_type="application/gzip", binary=False, sha256=plan.source_sha256,
    ))
    return plan


def binary_asset(package, version, r, universe, binary, fallback_distro=None):
    """Asset of one r-universe binary; None for platforms that are not published."""
    os_name = binary.get("os")
    arch = binary.get("arch")
    if arch == "arm64":
        arch = "aarch64"
    if os_name not in ("win", "mac", "linux"):
        return None
    if arch not in (None, "x86_64", "aarch64"):
        raise AssetError(f"unknown {os_name} architecture {arch!r}")
    short = {"x86_64": "x86_64", "aarch64": "arm64"}.get(arch)
    if os_name == "win":
        platform = "windows" if arch is None else f"windows-{short}"
        label = "Windows" if arch is None else f"Windows {short}"
        path = f"bin/windows/arm64/contrib/{r}" if arch == "aarch64" else f"bin/windows/contrib/{r}"
        family, extension, content_type = "windows", "zip", "application/zip"
    elif os_name == "mac":
        platform = "macos" if arch is None else f"macos-{short}"
        label = "macOS" if arch is None else f"macOS {short}"
        path = f"bin/macosx/big-sur-{short or 'arm64'}/contrib/{r}"
        family, extension, content_type = "macos", "tgz", "application/gzip"
    else:
        distro = binary.get("distro") or fallback_distro
        ubuntu = UBUNTU.get(distro)
        if ubuntu is None:
            raise AssetError(f"unknown Linux distribution {distro!r}")
        platform = f"linux-ubuntu-{ubuntu}" + ("" if arch is None else f"-{arch}")
        label = f"Ubuntu {ubuntu}" + ("" if arch is None else f" {arch}")
        # Pure R binaries are identical for both architectures.
        path = f"bin/linux/{distro}-{arch or 'x86_64'}/{r}/src/contrib"
        family, extension, content_type = "linux", "tar.gz", "application/gzip"
    blob = BLOB_RE.match(binary.get("fileid") or "")
    return Asset(
        name=f"{package}_{version}_R{r}_{platform}.{extension}",
        url=f"{universe}/{path}/{package}_{version}.{extension}",
        os=family, label=label, content_type=content_type, binary=True,
        sha256=blob.group(1) if blob else None,
        rank=ARCH_ORDER[family].index(arch) if arch else len(ARCH_ORDER[family]),
    )


class Publisher:
    def __init__(self, owner, github, http, pacer, summary, dry_run=False):
        self.owner = owner
        self.github = github
        self.http = http
        self.pacer = pacer
        self.summary = summary
        self.dry_run = dry_run

    def package(self, name, plans):
        if self.pacer.stopped:
            for plan in plans:
                self._defer(plan, self.pacer.stopped)
            return
        try:
            releases = self.github.releases(name)
        except RateLimited as exc:
            self.pacer.stop(_rate_reason(exc))
            for plan in plans:
                self._defer(plan, self.pacer.stopped)
            return
        except ReleasesError as exc:
            for plan in plans:
                self._fail(plan, f"cannot list releases: {exc}")
            return
        for plan in plans:
            if self.pacer.stopped:
                self._defer(plan, self.pacer.stopped)
                continue
            try:
                self.publish(plan, releases)
            except WritesStopped as exc:
                self._defer(plan, str(exc))
            except RateLimited as exc:
                self.pacer.stop(_rate_reason(exc))
                self._defer(plan, self.pacer.stopped)
            except (ReleasesError, OSError, ValueError, KeyError, TypeError) as exc:
                self._fail(plan, str(exc) or type(exc).__name__)

    def publish(self, plan, releases):
        devel = plan.branch == "devel"
        existing = next((r for r in releases if r.get("tag_name") == plan.tag), None)
        if existing is not None:
            if existing.get("draft"):
                return self._skip(plan, f"a draft release uses tag {plan.tag}")
            if bool(existing.get("prerelease")) != devel:
                kind = "pre-release" if existing.get("prerelease") else "release"
                return self._skip(plan, f"tag {plan.tag} belongs to a {kind}, expected the {plan.branch} release")
        assets = (existing or {}).get("assets") or []
        uploaded = {a.get("name") for a in assets if a.get("state") == "uploaded"}
        missing = [a for a in plan.assets if a.name not in uploaded]
        if not missing:
            self.summary["complete"] += 1
            if devel:
                self._cleanup(plan, releases, existing)
            return None
        stale = {a.get("name"): a for a in assets if a.get("state") != "uploaded"}
        needed = (0 if existing else 1) + len(missing) + sum(1 for a in missing if a.name in stale)
        if not self.pacer.can(1) or (existing is None and not self.pacer.can(needed) and self.pacer.writes):
            self.pacer.stop("write limit reached")
            raise WritesStopped(self.pacer.stopped)

        with tempfile.TemporaryDirectory(prefix="releases-") as workdir:
            files = {}
            for asset in sorted(missing, key=lambda a: a.binary):
                try:
                    files[asset.name] = self._download(plan, asset, Path(workdir))
                except AssetError as exc:
                    self._fail(plan, f"{asset.name}: {exc}", asset=asset.name)
                    if existing is None and not asset.binary:
                        return None
            if not files:
                return None
            present = uploaded | set(files)
            release = existing
            if release is None:
                release = self._create(plan, present)
            for asset in missing:
                if asset.name not in files:
                    continue
                if asset.name in stale:
                    self.github.delete_asset(plan.package, stale[asset.name])
                self._upload(plan, release, asset, files[asset.name])
                uploaded.add(asset.name)
        if existing is not None or uploaded != present:
            self._update_body(plan, release, uploaded)
        if devel and all(a.name in uploaded for a in plan.assets):
            self._cleanup(plan, releases, release)
        return None

    def _download(self, plan, asset, workdir):
        """Path of the verified file; None in a dry run."""
        if self.dry_run:
            return None
        path = workdir / asset.name
        size, digest = self.http.download(asset.url, path, MAX_ASSET)
        if size == 0:
            raise AssetError(f"{asset.url} is empty")
        if asset.sha256 and digest != asset.sha256:
            raise AssetError(f"{asset.url} has sha256 {digest}, expected {asset.sha256}")
        if asset.binary and plan.source_sha256 and digest == plan.source_sha256:
            raise AssetError(f"{asset.url} served the source tarball")
        built = built_r_version(path, plan.package, zipped=asset.name.endswith(".zip"))
        if asset.binary and built is None:
            raise AssetError(f"{asset.url} is not a binary package")
        if asset.binary and not built.startswith(f"{plan.r}."):
            raise AssetError(f"{asset.url} was built for R {built}, expected R {plan.r}")
        if not asset.binary and built is not None:
            raise AssetError(f"{asset.url} is a binary package, expected the source tarball")
        return path

    def _create(self, plan, names):
        target = plan.fallback_ref
        if plan.remote_sha and self.github.has_commit(plan.package, plan.remote_sha):
            target = plan.remote_sha
        payload = {
            "tag_name": plan.tag,
            "target_commitish": target,
            "name": plan.title,
            "body": render_body(plan, self.owner, names, linked=target == plan.remote_sha),
            "draft": False,
            "prerelease": plan.branch == "devel",
            "make_latest": "true" if plan.branch == "release" else "false",
        }
        release = self.github.create_release(plan.package, payload)
        self.summary["published"].append({
            "package": plan.package, "branch": plan.branch, "tag": plan.tag, "target": target,
            "url": (release or {}).get("html_url"),
        })
        log(f"{plan.package}: created {plan.tag} ({plan.branch})")
        return release or {"id": None, "tag_name": plan.tag, "target_commitish": target, "body": payload["body"],
                           "prerelease": payload["prerelease"], "assets": []}

    def _upload(self, plan, release, asset, path):
        self.github.upload_asset(plan.package, release, asset.name, path, asset.content_type)
        self.summary["assets_uploaded"].append({
            "package": plan.package, "branch": plan.branch, "tag": plan.tag, "asset": asset.name,
        })

    def _update_body(self, plan, release, names):
        linked = release.get("target_commitish") == plan.remote_sha and plan.remote_sha is not None
        body = render_body(plan, self.owner, names, linked=linked)
        if _normalize(release.get("body")) == _normalize(body):
            return
        if not self.pacer.can(1):
            return
        self.github.update_release(plan.package, release, {"body": body})

    def _cleanup(self, plan, releases, current):
        """Delete older devel pre-releases of this project once the current one is complete."""
        for release in releases:
            if release is current or not release.get("prerelease") or release.get("draft"):
                continue
            tag = release.get("tag_name") or ""
            if tag == plan.tag or not tag.startswith("v") or not VERSION_RE.match(tag[1:]):
                continue
            if MARKER not in (release.get("body") or "") or version_key(tag[1:]) >= version_key(plan.version):
                continue
            if not self.pacer.can(2):
                self._defer(plan, f"deleting {tag}: {self.pacer.stopped or 'write limit reached'}")
                return
            self.github.delete_release(plan.package, release)
            self.github.delete_tag(plan.package, tag)
            self.summary["deleted"].append({"package": plan.package, "tag": tag})
            log(f"{plan.package}: deleted {tag}")

    def _skip(self, plan, reason):
        self.summary["skipped"].append({"package": plan.package, "branch": plan.branch, "reason": reason})
        warn(f"{plan.package} ({plan.branch}): {reason}")

    def _defer(self, plan, reason):
        self.summary["deferred"].append({"package": plan.package, "branch": plan.branch, "reason": reason})

    def _fail(self, plan, error, asset=None):
        entry = {"package": plan.package, "branch": plan.branch, "error": error}
        if asset:
            entry["asset"] = asset
        self.summary["failed"].append(entry)
        warn(f"{plan.package} ({plan.branch}): {error}")


class Http:
    def __init__(self, urlopen=urllib.request.urlopen, sleep=time.sleep):
        self._urlopen = urlopen
        self._sleep = sleep

    def text(self, url):
        return self._ok(self.fetch("GET", url), url).body.decode("utf-8", "replace")

    def json(self, url):
        return self._ok(self.fetch("GET", url), url).json()

    def fetch(self, method, url, *, data=None, headers=None, authorization=None, retry=True):
        """Response of any status. Retries 5xx and network errors when `retry`; otherwise
        a network error gives status 0."""
        error = None
        for attempt in range(ATTEMPTS if retry else 1):
            if attempt:
                self._sleep(_backoff(attempt, error))
            request = urllib.request.Request(url, data=data, method=method, headers=dict(headers or {}))
            request.add_header("User-Agent", USER_AGENT)
            if authorization:
                request.add_unredirected_header("Authorization", authorization)
            try:
                with self._urlopen(request, timeout=TIMEOUT) as response:
                    body = response.read(MAX_BODY + 1)
                    if len(body) > MAX_BODY:
                        raise HttpError(f"response from {_display(url)} is larger than {MAX_BODY} bytes")
                    return Response(response.status, _headers(response.headers), body)
            except urllib.error.HTTPError as exc:
                result = Response(exc.code, _headers(exc.headers), _read_error(exc))
                if exc.code < 500 or not retry:
                    return result
                error = exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, HTTPException) as exc:
                if not retry:
                    return Response(0, {}, str(exc).encode())
                error = exc
        raise HttpError(f"{method} {_display(url)} failed after {ATTEMPTS} attempts: {error}")

    def download(self, url, path, max_bytes):
        """(size, sha256) of a streamed download to `path`."""
        error = None
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(_backoff(attempt, error))
            request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            try:
                digest = hashlib.sha256()
                size = 0
                with self._urlopen(request, timeout=TIMEOUT) as response, open(path, "wb") as fh:
                    while chunk := response.read(1024 * 1024):
                        size += len(chunk)
                        if size > max_bytes:
                            raise AssetError(f"{url} is larger than {max_bytes} bytes")
                        digest.update(chunk)
                        fh.write(chunk)
                return size, digest.hexdigest()
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code < 500 and exc.code != 429:
                    raise AssetError(f"GET {url} returned {exc.code}") from None
                error = exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, HTTPException) as exc:
                error = exc
        raise AssetError(f"GET {url} failed after {ATTEMPTS} attempts: {error}")

    @staticmethod
    def _ok(response, url):
        if response.status != 200:
            raise HttpError(f"GET {_display(url)} returned {response.status}")
        return response


class Pacer:
    """Write budget and spacing for GitHub's content creation limits."""

    def __init__(self, max_writes, time_budget, *, clock=time.monotonic, sleep=time.sleep, simulate=False):
        self.max_writes = max_writes
        self.writes = 0
        self.stopped = None
        self._clock = clock
        self._sleep = sleep
        self._simulate = simulate
        self._deadline = clock() + time_budget
        self._times = collections.deque(maxlen=max(n for _, n in WRITE_WINDOWS))

    def can(self, count):
        return self.stopped is None and self.writes + count <= self.max_writes

    def stop(self, reason):
        if self.stopped is None:
            self.stopped = reason
            warn(f"stopped writing: {reason}")

    def acquire(self):
        """Wait until the next write may start; WritesStopped when none may."""
        if self.stopped is None and self.writes >= self.max_writes:
            self.stop("write limit reached")
        if self.stopped is None and not self._simulate:
            now = self._clock()
            delay = 0.0
            if self._times:
                delay = self._times[-1] + WRITE_INTERVAL - now
            for span, limit in WRITE_WINDOWS:
                recent = [t for t in self._times if t > now - span]
                if len(recent) >= limit:
                    delay = max(delay, recent[-limit] + span - now)
            if now + max(delay, 0) > self._deadline:
                self.stop("time budget reached")
            elif delay > 0:
                self._sleep(delay)
        if self.stopped is not None:
            raise WritesStopped(self.stopped)

    def release(self):
        self.writes += 1
        self._times.append(self._clock())


class GitHub:
    def __init__(self, owner, token, http, pacer, *, dry_run=False, sleep=time.sleep, now=time.time):
        if not project_config.OWNER_RE.match(owner or ""):
            raise ReleasesError(f"invalid owner: {owner!r}")
        self.owner = owner
        self._token = token
        self._http = http
        self._pacer = pacer
        self._dry_run = dry_run
        self._sleep = sleep
        self._now = now

    def repositories(self):
        """{name: repository} of every repository of the owner."""
        found = {}
        for page in range(1, MAX_PAGES + 1):
            items = self._get_json(f"{API}/orgs/{self.owner}/repos?per_page=100&page={page}", HOURLY_WAIT)
            if not isinstance(items, list):
                raise HttpError("repository listing is not a list")
            for item in items:
                if isinstance(item, dict) and isinstance(item.get("name"), str):
                    found[item["name"]] = item
            if len(items) < 100:
                return found
        raise HttpError(f"more than {MAX_PAGES} pages of repositories")

    def releases(self, repo):
        found = []
        for page in range(1, 11):
            items = self._get_json(f"{self._repo_url(repo)}/releases?per_page=100&page={page}")
            if not isinstance(items, list):
                raise HttpError(f"release listing of {repo} is not a list")
            found.extend(item for item in items if isinstance(item, dict))
            if len(items) < 100:
                break
        return found

    def has_commit(self, repo, sha):
        response = self._get(f"{self._repo_url(repo)}/commits/{sha}")
        if response.status == 200:
            return True
        if response.status in (404, 409, 422):
            return False
        raise HttpError(f"commit lookup in {repo} returned {response.status}")

    def release_by_tag(self, repo, tag):
        response = self._get(f"{self._repo_url(repo)}/releases/tags/{urllib.parse.quote(tag, safe='')}")
        if response.status == 404:
            return None
        if response.status != 200:
            raise HttpError(f"release lookup of {repo} {tag} returned {response.status}")
        return response.json()

    def assets(self, repo, release_id):
        items = self._get_json(f"{self._repo_url(repo)}/releases/{int(release_id)}/assets?per_page=100")
        if not isinstance(items, list):
            raise HttpError(f"asset listing of {repo} is not a list")
        return [item for item in items if isinstance(item, dict)]

    def create_release(self, repo, payload):
        url = f"{self._repo_url(repo)}/releases"
        for attempt in range(UPLOAD_ATTEMPTS):
            response = self._write("POST", url, body=payload)
            if response is None:
                return None
            if response.status == 201:
                return response.json()
            # The release may exist when an earlier attempt failed after creating it.
            existing = None
            if response.status in (0, 422) or response.status >= 500:
                existing = self.release_by_tag(repo, payload["tag_name"])
            if existing is not None:
                return existing
            if 0 < response.status < 500:
                raise HttpError(f"creating {repo} {payload['tag_name']} returned {response.status}: "
                                f"{_message(response)}")
            self._sleep(_backoff(attempt + 1, None))
        raise HttpError(f"creating {repo} {payload['tag_name']} failed after {UPLOAD_ATTEMPTS} attempts")

    def update_release(self, repo, release, changes):
        self._write_idempotent("PATCH", f"{self._repo_url(repo)}/releases/{int(release.get('id') or 0)}",
                               body=changes, ok=(200,))

    def upload_asset(self, repo, release, name, path, content_type):
        release_id = release.get("id")
        if self._dry_run:
            self._check_write(f"{self._upload_base(repo)}/releases/{int(release_id or 0)}/assets")
            self._write_dry()
            return
        url = (f"{self._upload_base(repo)}/releases/{int(release_id)}/assets"
               f"?name={urllib.parse.quote(name, safe='')}")
        size = os.path.getsize(path)
        headers = {"Content-Type": content_type, "Content-Length": str(size)}
        for attempt in range(UPLOAD_ATTEMPTS):
            with open(path, "rb") as fh:
                response = self._write("POST", url, data=fh, headers=headers)
            if response.status == 201:
                return
            if response.status and response.status < 500 and response.status != 422:
                raise HttpError(f"uploading {name} to {repo} returned {response.status}: {_message(response)}")
            # A failed upload can leave a partial asset that blocks the name.
            current = next((a for a in self.assets(repo, release_id) if a.get("name") == name), None)
            if current is not None and current.get("state") == "uploaded" and current.get("size") == size:
                return
            if current is not None:
                self.delete_asset(repo, current)
            elif response.status == 422:
                raise HttpError(f"uploading {name} to {repo} returned 422: {_message(response)}")
            self._sleep(_backoff(attempt + 1, None))
        raise HttpError(f"uploading {name} to {repo} failed after {UPLOAD_ATTEMPTS} attempts")

    def delete_asset(self, repo, asset):
        self._write_idempotent("DELETE", f"{self._repo_url(repo)}/releases/assets/{int(asset['id'])}",
                               ok=(204, 404))

    def delete_release(self, repo, release):
        if not release.get("prerelease"):
            raise ReleasesError(f"refusing to delete {repo} {release.get('tag_name')}: not a pre-release")
        self._write_idempotent("DELETE", f"{self._repo_url(repo)}/releases/{int(release['id'])}", ok=(204, 404))

    def delete_tag(self, repo, tag):
        if not tag.startswith("v") or not VERSION_RE.match(tag[1:]):
            raise ReleasesError(f"refusing to delete tag {tag!r}")
        self._write_idempotent("DELETE", f"{self._repo_url(repo)}/git/refs/tags/{tag}", ok=(204, 404, 422))

    def _repo_url(self, repo):
        return f"{API}/repos/{self.owner}/{_repo_name(repo)}"

    def _upload_base(self, repo):
        return f"{UPLOADS}/repos/{self.owner}/{_repo_name(repo)}"

    def _headers(self, extra=None):
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        headers.update(extra or {})
        return headers

    def _authorization(self):
        return f"Bearer {self._token}" if self._token else None

    def _get(self, url, max_wait=SHORT_WAIT):
        if not url.startswith(f"{API}/"):
            raise ReleasesError(f"refusing to read {url}")
        for attempt in range(2):
            response = self._http.fetch("GET", url, headers=self._headers(), authorization=self._authorization())
            wait = rate_limit_wait(response, self._now)
            if wait is None:
                return response
            if attempt or wait > max_wait:
                raise RateLimited(f"GET {url} was rate limited", _timestamp(self._now() + wait))
            self._sleep(max(wait, 1))
        return response

    def _get_json(self, url, max_wait=SHORT_WAIT):
        response = self._get(url, max_wait)
        if response.status != 200:
            raise HttpError(f"GET {url} returned {response.status}: {_message(response)}")
        return response.json()

    def _check_write(self, url):
        check_write_url(self.owner, url)

    def _write_dry(self):
        self._pacer.acquire()
        self._pacer.release()

    def _write(self, method, url, *, body=None, data=None, headers=None):
        """Response of one write; None in a dry run. RateLimited stops the run's writes."""
        self._check_write(url)
        if self._dry_run:
            self._write_dry()
            return None
        if self._token is None:
            raise ReleasesError("writing needs MIRROR_TOKEN")
        self._pacer.acquire()
        extra = dict(headers or {})
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            extra["Content-Type"] = "application/json"
        try:
            response = self._http.fetch(method, url, data=data, headers=self._headers(extra),
                                        authorization=self._authorization(), retry=False)
        finally:
            self._pacer.release()
        wait = rate_limit_wait(response, self._now)
        if wait is not None:
            raise RateLimited(f"{method} {url} was rate limited", _timestamp(self._now() + wait))
        return response

    def _write_idempotent(self, method, url, *, body=None, ok=(200,)):
        if self._dry_run:
            self._check_write(url)
            self._write_dry()
            return
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(_backoff(attempt, None))
            response = self._write(method, url, body=body)
            if response.status in ok:
                return
            if response.status and response.status < 500:
                break
        raise HttpError(f"{method} {url} returned {response.status}: {_message(response)}")


def check_write_url(owner, url):
    """Raise unless `url` is under the owner's repositories on api.github.com or uploads.github.com."""
    segments = urllib.parse.unquote(urllib.parse.urlsplit(url).path).split("/")
    allowed = url.startswith((f"{API}/repos/{owner}/", f"{UPLOADS}/repos/{owner}/"))
    if not allowed or any(s in (".", "..") for s in segments) or len(segments) < 5 or not segments[3]:
        raise ReleasesError(f"refusing to write to {url}")


def rate_limit_wait(response, now=time.time):
    """Seconds to wait before retrying a rate limited response; None if it is not rate limited."""
    if response.status not in (403, 429):
        return None
    headers = response.headers
    retry_after = (headers.get("retry-after") or "").strip()
    if retry_after.isdigit():
        return int(retry_after)
    reset = (headers.get("x-ratelimit-reset") or "").strip()
    if headers.get("x-ratelimit-remaining") == "0" and reset.isdigit():
        return max(0, int(reset) - int(now()))
    if response.status == 429 or b"rate limit" in response.body.lower():
        return 60
    return None


def built_r_version(path, package, zipped):
    """R version in the Built field of the package's DESCRIPTION; None for a source package."""
    member = f"{package}/DESCRIPTION"
    try:
        if zipped:
            with zipfile.ZipFile(path) as archive:
                info = archive.getinfo(member)
                if info.file_size > MAX_DESCRIPTION:
                    raise AssetError(f"{member} is too large")
                text = archive.read(info).decode("utf-8", "replace")
        else:
            text = None
            with tarfile.open(path, "r:gz") as archive:
                for entry in archive:
                    if entry.isfile() and entry.name.removeprefix("./") == member:
                        handle = archive.extractfile(entry)
                        text = handle.read(MAX_DESCRIPTION).decode("utf-8", "replace")
                        break
            if text is None:
                raise AssetError(f"archive has no {member}")
    except (KeyError, zipfile.BadZipFile, tarfile.TarError, EOFError, OSError) as exc:
        raise AssetError(f"cannot read {member}: {exc}") from None
    match = re.search(r"^Built:\s*R\s+([0-9][0-9.]*)", text, re.M)
    return match.group(1) if match else None


def render_body(plan, owner, names, linked=False):
    base = f"https://github.com/{owner}/{plan.package}/releases/download/{plan.tag}"
    assets = [a for a in plan.assets if a.name in names]
    lines = [
        f"{plan.package} {plan.version} for Bioconductor {plan.bioc} and R {plan.r}.",
        "",
        "| Platform | R | File |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {a.label} | {plan.r} | [{a.name}]({base}/{a.name}) |" for a in assets]
    examples = []
    for family in ("windows", "macos", "linux"):
        asset = next((a for a in assets if a.os == family), None)
        if asset is not None:
            examples += [f"# {asset.label}", f'install.packages("{base}/{asset.name}", repos = NULL)']
    if examples:
        lines += ["", "Install a binary in R " + plan.r + ":", "", "```r", *examples, "```", "",
                  "`repos = NULL` installs this package only; install its dependencies first, "
                  "for example with `BiocManager::install()`."]
    commit = plan.remote_sha or "unknown"
    if plan.remote_sha and linked:
        commit = f"[`{plan.remote_sha[:12]}`](https://github.com/{owner}/{plan.package}/commit/{plan.remote_sha})"
    elif plan.remote_sha:
        commit = f"`{plan.remote_sha[:12]}`"
    lines += ["", f"Source: [{plan.universe}/{plan.package}]({plan.universe}/{plan.package}), commit {commit}.",
              "", MARKER]
    return "\n".join(lines) + "\n"


def new_summary(owner, options, targets):
    return {
        "owner": owner,
        "dry_run": options.dry_run,
        "targets": {b: {k: t[k] for k in ("bioc", "r", "universe", "error")} for b, t in targets.items()},
        "max_writes": options.max_writes,
        "writes": 0,
        "stopped": None,
        "published": [],
        "assets_uploaded": [],
        "complete": 0,
        "deleted": [],
        "skipped": [],
        "deferred": [],
        "failed": [],
    }


def markdown(summary, limit=100):
    lines = ["## GitHub Releases" + (" (dry run)" if summary["dry_run"] else ""), ""]
    for branch, target in summary["targets"].items():
        state = f": {target['error']}" if target["error"] else ""
        lines.append(f"- {branch}: Bioconductor {target['bioc']}, R {target['r']}, {target['universe']}{state}")
    lines += [
        "",
        "| Result | Count |",
        "| --- | --- |",
        f"| Releases created | {len(summary['published'])} |",
        f"| Assets uploaded | {len(summary['assets_uploaded'])} |",
        f"| Releases already complete | {summary['complete']} |",
        f"| Older devel releases deleted | {len(summary['deleted'])} |",
        f"| Skipped | {len(summary['skipped'])} |",
        f"| Deferred | {len(summary['deferred'])} |",
        f"| Failed | {len(summary['failed'])} |",
        f"| Writes | {summary['writes']} of {summary['max_writes']} |",
        "",
    ]
    if summary["stopped"]:
        lines += [f"Writing stopped: {_cell(summary['stopped'])}.", ""]
    for title, key, column in (("Failed", "failed", "error"), ("Skipped", "skipped", "reason"),
                               ("Deferred", "deferred", "reason")):
        entries = summary[key]
        if not entries:
            continue
        lines += [f"### {title}", "", "| Package | Branch | Detail |", "| --- | --- | --- |"]
        lines += [f"| {_cell(e['package'])} | {e['branch'] or ''} | {_cell(e[column])} |" for e in entries[:limit]]
        if len(entries) > limit:
            lines.append(f"| ... | | {len(entries) - limit} more |")
        lines.append("")
    return "\n".join(lines) + "\n"


def write_json(path, payload):
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
        fh.write("\n")
    os.replace(tmp, path)


def version_key(version):
    return tuple(int(p) for p in re.split(r"[.-]", version))


def log(message):
    print(message, file=sys.stderr)


def warn(message):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(prefix + message.replace("\n", " "), file=sys.stderr)


def _repo_name(repo):
    if not _is_package_name(repo):
        raise ReleasesError(f"invalid repository name: {repo!r}")
    return repo


def _is_package_name(name):
    return isinstance(name, str) and 2 <= len(name) <= 64 and bool(spec.NAME_RE.fullmatch(name))


def _sha256_of(value):
    return value if isinstance(value, str) and SHA256_RE.match(value) else None


def _rate_reason(exc):
    return f"rate limited until {exc.resume_at}"


def _timestamp(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _normalize(text):
    return (text or "").replace("\r\n", "\n").strip()


def _message(response):
    try:
        payload = json.loads(response.body)
    except ValueError:
        payload = None
    if isinstance(payload, dict) and payload.get("message"):
        return str(payload["message"])[:200]
    return response.body[:200].decode("utf-8", "replace")


def _headers(message):
    if message is None:
        return {}
    return {key.lower(): value for key, value in message.items()}


def _read_error(exc):
    try:
        return exc.read(MAX_ERROR_BODY) or b""
    except (OSError, ValueError, AttributeError):
        return b""
    finally:
        exc.close()


def _display(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def _backoff(attempt, error):
    retry_after = getattr(error, "headers", None) and error.headers.get("Retry-After")
    if retry_after and str(retry_after).isdigit():
        return min(int(retry_after), 60)
    return min(2 ** attempt, 30)


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")[:300]


def _subset(allowed):
    def parse(text):
        values = [v.strip() for v in text.split(",") if v.strip()]
        if not values or any(v not in allowed for v in values) or len(set(values)) != len(values):
            raise argparse.ArgumentTypeError(f"expected distinct values from {', '.join(allowed)}")
        return values
    return parse


def _bounded(low, high):
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("must be an integer") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be between {low} and {high}")
        return value
    return parse


if __name__ == "__main__":
    sys.exit(main())
