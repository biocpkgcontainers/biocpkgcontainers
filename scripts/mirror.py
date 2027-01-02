#!/usr/bin/env python3
"""Create and update the repositories that copy the git branches of Bioconductor packages."""

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bpc import bioc, spec  # noqa: E402
from bpc import config as project_config  # noqa: E402

API = "https://api.github.com"
TOKEN_ENV = "MIRROR_TOKEN"
PACKAGES_URL = "https://bioconductor.org/packages/{version}/bioc/src/contrib/PACKAGES"
UPSTREAMS = ("https://github.com/bioc/{name}", "https://git.bioconductor.org/packages/{name}")
DESCRIPTION = ("Mirror of bioc/{name} with its biocpkgcontainers images and conda package. "
               "Independent project, not maintained by Bioconductor.")
HOMEPAGE = "https://biocpkgcontainers.org"
RESERVED = (".github", "biocpkgconda")
DEFAULT_BRANCH = "devel"
SYNCED_RE = re.compile(r"^(devel|RELEASE_[0-9]+_[0-9]+)\Z")
# The bioc mirrors carry a branch named HEAD, which git confuses with the symbolic HEAD.
EXCLUDED_BRANCHES = frozenset({"HEAD"})
SHA_RE = re.compile(r"^[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+\Z")
LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})(?:\[bot\])?\Z")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')
TIMEOUT = 30
ATTEMPTS = 5
MAX_BODY = 16 * 1024 * 1024
MAX_PAGES = 1000
MAX_PACKAGES = 10000
# GitHub caps content creation at 80 requests per minute and 500 per hour.
WRITE_INTERVAL = 1.0
MAX_WAIT = 900
# Reads wait for the hourly API limit, which other workflows with the same account use too.
MAX_READ_WAIT = 3660
LS_REMOTE_TIMEOUT = 120
TRANSFER_TIMEOUT = 1800
REDACT_DIR = project_config.ROOT / "config" / "redact"
SKIP_FILE = project_config.ROOT / "config" / "mirror-skip.txt"
MAX_ROWS = 100


class MirrorError(RuntimeError):
    pass


class RequestError(MirrorError):
    pass


class GitError(RuntimeError):
    pass


@dataclass
class Response:
    status: int
    headers: dict = field(default_factory=dict)
    body: bytes = b""

    def json(self):
        try:
            return json.loads(self.body)
        except ValueError as exc:
            raise RequestError(f"invalid JSON from GitHub: {exc}") from None

    def message(self):
        try:
            data = json.loads(self.body)
        except ValueError:
            return ""
        return str(data.get("message") or "") if isinstance(data, dict) else ""


@dataclass
class Package:
    name: str
    repo: str
    exists: bool = False
    description: str = None
    default_branch: str = None
    heads: dict = None
    upstream: str = None
    upstream_heads: dict = None
    error: str = None
    new: bool = False
    branches: list = field(default_factory=list)
    remove: list = field(default_factory=list)
    refused: dict = field(default_factory=dict)
    pushed: list = None


