import base64
import hashlib
import io
import json
import sys
import unittest
import urllib.error
import urllib.parse
from email.message import Message
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "scripts"))

from bpc import registry  # noqa: E402
from bpc.registry import Registry, RegistryError  # noqa: E402

REF = "ghcr.io/acme/biocpkg-deseq2:RELEASE_3_23"
NAME = "acme/biocpkg-deseq2"
V2 = f"https://ghcr.io/v2/{NAME}"


def digest_of(body):
    return "sha256:" + hashlib.sha256(body).hexdigest()


def as_bytes(obj):
    return json.dumps(obj).encode()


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


class FakeUrlopen:
    """Routes requests by (method, url without query) to queued responses."""

    def __init__(self):
        self.routes = {}
        self.requests = []

    def add(self, method, url, status=200, body=b"", headers=None):
        self.routes.setdefault((method, url), []).append((status, body, headers))

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        url = request.full_url.split("?", 1)[0]
        queue = self.routes.get((request.get_method(), url))
        if not queue:
            status, body, headers = 404, b"", None
        elif len(queue) > 1:
            status, body, headers = queue.pop(0)
        else:
            status, body, headers = queue[0]
        if status >= 400:
            raise urllib.error.HTTPError(request.full_url, status, "error", message(headers),
                                         io.BytesIO(body))
        return FakeResponse(status, body, headers)

    def token_requests(self):
        return [r for r in self.requests if r.full_url.startswith("https://ghcr.io/token")]


def serve_token(fake, name=NAME, token="registry-token", status=200):
    fake.add("GET", "https://ghcr.io/token", status, as_bytes({"token": token}) if status == 200 else b"")


def serve_image(fake, labels, platform=("linux", "amd64"), name=NAME, tag="RELEASE_3_23"):
    config = as_bytes({"architecture": platform[1], "config": {"Labels": labels}})
    manifest = as_bytes({
        "schemaVersion": 2, "mediaType": registry.OCI_MANIFEST,
        "config": {"mediaType": "application/vnd.oci.image.config.v1+json", "digest": digest_of(config)},
        "layers": [],
    })
    index = as_bytes({
        "schemaVersion": 2, "mediaType": registry.OCI_INDEX,
        "manifests": [
            {"digest": "sha256:" + "0" * 64, "platform": {"os": "linux", "architecture": "arm64"}},
            {"digest": digest_of(manifest), "platform": {"os": platform[0], "architecture": platform[1]}},
        ],
    })
    v2 = f"https://ghcr.io/v2/{name}"
    fake.add("GET", f"{v2}/manifests/{tag}", body=index,
             headers={"Content-Type": registry.OCI_INDEX, "Docker-Content-Digest": digest_of(index)})
    fake.add("GET", f"{v2}/manifests/{digest_of(manifest)}", body=manifest,
             headers={"Content-Type": registry.OCI_MANIFEST})
    fake.add("GET", f"{v2}/blobs/{digest_of(config)}", body=config)
    return digest_of(index)


class ParseTest(unittest.TestCase):
    def test_parse_ref(self):
        self.assertEqual(registry.parse_ref(REF), (NAME, "RELEASE_3_23"))
        digest = "sha256:" + "a" * 64
        self.assertEqual(registry.parse_ref(f"ghcr.io/bioconductor/bioconductor@{digest}"),
                         ("bioconductor/bioconductor", digest))

    def test_parse_ref_rejects(self):
        for ref in ["ghcr.io/acme/x", "docker.io/acme/x:1", "ghcr.io/Acme/x:1", "ghcr.io/x:1",
                    "ghcr.io/acme/x:-bad", "ghcr.io/acme/x:1 --rm", None, "ghcr.io/acme/../x:1"]:
            with self.assertRaises(ValueError, msg=ref):
                registry.parse_ref(ref)

    def test_parse_repository(self):
        self.assertEqual(registry.parse_repository("ghcr.io/acme/biocpkg-deseq2"), NAME)
        with self.assertRaises(ValueError):
            registry.parse_repository("ghcr.io/acme/biocpkg-deseq2:release")


