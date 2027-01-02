import base64
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import mirror  # noqa: E402
from bpc import bioc  # noqa: E402

API = "https://api.github.com"
OWNER = "acme"
TOKEN = "ghp_0123456789abcdefSECRET"
LOGIN = "octo-bot"
BASIC = base64.b64encode(f"{LOGIN}:{TOKEN}".encode()).decode()
VERSIONS = {"release": bioc.branch_info("release", "3.23"), "devel": bioc.branch_info("devel", "3.24")}
PACKAGES_URL = "https://bioconductor.org/packages/{}/bioc/src/contrib/PACKAGES"
RELEASE = ["DNAcopy", "CNAnorm", "Foo", "combos", "Archived", "h5vc", "limma"]
DEVEL = ["DNAcopy", "CNAnorm", "Foo", "combos", "h5vc", "limma", "NewPkg"]
CREATE_URL = f"{API}/orgs/{OWNER}/repos"


def sha(label):
    return hashlib.sha1(label.encode()).hexdigest()


def packages_file(names):
    return "".join(f"Package: {n}\nVersion: 1.0.0\nLicense: GPL-2\n\n" for n in names).encode()


def repo(name, **fields):
    return {"name": name, "archived": False, "description": mirror.description(name),
            "default_branch": "devel", **fields}


def message(headers):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return msg


def as_bytes(obj):
    return json.dumps(obj).encode()


class FakeResponse(io.BytesIO):
    def __init__(self, status, body=b"", headers=None):
        super().__init__(body)
        self.status = status
        self.headers = message(headers)


class FakeClock:
    def __init__(self):
        self.now = 1_800_000_000.0
        self.sleeps = []

    def time(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class FakeHTTP:
    """Routes requests by (method, url without query) to queued responses, with defaults for writes."""

    def __init__(self, clock, events):
        self.clock = clock
        self.events = events
        self.routes = {}
        self.requests = []
        self.times = []

    def add(self, method, url, status=200, body=b"", headers=None):
        if not isinstance(body, bytes):
            body = as_bytes(body)
        self.routes.setdefault((method, url), []).append((status, body, headers))

    def __call__(self, request, timeout=None):
        method, url = request.get_method(), request.full_url.split("?", 1)[0]
        self.requests.append(request)
        self.times.append(self.clock.now)
        self.events.append(("http", method, url))
        queue = self.routes.get((method, url))
        if queue:
            status, body, headers = queue.pop(0) if len(queue) > 1 else queue[0]
        elif method == "GET" and url.endswith("/actions/permissions"):
            status, body, headers = 200, as_bytes({"enabled": False}), None
        else:
            status, body, headers = {"POST": (201, b"{}", None), "PUT": (204, b"", None),
                                     "PATCH": (200, b"{}", None)}.get(method, (404, b"", None))
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "error", message(headers),
                                         io.BytesIO(body))
        return FakeResponse(status, body, headers)

    def writes(self):
        return [(r.get_method(), r.full_url, json.loads(r.data) if r.data else None)
                for r in self.requests if r.get_method() != "GET"]


def remote(argv):
    return next((a for a in subcommand(argv)[1] if a.startswith("https://")), None)


def subcommand(argv):
    args = argv[1:]
    while args and args[0] in ("-c", "-C"):
        args = args[2:]
    return args[0], args[1:]


class FakeGit:
    def __init__(self, heads, events):
        self.heads = heads
        self.events = events
        self.calls = []
        self.failures = {}
        self.refused = {}
        self.rewritten = {}

    def __call__(self, argv, env, timeout):
        self.calls.append((list(argv), dict(env)))
        command, rest = subcommand(argv)
        url = next((a for a in rest if a.startswith("https://")), None)
        self.events.append(("git", command, url))
        if (command, url) in self.failures:
            return types.SimpleNamespace(returncode=1, stdout="", stderr=self.failures[(command, url)])
        if command == "push":
            branches = [a.split(":")[0].removeprefix("+refs/heads/") for a in rest if a.startswith("+refs/")]
            refused = [b for b in branches if (url, b) in self.refused]
            if refused:
                return types.SimpleNamespace(returncode=1, stdout="", stderr=self.refused[(url, refused[0])])
        if command == "ls-remote":
            heads = self.heads.get(url)
            if heads is None:
                return types.SimpleNamespace(
                    returncode=128, stdout="",
                    stderr="fatal: could not read Username for 'https://github.com': "
                           "terminal prompts disabled\n")
            out = "".join(f"{s}\trefs/heads/{b}\n" for b, s in heads.items())
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
        if command == "for-each-ref":
            out = "".join(f"{b} {s}\n" for b, s in self.rewritten.items())
            return types.SimpleNamespace(returncode=0, stdout=out, stderr="")
        return types.SimpleNamespace(returncode=0, stdout="", stderr="")

    def commands(self, command):
        return [(argv, env) for argv, env in self.calls if subcommand(argv)[0] == command]


class MirrorTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        config = json.loads((REPO / "config" / "project.json").read_text())
        config["github"]["owner"] = OWNER
        self.config = self.tmp / "project.json"
        self.config.write_text(json.dumps(config))
        self.out = self.tmp / "mirror.json"
        self.skip_file = self.tmp / "skip.txt"
        self.skip_file.write_text("")
        self.redact_dir = self.tmp / "redact"
        self.redact_dir.mkdir()
        (self.redact_dir / "packages.txt").write_text("")
        (self.redact_dir / "rules.txt").write_text("regex:ghp_[A-Za-z0-9]{36}==>REDACTED\n")
        self.events = []
        self.clock = FakeClock()
        self.http = FakeHTTP(self.clock, self.events)
        self.repos = [repo("biocpkgcontainers"), repo("combos"), repo(".github"), repo("biocpkgconda"),
                      repo("DNAcopy"), repo("CNAnorm"), repo("Foo", description="Something else"),
                      repo("Archived", archived=True)]
        self.git = FakeGit({
            "https://github.com/bioc/DNAcopy": {"devel": sha("dna-devel"), "RELEASE_3_23": sha("dna-323"),
                                                "RELEASE_3_22": sha("dna-322"), "feature": sha("dna-f")},
            "https://github.com/bioc/CNAnorm": {"devel": sha("cna-devel"), "RELEASE_3_23": sha("cna-323")},
            "https://git.bioconductor.org/packages/h5vc": {"devel": sha("h5-devel"),
                                                           "RELEASE_3_23": sha("h5-323")},
            "https://github.com/bioc/limma": {"devel": sha("limma-devel"), "RELEASE_3_23": sha("limma-323"),
                                              "RELEASE_3_22": sha("limma-322"), "HEAD": sha("limma-devel")},
            "https://github.com/bioc/NewPkg": {"devel": sha("new-devel")},
            "https://github.com/bioc/Foo": {"devel": sha("foo-devel")},
            f"https://github.com/{OWNER}/DNAcopy.git": {"devel": sha("dna-devel"), "RELEASE_3_23": sha("old"),
                                                        "other": sha("other")},
            f"https://github.com/{OWNER}/CNAnorm.git": {"devel": sha("cna-devel"),
                                                        "RELEASE_3_23": sha("cna-323")},
            f"https://github.com/{OWNER}/Foo.git": {"main": sha("foo-main")},
        }, self.events)

    def serve(self, repos=None):
        self.http.add("GET", PACKAGES_URL.format("3.23"), body=packages_file(RELEASE))
        self.http.add("GET", PACKAGES_URL.format("3.24"), body=packages_file(DEVEL))
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", body=self.repos if repos is None else repos)
        self.http.add("GET", f"{API}/user", body={"login": LOGIN})

    def run_mirror(self, *args, token=TOKEN, actions="", serve=True):
        if serve:
            self.serve()
        env = {"GITHUB_ACTIONS": actions, "MIRROR_TOKEN": token or ""}
        argv = ["--config", str(self.config), "--out", str(self.out), "--redact", str(self.redact_dir),
                "--skip", str(self.skip_file), *args]
        stdout, stderr = io.StringIO(), io.StringIO()
        with mock.patch.object(mirror.bioc, "versions", return_value=VERSIONS), \
                mock.patch.dict(os.environ, env), \
                contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = mirror.main(argv, urlopen=self.http, runner=self.git, sleep=self.clock.sleep,
                               clock=self.clock.time)
        self.stdout, self.stderr = stdout.getvalue(), stderr.getvalue()
        return code

    def summary(self):
        return json.loads(self.out.read_text())

    def writes_to(self, name):
        return [w for w in self.http.writes() if f"/{OWNER}/{name}" in w[1] or
                (w[0] == "POST" and w[2]["name"] == name)]


