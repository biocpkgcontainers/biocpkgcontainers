import contextlib
import copy
import hashlib
import io
import json
import os
import re
import sys
import tarfile
import tempfile
import unittest
import urllib.error
import urllib.parse
import zipfile
from email.message import Message
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

import releases  # noqa: E402
from bpc import bioc  # noqa: E402

OWNER = "acme"
RELEASE_U = "https://bioc-release.r-universe.dev"
DEVEL_U = "https://bioc.r-universe.dev"
BLOB = "https://r2.ropensci.org/"
SHA_DNACOPY_RELEASE = "a" * 40
SHA_DNACOPY_DEVEL = "b" * 40
SHA_BROWSERVIZ_RELEASE = "c" * 40
SHA_BROWSERVIZ_DEVEL = "d" * 40
EPOCH = 1_800_000_000
CONFIG_YAML = """\
## Bioconductor site configuration
release_version: "3.24"
devel_version: "3.25"
r_universe_release_version: "3.24"
r_universe_devel_version: "3.25"
r_ver_for_bioc_ver:
  "3.22": "4.5"
  "3.23": "4.6"
  # the next release
  "3.24": "4.6"
  "3.25": "4.7"
release_dates:
  "3.24": "11/26/2026"
"""
PACKAGES = {
    "3.24": {"BrowserViz": "2.36.0", "DNAcopy": "1.88.0", "Lagging": "1.5.0", "NoRepo": "1.0.0"},
    "3.25": {"BrowserViz": "2.37.0", "DNAcopy": "1.89.0", "Lagging": "1.7.0", "NoRepo": "1.1.0"},
}
COMPILED = [("win", "x86_64"), ("win", "aarch64"), ("mac", "aarch64"), ("mac", "x86_64"),
            ("linux", "x86_64"), ("linux", "aarch64")]
PURE = [("win", None), ("mac", None), ("linux", None)]
WRITES = ("POST", "PATCH", "DELETE", "PUT")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def description(package, version, built=None):
    text = f"Package: {package}\nVersion: {version}\nTitle: Test package\n"
    if built:
        text += f"Built: R {built}; x86_64-pc-linux-gnu; 2026-11-24 21:59:14 UTC; unix\n"
    return text.encode()


def tar_gz(package, text):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, data in ((f"{package}/R/{package}", b"code"), (f"{package}/DESCRIPTION", text)):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def zipped(package, text):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(f"{package}/DESCRIPTION", text)
    return buffer.getvalue()


def binary_url(base, package, version, r, os_name, arch):
    if os_name == "win":
        return f"{base}/bin/windows/{'arm64/' if arch == 'aarch64' else ''}contrib/{r}/{package}_{version}.zip"
    if os_name == "mac":
        return f"{base}/bin/macosx/big-sur-{arch == 'x86_64' and 'x86_64' or 'arm64'}/contrib/{r}/{package}_{version}.tgz"
    return f"{base}/bin/linux/resolute-{arch or 'x86_64'}/{r}/src/contrib/{package}_{version}.tar.gz"


def message(headers):
    msg = Message()
    for key, value in (headers or {}).items():
        msg[key] = value
    return msg


class FakeResponse(io.BytesIO):
    def __init__(self, status, body=b"", headers=None):
        super().__init__(body)
        self.status = status
        self.headers = message(headers)


class FakeClock:
    def __init__(self):
        self.t = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.t

    def time(self):
        return EPOCH + self.t

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.t += seconds


class Request:
    def __init__(self, method, url, headers, body, at):
        self.method = method
        self.url = url
        self.headers = headers
        self.body = body
        self.at = at

    @property
    def path(self):
        return urllib.parse.urlsplit(self.url).path