def main(argv=None, *, urlopen=urllib.request.urlopen, runner=None, sleep=time.sleep, clock=time.time):
    options = parse_args(argv)
    token = (os.environ.get(TOKEN_ENV) or "").strip() or None
    try:
        config = project_config.load(options.config)
        owner = check_owner(config, options.owner)
        if token is None and not options.dry_run:
            raise MirrorError(f"{TOKEN_ENV} is not set")
        github = GitHub(owner, token, urlopen=urlopen, sleep=sleep, clock=clock)
        packages = package_names(github, bioc.versions(), options.packages)
        repos = github.list_repos()
        login = None if options.dry_run else github.login()
        redact, rules = load_redactions(options.redact)
        excluded = read_package_list(options.skip)
        mirror = Mirror(config, github, token=token, login=login, runner=runner or run_command,
                        workers=options.workers, max_create=options.max_create,
                        dry_run=options.dry_run, redact=redact, redact_rules=rules, excluded=excluded)
        mirror.run(packages, repos)
        summary = mirror.summary(len(packages))
        if options.out:
            _write_json(options.out, summary)
    except (MirrorError, project_config.ConfigError, bioc.BiocError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(render(summary), end="")
    if mirror.fatal:
        print(f"error: {mirror.fatal}", file=sys.stderr)
        return 1
    return 0


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--packages", type=parse_packages, default=None,
                        help="JSON list of package names to restrict the run to; [] for every package")
    parser.add_argument("--max-create", type=_bounded(0, MAX_PACKAGES), default=400,
                        help="maximum number of repositories to create")
    parser.add_argument("--workers", type=_bounded(1, 64), default=16,
                        help="concurrent git operations")
    parser.add_argument("--dry-run", action="store_true",
                        help="report what would be created and pushed without writing")
    parser.add_argument("--out", type=Path, help="JSON summary file")
    parser.add_argument("--owner", help="organization (must equal github.owner in the configuration)")
    parser.add_argument("--config", type=Path, default=project_config.DEFAULT_PATH)
    parser.add_argument("--redact", type=Path, default=REDACT_DIR,
                        help="directory holding packages.txt, the packages whose history is copied "
                             "with the replacements of rules.txt (git filter-repo --replace-text)")
    parser.add_argument("--skip", type=Path, default=SKIP_FILE,
                        help="packages that get no copy, one per line")
    return parser.parse_args(argv)


def read_package_list(path):
    """Lowercase package names listed one per line in a file."""
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        raise MirrorError(f"cannot read {path}: {exc}") from None
    names = {line.strip() for line in lines if line.strip()}
    invalid = sorted(n for n in names if not _is_package_name(n))
    if invalid:
        raise MirrorError(f"invalid package names in {path}: {', '.join(invalid)}")
    return {n.lower() for n in names}


def load_redactions(directory):
    """(lowercase package names, rules file) of the packages copied with replaced text."""
    names = read_package_list(Path(directory) / "packages.txt")
    rules = Path(directory) / "rules.txt"
    try:
        has_rules = any(line.strip() for line in rules.read_text(encoding="utf-8").splitlines())
    except OSError as exc:
        raise MirrorError(f"cannot read {rules}: {exc}") from None
    if names and not has_rules:
        raise MirrorError(f"{rules} has no rules")
    return names, rules.resolve()


def parse_packages(text):
    """A JSON list of package names; None for an empty list."""
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        raise argparse.ArgumentTypeError("must be a JSON list of package names") from None
    if not isinstance(value, list) or len(value) > MAX_PACKAGES:
        raise argparse.ArgumentTypeError(f"must be a JSON list of at most {MAX_PACKAGES} names")
    for item in value:
        if not _is_package_name(item):
            raise argparse.ArgumentTypeError(f"not a package name: {item!r}")
    return tuple(value) or None


def check_owner(config, override):
    configured = project_config.owner(config)
    if override is not None and project_config.owner(config, override) != configured:
        raise MirrorError(f"--owner {override} differs from github.owner {configured} "
                          "in the configuration")
    return configured


def check_write_url(url, owner):
    """Raises unless the URL is a resource of the owner on api.github.com or github.com."""
    parts = urllib.parse.urlsplit(url)
    segments = parts.path.split("/")[1:]
    prefixes = {"api.github.com": (("orgs", owner), ("repos", owner)), "github.com": ((owner,),)}
    allowed = (parts.scheme == "https" and not parts.query and not parts.fragment
               and all(SEGMENT_RE.fullmatch(s) and s not in (".", "..") for s in segments)
               and any(tuple(segments[:len(p)]) == p and len(segments) > len(p)
                       for p in prefixes.get(parts.netloc, ())))
    if not allowed:
        raise MirrorError(f"refusing to write outside {owner}: {url}")


