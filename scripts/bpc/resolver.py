"""Run builder/resolve.R inside a base image."""

import collections
import json
import os
import re
import subprocess
import sys
import threading
import time
from dataclasses import dataclass
from pathlib import Path

DEFAULT_MAX_INSTALL = 2500
RESOLVE_TIMEOUT = 3600
PULL_ATTEMPTS = 3
TAIL_LINES = 40

IMAGE_REF_RE = re.compile(
    r"^[a-z0-9][a-z0-9.-]*(?::[0-9]+)?(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)+"
    r"(?::[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?(?:@sha256:[0-9a-f]{64})?$"
)
REPO_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9]*\Z")
_SENSITIVE_ENV_RE = re.compile(r"TOKEN|SECRET|PASSWORD", re.IGNORECASE)


class ResolverError(RuntimeError):
    pass


@dataclass
class CommandResult:
    returncode: int
    tail: str = ""


class Docker:
    """Runs the docker CLI, streaming its output and keeping the last lines for error messages."""

    def __init__(self, executable="docker", stream=None):
        self.executable = executable
        self.stream = stream or sys.stdout

    def run(self, args, *, timeout=None, quiet=False):
        process = subprocess.Popen(
            [self.executable, *args], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, text=True, errors="replace", env=docker_env(),
        )
        timer = threading.Timer(timeout, process.kill) if timeout else None
        if timer:
            timer.start()
        tail = collections.deque(maxlen=TAIL_LINES)
        try:
            for line in process.stdout:
                tail.append(line)
                if not quiet:
                    self.stream.write(line)
                    self.stream.flush()
            returncode = process.wait()
        finally:
            if timer:
                timer.cancel()
            process.stdout.close()
        return CommandResult(returncode, "".join(tail))


def docker_env():
    """Environment for the docker CLI, without credentials of the calling workflow."""
    return {key: value for key, value in os.environ.items() if not _SENSITIVE_ENV_RE.search(key)}


def check_image_ref(ref):
    if not isinstance(ref, str) or not IMAGE_REF_RE.fullmatch(ref):
        raise ResolverError(f"invalid image reference: {ref!r}")
    return ref


def pull(base_ref, docker=None, attempts=PULL_ATTEMPTS, sleep=None):
    docker = docker or Docker()
    sleep = sleep or time.sleep
    check_image_ref(base_ref)
    result = None
    for attempt in range(attempts):
        if attempt:
            sleep(15 * attempt)
        result = docker.run(["pull", "--quiet", base_ref])
        if result.returncode == 0:
            return
    raise ResolverError(f"docker pull {base_ref} failed:\n{result.tail}")


def resolve(base_ref, items, builder_dir, workdir, max_install=DEFAULT_MAX_INSTALL, docker=None):
    """Locks for {"key", "spec"} items, resolved in base_ref; see resolve.R for the format."""
    check_image_ref(base_ref)
    _check_items(items)
    if not isinstance(max_install, int) or isinstance(max_install, bool) or max_install < 1:
        raise ResolverError(f"invalid max_install: {max_install!r}")
    work = _mount_source(workdir, create=True)
    (work / "items.json").write_text(json.dumps({"items": items}), encoding="utf-8")
    return _run(docker, base_ref, builder_dir, work, "locks.json",
                ["--in=/work/items.json", f"--max-install={max_install}"])


def list_packages(base_ref, repos, builder_dir, workdir, docker=None):
    """{"bioc_version", "packages": [{"package", "version"}]} of the named repositories."""
    check_image_ref(base_ref)
    if not isinstance(repos, (list, tuple)) or not repos \
            or not all(isinstance(r, str) and REPO_NAME_RE.fullmatch(r) for r in repos):
        raise ResolverError(f"invalid repository names: {repos!r}")
    work = _mount_source(workdir, create=True)
    return _run(docker, base_ref, builder_dir, work, "packages.json",
                [f"--list={','.join(repos)}"])


def _run(docker, base_ref, builder_dir, work, output, options):
    docker = docker or Docker()
    builder = _mount_source(builder_dir)
    target = work / output
    target.unlink(missing_ok=True)
    args = [
        "run", "--rm",
        "-v", f"{builder}:/builder:ro",
        "-v", f"{work}:/work",
        base_ref,
        "Rscript", "/builder/resolve.R", *options, f"--out=/work/{output}",
    ]
    result = docker.run(args, timeout=RESOLVE_TIMEOUT)
    if result.returncode != 0:
        raise ResolverError(f"resolve.R failed in {base_ref} with status {result.returncode}:\n"
                            f"{result.tail}")
    try:
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ResolverError(f"resolve.R wrote no readable {output}: {exc}") from None
    if not isinstance(data, dict):
        raise ResolverError(f"{output} is not a JSON object")
    return data


def _check_items(items):
    if not isinstance(items, list):
        raise ResolverError("items must be a list")
    keys = set()
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("key"), str) \
                or not isinstance(item.get("spec"), dict):
            raise ResolverError(f"invalid resolver item: {item!r}")
        if item["key"] in keys:
            raise ResolverError(f"duplicate resolver item key: {item['key']}")
        keys.add(item["key"])


def _mount_source(path, create=False):
    resolved = Path(path).resolve()
    if create:
        resolved.mkdir(parents=True, exist_ok=True)
    if not resolved.is_dir():
        raise ResolverError(f"not a directory: {resolved}")
    # docker -v splits its argument on ':'.
    if ":" in str(resolved):
        raise ResolverError(f"path cannot be mounted: {resolved}")
    return resolved