class GuardTest(MirrorTestCase):
    def test_owner_must_match_the_configuration(self):
        self.assertEqual(self.run_mirror("--owner", "someone-else"), 1)
        self.assertIn("differs from github.owner", self.stderr)
        self.assertEqual(self.http.requests, [])
        self.assertEqual(self.git.calls, [])
        self.assertFalse(self.out.exists())

    def test_owner_is_case_insensitive(self):
        self.assertEqual(self.run_mirror("--owner", "ACME"), 0)

    def test_write_urls(self):
        for url in [f"{API}/orgs/{OWNER}/repos", f"{API}/repos/{OWNER}/DNAcopy",
                    f"{API}/repos/{OWNER}/DNAcopy/actions/permissions",
                    f"https://github.com/{OWNER}/DNAcopy.git"]:
            mirror.check_write_url(url, OWNER)
        for url in [f"{API}/orgs/other/repos", f"{API}/orgs/acmex/repos", f"{API}/repos/other/x",
                    f"{API}/user", f"{API}/orgs/{OWNER}/", f"{API}/repos/{OWNER}/x?y=1",
                    f"http://api.github.com/orgs/{OWNER}/repos", f"https://api.github.com:443/orgs/{OWNER}/repos",
                    "https://github.com/bioc/DNAcopy", f"https://x@github.com/{OWNER}/DNAcopy.git",
                    f"https://github.com/{OWNER}/../bioc/x", f"https://github.com/{OWNER}",
                    f"https://github.com/{OWNER}/%2e%2e/x", f"https://github.com.example.org/{OWNER}/x",
                    "https://git.bioconductor.org/packages/DNAcopy"]:
            with self.assertRaises(mirror.MirrorError, msg=url):
                mirror.check_write_url(url, OWNER)

    def test_client_refuses_foreign_writes_before_sending(self):
        client = mirror.GitHub(OWNER, TOKEN, urlopen=self.http, sleep=self.clock.sleep)
        with self.assertRaises(mirror.MirrorError):
            client.write("POST", f"{API}/orgs/bioc/repos", {"name": "x"})
        with self.assertRaises(mirror.MirrorError):
            client.write("PATCH", f"{API}/repos/bioc/DNAcopy", {"default_branch": "devel"})
        self.assertEqual(self.http.requests, [])

    def test_missing_token(self):
        self.assertEqual(self.run_mirror(token=None), 1)
        self.assertIn("MIRROR_TOKEN is not set", self.stderr)
        self.assertEqual(self.http.writes(), [])


class SkipTest(MirrorTestCase):
    def test_reserved_and_non_mirror_repositories(self):
        self.assertEqual(self.run_mirror(), 0)
        skipped = self.summary()["skipped"]
        self.assertEqual(set(skipped), {"combos", "Foo", "Archived"})
        self.assertIn("reserved", skipped["combos"])
        self.assertIn("no devel branch", skipped["Foo"])
        self.assertIn("warning: skipping combos", self.stderr)
        self.assertIn("warning: skipping Foo", self.stderr)
        for name in ("combos", "Foo", "Archived"):
            self.assertEqual(self.writes_to(name), [])
        pushed = [remote(argv) for argv, _ in self.git.commands("push")]
        self.assertNotIn(f"https://github.com/{OWNER}/Foo.git", pushed)
        self.assertNotIn(f"https://github.com/{OWNER}/combos.git", pushed)

    def test_empty_repository_is_resumed_only_with_the_mirror_description(self):
        self.repos += [repo("limma", default_branch="main"), repo("NewPkg", description="Mine")]
        self.git.heads[f"https://github.com/{OWNER}/limma.git"] = {}
        self.git.heads[f"https://github.com/{OWNER}/NewPkg.git"] = {}
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertNotIn("limma", result["created"])
        self.assertEqual(result["synced"]["limma"], ["RELEASE_3_22", "RELEASE_3_23", "devel"])
        self.assertEqual([w[0] for w in self.writes_to("limma")], ["PUT", "PATCH"])
        self.assertIn("NewPkg", result["skipped"])
        self.assertEqual(self.writes_to("NewPkg"), [])

    def test_listed_packages_get_no_copy(self):
        self.skip_file.write_text("limma\nCNAnorm\n")
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertEqual(result["skipped"]["limma"], "listed as not copied")
        self.assertEqual(result["skipped"]["CNAnorm"], "listed as not copied")
        self.assertNotIn("limma", result["created"])
        self.assertEqual(self.writes_to("limma"), [])
        self.assertFalse([a for a, _ in self.git.commands("ls-remote") if any("limma" in x for x in a)])

    def test_invalid_skip_list_is_an_error(self):
        self.skip_file.write_text("not a package\n")
        self.assertEqual(self.run_mirror(), 1)
        self.assertIn("invalid package names", self.stderr)

    def test_restricted_package_list(self):
        self.assertEqual(self.run_mirror("--packages", '["DNAcopy", "NotAPackage"]'), 0)
        result = self.summary()
        self.assertEqual(result["packages"], 1)
        self.assertEqual(list(result["synced"]), ["DNAcopy"])
        self.assertEqual(result["created"], [])
        self.assertIn("NotAPackage is not a Bioconductor software package", self.stderr)