def package_names(github, versions, restrict=None):
    """Software packages of the release and devel branches, sorted case-insensitively."""
    names = {}
    for branch in ("release", "devel"):
        url = PACKAGES_URL.format(version=versions[branch]["version"])
        found = 0
        for line in github.text(url).splitlines():
            if line.startswith("Package:"):
                name = line.split(":", 1)[1].strip()
                if _is_package_name(name):
                    names.setdefault(name.lower(), name)
                    found += 1
        if not found:
            raise MirrorError(f"{url} lists no packages")
    if restrict is not None:
        unknown = [n for n in restrict if n.lower() not in names]
        for name in unknown:
            warn(f"{name} is not a Bioconductor software package")
        wanted = {n.lower() for n in restrict}
        names = {key: name for key, name in names.items() if key in wanted}
    return sorted(names.values(), key=str.lower)


class GitHub:
    """REST client for one owner; writes are paced and limited to the owner's resources."""

    def __init__(self, owner, token=None, *, urlopen=urllib.request.urlopen, sleep=time.sleep,
                 clock=time.time):
        self.owner = owner
        self._token = token or None
        self._urlopen = urlopen
        self._sleep = sleep
        self._clock = clock
        self._last_write = None

    def get(self, url):
        return self._request("GET", url)

    def write(self, method, url, body):
        check_write_url(url, self.owner)
        if self._token is None:
            raise MirrorError(f"{method} {url} needs a token")
        if self._last_write is not None:
            delay = self._last_write + WRITE_INTERVAL - self._clock()
            if delay > 0:
                self._sleep(delay)
        try:
            return self._request(method, url, body)
        finally:
            self._last_write = self._clock()

    def wait(self, response, limit=MAX_WAIT):
        """Sleeps as long as a rate-limited response asks, at most `limit`; whether that sufficed."""
        delay = limit_delay(response, self._clock())
        self._sleep(min(delay, limit))
        return delay <= limit

    def text(self, url):
        response = self._request("GET", url)
        if response.status != 200:
            raise MirrorError(f"GET {url} returned {response.status}")
        return response.body.decode("utf-8", errors="replace")

    def list_repos(self):
        url = f"{API}/orgs/{self.owner}/repos?per_page=100&type=all"
        repos = []
        for _ in range(MAX_PAGES):
            response = self.get(url)
            if response.status != 200:
                raise MirrorError(f"cannot list the repositories of {self.owner}: {describe(response)}")
            page = response.json()
            if not isinstance(page, list):
                raise MirrorError(f"unexpected repository listing of {self.owner}")
            repos.extend(r for r in page if isinstance(r, dict) and isinstance(r.get("name"), str))
            url = _next_link(response.headers.get("link"))
            if url is None:
                return repos
        raise MirrorError(f"too many repository pages for {self.owner}")

    def login(self):
        response = self.get(f"{API}/user")
        data = response.json() if response.status == 200 else None
        login = data.get("login") if isinstance(data, dict) else None
        if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
            raise MirrorError(f"cannot read the account of {TOKEN_ENV}: {describe(response)}")
        return login

    def _request(self, method, url, body=None):
        data = None if body is None else json.dumps(body).encode("utf-8")
        is_api = url.startswith(API + "/")
        error = None
        for attempt in range(1, ATTEMPTS + 1):
            request = urllib.request.Request(url, data=data, method=method)
            request.add_header("User-Agent", "biocpkgcontainers")
            if is_api:
                request.add_header("Accept", "application/vnd.github+json")
                request.add_header("X-GitHub-Api-Version", "2022-11-28")
                if self._token:
                    request.add_unredirected_header("Authorization", f"Bearer {self._token}")
            if data is not None:
                request.add_header("Content-Type", "application/json")
            try:
                with self._urlopen(request, timeout=TIMEOUT) as response:
                    payload = response.read(MAX_BODY + 1)
                    if len(payload) > MAX_BODY:
                        raise RequestError(f"response from {url} is larger than {MAX_BODY} bytes")
                    return Response(response.status, _headers(response.headers), payload)
            except urllib.error.HTTPError as exc:
                result = Response(exc.code, _headers(exc.headers), _read_error(exc))
                retry_limit = method == "GET" and rate_limited(result)
                if exc.code < 500 and not retry_limit:
                    return result
                if attempt == ATTEMPTS:
                    if retry_limit:
                        return result
                    error = f"status {exc.code}"
                    break
                if retry_limit:
                    if not self.wait(result, MAX_READ_WAIT):
                        return result
                else:
                    self._sleep(min(2 ** attempt, 30))
                error = f"status {exc.code}"
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                error = exc
                if attempt < ATTEMPTS:
                    self._sleep(min(2 ** attempt, 30))
        raise RequestError(f"{method} {url} failed after {ATTEMPTS} attempts: {error}")