class TokenTest(unittest.TestCase):
    def test_anonymous_token_exchange(self):
        fake = FakeUrlopen()
        serve_token(fake)
        digest = serve_image(fake, {})
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", headers={"Docker-Content-Digest": digest})
        Registry(urlopen=fake).index_digest(REF)
        token_request = fake.token_requests()[0]
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(token_request.full_url).query)
        self.assertEqual(query, {"service": ["ghcr.io"], "scope": [f"repository:{NAME}:pull"]})
        self.assertIsNone(token_request.get_header("Authorization"))
        manifest_request = fake.requests[-1]
        self.assertEqual(manifest_request.unredirected_hdrs["Authorization"], "Bearer registry-token")

    def test_token_is_exchanged_with_basic_auth(self):
        fake = FakeUrlopen()
        serve_token(fake, token="exchanged")
        digest = serve_image(fake, {})
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", headers={"Docker-Content-Digest": digest})
        Registry("secret-token", urlopen=fake).index_digest(REF)
        token_request = fake.token_requests()[0]
        expected = "Basic " + base64.b64encode(b"x:secret-token").decode()
        self.assertEqual(token_request.unredirected_hdrs["Authorization"], expected)
        for request in fake.requests[1:]:
            self.assertEqual(request.unredirected_hdrs["Authorization"], "Bearer exchanged")
            self.assertNotIn("Authorization", request.headers)

    def test_token_is_cached_per_repository(self):
        fake = FakeUrlopen()
        serve_token(fake)
        serve_image(fake, {"a": "1"})
        client = Registry(urlopen=fake)
        client.labels(REF)
        client.labels(REF)
        self.assertEqual(len(fake.token_requests()), 1)

    def test_expired_token_is_refreshed_once(self):
        fake = FakeUrlopen()
        serve_token(fake)
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", 401)
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", headers={"Docker-Content-Digest": "sha256:" + "1" * 64})
        self.assertEqual(Registry(urlopen=fake).index_digest(REF), "sha256:" + "1" * 64)
        self.assertEqual(len(fake.token_requests()), 2)

    def test_denied_token_means_absent(self):
        fake = FakeUrlopen()
        serve_token(fake, status=403)
        client = Registry(urlopen=fake)
        self.assertIsNone(client.index_digest(REF))
        self.assertIsNone(client.labels(REF))
        self.assertEqual(client.tags("ghcr.io/acme/biocpkg-deseq2"), [])


class IndexDigestTest(unittest.TestCase):
    def test_head_returns_digest_header(self):
        fake = FakeUrlopen()
        serve_token(fake)
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", headers={"Docker-Content-Digest": "sha256:" + "c" * 64})
        self.assertEqual(Registry(urlopen=fake).index_digest(REF), "sha256:" + "c" * 64)
        accept = fake.requests[-1].get_header("Accept")
        for media_type in registry.INDEX_TYPES + registry.MANIFEST_TYPES:
            self.assertIn(media_type, accept)

    def test_missing_header_falls_back_to_body_digest(self):
        fake = FakeUrlopen()
        serve_token(fake)
        digest = serve_image(fake, {})
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23")
        self.assertEqual(Registry(urlopen=fake).index_digest(REF), digest)

    def test_missing_tag(self):
        fake = FakeUrlopen()
        serve_token(fake)
        self.assertIsNone(Registry(urlopen=fake).index_digest(REF))

    def test_unexpected_status_raises(self):
        fake = FakeUrlopen()
        serve_token(fake)
        fake.add("HEAD", f"{V2}/manifests/RELEASE_3_23", 400)
        with self.assertRaises(RegistryError):
            Registry(urlopen=fake).index_digest(REF)


class LabelsTest(unittest.TestCase):
    def test_labels_of_platform_manifest(self):
        fake = FakeUrlopen()
        serve_token(fake)
        serve_image(fake, {"org.biocpkgcontainers.fingerprint": "f" * 64})
        self.assertEqual(Registry(urlopen=fake).labels(REF),
                         {"org.biocpkgcontainers.fingerprint": "f" * 64})

    def test_single_manifest(self):
        fake = FakeUrlopen()
        serve_token(fake)
        config = as_bytes({"config": {"Labels": {"x": "y"}}})
        manifest = as_bytes({"schemaVersion": 2, "mediaType": registry.DOCKER_MANIFEST,
                             "config": {"digest": digest_of(config)}, "layers": []})
        fake.add("GET", f"{V2}/manifests/RELEASE_3_23", body=manifest,
                 headers={"Content-Type": registry.DOCKER_MANIFEST})
        fake.add("GET", f"{V2}/blobs/{digest_of(config)}", body=config)
        self.assertEqual(Registry(urlopen=fake).labels(REF), {"x": "y"})

    def test_no_labels(self):
        fake = FakeUrlopen()
        serve_token(fake)
        serve_image(fake, None)
        self.assertEqual(Registry(urlopen=fake).labels(REF), {})

    def test_missing_tag_or_platform(self):
        fake = FakeUrlopen()
        serve_token(fake)
        self.assertIsNone(Registry(urlopen=fake).labels(REF))
        serve_image(fake, {"a": "b"}, platform=("linux", "s390x"))
        self.assertIsNone(Registry(urlopen=fake).labels(REF))

    def test_digest_mismatch_raises(self):
        fake = FakeUrlopen()
        serve_token(fake)
        config = as_bytes({"config": {"Labels": {}}})
        manifest = as_bytes({"mediaType": registry.DOCKER_MANIFEST, "config": {"digest": "sha256:" + "9" * 64}})
        fake.add("GET", f"{V2}/manifests/RELEASE_3_23", body=manifest)
        fake.add("GET", f"{V2}/blobs/sha256:{'9' * 64}", body=config)
        with self.assertRaises(RegistryError):
            Registry(urlopen=fake).labels(REF)

    def test_fingerprints(self):
        fake = FakeUrlopen()
        serve_token(fake)
        serve_image(fake, {"org.biocpkgcontainers.fingerprint": "f" * 64})
        serve_image(fake, {"other": "x"}, tag="release")
        refs = [REF, "ghcr.io/acme/biocpkg-deseq2:release", "ghcr.io/acme/biocpkg-deseq2:devel", REF]
        self.assertEqual(Registry(urlopen=fake).fingerprints(refs, workers=4), {
            REF: "f" * 64,
            "ghcr.io/acme/biocpkg-deseq2:release": None,
            "ghcr.io/acme/biocpkg-deseq2:devel": None,
        })


    def test_fingerprint_errors(self):
        fake = FakeUrlopen()
        serve_token(fake)
        serve_image(fake, {"org.biocpkgcontainers.fingerprint": "f" * 64})
        fake.add("GET", f"{V2}/manifests/release", 503)
        refs = [REF, "ghcr.io/acme/biocpkg-deseq2:release"]
        reg = Registry(urlopen=fake, sleep=lambda seconds: None)
        with self.assertRaises(RegistryError):
            reg.fingerprints(refs)
        errors = {}
        self.assertEqual(reg.fingerprints(refs, errors=errors), {REF: "f" * 64})
        self.assertEqual(list(errors), ["ghcr.io/acme/biocpkg-deseq2:release"])
        self.assertIn("503", errors["ghcr.io/acme/biocpkg-deseq2:release"])