class FakeGitHub:
    """Repositories, releases, assets and commits of one owner."""

    def __init__(self):
        self.repos = {}
        self.data = {}
        self._next = 1000

    def add_repo(self, name, commits=()):
        self.repos[name] = {"releases": [], "commits": set(commits), "tags": set()}

    def add_release(self, repo, tag, prerelease=False, body=releases.MARKER, assets=(), target="devel"):
        release = {"id": self._id(), "tag_name": tag, "name": tag, "prerelease": prerelease, "draft": False,
                   "body": body, "target_commitish": target, "assets": []}
        for name, state in assets:
            release["assets"].append({"id": self._id(), "name": name, "state": state, "size": 3})
        self.repos[repo]["releases"].append(release)
        self.repos[repo]["tags"].add(tag)
        return release

    def release(self, repo, tag):
        return next((r for r in self.repos[repo]["releases"] if r["tag_name"] == tag), None)

    def asset_names(self, repo, tag):
        return sorted(a["name"] for a in self.release(repo, tag)["assets"] if a["state"] == "uploaded")

    def _id(self):
        self._next += 1
        return self._next

    def handle(self, method, url, body, headers):
        parts = urllib.parse.urlsplit(url)
        query = urllib.parse.parse_qs(parts.query)
        path = parts.path
        if parts.netloc == "api.github.com" and method == "GET" and path == f"/orgs/{OWNER}/repos":
            page = int(query.get("page", ["1"])[0])
            names = sorted(self.repos) + ["biocpkgcontainers", "combos"]
            return 200, [{"name": n, "archived": False} for n in names] if page == 1 else []
        match = re.fullmatch(rf"/repos/{OWNER}/([^/]+)(/.*)", path)
        if not match or match.group(1) not in self.repos:
            return 404, {"message": "Not Found"}
        repo, rest = self.repos[match.group(1)], match.group(2)
        name = match.group(1)
        if parts.netloc == "uploads.github.com":
            found = re.fullmatch(r"/releases/(\d+)/assets", rest)
            release = self._by_id(repo, found and int(found.group(1)))
            asset_name = query["name"][0]
            if method != "POST" or release is None:
                return 404, {"message": "Not Found"}
            if any(a["name"] == asset_name for a in release["assets"]):
                return 422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]}
            if int(headers["Content-length"]) != len(body):
                return 400, {"message": "bad length"}
            asset = {"id": self._id(), "name": asset_name, "state": "uploaded", "size": len(body),
                     "content_type": headers["Content-type"]}
            release["assets"].append(asset)
            self.data[asset_name] = body
            return 201, asset
        if method == "GET" and rest == "/releases":
            page = int(query.get("page", ["1"])[0])
            return 200, copy.deepcopy(repo["releases"]) if page == 1 else []
        if method == "GET" and rest.startswith("/releases/tags/"):
            release = next((r for r in repo["releases"] if r["tag_name"] == rest.rsplit("/", 1)[1]), None)
            return (200, copy.deepcopy(release)) if release else (404, {"message": "Not Found"})
        if method == "GET" and (found := re.fullmatch(r"/releases/(\d+)/assets", rest)):
            return 200, copy.deepcopy(self._by_id(repo, int(found.group(1)))["assets"])
        if method == "GET" and rest.startswith("/commits/"):
            return (200, {"sha": rest[9:]}) if rest[9:] in repo["commits"] else (422, {"message": "No commit"})
        if method == "POST" and rest == "/releases":
            payload = json.loads(body)
            if any(r["tag_name"] == payload["tag_name"] for r in repo["releases"]):
                return 422, {"message": "Validation Failed", "errors": [{"code": "already_exists"}]}
            release = {**payload, "id": self._id(), "assets": [],
                       "html_url": f"https://github.com/{OWNER}/{name}/releases/tag/{payload['tag_name']}"}
            repo["releases"].append(release)
            repo["tags"].add(payload["tag_name"])
            return 201, copy.deepcopy(release)
        if method == "PATCH" and (found := re.fullmatch(r"/releases/(\d+)", rest)):
            release = self._by_id(repo, int(found.group(1)))
            release.update(json.loads(body))
            return 200, copy.deepcopy(release)
        if method == "DELETE" and (found := re.fullmatch(r"/releases/assets/(\d+)", rest)):
            for release in repo["releases"]:
                release["assets"] = [a for a in release["assets"] if a["id"] != int(found.group(1))]
            return 204, None
        if method == "DELETE" and (found := re.fullmatch(r"/releases/(\d+)", rest)):
            repo["releases"] = [r for r in repo["releases"] if r["id"] != int(found.group(1))]
            return 204, None
        if method == "DELETE" and rest.startswith("/git/refs/tags/"):
            tag = rest.rsplit("/", 1)[1]
            if tag not in repo["tags"]:
                return 422, {"message": "Reference does not exist"}
            repo["tags"].discard(tag)
            return 204, None
        return 404, {"message": "Not Found"}

    @staticmethod
    def _by_id(repo, release_id):
        return next((r for r in repo["releases"] if r["id"] == release_id), None)


class FakeWeb:
    """urlopen for r-universe, Bioconductor and GitHub."""

    def __init__(self, clock):
        self.clock = clock
        self.github = FakeGitHub()
        self.routes = {}
        self.requests = []
        self.faults = []

    def serve(self, url, body, status=200, headers=None):
        self.routes.setdefault(url, []).append((status, body, headers))

    def replace(self, url, body):
        self.routes[url] = [(200, body, None)]

    def fault(self, predicate, status, body=b"", headers=None, skip=0):
        """Answer the (skip + 1)-th request matching `predicate` with a fault, once."""
        self.faults.append([predicate, skip, status, body, headers])

    def writes(self):
        return [r for r in self.requests if r.method in WRITES]

    def __call__(self, request, timeout=None):
        body = request.data
        if hasattr(body, "read"):
            body = body.read()
        headers = dict(request.header_items())
        method = request.get_method()
        self.requests.append(Request(method, request.full_url, headers, body, self.clock.t))
        for fault in self.faults:
            if fault[0](method, request.full_url):
                if fault[1] == 0:
                    self.faults.remove(fault)
                    return self._respond(request, fault[2], fault[3], fault[4])
                fault[1] -= 1
        host = urllib.parse.urlsplit(request.full_url).netloc
        if host in ("api.github.com", "uploads.github.com"):
            status, payload = self.github.handle(method, request.full_url, body, headers)
            data = b"" if payload is None else json.dumps(payload).encode()
            return self._respond(request, status, data, None)
        queue = self.routes.get(request.full_url.split("?", 1)[0])
        if not queue or method != "GET":
            return self._respond(request, 404, b"not found", None)
        status, data, extra = queue.pop(0) if len(queue) > 1 else queue[0]
        return self._respond(request, status, data, extra)

    @staticmethod
    def _respond(request, status, body, headers):
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "error", message(headers), io.BytesIO(body))
        return FakeResponse(status, body, headers)