class CreateTest(MirrorTestCase):
    def test_creation_requests(self):
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(self.summary()["created"], ["h5vc", "limma", "NewPkg"])
        posts = [w for w in self.http.writes() if w[0] == "POST"]
        self.assertEqual([w[1] for w in posts], [CREATE_URL] * 3)
        self.assertEqual(posts[0][2], {
            "name": "h5vc",
            "description": "Mirror of bioc/h5vc with its biocpkgcontainers images and conda package. "
                           "Independent project, not maintained by Bioconductor.",
            "homepage": "https://biocpkgcontainers.org", "visibility": "public",
            "has_issues": False, "has_wiki": False, "has_projects": False})
        for name in ("h5vc", "limma", "NewPkg"):
            self.assertEqual(self.writes_to(name), [
                ("POST", CREATE_URL, posts[["h5vc", "limma", "NewPkg"].index(name)][2]),
                ("PUT", f"{API}/repos/{OWNER}/{name}/actions/permissions", {"enabled": False}),
                ("PATCH", f"{API}/repos/{OWNER}/{name}", {"default_branch": "devel"})])
            order = [e for e in self.events if name in (e[2] or "")
                     and e[1] in ("POST", "PUT", "PATCH", "push")]
            self.assertEqual([e[1] for e in order], ["PUT", "push", "PATCH"])
            first_post = self.events.index(("http", "POST", CREATE_URL))
            self.assertLess(first_post, self.events.index(order[0]))

    def test_writes_are_paced(self):
        self.assertEqual(self.run_mirror(), 0)
        times = [t for r, t in zip(self.http.requests, self.http.times) if r.get_method() != "GET"]
        self.assertGreater(len(times), 3)
        for before, after in zip(times, times[1:]):
            self.assertGreaterEqual(after - before, mirror.WRITE_INTERVAL)

    def test_creation_cap(self):
        self.assertEqual(self.run_mirror("--max-create", "1"), 0)
        result = self.summary()
        self.assertEqual(result["created"], ["h5vc"])
        self.assertEqual(result["deferred"], ["limma", "NewPkg"])
        listed = [argv[-1] for argv, _ in self.git.commands("ls-remote")]
        self.assertNotIn("https://github.com/bioc/limma", listed)
        self.assertIn("2 packages without a repository wait for a later run.", self.stdout)

    def test_secondary_rate_limit_stops_creation(self):
        self.http.add("POST", CREATE_URL, 201, {})
        self.http.add("POST", CREATE_URL, 403, {"message": "You have exceeded a secondary rate limit."},
                      headers={"Retry-After": "30"})
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertEqual(result["created"], ["h5vc"])
        self.assertEqual(result["deferred"], ["limma", "NewPkg"])
        self.assertEqual(result["failed"], {})
        self.assertIn("rate limited", result["stopped"])
        self.assertIn(30, self.clock.sleeps)
        self.assertEqual(len([w for w in self.http.writes() if w[0] == "POST"]), 2)
        self.assertIn("h5vc", result["synced"])

    def test_rate_limit_reset_header(self):
        reset = int(self.clock.now) + 120
        self.http.add("POST", CREATE_URL, 429, {"message": "API rate limit exceeded"},
                      headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(self.summary()["deferred"], ["h5vc", "limma", "NewPkg"])
        self.assertIn(121, self.clock.sleeps)

    def test_listing_waits_for_the_hourly_limit(self):
        reset = int(self.clock.now) + 3500
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", 403, {"message": "API rate limit exceeded for user ID 1."},
                      headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(reset)})
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(self.clock.sleeps[0], 3501)
        self.assertEqual(self.summary()["created"], ["h5vc", "limma", "NewPkg"])

    def test_permission_error_stops_creation_and_fails_the_run(self):
        self.http.add("POST", CREATE_URL, 403, {"message": "Resource not accessible by personal access token"})
        self.assertEqual(self.run_mirror(), 1)
        result = self.summary()
        self.assertEqual(result["created"], [])
        self.assertEqual(list(result["failed"]), ["h5vc"])
        self.assertEqual(result["deferred"], ["limma", "NewPkg"])

    def test_actions_failure_prevents_the_push(self):
        self.http.add("PUT", f"{API}/repos/{OWNER}/limma/actions/permissions", 403, {"message": "Forbidden"})
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertIn("limma", result["created"])
        self.assertIn("Actions", result["failed"]["limma"])
        self.assertNotIn("limma", result["synced"])
        pushed = [remote(argv) for argv, _ in self.git.commands("push")]
        self.assertNotIn(f"https://github.com/{OWNER}/limma.git", pushed)