class VisibilityTest(unittest.TestCase):
    def test_public(self):
        fake = FakeUrlopen()
        serve_token(fake)
        self.assertTrue(Registry("secret", urlopen=fake).is_public("ghcr.io/acme/biocpkg-deseq2"))
        self.assertIsNone(fake.requests[0].get_header("Authorization"))
        self.assertNotIn("Authorization", fake.requests[0].unredirected_hdrs)

    def test_private(self):
        fake = FakeUrlopen()
        serve_token(fake, status=403)
        self.assertFalse(Registry(urlopen=fake).is_public("ghcr.io/acme/biocpkg-deseq2"))


class TagsTest(unittest.TestCase):
    def test_pagination(self):
        fake = FakeUrlopen()
        serve_token(fake)
        fake.add("GET", f"{V2}/tags/list", body=as_bytes({"name": NAME, "tags": ["a", "b"]}),
                 headers={"Link": f'</v2/{NAME}/tags/list?last=b&n=1000>; rel="next"'})
        fake.add("GET", f"{V2}/tags/list", body=as_bytes({"name": NAME, "tags": ["c"]}))
        self.assertEqual(Registry(urlopen=fake).tags("ghcr.io/acme/biocpkg-deseq2"), ["a", "b", "c"])
        self.assertIn("last=b", fake.requests[-1].full_url)

    def test_absent_repository(self):
        fake = FakeUrlopen()
        serve_token(fake)
        self.assertEqual(Registry(urlopen=fake).tags("ghcr.io/acme/biocpkg-deseq2"), [])

    def test_foreign_link_is_rejected(self):
        fake = FakeUrlopen()
        serve_token(fake)
        fake.add("GET", f"{V2}/tags/list", body=as_bytes({"tags": ["a"]}),
                 headers={"Link": '<https://example.com/v2/x/tags/list?last=a>; rel="next"'})
        with self.assertRaises(RegistryError):
            Registry(urlopen=fake).tags("ghcr.io/acme/biocpkg-deseq2")


class RetryTest(unittest.TestCase):
    def test_server_errors_are_retried(self):
        fake = FakeUrlopen()
        sleeps = []
        fake.add("GET", "https://ghcr.io/token", 503)
        fake.add("GET", "https://ghcr.io/token", 429, headers={"Retry-After": "7"})
        serve_token(fake)
        self.assertTrue(Registry(urlopen=fake, sleep=sleeps.append).is_public("ghcr.io/acme/x"))
        self.assertEqual(sleeps, [2, 7])

    def test_network_errors_are_retried(self):
        calls = []

        def flaky(request, timeout=None):
            calls.append(timeout)
            if len(calls) < 3:
                raise urllib.error.URLError("reset")
            return FakeResponse(200, as_bytes({"token": "t"}))

        self.assertTrue(Registry(urlopen=flaky, sleep=lambda s: None).is_public("ghcr.io/acme/x"))
        self.assertEqual(calls, [registry.TIMEOUT] * 3)

    def test_gives_up(self):
        fake = FakeUrlopen()
        sleeps = []
        fake.add("GET", "https://ghcr.io/token", 502)
        with self.assertRaises(RegistryError):
            Registry(urlopen=fake, sleep=sleeps.append).is_public("ghcr.io/acme/x")
        self.assertEqual(len(fake.requests), registry.ATTEMPTS)
        self.assertEqual(len(sleeps), registry.ATTEMPTS - 1)

    def test_oversized_body_raises(self):
        def huge(request, timeout=None):
            return FakeResponse(200, b"x" * (registry.MAX_BODY + 1))

        with self.assertRaises(RegistryError):
            Registry(urlopen=huge).labels(REF)


if __name__ == "__main__":
    unittest.main()