class Universe:
    def __init__(self, web, base, r_full):
        self.web = web
        self.base = base
        self.r_full = r_full
        self.r = r_full.rsplit(".", 1)[0]
        self.records = []

    def add(self, package, version, sha, platforms, ref="HEAD"):
        source = tar_gz(package, description(package, version))
        self.web.serve(f"{self.base}/src/contrib/{package}_{version}.tar.gz", source)
        binaries = []
        for os_name, arch in platforms:
            text = description(package, version, self.r_full)
            data = zipped(package, text) if os_name == "win" else tar_gz(package, text)
            self.web.serve(binary_url(self.base, package, version, self.r, os_name, arch), data)
            entry = {"r": self.r_full, "os": os_name, "version": version, "commit": sha,
                     "fileid": BLOB + sha256(data), "status": "success", "check": "OK"}
            if arch:
                entry["arch"] = arch
            if os_name == "linux":
                entry["distro"] = "resolute"
            binaries.append(entry)
        binaries += [
            {"r": "4.5.3", "os": "win", "arch": "x86_64", "version": version, "commit": sha,
             "fileid": BLOB + "1" * 64, "status": "success"},
            {"r": "4.6.0", "os": "wasm", "arch": "emscripten", "version": version, "commit": sha,
             "fileid": BLOB + "2" * 64, "status": "success"},
        ]
        record = {"Package": package, "Version": version, "RemoteRef": ref, "RemoteSha": sha,
                  "_sha256": sha256(source), "_fileid": BLOB + sha256(source), "_distro": "resolute",
                  "_binaries": binaries}
        self.records.append(record)
        return record

    def binary(self, package, os_name, arch):
        record = next(r for r in self.records if r["Package"] == package)
        entry = next(b for b in record["_binaries"] if b["os"] == os_name and b.get("arch") == arch)
        return record, entry

    def publish(self):
        self.web.routes.pop(f"{self.base}/api/packages", None)
        self.web.serve(f"{self.base}/api/packages", json.dumps(self.records).encode())


def packages_file(versions):
    return "".join(f"Package: {p}\nVersion: {v}\nLicense: GPL\n\n" for p, v in versions.items()).encode()


def target(branch):
    info = bioc.branch_info(branch, "3.24" if branch == "release" else "3.25")
    return {"branch": branch, "bioc": info["version"], "bioc_branch": info["bioc_branch"],
            "r": "4.6" if branch == "release" else "4.7", "universe": releases.UNIVERSES[branch], "error": None}


class ReleasesTestCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        config = json.loads((REPO / "config" / "project.json").read_text())
        config["github"]["owner"] = OWNER
        self.config = self.tmp / "project.json"
        self.config.write_text(json.dumps(config))
        self.out = self.tmp / "summary.json"
        self.markdown = self.tmp / "summary.md"
        self.clock = FakeClock()
        self.web = FakeWeb(self.clock)
        self.github = self.web.github
        self.web.serve(bioc.CONFIG_URL, CONFIG_YAML.encode())
        for version, versions in PACKAGES.items():
            self.web.serve(releases.BIOC_PACKAGES.format(version=version), packages_file(versions))
        self.release = Universe(self.web, RELEASE_U, "4.6.2")
        self.devel = Universe(self.web, DEVEL_U, "4.7.0")
        self.release.add("DNAcopy", "1.88.0", SHA_DNACOPY_RELEASE, COMPILED, ref="RELEASE_3_24")
        self.devel.add("DNAcopy", "1.89.0", SHA_DNACOPY_DEVEL, [p for p in COMPILED if p[0] != "mac"])
        self.release.add("BrowserViz", "2.36.0", SHA_BROWSERVIZ_RELEASE, PURE, ref="RELEASE_3_24")
        self.devel.add("BrowserViz", "2.37.0", SHA_BROWSERVIZ_DEVEL, [("win", None), ("linux", None)])
        self.release.add("Lagging", "1.6.0", "e" * 40, COMPILED[:1], ref="RELEASE_3_24")
        self.github.add_repo("DNAcopy", commits=[SHA_DNACOPY_RELEASE])
        self.github.add_repo("BrowserViz", commits=[SHA_BROWSERVIZ_RELEASE, SHA_BROWSERVIZ_DEVEL])
        self.github.add_repo("Lagging")

    def run_main(self, *args, token="test-token", owner=OWNER, setup=None):
        self.release.publish()
        self.devel.publish()
        if setup:
            setup()
        if self.out.exists():
            self.out.unlink()
        argv = ["--owner", owner, "--config", str(self.config), "--out", str(self.out),
                "--summary", str(self.markdown), *args]
        env = {"MIRROR_TOKEN": token or "", "GITHUB_ACTIONS": ""}
        self.stderr = io.StringIO()
        with mock.patch.dict(os.environ, env), contextlib.redirect_stderr(self.stderr):
            code = releases.main(argv, urlopen=self.web, sleep=self.clock.sleep, clock=self.clock.monotonic,
                                 now=self.clock.time)
        summary = json.loads(self.out.read_text()) if self.out.exists() else None
        return code, summary

    def uploads(self):
        return [r for r in self.web.requests if r.method == "POST" and "uploads.github.com" in r.url]


class ParseTest(unittest.TestCase):
    def test_r_versions(self):
        self.assertEqual(releases.parse_r_versions(CONFIG_YAML),
                         {"3.22": "4.5", "3.23": "4.6", "3.24": "4.6", "3.25": "4.7"})

    def test_packages(self):
        text = "Package: a4\nVersion: 1.62.0\nDepends: a4Base,\n        limma\n\r\nPackage: b\nVersion: 2.0\n"
        self.assertEqual(releases.parse_packages(text), {"a4": "1.62.0", "b": "2.0"})

    def test_targets(self):
        targets = releases.load_targets(CONFIG_YAML, ["release", "devel"])
        self.assertEqual(targets["release"], target("release"))
        self.assertEqual(targets["devel"], target("devel"))

    def test_universe_on_another_version(self):
        text = CONFIG_YAML.replace('r_universe_devel_version: "3.25"', 'r_universe_devel_version: "3.24"')
        targets = releases.load_targets(text, ["release", "devel"])
        self.assertIsNone(targets["release"]["error"])
        self.assertIn("builds Bioconductor 3.24", targets["devel"]["error"])

    def test_missing_r_version(self):
        with self.assertRaisesRegex(releases.ReleasesError, "no R version for Bioconductor 3.25"):
            releases.load_targets(CONFIG_YAML.replace('  "3.25": "4.7"\n', ""), ["devel"])

    def test_packages_argument(self):
        self.assertEqual(releases.parse_packages_arg('["DNAcopy"]'), ["DNAcopy"])
        self.assertIsNone(releases.parse_packages_arg("[]"))
        for bad in ('"DNAcopy"', '["../x"]', "[1]", "{"):
            with self.assertRaises(Exception, msg=bad):
                releases.parse_packages_arg(bad)