class SyncTest(MirrorTestCase):
    def test_new_repositories_get_every_branch(self):
        self.assertEqual(self.run_mirror(), 0)
        fetches = {argv[argv.index("--quiet") + 1]: argv[argv.index("--quiet") + 2:]
                   for argv, _ in self.git.commands("fetch")}
        pushes = {remote(argv): argv[argv.index(remote(argv)) + 1:] for argv, _ in self.git.commands("push")}
        refspecs = [f"+refs/heads/{b}:refs/heads/{b}" for b in ("RELEASE_3_22", "RELEASE_3_23", "devel")]
        self.assertEqual(fetches["https://github.com/bioc/limma"], refspecs)
        self.assertEqual(pushes[f"https://github.com/{OWNER}/limma.git"], refspecs)
        self.assertEqual(self.summary()["synced"]["limma"], ["RELEASE_3_22", "RELEASE_3_23", "devel"])

    def test_head_branch_is_removed_from_existing_repositories(self):
        self.git.heads[f"https://github.com/{OWNER}/CNAnorm.git"]["HEAD"] = sha("cna-devel")
        self.assertEqual(self.run_mirror(), 0)
        pushes = [argv for argv, _ in self.git.commands("push") if f"https://github.com/{OWNER}/CNAnorm.git" in argv]
        self.assertEqual(pushes[0][-1:], [":refs/heads/HEAD"])
        self.assertFalse([argv for argv, _ in self.git.commands("fetch") if "https://github.com/bioc/CNAnorm" in argv])

    def test_existing_repositories_get_changed_branches_only(self):
        self.assertEqual(self.run_mirror(), 0)
        refspecs = ["+refs/heads/RELEASE_3_22:refs/heads/RELEASE_3_22",
                    "+refs/heads/RELEASE_3_23:refs/heads/RELEASE_3_23"]
        fetch = [argv for argv, _ in self.git.commands("fetch") if "https://github.com/bioc/DNAcopy" in argv]
        push = [argv for argv, _ in self.git.commands("push")
                if f"https://github.com/{OWNER}/DNAcopy.git" in argv]
        self.assertEqual(fetch[0][-2:], refspecs)
        self.assertIn("--no-tags", fetch[0])
        self.assertEqual(push[0][-2:], refspecs)
        self.assertIn("--atomic", push[0])
        result = self.summary()
        self.assertEqual(result["synced"]["DNAcopy"], ["RELEASE_3_22", "RELEASE_3_23"])
        self.assertEqual(result["current"], 1)
        self.assertEqual(self.writes_to("DNAcopy"), [])
        for command in ("fetch", "push"):
            self.assertFalse([a for a, _ in self.git.commands(command) if any("CNAnorm" in x for x in a)])

    def test_actions_are_turned_off_before_updating(self):
        self.http.add("GET", f"{API}/repos/{OWNER}/DNAcopy/actions/permissions", body={"enabled": True})
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(self.writes_to("DNAcopy"),
                         [("PUT", f"{API}/repos/{OWNER}/DNAcopy/actions/permissions", {"enabled": False})])
        put = self.events.index(("http", "PUT", f"{API}/repos/{OWNER}/DNAcopy/actions/permissions"))
        push = self.events.index(("git", "push", f"https://github.com/{OWNER}/DNAcopy.git"))
        self.assertLess(put, push)

    def test_default_branch_is_repaired(self):
        self.repos[5] = repo("CNAnorm", default_branch="main")
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(self.writes_to("CNAnorm"),
                         [("PATCH", f"{API}/repos/{OWNER}/CNAnorm", {"default_branch": "devel"})])

    def test_fallback_upstream(self):
        self.assertEqual(self.run_mirror(), 0)
        listed = [argv[-1] for argv, _ in self.git.commands("ls-remote")]
        self.assertIn("https://github.com/bioc/h5vc", listed)
        self.assertIn("https://git.bioconductor.org/packages/h5vc", listed)
        self.assertNotIn("https://git.bioconductor.org/packages/limma", listed)
        fetch = [argv for argv, _ in self.git.commands("fetch") if any("h5vc" in a for a in argv)]
        self.assertIn("https://git.bioconductor.org/packages/h5vc", fetch[0])
        self.assertEqual(self.summary()["synced"]["h5vc"], ["RELEASE_3_23", "devel"])

    def test_unreadable_upstream_is_a_failure(self):
        del self.git.heads["https://git.bioconductor.org/packages/h5vc"]
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertIn("no readable upstream", result["failed"]["h5vc"])
        self.assertNotIn("h5vc", result["created"])
        self.assertEqual(self.writes_to("h5vc"), [])

    def test_push_failure_is_reported_as_a_warning(self):
        self.git.failures[("push", f"https://github.com/{OWNER}/limma.git")] = "error: failed to push\n"
        self.assertEqual(self.run_mirror(actions="true"), 0)
        result = self.summary()
        self.assertIn("push failed", result["failed"]["limma"])
        self.assertNotIn("limma", result["synced"])
        self.assertIn("::warning::limma: push failed", self.stderr)
        self.assertNotIn(("PATCH", f"{API}/repos/{OWNER}/limma", {"default_branch": "devel"}),
                         self.http.writes())


    def test_push_rejection_keeps_the_server_reasons(self):
        self.git.failures[("push", f"https://github.com/{OWNER}/limma.git")] = (
            "remote: error: GH013: Repository rule violations found\n"
            "remote: - Push cannot contain secrets\n"
            " ! [remote rejected] devel -> devel (push declined)\n"
            "error: failed to push some refs\n")
        self.assertEqual(self.run_mirror(actions="true"), 0)
        error = self.summary()["failed"]["limma"]
        self.assertIn("GH013", error)
        self.assertIn("push declined", error)
        self.assertIn("failed to push some refs", error)

    def test_refused_branches_are_pushed_without_the_others(self):
        url = f"https://github.com/{OWNER}/limma.git"
        self.git.refused[(url, "RELEASE_3_22")] = (
            "remote: error: GH013: Repository rule violations found for refs/heads/RELEASE_3_22.\n"
            "error: failed to push some refs\n")
        self.assertEqual(self.run_mirror(actions="true"), 0)
        pushes = [argv for argv, _ in self.git.commands("push") if url in argv]
        self.assertEqual(len(pushes), 4)
        self.assertIn("--atomic", pushes[0])
        self.assertFalse([p for p in pushes[1:] if "--atomic" in p])
        self.assertEqual([p[-1] for p in pushes[1:]],
                         [f"+refs/heads/{b}:refs/heads/{b}" for b in ("devel", "RELEASE_3_22", "RELEASE_3_23")])
        result = self.summary()
        self.assertEqual(result["synced"]["limma"], ["RELEASE_3_23", "devel"])
        self.assertIn("GH013", result["refused"]["limma"]["RELEASE_3_22"])
        self.assertNotIn("limma", result["failed"])
        self.assertIn("::warning::limma: GitHub refused RELEASE_3_22", self.stderr)
        self.assertIn(("PATCH", f"{API}/repos/{OWNER}/limma", {"default_branch": "devel"}), self.http.writes())
        self.assertIn("### Branches refused by GitHub", self.stdout)
        self.assertIn("| limma | RELEASE_3_22 |", self.stdout)

    def test_refused_devel_fails_the_push(self):
        url = f"https://github.com/{OWNER}/limma.git"
        self.git.refused[(url, "devel")] = "remote: error: GH013: Repository rule violations found\n"
        self.assertEqual(self.run_mirror(actions="true"), 0)
        pushes = [argv for argv, _ in self.git.commands("push") if url in argv]
        self.assertEqual(len(pushes), 2)
        result = self.summary()
        self.assertIn("GH013", result["failed"]["limma"])
        self.assertNotIn("limma", result["synced"])
        self.assertNotIn("limma", result["refused"])
        self.assertNotIn(("PATCH", f"{API}/repos/{OWNER}/limma", {"default_branch": "devel"}),
                         self.http.writes())


