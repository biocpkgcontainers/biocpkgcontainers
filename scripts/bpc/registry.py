"""Read-only client for the ghcr.io registry API."""

import base64
import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .fingerprint import LABEL

HOST = "ghcr.io"
BASE_URL = f"https://{HOST}"
TIMEOUT = 30
ATTEMPTS = 5
MAX_BODY = 16 * 1024 * 1024
MAX_PAGES = 1000

OCI_INDEX = "application/vnd.oci.image.index.v1+json"
DOCKER_LIST = "application/vnd.docker.distribution.manifest.list.v2+json"
OCI_MANIFEST = "application/vnd.oci.image.manifest.v1+json"
DOCKER_MANIFEST = "application/vnd.docker.distribution.manifest.v2+json"
INDEX_TYPES = (OCI_INDEX, DOCKER_LIST)
MANIFEST_TYPES = (OCI_MANIFEST, DOCKER_MANIFEST)

_NAME = r"[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*(?:/[a-z0-9]+(?:(?:\.|_|__|-+)[a-z0-9]+)*)+"
_REF_RE = re.compile(
    rf"^{re.escape(HOST)}/(?P<name>{_NAME})"
    r"(?::(?P<tag>[A-Za-z0-9_][A-Za-z0-9._-]{0,127}))?"
    r"(?:@(?P<digest>sha256:[0-9a-f]{64}))?$"
)
_REPOSITORY_RE = re.compile(rf"^{re.escape(HOST)}/(?P<name>{_NAME})\Z")
_DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}\Z")
_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="?next"?')
_RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
_MISSING_STATUSES = frozenset({401, 403, 404})


class RegistryError(RuntimeError):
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
            raise RegistryError(f"invalid JSON from registry: {exc}") from None


def parse_ref(ref):
    """(name, reference) of 'ghcr.io/<name>:<tag>' or 'ghcr.io/<name>@<digest>'."""
    match = _REF_RE.fullmatch(ref or "") if isinstance(ref, str) else None
    if not match or not (match["tag"] or match["digest"]):
        raise ValueError(f"not a ghcr.io image reference: {ref!r}")
    return match["name"], match["digest"] or match["tag"]


def parse_repository(repository):
    """Name of 'ghcr.io/<owner>/<name>'."""
    match = _REPOSITORY_RE.fullmatch(repository or "") if isinstance(repository, str) else None
    if not match:
        raise ValueError(f"not a ghcr.io repository: {repository!r}")
    return match["name"]