class Mirror:
    def __init__(self, config, github, *, token=None, login=None, runner=None, workers=16,
                 max_create=400, dry_run=False, redact=(), redact_rules=None, excluded=()):
        self.github = github
        self.excluded = set(excluded)
        self.redacted = set(redact)
        self.redact_rules = redact_rules
        self.owner = github.owner
        names = config["github"]
        self.reserved = {n.lower() for n in (names["builder_repo"], names["combos_repo"], *RESERVED)}
        self.runner = runner or run_command
        self.workers = workers
        self.max_create = max_create
        self.dry_run = dry_run
        self.secrets = [token] if token else []
        self.auth = None
        if token and login:
            basic = base64.b64encode(f"{login}:{token}".encode("utf-8")).decode("ascii")
            self.secrets.append(basic)
            # Passed through the environment so that it never appears in a command line.
            self.auth = {"GIT_CONFIG_COUNT": "1",
                         "GIT_CONFIG_KEY_0": f"http.https://github.com/{self.owner}/.extraheader",
                         "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {basic}"}
        self.stopped = None
        self.fatal = None
        self.created = []
        self.synced = {}
        self.current = 0
        self.skipped = {}
        self.failed = {}
        self.refused = {}
        self.deferred = []

    def run(self, packages, repos):
        by_name = {r["name"].lower(): r for r in repos}
        existing, missing = [], []
        for name in packages:
            repo = by_name.get(name.lower())
            if name.lower() in self.reserved:
                self.skip(name, "reserved repository name", notify=True)
            elif name.lower() in self.excluded:
                self.skip(name, "listed as not copied")
            elif repo is None:
                missing.append(Package(name, name))
            elif repo.get("archived") or repo.get("disabled"):
                self.skip(name, f"{self.owner}/{repo['name']} is archived or disabled")
            else:
                existing.append(Package(name, repo["name"], exists=True,
                                        description=repo.get("description"),
                                        default_branch=repo.get("default_branch")))
        candidates = missing[:self.max_create]
        self.deferred.extend(p.name for p in missing[self.max_create:])

        to_create, to_resume, to_update, to_fix = [], [], [], []
        for pkg in self.map(self.inspect, existing + candidates):
            if pkg.error:
                self.fail(pkg, pkg.error)
            elif pkg.exists and "devel" in pkg.heads:
                pkg.branches = changed_branches(pkg.upstream_heads, pkg.heads)
                pkg.remove = sorted(EXCLUDED_BRANCHES & set(pkg.heads))
                if pkg.branches or pkg.remove:
                    to_update.append(pkg)
                else:
                    self.current += 1
                    if pkg.default_branch != DEFAULT_BRANCH:
                        to_fix.append(pkg)
            elif pkg.upstream_heads is None:
                self.skip(pkg.name, f"{self.owner}/{pkg.repo} exists and has no devel branch",
                          notify=True)
            elif "devel" not in pkg.upstream_heads:
                self.skip(pkg.name, f"{pkg.upstream} has no devel branch", notify=True)
            else:
                pkg.new = True
                (to_resume if pkg.exists else to_create).append(pkg)

        to_push = []
        for index, pkg in enumerate(to_create):
            if self.stopped:
                self.deferred.extend(p.name for p in to_create[index:])
                break
            if self.dry_run:
                self.created.append(pkg.name)
                log(f"would create {self.owner}/{pkg.repo}")
                to_push.append(pkg)
            elif self.create(pkg) and self.disable_actions(pkg):
                to_push.append(pkg)
        for pkg in to_resume:
            if self.dry_run or self.disable_actions(pkg):
                to_push.append(pkg)
        for pkg in to_update:
            if self.dry_run or self.actions_off(pkg):
                to_push.append(pkg)

        for pkg, error in zip(to_push, self.map(self.push, to_push)):
            if error:
                self.fail(pkg, f"push failed: {error}")
                continue
            if pkg.pushed is not None:
                branches = pkg.pushed
            else:
                branches = mirrored_branches(pkg.upstream_heads) if pkg.new else pkg.branches
            branches = [b for b in branches if b not in pkg.refused]
            if not branches and not pkg.refused and not pkg.remove and pkg.exists and not pkg.new:
                self.current += 1
                if pkg.default_branch != DEFAULT_BRANCH:
                    to_fix.append(pkg)
                continue
            if pkg.refused:
                self.refused[pkg.name] = pkg.refused
                warn(f"{pkg.name}: GitHub refused {', '.join(sorted(pkg.refused))}")
            if branches:
                self.synced[pkg.name] = branches
                log(f"{'would push' if self.dry_run else 'pushed'} {self.owner}/{pkg.repo}: "
                    + ", ".join(branches))
            if pkg.new or pkg.default_branch != DEFAULT_BRANCH:
                to_fix.append(pkg)
        for pkg in to_fix:
            self.set_default_branch(pkg)

    def inspect(self, pkg):
        """Reads the branch heads of the package's repository and of its upstream."""
        try:
            if pkg.exists:
                pkg.heads = self.ls_remote(self.repo_url(pkg.repo))
                if "devel" not in pkg.heads and (pkg.heads or pkg.description != description(pkg.name)):
                    return pkg
            pkg.upstream, pkg.upstream_heads = self.find_upstream(pkg.name)
        except GitError as exc:
            pkg.error = str(exc)
        return pkg

    def find_upstream(self, name):
        errors = []
        for template in UPSTREAMS:
            url = template.format(name=name)
            try:
                heads = self.ls_remote(url)
            except GitError as exc:
                errors.append(str(exc))
                continue
            if heads:
                return url, heads
            errors.append(f"{url} has no branches")
        raise GitError("no readable upstream: " + "; ".join(errors))

    def ls_remote(self, url):
        heads = {}
        for line in self.git("ls-remote", ["--heads", url], timeout=LS_REMOTE_TIMEOUT).splitlines():
            sha, _, ref = line.partition("\t")
            if SHA_RE.fullmatch(sha) and ref.startswith("refs/heads/"):
                heads[ref[len("refs/heads/"):]] = sha
        return heads

    def create(self, pkg):
        body = {"name": pkg.repo, "description": description(pkg.name), "homepage": HOMEPAGE,
                "visibility": "public", "has_issues": False, "has_wiki": False,
                "has_projects": False}
        try:
            response = self.github.write("POST", f"{API}/orgs/{self.owner}/repos", body)
        except RequestError as exc:
            self.fail(pkg, f"cannot create the repository: {exc}")
            return False
        if response.status == 201:
            self.created.append(pkg.name)
            log(f"created {self.owner}/{pkg.repo}")
            return True
        if rate_limited(response):
            self.github.wait(response)
            self.stopped = f"rate limited after {len(self.created)} new repositories"
            self.deferred.append(pkg.name)
            warn(f"creation stopped: {self.stopped}; the rest wait for a later run")
            return False
        if response.status in (401, 403, 404):
            self.fatal = self.stopped = f"cannot create repositories in {self.owner}: {describe(response)}"
        self.fail(pkg, f"cannot create the repository: {describe(response)}")
        return False

    def disable_actions(self, pkg):
        # Workflows in the copied branches must never run in the organization.
        url = f"{API}/repos/{self.owner}/{pkg.repo}/actions/permissions"
        try:
            response = self.write("PUT", url, {"enabled": False})
        except RequestError as exc:
            self.fail(pkg, f"cannot turn off Actions: {exc}")
            return False
        if response.status in (200, 204):
            return True
        self.fail(pkg, f"cannot turn off Actions: {describe(response)}")
        return False

    def actions_off(self, pkg):
        """Whether Actions are off in an existing repository, turning them off if needed."""
        url = f"{API}/repos/{self.owner}/{pkg.repo}/actions/permissions"
        try:
            response = self.github.get(url)
            data = response.json() if response.status == 200 else None
        except RequestError as exc:
            self.fail(pkg, f"cannot read the Actions settings: {exc}")
            return False
        if isinstance(data, dict) and data.get("enabled") is False:
            return True
        if isinstance(data, dict) and data.get("enabled") is True:
            return self.disable_actions(pkg)
        self.fail(pkg, f"cannot read the Actions settings: {describe(response)}")
        return False

    def set_default_branch(self, pkg):
        if self.dry_run:
            log(f"would set the default branch of {self.owner}/{pkg.repo} to {DEFAULT_BRANCH}")
            return
        try:
            response = self.write("PATCH", f"{API}/repos/{self.owner}/{pkg.repo}",
                                  {"default_branch": DEFAULT_BRANCH})
        except RequestError as exc:
            self.fail(pkg, f"cannot set the default branch: {exc}")
            return
        if response.status != 200:
            self.fail(pkg, f"cannot set the default branch: {describe(response)}")

    def write(self, method, url, body):
        response = self.github.write(method, url, body)
        if rate_limited(response):
            self.stopped = self.stopped or f"rate limited after {len(self.created)} new repositories"
            if self.github.wait(response):
                response = self.github.write(method, url, body)
        return response

    def push(self, pkg):
        """Copies the package's branches from upstream; returns an error message or None.

        Branches other than devel that GitHub refuses are left out and recorded in pkg.refused.
        The history of a package listed for redaction is rewritten before the push, and only
        the branches whose rewritten head differs from the copy are pushed.
        """
        if self.dry_run:
            return None
        branches = mirrored_branches(pkg.upstream_heads) if pkg.new else pkg.branches
        deletions = [f":refs/heads/{b}" for b in pkg.remove]
        url = self.repo_url(pkg.repo)
        try:
            check_write_url(url, self.owner)
            with tempfile.TemporaryDirectory(prefix="bpc-mirror-") as workdir:
                self.git("init", ["--bare", "--quiet", workdir], timeout=LS_REMOTE_TIMEOUT)
                if branches:
                    self.git("fetch", ["--no-tags", "--quiet", pkg.upstream, *map(_refspec, branches)],
                             cwd=workdir, timeout=TRANSFER_TIMEOUT)
                if branches and pkg.name.lower() in self.redacted:
                    branches = self.redact_history(workdir, pkg, branches)
                pkg.pushed = list(branches)
                refspecs = [_refspec(b) for b in branches]
                if not refspecs and not deletions:
                    return None
                try:
                    self._push(workdir, url, [*refspecs, *deletions], atomic=True)
                except GitError:
                    if len(branches) < 2:
                        raise
                    # One refused branch (a secret or a file over 100 MB in its history) fails the
                    # atomic push, so the branches are pushed one at a time, devel first.
                    for branch in sorted(branches, key=lambda b: b != DEFAULT_BRANCH):
                        try:
                            self._push(workdir, url, [_refspec(branch)])
                        except GitError as exc:
                            if branch == DEFAULT_BRANCH:
                                raise
                            pkg.refused[branch] = str(exc)
                    if deletions:
                        self._push(workdir, url, deletions)
        except (GitError, MirrorError, OSError) as exc:
            return str(exc)
        return None

    def redact_history(self, workdir, pkg, branches):
        """Rewrites the fetched branches with the redaction rules; returns those that differ
        from the package repository."""
        rules = str(self.redact_rules)
        self.git("filter-repo", ["--quiet", "--force", "--replace-text", rules, "--replace-message", rules],
                 cwd=workdir, timeout=TRANSFER_TIMEOUT)
        heads = {}
        listing = self.git("for-each-ref", ["--format=%(refname:strip=2) %(objectname)", "refs/heads"],
                           cwd=workdir, timeout=LS_REMOTE_TIMEOUT)
        for line in listing.splitlines():
            name, _, sha = line.partition(" ")
            heads[name] = sha
        return [b for b in branches if heads.get(b) != (pkg.heads or {}).get(b)]

    def _push(self, workdir, url, refspecs, atomic=False):
        options = ["--quiet", "--atomic"] if atomic else ["--quiet"]
        self.git("push", [*options, url, *refspecs], cwd=workdir, timeout=TRANSFER_TIMEOUT, auth=True)

    def git(self, command, args, *, cwd=None, timeout, auth=False):
        if auth and self.auth is None:
            raise GitError("no credentials for pushing")
        argv = ["git", "-c", "credential.helper="]
        if auth:
            argv += ["-c", "push.negotiate=true"]
        if cwd is not None:
            argv += ["-C", str(cwd)]
        argv += [command, *args]
        try:
            proc = self.runner(argv, git_env(self.auth if auth else None), timeout)
        except subprocess.TimeoutExpired:
            raise GitError(f"git {command} timed out after {timeout} s") from None
        except OSError as exc:
            raise GitError(f"git {command}: {exc}") from None
        if proc.returncode != 0:
            lines = [line.strip() for line in (proc.stderr or "").splitlines() if line.strip()]
            # The server's reasons for a rejected push come before git's closing error line.
            reasons = [line for line in lines if line.startswith(("remote:", "! ["))]
            chosen = (reasons[:6] + lines[-1:]) if reasons else lines[-1:]
            detail = self.redact(" | ".join(chosen))[:900] if chosen else f"exit status {proc.returncode}"
            raise GitError(f"git {command}: {detail}")
        return proc.stdout or ""

    def repo_url(self, repo):
        return f"https://github.com/{self.owner}/{repo}.git"

    def map(self, function, items):
        if not items:
            return []
        with ThreadPoolExecutor(max_workers=self.workers) as pool:
            return list(pool.map(function, items))

    def skip(self, name, reason, notify=False):
        self.skipped[name] = reason
        if notify:
            warn(f"skipping {name}: {reason}")

    def fail(self, pkg, error):
        error = self.redact(str(error))
        self.failed[pkg.name] = error
        warn(f"{pkg.name}: {error}")

    def redact(self, text):
        for secret in self.secrets:
            text = text.replace(secret, "***")
        return text

    def summary(self, packages):
        def ordered(mapping):
            return {key: mapping[key] for key in sorted(mapping, key=str.lower)}

        return {
            "owner": self.owner,
            "dry_run": self.dry_run,
            "packages": packages,
            "created": sorted(self.created, key=str.lower),
            "synced": ordered(self.synced),
            "current": self.current,
            "skipped": ordered(self.skipped),
            "failed": ordered(self.failed),
            "refused": ordered(self.refused),
            "deferred": sorted(self.deferred, key=str.lower),
            "stopped": self.stopped,
        }