class RedactTest(MirrorTestCase):
    def setUp(self):
        super().setUp()
        (self.redact_dir / "packages.txt").write_text("limma\nDNAcopy\n")
        self.rules = str((self.redact_dir / "rules.txt").resolve())

    def filters(self):
        return [argv for argv, _ in self.git.commands("filter-repo")]

    def test_new_repository_history_is_rewritten_before_the_push(self):
        url = f"https://github.com/{OWNER}/limma.git"
        self.git.rewritten = {"devel": sha("r-devel"), "RELEASE_3_22": sha("r-322"), "RELEASE_3_23": sha("r-323")}
        self.assertEqual(self.run_mirror(), 0)
        self.assertTrue(self.filters())
        options = subcommand(self.filters()[0])[1]
        self.assertEqual(options, ["--quiet", "--force", "--replace-text", self.rules,
                                   "--replace-message", self.rules])
        order = [e[1] for e in self.events if e[0] == "git" and e[1] in ("fetch", "filter-repo", "push")
                 and (e[1] == "filter-repo" or e[2] in (url, "https://github.com/bioc/limma"))]
        self.assertEqual(order[:3], ["fetch", "filter-repo", "push"])
        push = [argv for argv, _ in self.git.commands("push") if url in argv][0]
        self.assertEqual(push[-3:], [f"+refs/heads/{b}:refs/heads/{b}" for b in ("RELEASE_3_22", "RELEASE_3_23", "devel")])
        self.assertEqual(self.summary()["synced"]["limma"], ["RELEASE_3_22", "RELEASE_3_23", "devel"])

    def test_only_branches_that_differ_after_rewriting_are_pushed(self):
        url = f"https://github.com/{OWNER}/DNAcopy.git"
        self.git.heads[url] = {"devel": sha("r-devel"), "RELEASE_3_23": sha("r-323")}
        self.git.rewritten = {"devel": sha("r-devel"), "RELEASE_3_22": sha("r-322"), "RELEASE_3_23": sha("r-323")}
        self.assertEqual(self.run_mirror(), 0)
        fetch = [argv for argv, _ in self.git.commands("fetch") if "https://github.com/bioc/DNAcopy" in argv][0]
        self.assertEqual(fetch[-3:], [f"+refs/heads/{b}:refs/heads/{b}" for b in ("RELEASE_3_22", "RELEASE_3_23", "devel")])
        push = [argv for argv, _ in self.git.commands("push") if url in argv]
        self.assertEqual(push[0][-1:], ["+refs/heads/RELEASE_3_22:refs/heads/RELEASE_3_22"])
        self.assertEqual(self.summary()["synced"]["DNAcopy"], ["RELEASE_3_22"])

    def test_unchanged_rewritten_history_is_up_to_date(self):
        url = f"https://github.com/{OWNER}/DNAcopy.git"
        self.git.heads[url] = {"devel": sha("r-devel"), "RELEASE_3_22": sha("r-322"), "RELEASE_3_23": sha("r-323")}
        self.git.rewritten = dict(self.git.heads[url])
        self.assertEqual(self.run_mirror(), 0)
        self.assertFalse([argv for argv, _ in self.git.commands("push") if url in argv])
        result = self.summary()
        self.assertNotIn("DNAcopy", result["synced"])
        self.assertEqual(result["current"], 2)

    def test_other_packages_are_copied_unchanged(self):
        self.assertEqual(self.run_mirror(), 0)
        self.assertEqual(len(self.filters()), 2)
        self.assertIn("h5vc", self.summary()["synced"])
        self.assertGreater(len(self.git.commands("push")), 2)

    def test_invalid_redaction_list_is_an_error(self):
        (self.redact_dir / "packages.txt").write_text("limma\nnot a package\n")
        self.assertEqual(self.run_mirror(), 1)
        self.assertIn("invalid package names", self.stderr)

    def test_listed_packages_need_rules(self):
        (self.redact_dir / "rules.txt").write_text("\n")
        self.assertEqual(self.run_mirror(), 1)
        self.assertIn("has no rules", self.stderr)


