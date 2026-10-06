import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import resolver  # noqa: E402
from bpc.resolver import CommandResult, ResolverError  # noqa: E402

BASE = "ghcr.io/bioconductor/bioconductor@sha256:" + "a" * 64
ITEMS = [{"key": "package:limma",
          "spec": {"schema": 1, "packages": [{"name": "limma", "deps": True, "suggests": True}]}}]
LOCKS = {"r_version": "4.6.1", "bioc_version": "3.23", "repos": {},
         "items": {"package:limma": {"ok": True, "error": None, "lock": [], "dropped": []}}}


def mount(args, target):
    for i, arg in enumerate(args):
        if arg == "-v" and args[i + 1].split(":")[1] == target:
            return Path(args[i + 1].split(":")[0])
    raise AssertionError(f"no mount for {target}")


class FakeDocker:
    def __init__(self, output=None, returncode=0, results=None):
        self.output = output
        self.returncode = returncode
        self.results = list(results or [])
        self.calls = []

    def run(self, args, *, timeout=None, quiet=False):
        self.calls.append(list(args))
        if self.results:
            return self.results.pop(0)
        if args[0] == "run" and self.output is not None:
            out = next(a for a in args if a.startswith("--out=")).split("=", 1)[1]
            work = mount(args, "/work")
            (work / Path(out).name).write_text(json.dumps(self.output))
        return CommandResult(self.returncode, "line 1\nfatal: boom\n" if self.returncode else "")


class ResolveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.work = Path(self.tmp.name) / "work"

    def test_runs_resolve_in_base(self):
        docker = FakeDocker(LOCKS)
        self.assertEqual(resolver.resolve(BASE, ITEMS, REPO / "builder", self.work, 300, docker), LOCKS)
        work = self.work.resolve()
        self.assertEqual(docker.calls, [[
            "run", "--rm",
            "-v", f"{(REPO / 'builder').resolve()}:/builder:ro",
            "-v", f"{work}:/work",
            BASE,
            "Rscript", "/builder/resolve.R", "--in=/work/items.json", "--max-install=300",
            "--out=/work/locks.json",
        ]])
        self.assertEqual(json.loads((work / "items.json").read_text()), {"items": ITEMS})

    def test_no_environment_reaches_the_container(self):
        docker = FakeDocker(LOCKS)
        resolver.resolve(BASE, ITEMS, REPO / "builder", self.work, docker=docker)
        args = docker.calls[0]
        for flag in ("-e", "--env", "--env-file"):
            self.assertNotIn(flag, args)
        self.assertIn("--max-install=2500", args)

    def test_stale_output_is_removed(self):
        self.work.mkdir()
        (self.work / "locks.json").write_text("{}")
        with self.assertRaises(ResolverError):
            resolver.resolve(BASE, ITEMS, REPO / "builder", self.work, docker=FakeDocker(None))

    def test_failure_carries_output_tail(self):
        with self.assertRaises(ResolverError) as cm:
            resolver.resolve(BASE, ITEMS, REPO / "builder", self.work, docker=FakeDocker(LOCKS, 1))
        self.assertIn("fatal: boom", str(cm.exception))

    def test_invalid_inputs(self):
        docker = FakeDocker(LOCKS)
        for base in ["--privileged", "ghcr.io/x/y:1;rm", "ghcr.io/X/y:1", ""]:
            with self.assertRaises(ResolverError, msg=base):
                resolver.resolve(base, ITEMS, REPO / "builder", self.work, docker=docker)
        for items in [{"key": "a"}, [{"key": 1, "spec": {}}], ITEMS + ITEMS]:
            with self.assertRaises(ResolverError):
                resolver.resolve(BASE, items, REPO / "builder", self.work, docker=docker)
        for value in [0, -1, "10", True]:
            with self.assertRaises(ResolverError):
                resolver.resolve(BASE, ITEMS, REPO / "builder", self.work, value, docker)
        self.assertEqual(docker.calls, [])

    def test_unmountable_path(self):
        bad = Path(self.tmp.name) / "a:b"
        with self.assertRaises(ResolverError):
            resolver.resolve(BASE, ITEMS, REPO / "builder", bad, docker=FakeDocker(LOCKS))


class ListPackagesTest(unittest.TestCase):
    def test_list(self):
        listing = {"bioc_version": "3.23", "packages": [{"package": "limma", "version": "3.66.0"}]}
        docker = FakeDocker(listing)
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(resolver.list_packages(BASE, ["BioCsoft", "BioCexp"], REPO / "builder",
                                                    tmp, docker), listing)
        self.assertEqual(docker.calls[0][-3:], ["/builder/resolve.R", "--list=BioCsoft,BioCexp",
                                                "--out=/work/packages.json"])

    def test_invalid_repository_names(self):
        for repos in [[], ["BioC soft"], ["--in=x"], "BioCsoft"]:
            with self.assertRaises(ResolverError):
                resolver.list_packages(BASE, repos, REPO / "builder", ".", FakeDocker({}))


class PullTest(unittest.TestCase):
    def test_retries(self):
        sleeps = []
        docker = FakeDocker(results=[CommandResult(1, "x"), CommandResult(0)])
        resolver.pull(BASE, docker, sleep=sleeps.append)
        self.assertEqual(docker.calls, [["pull", "--quiet", BASE]] * 2)
        self.assertEqual(sleeps, [15])

    def test_gives_up(self):
        docker = FakeDocker(returncode=1)
        with self.assertRaises(ResolverError):
            resolver.pull(BASE, docker, sleep=lambda s: None)
        self.assertEqual(len(docker.calls), resolver.PULL_ATTEMPTS)


class DockerTest(unittest.TestCase):
    def test_streams_output_and_keeps_tail(self):
        stream = io.StringIO()
        result = resolver.Docker("/bin/sh", stream).run(
            ["-c", "for i in $(seq 1 50); do echo line $i; done; exit 3"])
        self.assertEqual(result.returncode, 3)
        self.assertIn("line 1\n", stream.getvalue())
        self.assertTrue(result.tail.startswith("line 11\n"))
        self.assertTrue(result.tail.endswith("line 50\n"))

    def test_quiet(self):
        stream = io.StringIO()
        result = resolver.Docker("/bin/sh", stream).run(["-c", "echo hidden"], quiet=True)
        self.assertEqual((result.returncode, stream.getvalue(), result.tail), (0, "", "hidden\n"))

    def test_timeout_kills(self):
        result = resolver.Docker("/bin/sh", io.StringIO()).run(["-c", "exec sleep 5"], timeout=0.2)
        self.assertNotEqual(result.returncode, 0)

    def test_credentials_are_not_passed(self):
        env = {"PATH": os.environ.get("PATH", ""), "REGISTRY_TOKEN": "s1", "GITHUB_TOKEN": "s2",
               "ACTIONS_RUNTIME_TOKEN": "s3", "MY_SECRET": "s4", "HOME": "/home/x"}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(resolver.docker_env(), {"PATH": env["PATH"], "HOME": "/home/x"})
            stream = io.StringIO()
            resolver.Docker("/bin/sh", stream).run(["-c", "env"])
        self.assertNotIn("s1", stream.getvalue())
        self.assertNotIn("TOKEN", stream.getvalue())


if __name__ == "__main__":
    unittest.main()