class PlanTest(unittest.TestCase):
    def setUp(self):
        self.web = FakeWeb(FakeClock())
        self.universe = Universe(self.web, RELEASE_U, "4.6.2")

    def plan(self, record, branch="release", bioc_version=None):
        return releases.plan_target(record["Package"], target(branch), record, bioc_version or record["Version"])

    def test_selects_binaries_by_r_version_and_status(self):
        record = self.universe.add("DNAcopy", "1.88.0", SHA_DNACOPY_RELEASE, [("win", "x86_64")])
        newest = record["_binaries"][0]["fileid"]
        record["_binaries"] += [
            {"r": "4.6.1", "os": "win", "arch": "x86_64", "version": "1.88.0", "fileid": BLOB + "3" * 64,
             "status": "success"},
            {"r": "4.7.0", "os": "linux", "arch": "x86_64", "distro": "resolute", "version": "1.88.0",
             "fileid": BLOB + "4" * 64, "status": "success"},
            {"r": "4.6.2", "os": "mac", "arch": "aarch64", "version": "1.88.0", "fileid": BLOB + "5" * 64,
             "status": "failure"},
            {"r": "4.6.2", "os": "linux", "arch": "x86_64", "distro": "resolute", "version": "1.87.0",
             "fileid": BLOB + "6" * 64, "status": "success"},
        ]
        plan = self.plan(record)
        self.assertEqual([a.name for a in plan.assets],
                         ["DNAcopy_1.88.0_R4.6_windows-x86_64.zip", "DNAcopy_1.88.0.tar.gz"])
        self.assertEqual(plan.assets[0].sha256, newest.rsplit("/", 1)[1])
        self.assertEqual(plan.assets[1].sha256, record["_sha256"])
        self.assertEqual((plan.tag, plan.title, plan.remote_sha, plan.fallback_ref),
                         ("v1.88.0", "DNAcopy 1.88.0 (Bioconductor 3.24, R 4.6)", SHA_DNACOPY_RELEASE,
                          "RELEASE_3_24"))

    def test_compiled_platforms(self):
        plan = self.plan(self.universe.add("DNAcopy", "1.88.0", SHA_DNACOPY_RELEASE, COMPILED))
        self.assertEqual([(a.name, a.url, a.content_type) for a in plan.assets], [
            ("DNAcopy_1.88.0_R4.6_windows-x86_64.zip",
             f"{RELEASE_U}/bin/windows/contrib/4.6/DNAcopy_1.88.0.zip", "application/zip"),
            ("DNAcopy_1.88.0_R4.6_windows-arm64.zip",
             f"{RELEASE_U}/bin/windows/arm64/contrib/4.6/DNAcopy_1.88.0.zip", "application/zip"),
            ("DNAcopy_1.88.0_R4.6_macos-arm64.tgz",
             f"{RELEASE_U}/bin/macosx/big-sur-arm64/contrib/4.6/DNAcopy_1.88.0.tgz", "application/gzip"),
            ("DNAcopy_1.88.0_R4.6_macos-x86_64.tgz",
             f"{RELEASE_U}/bin/macosx/big-sur-x86_64/contrib/4.6/DNAcopy_1.88.0.tgz", "application/gzip"),
            ("DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-x86_64.tar.gz",
             f"{RELEASE_U}/bin/linux/resolute-x86_64/4.6/src/contrib/DNAcopy_1.88.0.tar.gz", "application/gzip"),
            ("DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-aarch64.tar.gz",
             f"{RELEASE_U}/bin/linux/resolute-aarch64/4.6/src/contrib/DNAcopy_1.88.0.tar.gz", "application/gzip"),
            ("DNAcopy_1.88.0.tar.gz", f"{RELEASE_U}/src/contrib/DNAcopy_1.88.0.tar.gz", "application/gzip"),
        ])

    def test_pure_r_platforms(self):
        plan = self.plan(self.universe.add("BrowserViz", "2.36.0", SHA_BROWSERVIZ_RELEASE, PURE))
        self.assertEqual([(a.name, a.url) for a in plan.assets], [
            ("BrowserViz_2.36.0_R4.6_windows.zip", f"{RELEASE_U}/bin/windows/contrib/4.6/BrowserViz_2.36.0.zip"),
            ("BrowserViz_2.36.0_R4.6_macos.tgz",
             f"{RELEASE_U}/bin/macosx/big-sur-arm64/contrib/4.6/BrowserViz_2.36.0.tgz"),
            ("BrowserViz_2.36.0_R4.6_linux-ubuntu-26.04.tar.gz",
             f"{RELEASE_U}/bin/linux/resolute-x86_64/4.6/src/contrib/BrowserViz_2.36.0.tar.gz"),
            ("BrowserViz_2.36.0.tar.gz", f"{RELEASE_U}/src/contrib/BrowserViz_2.36.0.tar.gz"),
        ])

    def test_unknown_distribution_is_skipped(self):
        record = self.universe.add("DNAcopy", "1.88.0", SHA_DNACOPY_RELEASE, [("linux", "x86_64"), ("win", None)])
        record["_binaries"][0]["distro"] = "plucky"
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            plan = self.plan(record)
        self.assertEqual([a.name for a in plan.assets], ["DNAcopy_1.88.0_R4.6_windows.zip", "DNAcopy_1.88.0.tar.gz"])
        self.assertIn("unknown Linux distribution 'plucky'", stderr.getvalue())

    def test_version_mismatch_is_skipped(self):
        record = self.universe.add("Lagging", "1.6.0", "e" * 40, COMPILED)
        with self.assertRaisesRegex(releases.AssetError, "r-universe has 1.6.0, Bioconductor 3.24 has 1.5.0"):
            self.plan(record, bioc_version="1.5.0")

    def test_older_release_branch_is_skipped(self):
        record = self.universe.add("Old", "1.4.0", "e" * 40, COMPILED, ref="RELEASE_3_23")
        with self.assertRaisesRegex(releases.AssetError, "builds RELEASE_3_23, not RELEASE_3_24"):
            self.plan(record)

    def test_unavailable(self):
        with self.assertRaisesRegex(releases.Unavailable, "not built by r-universe"):
            releases.plan_target("X1", target("devel"), None, "1.0.0")
        with self.assertRaisesRegex(releases.Unavailable, "not in Bioconductor 3.25"):
            releases.plan_target("X1", target("devel"), {"Version": "1.0.0"}, None)