def mirrored_branches(upstream):
    """Every upstream branch a new repository gets."""
    return sorted(b for b in upstream if b not in EXCLUDED_BRANCHES)


def changed_branches(upstream, mirrored):
    """devel and RELEASE_<x>_<y> branches whose upstream head is missing or different."""
    return sorted(b for b, sha in upstream.items() if SYNCED_RE.fullmatch(b) and mirrored.get(b) != sha)


def _refspec(branch):
    return f"+refs/heads/{branch}:refs/heads/{branch}"


def description(name):
    return DESCRIPTION.format(name=name)


def rate_limited(response):
    """Whether a response is a primary or secondary rate limit."""
    if response.status == 429:
        return True
    if response.status != 403:
        return False
    headers = response.headers
    if "retry-after" in headers or headers.get("x-ratelimit-remaining") == "0":
        return True
    return "rate limit" in response.message().lower()


def limit_delay(response, now):
    """Seconds to wait before the next request after a rate-limited response."""
    retry_after = response.headers.get("retry-after", "")
    if retry_after.isdigit():
        return int(retry_after)
    reset = response.headers.get("x-ratelimit-reset", "")
    if reset.isdigit():
        return max(int(reset) - int(now), 0) + 1
    return 60


def describe(response):
    return f"{response.status} {response.message()}".strip()