class SecretTest(MirrorTestCase):
    def test_token_never_in_arguments_or_output(self):
        self.git.failures[("push", f"https://github.com/{OWNER}/limma.git")] = \
            f"fatal: unable to access with {BASIC} or {TOKEN}\n"
        self.assertEqual(self.run_mirror(actions="true"), 0)
        texts = [" ".join(argv) for argv, _ in self.git.calls]
        texts += [self.stdout, self.stderr, self.out.read_text()]
        for text in texts:
            self.assertNotIn(TOKEN, text)
            self.assertNotIn(BASIC, text)
        self.assertIn("***", self.summary()["failed"]["limma"])

    def test_credentials_only_reach_pushes_to_the_owner(self):
        self.assertEqual(self.run_mirror(), 0)
        pushes = self.git.commands("push")
        self.assertTrue(pushes)
        for argv, env in self.git.calls:
            self.assertEqual(env["GIT_TERMINAL_PROMPT"], "0")
            self.assertNotIn("MIRROR_TOKEN", env)
            self.assertIn("credential.helper=", argv)
            if subcommand(argv)[0] == "push":
                self.assertEqual(env["GIT_CONFIG_COUNT"], "1")
                self.assertEqual(env["GIT_CONFIG_KEY_0"], f"http.https://github.com/{OWNER}/.extraheader")
                self.assertEqual(env["GIT_CONFIG_VALUE_0"], f"AUTHORIZATION: basic {BASIC}")
                self.assertTrue(remote(argv).startswith(f"https://github.com/{OWNER}/"))
            else:
                self.assertFalse([k for k in env if k.startswith("GIT_CONFIG")])

    def test_token_is_sent_only_to_the_api(self):
        self.assertEqual(self.run_mirror(), 0)
        for request in self.http.requests:
            header = request.get_header("Authorization")
            if request.full_url.startswith(API + "/"):
                self.assertEqual(header, f"Bearer {TOKEN}")
                self.assertNotIn("Authorization", request.headers)
            else:
                self.assertIsNone(header)


class DryRunTest(MirrorTestCase):
    def test_dry_run_writes_nothing(self):
        self.assertEqual(self.run_mirror("--dry-run", token=None), 0)
        self.assertEqual(self.http.writes(), [])
        self.assertEqual({subcommand(argv)[0] for argv, _ in self.git.calls}, {"ls-remote"})
        self.assertNotIn(f"{API}/user", [r.full_url for r in self.http.requests])
        result = self.summary()
        self.assertTrue(result["dry_run"])
        self.assertEqual(result["created"], ["h5vc", "limma", "NewPkg"])
        self.assertEqual(result["synced"]["DNAcopy"], ["RELEASE_3_22", "RELEASE_3_23"])
        self.assertIn("would create acme/h5vc", self.stderr)
        self.assertIn("would push acme/DNAcopy: RELEASE_3_22, RELEASE_3_23", self.stderr)
        self.assertIn("## Package repositories (dry run)", self.stdout)