class PublishTest(ReleasesTestCase):
    def test_publishes_release_and_devel(self):
        code, summary = self.run_main()
        self.assertEqual(code, 0, self.stderr.getvalue())
        release = self.github.release("DNAcopy", "v1.88.0")
        self.assertEqual((release["name"], release["prerelease"], release["make_latest"], release["draft"],
                          release["target_commitish"]),
                         ("DNAcopy 1.88.0 (Bioconductor 3.24, R 4.6)", False, "true", False, SHA_DNACOPY_RELEASE))
        self.assertEqual(self.github.asset_names("DNAcopy", "v1.88.0"), sorted([
            "DNAcopy_1.88.0.tar.gz",
            "DNAcopy_1.88.0_R4.6_windows-x86_64.zip", "DNAcopy_1.88.0_R4.6_windows-arm64.zip",
            "DNAcopy_1.88.0_R4.6_macos-arm64.tgz", "DNAcopy_1.88.0_R4.6_macos-x86_64.tgz",
            "DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-x86_64.tar.gz",
            "DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-aarch64.tar.gz"]))
        served = self.web.routes[binary_url(RELEASE_U, "DNAcopy", "1.88.0", "4.6", "win", "aarch64")][0][1]
        self.assertEqual(self.github.data["DNAcopy_1.88.0_R4.6_windows-arm64.zip"], served)
        types = {a["name"]: a["content_type"] for a in release["assets"]}
        self.assertEqual(types["DNAcopy_1.88.0_R4.6_windows-x86_64.zip"], "application/zip")
        self.assertEqual(types["DNAcopy_1.88.0_R4.6_macos-arm64.tgz"], "application/gzip")

        devel = self.github.release("DNAcopy", "v1.89.0")
        self.assertEqual((devel["prerelease"], devel["make_latest"], devel["target_commitish"]),
                         (True, "false", "devel"))
        self.assertEqual(self.github.asset_names("DNAcopy", "v1.89.0"), sorted([
            "DNAcopy_1.89.0.tar.gz", "DNAcopy_1.89.0_R4.7_windows-x86_64.zip",
            "DNAcopy_1.89.0_R4.7_windows-arm64.zip", "DNAcopy_1.89.0_R4.7_linux-ubuntu-26.04-x86_64.tar.gz",
            "DNAcopy_1.89.0_R4.7_linux-ubuntu-26.04-aarch64.tar.gz"]))
        self.assertEqual(self.github.asset_names("BrowserViz", "v2.36.0"), sorted([
            "BrowserViz_2.36.0.tar.gz", "BrowserViz_2.36.0_R4.6_windows.zip", "BrowserViz_2.36.0_R4.6_macos.tgz",
            "BrowserViz_2.36.0_R4.6_linux-ubuntu-26.04.tar.gz"]))
        self.assertEqual(self.github.release("BrowserViz", "v2.37.0")["target_commitish"], SHA_BROWSERVIZ_DEVEL)
        self.assertEqual(self.github.repos["Lagging"]["releases"], [])

        body = release["body"]
        base = f"https://github.com/{OWNER}/DNAcopy/releases/download/v1.88.0"
        self.assertIn(f"| Windows x86_64 | 4.6 | [DNAcopy_1.88.0_R4.6_windows-x86_64.zip]"
                      f"({base}/DNAcopy_1.88.0_R4.6_windows-x86_64.zip) |", body)
        self.assertIn(f'install.packages("{base}/DNAcopy_1.88.0_R4.6_windows-x86_64.zip", repos = NULL)', body)
        self.assertIn(f'install.packages("{base}/DNAcopy_1.88.0_R4.6_macos-arm64.tgz", repos = NULL)', body)
        self.assertIn(f'install.packages("{base}/DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-x86_64.tar.gz", '
                      "repos = NULL)", body)
        self.assertEqual(body.count("install.packages("), 3)
        self.assertIn(f"{RELEASE_U}/DNAcopy", body)
        self.assertIn(f"https://github.com/{OWNER}/DNAcopy/commit/{SHA_DNACOPY_RELEASE}", body)
        self.assertTrue(body.rstrip().endswith(releases.MARKER))
        self.assertIn(f"`{SHA_DNACOPY_DEVEL[:12]}`", devel["body"])
        self.assertNotIn("/commit/", devel["body"])

        self.assertEqual(len(summary["published"]), 4)
        self.assertEqual(len(summary["assets_uploaded"]), 7 + 5 + 4 + 3)
        self.assertEqual(summary["writes"], 23)
        self.assertEqual(summary["failed"], [])
        self.assertIn({"package": "Lagging", "branch": "release",
                       "reason": "r-universe has 1.6.0, Bioconductor 3.24 has 1.5.0"}, summary["skipped"])
        self.assertIn({"package": "Lagging", "branch": "devel", "reason": "not built by r-universe"},
                      summary["skipped"])
        self.assertIn("warning: Lagging (release): r-universe has 1.6.0", self.stderr.getvalue())
        for request in self.web.requests:
            github = urllib.parse.urlsplit(request.url).netloc.endswith("github.com")
            self.assertEqual("Authorization" in request.headers, github, request.url)

    def test_writes_are_spaced(self):
        self.run_main("--packages", '["BrowserViz"]')
        times = [r.at for r in self.web.writes()]
        self.assertEqual(len(times), 9)
        self.assertTrue(all(b - a >= releases.WRITE_INTERVAL for a, b in zip(times, times[1:])), times)

    def test_rerun_is_idempotent(self):
        self.run_main()
        first = len(self.web.writes())
        code, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(len(self.web.writes()), first)
        self.assertEqual((summary["complete"], summary["published"], summary["assets_uploaded"], summary["writes"]),
                         (4, [], [], 0))

    def test_uploads_missing_assets_only(self):
        existing = self.github.add_release(
            "DNAcopy", "v1.88.0", body="old\n" + releases.MARKER, target=SHA_DNACOPY_RELEASE,
            assets=[("DNAcopy_1.88.0.tar.gz", "uploaded"), ("DNAcopy_1.88.0_R4.6_windows-x86_64.zip", "starter")])
        stale = existing["assets"][1]["id"]
        code, summary = self.run_main("--branches", "release", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0, self.stderr.getvalue())
        self.assertFalse(any(r.method == "POST" and r.path.endswith("/releases") for r in self.web.requests))
        self.assertIn(f"/repos/{OWNER}/DNAcopy/releases/assets/{stale}",
                      [r.path for r in self.web.requests if r.method == "DELETE"])
        self.assertEqual(len(self.uploads()), 6)
        self.assertEqual(len(self.github.asset_names("DNAcopy", "v1.88.0")), 7)
        body = self.github.release("DNAcopy", "v1.88.0")["body"]
        self.assertIn("DNAcopy_1.88.0_R4.6_macos-x86_64.tgz", body)
        self.assertIn(f"/commit/{SHA_DNACOPY_RELEASE}", body)
        self.assertEqual(len(summary["assets_uploaded"]), 6)
        self.assertEqual(summary["writes"], 8)

    def test_rejects_source_tarball_served_as_binary(self):
        record, _ = self.release.binary("DNAcopy", "linux", "x86_64")
        source = f"{RELEASE_U}/src/contrib/DNAcopy_1.88.0.tar.gz"
        self.web.replace(binary_url(RELEASE_U, "DNAcopy", "1.88.0", "4.6", "linux", "x86_64"),
                         self.web.routes[source][0][1])
        code, summary = self.run_main("--branches", "release", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0)
        name = "DNAcopy_1.88.0_R4.6_linux-ubuntu-26.04-x86_64.tar.gz"
        self.assertEqual([(f["asset"], "expected" in f["error"]) for f in summary["failed"]], [(name, True)])
        self.assertNotIn(name, self.github.asset_names("DNAcopy", "v1.88.0"))
        self.assertEqual(len(self.github.asset_names("DNAcopy", "v1.88.0")), 6)
        self.assertNotIn(name, self.github.release("DNAcopy", "v1.88.0")["body"])

    def test_rejects_unverified_archives(self):
        cases = [
            ("linux", "x86_64", tar_gz("DNAcopy", description("DNAcopy", "1.88.0") + b"Repository: x\n"),
             "is not a binary package"),
            ("win", "x86_64", zipped("DNAcopy", description("DNAcopy", "1.88.0", "4.5.3")), "built for R 4.5.3"),
            ("mac", "aarch64", b"", "is empty"),
        ]
        for os_name, arch, data, _ in cases:
            _, entry = self.release.binary("DNAcopy", os_name, arch)
            del entry["fileid"]
            self.web.replace(binary_url(RELEASE_U, "DNAcopy", "1.88.0", "4.6", os_name, arch), data)
        code, summary = self.run_main("--branches", "release", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0)
        errors = sorted(f["error"] for f in summary["failed"])
        for _, _, _, expected in cases:
            self.assertTrue(any(expected in e for e in errors), (expected, errors))
        self.assertEqual(len(self.github.asset_names("DNAcopy", "v1.88.0")), 4)

    def test_missing_source_creates_no_release(self):
        self.web.routes.pop(f"{RELEASE_U}/src/contrib/DNAcopy_1.88.0.tar.gz")
        code, summary = self.run_main("--branches", "release", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0)
        self.assertIsNone(self.github.release("DNAcopy", "v1.88.0"))
        self.assertEqual(self.web.writes(), [])
        self.assertIn("returned 404", summary["failed"][0]["error"])

    def test_replaces_older_devel_release(self):
        self.github.add_release("DNAcopy", "v1.88.0", prerelease=False)
        self.github.add_release("DNAcopy", "v1.86.0", prerelease=False)
        self.github.add_release("DNAcopy", "v1.87.0", prerelease=True)
        self.github.add_release("DNAcopy", "v1.85.0", prerelease=True, body="Someone else's pre-release")
        self.github.add_release("DNAcopy", "v1.91.0", prerelease=True)
        code, summary = self.run_main("--branches", "devel", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0, self.stderr.getvalue())
        tags = sorted(r["tag_name"] for r in self.github.repos["DNAcopy"]["releases"])
        self.assertEqual(tags, ["v1.85.0", "v1.86.0", "v1.88.0", "v1.89.0", "v1.91.0"])
        self.assertNotIn("v1.87.0", self.github.repos["DNAcopy"]["tags"])
        self.assertEqual(summary["deleted"], [{"package": "DNAcopy", "tag": "v1.87.0"}])
        writes = self.web.writes()
        self.assertEqual([r.method for r in writes[-2:]], ["DELETE", "DELETE"])
        self.assertTrue(writes[-1].path.endswith("/git/refs/tags/v1.87.0"))
        self.assertTrue(all(r.method == "POST" for r in writes[:-2]))

    def test_keeps_older_devel_release_until_the_new_one_is_complete(self):
        self.github.add_release("DNAcopy", "v1.87.0", prerelease=True)
        self.web.replace(binary_url(DEVEL_U, "DNAcopy", "1.89.0", "4.7", "linux", "aarch64"), b"broken")
        code, summary = self.run_main("--branches", "devel", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0)
        self.assertIsNotNone(self.github.release("DNAcopy", "v1.87.0"))
        self.assertEqual(summary["deleted"], [])
        self.assertEqual(len(summary["failed"]), 1)

    def test_never_deletes_a_release(self):
        github = releases.GitHub(OWNER, "t", releases.Http(urlopen=self.web), releases.Pacer(10, 3600))
        with self.assertRaisesRegex(releases.ReleasesError, "not a pre-release"):
            github.delete_release("DNAcopy", {"id": 1, "tag_name": "v1.88.0", "prerelease": False})
        with self.assertRaisesRegex(releases.ReleasesError, "refusing to delete tag"):
            github.delete_tag("DNAcopy", "devel")
        self.assertEqual(self.web.requests, [])

    def test_tag_of_another_kind_is_skipped(self):
        self.github.add_release("DNAcopy", "v1.89.0", prerelease=False)
        code, summary = self.run_main("--branches", "devel", "--packages", '["DNAcopy"]')
        self.assertEqual(code, 0)
        self.assertEqual(self.web.writes(), [])
        self.assertIn("belongs to a release", summary["skipped"][0]["reason"])

    def test_packages_filter(self):
        code, summary = self.run_main("--packages", '["browserviz", "NoRepo", "Unknown"]')
        self.assertEqual(code, 0)
        self.assertEqual({p["package"] for p in summary["published"]}, {"BrowserViz"})
        self.assertIn({"package": "NoRepo", "branch": None, "reason": "no repository"}, summary["skipped"])
        self.assertIn({"package": "Unknown", "branch": None, "reason": "not a Bioconductor software package"},
                      summary["skipped"])

    def test_retries_server_errors(self):
        def flaky():
            self.web.routes[f"{RELEASE_U}/api/packages"].insert(0, (502, b"bad gateway", None))

        self.web.fault(lambda m, u: m == "POST" and "uploads.github.com" in u, 502)
        code, summary = self.run_main("--branches", "release", "--packages", '["BrowserViz"]', setup=flaky)
        self.assertEqual(code, 0, self.stderr.getvalue())
        self.assertEqual(summary["failed"], [])
        self.assertEqual(len(self.github.asset_names("BrowserViz", "v2.36.0")), 4)
        self.assertEqual(len(self.uploads()), 5)