def git_env(extra=None):
    env = {key: value for key, value in os.environ.items()
           if not key.startswith("GIT_CONFIG")
           and key not in (TOKEN_ENV, "GITHUB_TOKEN", "GH_TOKEN", "GIT_ASKPASS", "SSH_ASKPASS")}
    env["GIT_TERMINAL_PROMPT"] = "0"
    env.update(extra or {})
    return env


def run_command(argv, env, timeout):
    return subprocess.run(argv, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, check=False)


def render(summary):
    title = "## Package repositories" + (" (dry run)" if summary["dry_run"] else "")
    branches = sum(len(b) for b in summary["synced"].values())
    lines = [title, "",
             "| packages | created | synced | branches | up to date | skipped | failed | deferred |",
             "| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
             f"| {summary['packages']} | {len(summary['created'])} | {len(summary['synced'])} | "
             f"{branches} | {summary['current']} | {len(summary['skipped'])} | "
             f"{len(summary['failed'])} | {len(summary['deferred'])} |"]
    notes = []
    if summary["dry_run"]:
        notes.append("Nothing was created or pushed; the counts are what the run would do.")
    if summary["stopped"]:
        notes.append(f"Creation stopped: {_cell(summary['stopped'])}.")
    if summary["deferred"]:
        notes.append(f"{len(summary['deferred'])} packages without a repository wait for a later run.")
    if notes:
        lines += ["", *notes]
    lines += _table("Failed", ("repository", "error"), summary["failed"].items())
    lines += _table("Branches refused by GitHub", ("repository", "branches", "first reason"),
                    ((n, ", ".join(sorted(r)), r[min(r)]) for n, r in summary["refused"].items()))
    lines += _table("Skipped", ("repository", "reason"), summary["skipped"].items())
    lines += _table("Created", ("repository",), ((n,) for n in summary["created"]))
    lines += _table("Synced", ("repository", "branches"),
                    ((n, ", ".join(b)) for n, b in summary["synced"].items()))
    return "\n".join(lines) + "\n"