class SummaryTest(MirrorTestCase):
    def test_summary_file_and_markdown(self):
        self.assertEqual(self.run_mirror(), 0)
        result = self.summary()
        self.assertEqual(set(result), {"owner", "dry_run", "packages", "created", "synced", "current",
                                       "skipped", "failed", "refused", "deferred", "stopped"})
        self.assertEqual(result["owner"], OWNER)
        self.assertEqual(result["packages"], 8)
        self.assertEqual(result["failed"], {})
        self.assertEqual(result["deferred"], [])
        self.assertIsNone(result["stopped"])
        self.assertIn("| 8 | 3 | 4 | 8 | 1 | 3 | 0 | 0 |", self.stdout)
        self.assertIn("### Skipped", self.stdout)
        self.assertNotIn("\n\n\n", self.stdout)
        self.assertIn("| DNAcopy | RELEASE_3_22, RELEASE_3_23 |", self.stdout)


class HttpTest(MirrorTestCase):
    def test_server_errors_are_retried(self):
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", 502)
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", body=self.repos)
        self.http.add("GET", PACKAGES_URL.format("3.23"), body=packages_file(RELEASE))
        self.http.add("GET", PACKAGES_URL.format("3.24"), body=packages_file(DEVEL))
        self.http.add("GET", f"{API}/user", body={"login": LOGIN})
        self.assertEqual(self.run_mirror(serve=False), 0)
        self.assertEqual(self.clock.sleeps[0], 2)
        self.assertEqual(self.summary()["created"], ["h5vc", "limma", "NewPkg"])

    def test_repository_pages(self):
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", body=self.repos[:4],
                      headers={"Link": f'<{API}/organizations/42/repos?per_page=100&page=2>; rel="next"'})
        self.http.add("GET", f"{API}/organizations/42/repos", body=self.repos[4:])
        self.http.add("GET", PACKAGES_URL.format("3.23"), body=packages_file(RELEASE))
        self.http.add("GET", PACKAGES_URL.format("3.24"), body=packages_file(DEVEL))
        self.http.add("GET", f"{API}/user", body={"login": LOGIN})
        self.assertEqual(self.run_mirror(serve=False), 0)
        self.assertEqual(self.summary()["current"], 1)
        self.assertEqual(self.summary()["created"], ["h5vc", "limma", "NewPkg"])

    def test_foreign_pagination_link_is_rejected(self):
        self.http.add("GET", f"{API}/orgs/{OWNER}/repos", body=self.repos,
                      headers={"Link": '<https://example.org/repos?page=2>; rel="next"'})
        self.assertEqual(self.run_mirror(), 1)
        self.assertIn("unexpected pagination link", self.stderr)
        self.assertEqual(self.http.writes(), [])

    def test_unreadable_package_list_is_an_error(self):
        self.http.add("GET", PACKAGES_URL.format("3.24"), 404)
        self.assertEqual(self.run_mirror(serve=False), 1)
        self.assertEqual(self.http.writes(), [])


class HelperTest(unittest.TestCase):
    def test_changed_branches(self):
        upstream = {"devel": "a", "RELEASE_3_23": "b", "RELEASE_3_22": "c", "feature": "d", "master": "e"}
        self.assertEqual(mirror.changed_branches(upstream, {"devel": "a", "RELEASE_3_23": "x"}),
                         ["RELEASE_3_22", "RELEASE_3_23"])

    def test_rate_limit_detection(self):
        def response(status, headers=None, body=b""):
            return mirror.Response(status, {k.lower(): v for k, v in (headers or {}).items()}, body)

        self.assertTrue(mirror.rate_limited(response(429)))
        self.assertTrue(mirror.rate_limited(response(403, {"Retry-After": "60"})))
        self.assertTrue(mirror.rate_limited(response(403, {"X-RateLimit-Remaining": "0"})))
        self.assertTrue(mirror.rate_limited(response(403, body=b'{"message": "secondary rate limit"}')))
        self.assertFalse(mirror.rate_limited(response(403, {"X-RateLimit-Remaining": "4999"},
                                                      b'{"message": "Resource not accessible"}')))
        self.assertFalse(mirror.rate_limited(response(422)))
        self.assertEqual(mirror.limit_delay(response(403, {"Retry-After": "7"}), 0), 7)
        self.assertEqual(mirror.limit_delay(response(403, {"X-RateLimit-Reset": "100"}), 40), 61)
        self.assertEqual(mirror.limit_delay(response(403), 0), 60)

    def test_package_list_option(self):
        self.assertIsNone(mirror.parse_packages("[]"))
        self.assertEqual(mirror.parse_packages('["DNAcopy"]'), ("DNAcopy",))
        for text in ['"DNAcopy"', '["../x"]', '[1]', "not json"]:
            with self.assertRaises(Exception, msg=text):
                mirror.parse_packages(text)


if __name__ == "__main__":
    unittest.main()