class LimitTest(ReleasesTestCase):
    def test_write_limit_defers_whole_releases(self):
        code, summary = self.run_main("--max-writes", "12")
        self.assertEqual(code, 0)
        self.assertEqual(summary["writes"], 9)
        self.assertEqual(summary["stopped"], "write limit reached")
        self.assertEqual(self.github.repos["DNAcopy"]["releases"], [])
        self.assertEqual([(d["package"], d["branch"]) for d in summary["deferred"]],
                         [("DNAcopy", "release"), ("DNAcopy", "devel")])
        self.assertIn("Writing stopped: write limit reached.", self.markdown.read_text())

    def test_rate_limit_stops_writing(self):
        reset = EPOCH + 5000
        self.web.fault(lambda m, u: m == "POST" and "uploads.github.com" in u, 403,
                       body=b'{"message": "API rate limit exceeded"}', skip=2,
                       headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(reset)})
        code, summary = self.run_main()
        self.assertEqual(code, 0)
        writes = self.web.writes()
        self.assertEqual(len(writes), 4)
        self.assertEqual(writes[-1].method, "POST")
        self.assertTrue(summary["stopped"].startswith("rate limited until "))
        self.assertEqual(summary["stopped"], "rate limited until " + releases._timestamp(reset))
        self.assertEqual([(d["package"], d["branch"]) for d in summary["deferred"]],
                         [("BrowserViz", "release"), ("BrowserViz", "devel"), ("DNAcopy", "release"),
                          ("DNAcopy", "devel")])

    def test_listing_waits_for_the_hourly_limit(self):
        self.web.fault(lambda m, u: m == "GET" and "/orgs/" in u, 403,
                       body=b'{"message": "API rate limit exceeded"}',
                       headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(EPOCH + 3000)})
        code, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertIn(2000, self.clock.sleeps)
        self.assertEqual(len(summary["published"]), 4)

    def test_secondary_rate_limit_on_a_read(self):
        self.web.fault(lambda m, u: m == "GET" and u.endswith("/BrowserViz/releases?per_page=100&page=1"), 403,
                       body=b'{"message": "You have exceeded a secondary rate limit"}', headers={"retry-after": "30"})
        code, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertIsNone(summary["stopped"])
        self.assertIn(30, self.clock.sleeps)
        self.assertEqual(len(summary["published"]), 4)

    def test_hourly_window(self):
        clock = FakeClock()
        pacer = releases.Pacer(600, 86400, clock=clock.monotonic, sleep=clock.sleep)
        start = clock.t
        for _ in range(500):
            pacer.acquire()
            pacer.release()
        pacer.acquire()
        self.assertGreaterEqual(clock.t - start, 3600)

    def test_time_budget(self):
        clock = FakeClock()
        pacer = releases.Pacer(600, 60, clock=clock.monotonic, sleep=clock.sleep)
        clock.t += 61
        with self.assertRaisesRegex(releases.WritesStopped, "time budget reached"), \
                contextlib.redirect_stderr(io.StringIO()):
            pacer.acquire()
        self.assertFalse(pacer.can(1))