def log(message):
    print(message, file=sys.stderr)


def warn(message):
    prefix = "::warning::" if os.environ.get("GITHUB_ACTIONS") == "true" else "warning: "
    print(prefix + message.replace("\n", " "), file=sys.stderr)


def _table(title, columns, rows):
    rows = list(rows)
    if not rows:
        return []
    lines = ["", f"### {title}", "", "| " + " | ".join(columns) + " |",
             "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(_cell(v) for v in row) + " |" for row in rows[:MAX_ROWS]]
    if len(rows) > MAX_ROWS:
        lines.append(f"\n{len(rows) - MAX_ROWS} more in the summary file.")
    return lines


def _next_link(link):
    match = _LINK_NEXT_RE.search(link or "")
    if not match:
        return None
    parts = urllib.parse.urlsplit(match.group(1))
    if parts.scheme != "https" or parts.netloc != "api.github.com":
        raise MirrorError(f"unexpected pagination link: {link!r}")
    return match.group(1)


def _headers(message):
    if message is None:
        return {}
    return {key.lower(): value for key, value in message.items()}


def _read_error(exc):
    try:
        return exc.read(MAX_BODY) or b""
    except (OSError, ValueError, AttributeError):
        return b""
    finally:
        exc.close()


def _is_package_name(name):
    return isinstance(name, str) and 2 <= len(name) <= 64 and bool(spec.NAME_RE.fullmatch(name))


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


def _cell(text):
    return str(text).replace("|", "\\|").replace("\n", " ")[:300]


def _write_json(path, payload):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, sort_keys=True)
        fh.write("\n")


if __name__ == "__main__":
    sys.exit(main())