class Registry:
    def __init__(self, token=None, *, urlopen=urllib.request.urlopen, sleep=time.sleep):
        self._token = token or None
        self._urlopen = urlopen
        self._sleep = sleep
        self._tokens = {}
        self._lock = threading.Lock()

    def index_digest(self, ref):
        """Digest of the manifest or index a reference points to; None if it does not exist."""
        name, reference = parse_ref(ref)
        response = self._v2(name, f"manifests/{reference}", accept=INDEX_TYPES + MANIFEST_TYPES,
                            method="HEAD")
        if response is None:
            return None
        digest = response.headers.get("docker-content-digest")
        if not digest:
            response = self._v2(name, f"manifests/{reference}", accept=INDEX_TYPES + MANIFEST_TYPES)
            if response is None:
                return None
            digest = "sha256:" + hashlib.sha256(response.body).hexdigest()
        if not _DIGEST_RE.match(digest):
            raise RegistryError(f"unexpected digest for {ref}: {digest!r}")
        return digest

    def labels(self, ref, platform="linux/amd64"):
        """Labels of the image for a platform; None if the reference does not exist."""
        name, reference = parse_ref(ref)
        manifest = self._manifest(name, reference)
        if manifest is None:
            return None
        if _media_type(manifest) in INDEX_TYPES:
            digest = _platform_digest(manifest, platform)
            if digest is None:
                return None
            manifest = self._manifest(name, digest)
            if manifest is None:
                return None
        config_digest = (manifest.get("config") or {}).get("digest")
        if not isinstance(config_digest, str) or not _DIGEST_RE.match(config_digest):
            raise RegistryError(f"{ref} has no image config")
        blob = self._v2(name, f"blobs/{config_digest}")
        if blob is None:
            return None
        _verify(blob.body, config_digest)
        config = blob.json()
        if not isinstance(config, dict):
            raise RegistryError(f"image config of {ref} is not an object")
        return dict((config.get("config") or {}).get("Labels") or {})

    def is_public(self, repository):
        """Whether anonymous pulls are allowed."""
        name = parse_repository(repository)
        response = self._fetch(_token_url(name))
        return response.status == 200

    def fingerprints(self, refs, workers=16, errors=None):
        """{ref: fingerprint label or None} for every reference.

        With an `errors` dict, a reference whose lookup fails is left out of the
        result and its error message is stored in `errors` instead of raised.
        """
        unique = list(dict.fromkeys(refs))

        def lookup(ref):
            try:
                return self.labels(ref), None
            except (RegistryError, OSError) as exc:
                if errors is None:
                    raise
                return None, str(exc)

        result = {}
        with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            for ref, (found, error) in zip(unique, pool.map(lookup, unique)):
                if error is None:
                    result[ref] = (found or {}).get(LABEL)
                else:
                    errors[ref] = error
        return result

    def tags(self, repository):
        """Every tag of a repository; [] if it does not exist."""
        name = parse_repository(repository)
        path = "tags/list?n=1000"
        result = []
        for _ in range(MAX_PAGES):
            response = self._v2(name, path)
            if response is None:
                return result
            result.extend(response.json().get("tags") or [])
            path = _next_path(response.headers.get("link"), name)
            if path is None:
                return result
        raise RegistryError(f"too many tag pages for {repository}")

    def _manifest(self, name, reference):
        response = self._v2(name, f"manifests/{reference}", accept=INDEX_TYPES + MANIFEST_TYPES)
        if response is None:
            return None
        if _DIGEST_RE.match(reference):
            _verify(response.body, reference)
        manifest = response.json()
        if not isinstance(manifest, dict):
            raise RegistryError(f"manifest {name}:{reference} is not an object")
        manifest.setdefault("mediaType", response.headers.get("content-type", "").split(";")[0])
        return manifest

    def _v2(self, name, path, accept=(), method="GET"):
        """Authenticated registry request; None when the name or reference does not exist."""
        url = f"{BASE_URL}/v2/{name}/{path}"
        headers = {"Accept": ", ".join(accept)} if accept else {}
        for fresh in (False, True):
            bearer = self._bearer(name, fresh)
            if bearer is None:
                return None
            response = self._fetch(url, method=method, headers=headers,
                                   authorization=f"Bearer {bearer}")
            if response.status == 401 and not fresh:
                continue
            if response.status in _MISSING_STATUSES:
                return None
            if response.status != 200:
                raise RegistryError(f"{method} {url} returned {response.status}")
            return response
        return None

    def _bearer(self, name, fresh):
        with self._lock:
            if not fresh and name in self._tokens:
                return self._tokens[name]
        authorization = None
        if self._token:
            basic = base64.b64encode(f"x:{self._token}".encode("utf-8")).decode("ascii")
            authorization = f"Basic {basic}"
        response = self._fetch(_token_url(name), authorization=authorization)
        if response.status in _MISSING_STATUSES:
            return None
        if response.status != 200:
            raise RegistryError(f"token request for {name} returned {response.status}")
        token = response.json().get("token")
        if not isinstance(token, str) or not token:
            raise RegistryError(f"token response for {name} has no token")
        with self._lock:
            self._tokens[name] = token
        return token

    def _fetch(self, url, method="GET", headers=None, authorization=None):
        request = urllib.request.Request(url, method=method, headers=dict(headers or {}))
        request.add_header("User-Agent", "biocpkgcontainers")
        if authorization:
            # Unredirected: blob downloads redirect to a signed URL on another host.
            request.add_unredirected_header("Authorization", authorization)
        error = None
        for attempt in range(ATTEMPTS):
            if attempt:
                self._sleep(_backoff(attempt, error))
            try:
                with self._urlopen(request, timeout=TIMEOUT) as response:
                    body = response.read(MAX_BODY + 1)
                    if len(body) > MAX_BODY:
                        raise RegistryError(f"response from {url} is larger than {MAX_BODY} bytes")
                    return Response(response.status, _headers(response.headers), body)
            except urllib.error.HTTPError as exc:
                exc.close()
                if exc.code not in _RETRY_STATUSES:
                    return Response(exc.code, _headers(exc.headers))
                error = exc
            except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
                error = exc
        raise RegistryError(f"{method} {url} failed after {ATTEMPTS} attempts: {error}")


def _token_url(name):
    query = urllib.parse.urlencode({"service": HOST, "scope": f"repository:{name}:pull"})
    return f"{BASE_URL}/token?{query}"


def _headers(message):
    if message is None:
        return {}
    return {key.lower(): value for key, value in message.items()}


def _backoff(attempt, error):
    retry_after = getattr(error, "headers", None) and error.headers.get("Retry-After")
    if retry_after and retry_after.isdigit():
        return min(int(retry_after), 60)
    return min(2 ** attempt, 30)


def _media_type(manifest):
    return manifest.get("mediaType") or ""


def _platform_digest(index, platform):
    os_name, _, rest = platform.partition("/")
    architecture, _, variant = rest.partition("/")
    for entry in index.get("manifests") or []:
        wanted = entry.get("platform") or {}
        if wanted.get("os") != os_name or wanted.get("architecture") != architecture:
            continue
        if variant and wanted.get("variant") != variant:
            continue
        digest = entry.get("digest")
        if isinstance(digest, str) and _DIGEST_RE.match(digest):
            return digest
    return None


def _verify(body, digest):
    actual = "sha256:" + hashlib.sha256(body).hexdigest()
    if actual != digest:
        raise RegistryError(f"content digest {actual} does not match {digest}")


def _next_path(link, name):
    """Path of the next tags page from a Link header, relative to /v2/<name>/."""
    match = _LINK_NEXT_RE.search(link or "")
    if not match:
        return None
    url = urllib.parse.urljoin(BASE_URL, match.group(1))
    parsed = urllib.parse.urlsplit(url)
    prefix = f"/v2/{name}/"
    if parsed.scheme != "https" or parsed.netloc != HOST or not parsed.path.startswith(prefix):
        raise RegistryError(f"unexpected pagination link: {link!r}")
    path = parsed.path[len(prefix):]
    return f"{path}?{parsed.query}" if parsed.query else path