class GuardTest(ReleasesTestCase):
    def test_owner_must_match_the_configuration(self):
        code, summary = self.run_main(owner="someone-else")
        self.assertEqual(code, 1)
        self.assertIsNone(summary)
        self.assertEqual(self.web.requests, [])
        self.assertIn("does not match github.owner", self.stderr.getvalue())

    def test_write_urls(self):
        for url in (f"https://api.github.com/repos/{OWNER}/DNAcopy/releases",
                    f"https://uploads.github.com/repos/{OWNER}/DNAcopy/releases/1/assets?name=x.zip"):
            releases.check_write_url(OWNER, url)
        for url in (f"https://api.github.com/repos/{OWNER}-evil/DNAcopy/releases",
                    "https://api.github.com/repos/other/DNAcopy/releases",
                    f"https://api.github.com/orgs/{OWNER}/repos",
                    f"https://api.github.com.example.com/repos/{OWNER}/DNAcopy/releases",
                    f"http://api.github.com/repos/{OWNER}/DNAcopy/releases",
                    f"https://api.github.com/repos/{OWNER}/../other/x/releases",
                    f"https://api.github.com/repos/{OWNER}/%2e%2e/other/releases",
                    f"https://api.github.com/repos/{OWNER}//releases"):
            with self.assertRaises(releases.ReleasesError, msg=url):
                releases.check_write_url(OWNER, url)

    def test_token_is_required_to_write(self):
        code, summary = self.run_main(token=None)
        self.assertEqual(code, 1)
        self.assertEqual(self.web.requests, [])
        self.assertIn("MIRROR_TOKEN is not set", self.stderr.getvalue())


class DryRunTest(ReleasesTestCase):
    def test_dry_run_writes_nothing(self):
        self.github.add_release("DNAcopy", "v1.87.0", prerelease=True)
        code, summary = self.run_main("--dry-run", token=None)
        self.assertEqual(code, 0, self.stderr.getvalue())
        self.assertEqual(self.web.writes(), [])
        paths = {r.path for r in self.web.requests if "r-universe.dev" in r.url}
        self.assertEqual(paths, {"/api/packages"})
        self.assertEqual(len(summary["published"]), 4)
        self.assertEqual(len(summary["assets_uploaded"]), 19)
        self.assertEqual(summary["deleted"], [{"package": "DNAcopy", "tag": "v1.87.0"}])
        self.assertTrue(summary["dry_run"])
        self.assertEqual(summary["writes"], 25)
        self.assertIsNotNone(self.github.release("DNAcopy", "v1.87.0"))

    def test_dry_run_respects_the_write_limit(self):
        code, summary = self.run_main("--dry-run", "--max-writes", "12")
        self.assertEqual(code, 0)
        self.assertEqual(self.web.writes(), [])
        self.assertEqual(summary["stopped"], "write limit reached")
        self.assertEqual(len(summary["deferred"]), 2)


class SummaryTest(ReleasesTestCase):
    def test_summary_files(self):
        self.web.replace(binary_url(RELEASE_U, "DNAcopy", "1.88.0", "4.6", "win", "x86_64"), b"broken")
        code, summary = self.run_main()
        self.assertEqual(code, 0)
        self.assertEqual(set(summary), {"owner", "dry_run", "targets", "max_writes", "writes", "stopped",
                                        "published", "assets_uploaded", "complete", "deleted", "skipped",
                                        "deferred", "failed"})
        self.assertEqual(summary["targets"]["devel"], {"bioc": "3.25", "r": "4.7", "universe": DEVEL_U,
                                                       "error": None})
        self.assertEqual(summary["published"][0], {
            "package": "BrowserViz", "branch": "release", "tag": "v2.36.0", "target": SHA_BROWSERVIZ_RELEASE,
            "url": f"https://github.com/{OWNER}/BrowserViz/releases/tag/v2.36.0"})
        text = self.markdown.read_text()
        self.assertIn("## GitHub Releases", text)
        self.assertIn("| Releases created | 4 |", text)
        self.assertIn("| Failed | 1 |", text)
        self.assertIn("### Failed", text)
        self.assertIn("| Lagging | release | r-universe has 1.6.0, Bioconductor 3.24 has 1.5.0 |", text)

    def test_markdown_truncates_long_lists(self):
        summary = releases.new_summary(OWNER, mock.Mock(dry_run=True, max_writes=1),
                                       {"release": target("release")})
        summary["skipped"] = [{"package": f"P{i}", "branch": "release", "reason": "x|y"} for i in range(5)]
        text = releases.markdown(summary, limit=2)
        self.assertIn("(dry run)", text)
        self.assertIn("| P1 | release | x\\|y |", text)
        self.assertNotIn("| P2 |", text)
        self.assertIn("3 more", text)


if __name__ == "__main__":
    unittest.main()
