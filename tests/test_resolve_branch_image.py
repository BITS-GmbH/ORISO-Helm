"""Helm #183: deploy the image built from the branch HEAD, pinned by digest.

Two merges seconds apart once left the mutable `:pre-dev` tag on the older
image, and the deploy pinned that older digest. The resolver must pin the
per-commit `sha-<commit>` image, prove its revision label is the expected
commit, and fail loudly when that image is missing."""

import hashlib
import http.server
import importlib.util
import io
import json
import re
from pathlib import Path
import threading
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("resolve_branch_image", ROOT / "scripts" / "resolve_branch_image.py")
resolver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(resolver)

REPOSITORY = "ghcr.io/openresilienceinitiative/oriso-agencyservice"
HEAD = "a827f2c" + "1" * 33
OLDER = "485240f" + "2" * 33
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"


def digest(body: bytes) -> str:
    return "sha256:" + hashlib.sha256(body).hexdigest()


class FakeRegistry:
    """In-memory registry with content-addressed manifests and blobs."""

    def __init__(self):
        self.manifests = {}  # reference (tag or digest) -> (content type, body)
        self.blobs = {}
        self.requests = []

    def add_image(self, tag, revision, *, index=True, platforms=("amd64", "arm64")):
        children = []
        for architecture in platforms:
            label = revision.get(architecture) if isinstance(revision, dict) else revision
            config = json.dumps({"architecture": architecture, "config": {"Labels": {
                "org.opencontainers.image.revision": label}}}).encode()
            self.blobs[digest(config)] = config
            manifest = json.dumps({"schemaVersion": 2, "mediaType": MANIFEST, "config": {
                "mediaType": "application/vnd.oci.image.config.v1+json", "digest": digest(config),
                "size": len(config)}, "layers": []}).encode()
            self.manifests[digest(manifest)] = (MANIFEST, manifest)
            children.append({"mediaType": MANIFEST, "digest": digest(manifest), "size": len(manifest),
                             "platform": {"architecture": architecture, "os": "linux"}})
        if not index:
            self.manifests[tag] = self.manifests[children[0]["digest"]]
            return children[0]["digest"]
        # Build attestations appear as unknown/unknown entries in real GHCR indexes.
        children.append({"mediaType": MANIFEST, "digest": "sha256:" + "e" * 64, "size": 1,
                         "platform": {"architecture": "unknown", "os": "unknown"}})
        body = json.dumps({"schemaVersion": 2, "mediaType": INDEX, "manifests": children}).encode()
        self.manifests[tag] = (INDEX, body)
        self.manifests[digest(body)] = (INDEX, body)
        return digest(body)

    def get(self, path, accept):
        self.requests.append(path)
        kind, reference = path.split("/", 1)
        table = self.manifests if kind == "manifests" else self.blobs
        if reference not in table:
            raise resolver.NotFound(path)
        if kind == "blobs":
            return {}, table[reference]
        content_type, body = table[reference]
        return {"Content-Type": content_type, "Docker-Content-Digest": digest(body)}, body


def run(registry, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = resolver.main(list(argv), registry_factory=lambda host, repository: registry)
    return status, out.getvalue(), err.getvalue()


class ResolveBranchImageTest(unittest.TestCase):
    def test_pins_the_branch_head_image_by_index_digest(self):
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD)
        status, out, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, 0, err)
        self.assertEqual(out, f"{REPOSITORY}@{head}\n")

    def test_mutable_tag_that_lost_the_race_is_reported_and_not_deployed(self):
        # The #183 incident: :pre-dev ended on the older merge.
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD)
        registry.add_image("pre-dev", OLDER)
        status, out, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "pre-dev")
        self.assertEqual(status, 0, err)
        self.assertEqual(out, f"{REPOSITORY}@{head}\n")
        self.assertIn(":pre-dev", err)
        self.assertIn(OLDER, err)

    def test_matching_mutable_tag_is_silent(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", HEAD)
        registry.add_image("dev", HEAD)
        status, _, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "dev")
        self.assertEqual(status, 0, err)
        self.assertEqual(err, "")

    def test_missing_head_image_fails_loudly(self):
        registry = FakeRegistry()
        registry.add_image("pre-dev", OLDER)
        status, out, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "pre-dev")
        self.assertEqual(status, resolver.EXIT_NOT_PUBLISHED)
        self.assertEqual(out, "")
        self.assertIn("sha-a827f2c", err)

    def test_wrong_revision_label_is_refused(self):
        # A short-SHA tag that names a different full commit must not deploy.
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", OLDER)
        status, out, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, resolver.EXIT_WRONG_REVISION)
        self.assertEqual(out, "")
        self.assertIn(OLDER, err)

    def test_every_platform_must_carry_the_revision(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", {"amd64": HEAD, "arm64": OLDER})
        status, _, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, resolver.EXIT_WRONG_REVISION, err)

    def test_single_platform_manifest_is_pinned(self):
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD, index=False, platforms=("amd64",))
        status, out, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, 0, err)
        self.assertEqual(out, f"{REPOSITORY}@{head}\n")

    def test_index_without_runnable_platform_is_refused(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", HEAD, platforms=())
        status, _, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, resolver.EXIT_WRONG_REVISION)
        self.assertIn("no image", err)

    def test_body_that_does_not_match_its_digest_is_refused(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", HEAD)
        content_type, body = registry.manifests["sha-a827f2c"]
        original = registry.get

        def tampered(path, accept):
            headers, data = original(path, accept)
            if path == "manifests/sha-a827f2c":
                headers = {**headers, "Docker-Content-Digest": "sha256:" + "0" * 64}
            return headers, data
        registry.get = tampered
        status, out, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, resolver.EXIT_REGISTRY)
        self.assertEqual(out, "")

    def test_rejects_short_or_invalid_commits_and_tagged_repositories(self):
        registry = FakeRegistry()
        for argv in ((REPOSITORY, "a827f2c"), (REPOSITORY, "A" * 40), (REPOSITORY + ":dev", HEAD),
                     (REPOSITORY + "@sha256:" + "a" * 64, HEAD), ("oriso-agencyservice", HEAD)):
            with self.subTest(argv=argv), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    resolver.main(list(argv), registry_factory=lambda host, repository: registry)
                self.assertEqual(raised.exception.code, 2)
        self.assertEqual(registry.requests, [])


class ResolverFailureModesTest(unittest.TestCase):
    def test_unreadable_mutable_tag_does_not_block_the_verified_head(self):
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD)
        registry.manifests["dev"] = (INDEX, b"not json")
        status, out, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "dev")
        self.assertEqual((status, out), (0, f"{REPOSITORY}@{head}\n"), err)
        self.assertIn("unreadable", err)

    def test_rebuild_of_the_same_commit_is_described_as_such(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", HEAD)
        registry.add_image("dev", HEAD, platforms=("amd64",))
        status, _, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "dev")
        self.assertEqual(status, 0, err)
        self.assertIn("different build of the same commit", err)

    def test_missing_child_behind_an_existing_tag_is_broken_not_pending(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", HEAD)
        _, body = registry.manifests["sha-a827f2c"]
        del registry.manifests[json.loads(body)["manifests"][0]["digest"]]
        status, _, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual(status, resolver.EXIT_REGISTRY, err)

    def test_child_fetched_by_digest_needs_no_digest_header(self):
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD)
        original = registry.get

        def without_header(path, accept):
            headers, data = original(path, accept)
            if path.startswith("manifests/sha256:"):
                headers = {"Content-Type": headers["Content-Type"]}
            return headers, data
        registry.get = without_header
        status, out, err = run(registry, REPOSITORY, HEAD)
        self.assertEqual((status, out), (0, f"{REPOSITORY}@{head}\n"), err)

    def test_malformed_registry_json_exits_with_registry_failure(self):
        registry = FakeRegistry()
        body = json.dumps({"mediaType": INDEX, "manifests": [{"platform": "linux/amd64"}, 7]}).encode()
        registry.manifests["sha-a827f2c"] = (INDEX, body)
        status, _, err = run(registry, REPOSITORY, HEAD)
        # A corrupt index is a content failure (5), not a wrong commit (4).
        self.assertEqual(status, resolver.EXIT_REGISTRY, err)
        self.assertNotIn("Traceback", err)

    def test_non_string_media_type_or_deep_json_is_a_registry_failure(self):
        for body in (json.dumps({"mediaType": {"a": 1}}).encode(), b"[" * 100000 + b"]" * 100000):
            with self.subTest(body=body[:20]):
                registry = FakeRegistry()
                registry.manifests["sha-a827f2c"] = (INDEX, body)
                status, _, err = run(registry, REPOSITORY, HEAD)
                self.assertEqual(status, resolver.EXIT_REGISTRY, err)

    def test_malformed_mutable_tag_never_blocks_the_verified_head(self):
        registry = FakeRegistry()
        head = registry.add_image("sha-a827f2c", HEAD)
        registry.manifests["dev"] = (INDEX, json.dumps({"mediaType": ["x"]}).encode())
        status, out, err = run(registry, REPOSITORY, HEAD, "--mutable-tag", "dev")
        self.assertEqual((status, out), (0, f"{REPOSITORY}@{head}\n"), err)
        self.assertIn("unreadable", err)


class FakeClock:
    """Records sleeps and advances a monotonic clock instead of waiting."""

    def __init__(self, on_sleep=None):
        self.now = 1000.0
        self.sleeps = []
        self.on_sleep = on_sleep

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds
        if self.on_sleep:
            self.on_sleep(len(self.sleeps))


def run_waiting(registry, clock, *argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        status = resolver.main(list(argv), registry_factory=lambda host, repository: registry,
                               sleep=clock.sleep, monotonic=clock.monotonic)
    return status, out.getvalue(), err.getvalue()


class WaitForPublishTest(unittest.TestCase):
    """Frank's decision on #183 (10 Dec): wait up to about 15 minutes, then skip."""

    def test_no_wait_by_default(self):
        clock = FakeClock()
        status, _, _ = run_waiting(FakeRegistry(), clock, REPOSITORY, HEAD)
        self.assertEqual((status, clock.sleeps), (resolver.EXIT_NOT_PUBLISHED, []))

    def test_image_published_while_waiting_is_pinned(self):
        registry = FakeRegistry()
        published = {}

        def publish(count):
            if count == 2:
                published["digest"] = registry.add_image("sha-a827f2c", HEAD)
        clock = FakeClock(publish)
        status, out, err = run_waiting(registry, clock, REPOSITORY, HEAD, "--wait-seconds", "900")
        self.assertEqual((status, out), (0, f"{REPOSITORY}@{published['digest']}\n"), err)
        self.assertEqual(clock.sleeps, [60, 60])
        self.assertIn("not published yet; retrying in 60 s", err)

    def test_gives_up_after_the_wait_and_exits_not_published(self):
        clock = FakeClock()
        status, out, err = run_waiting(FakeRegistry(), clock, REPOSITORY, HEAD, "--wait-seconds", "900")
        self.assertEqual((status, out), (resolver.EXIT_NOT_PUBLISHED, ""))
        self.assertEqual(sum(clock.sleeps), 900)
        self.assertTrue(all(0 < seconds <= 60 for seconds in clock.sleeps))
        self.assertIn("after waiting 900 s", err)

    def test_only_a_missing_image_is_waited_for(self):
        registry = FakeRegistry()
        registry.add_image("sha-a827f2c", OLDER)
        clock = FakeClock()
        status, _, _ = run_waiting(registry, clock, REPOSITORY, HEAD, "--wait-seconds", "900")
        self.assertEqual((status, clock.sleeps), (resolver.EXIT_WRONG_REVISION, []))

    def test_nightly_launcher_allows_the_wait_plus_a_rollout(self):
        launcher = (ROOT / "scripts" / "oriso-dev-deploy-all").read_text(encoding="utf-8")
        minutes = re.search(r'timeout (\d+)m "\$script"', launcher)
        runbook = (ROOT / "runbooks" / "dev-nightly-image-deployment.md").read_text(encoding="utf-8")
        wait = re.search(r"--wait-seconds (\d+)", runbook)
        rollout = re.search(r"rollout status .*--timeout=(\d+)s", runbook)
        self.assertTrue(minutes and wait and rollout)
        # Margin: a few verification rounds at the per-request timeout.
        margin = 10 * resolver.TIMEOUT_SECONDS
        self.assertGreaterEqual(int(minutes.group(1)) * 60, int(wait.group(1)) + int(rollout.group(1)) + margin)

    def test_brief_registry_errors_while_waiting_are_retried(self):
        registry = FakeRegistry()
        published = {}
        original = registry.get

        def flaky(path, accept):
            if len(clock.sleeps) == 1:
                raise resolver.TransientRegistryError("registry answered HTTP 503")
            return original(path, accept)
        registry.get = flaky

        def publish(count):
            if count == 2:
                published["digest"] = registry.add_image("sha-a827f2c", HEAD)
        clock = FakeClock(publish)
        status, out, err = run_waiting(registry, clock, REPOSITORY, HEAD, "--wait-seconds", "900")
        self.assertEqual((status, out), (0, f"{REPOSITORY}@{published['digest']}\n"), err)
        self.assertIn("unreachable", err)

    def test_registry_errors_at_the_deadline_are_failures_not_skips(self):
        registry = FakeRegistry()

        def down(path, accept):
            raise resolver.TransientRegistryError("registry answered HTTP 503")
        registry.get = down
        clock = FakeClock()
        status, _, _ = run_waiting(registry, clock, REPOSITORY, HEAD, "--wait-seconds", "120")
        self.assertEqual((status, sum(clock.sleeps)), (resolver.EXIT_REGISTRY, 120))

    def test_registry_error_on_the_last_check_of_a_missing_image_is_a_skip(self):
        registry = FakeRegistry()
        original = registry.get

        def missing_then_down(path, accept):
            if clock.now - 1000.0 >= 120:
                raise resolver.TransientRegistryError("registry answered HTTP 503")
            return original(path, accept)
        registry.get = missing_then_down
        clock = FakeClock()
        status, _, err = run_waiting(registry, clock, REPOSITORY, HEAD, "--wait-seconds", "120")
        self.assertEqual(status, resolver.EXIT_NOT_PUBLISHED, err)
        self.assertIn("still running, failed or never ran", err)

    def test_wait_must_be_bounded(self):
        for value in ("-1", "3601", "soon"):
            with self.subTest(value=value), redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit) as raised:
                    resolver.main([REPOSITORY, HEAD, "--wait-seconds", value],
                                  registry_factory=lambda host, repository: FakeRegistry())
                self.assertEqual(raised.exception.code, 2)


class BlobHostHandler(http.server.BaseHTTPRequestHandler):
    """Stands in for the separate storage host a registry redirects blobs to."""

    registry = None
    authorizations = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        BlobHostHandler.authorizations.append(self.headers.get("Authorization"))
        headers, body = self.registry.get(self.path.lstrip("/"), "*/*")
        self.send_response(200)
        self.end_headers()
        self.wfile.write(body)


class AnonymousTokenHandler(http.server.BaseHTTPRequestHandler):
    """Minimal registry that demands an anonymous bearer token, like GHCR."""

    registry = None
    blob_host = None
    realm_host = None
    token = "anonymous-pull"
    token_status = 200
    issued = 0

    def log_message(self, *args):
        pass

    def do_GET(self):
        if self.path.startswith("/token?"):
            self.send_response(self.token_status)
            self.end_headers()
            if self.token_status != 200:
                return
            AnonymousTokenHandler.issued += 1
            self.wfile.write(json.dumps({"token": self.token}).encode())
            return
        if self.headers.get("Authorization") != f"Bearer {self.token}":
            self.send_response(401)
            realm = f"http://{self.realm_host or self.headers['Host']}/token"
            self.send_header("WWW-Authenticate",
                             f'Bearer realm="{realm}",service="test",scope="repository:x:pull"')
            self.end_headers()
            return
        prefix = "/v2/openresilienceinitiative/oriso-agencyservice/"
        if self.blob_host and self.path.startswith(prefix + "blobs/"):
            self.send_response(307)
            self.send_header("Location", f"{self.blob_host}/{self.path[len(prefix):]}")
            self.end_headers()
            return
        try:
            headers, body = self.registry.get(self.path[len(prefix):], self.headers.get("Accept"))
        except resolver.NotFound:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        for name, value in headers.items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)


class HttpRegistryTest(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()
        AnonymousTokenHandler.registry = self.registry
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), AnonymousTokenHandler)
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def factory(self, host, repository):
        self.assertEqual((host, repository), ("ghcr.io", "openresilienceinitiative/oriso-agencyservice"))
        return resolver.HttpRegistry(self.base, repository, allow_insecure_for_tests=True)

    def test_anonymous_token_flow_and_missing_tag(self):
        head = self.registry.add_image("sha-a827f2c", HEAD)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = resolver.main([REPOSITORY, HEAD], registry_factory=self.factory)
        self.assertEqual((status, out.getvalue()), (0, f"{REPOSITORY}@{head}\n"), err.getvalue())

        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            status = resolver.main([REPOSITORY, OLDER], registry_factory=self.factory)
        self.assertEqual(status, resolver.EXIT_NOT_PUBLISHED)

    def test_token_is_not_sent_to_the_blob_redirect_host(self):
        blobs = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BlobHostHandler)
        threading.Thread(target=blobs.serve_forever, daemon=True).start()
        self.addCleanup(blobs.server_close)
        self.addCleanup(blobs.shutdown)
        BlobHostHandler.registry, BlobHostHandler.authorizations = self.registry, []
        AnonymousTokenHandler.blob_host = f"http://127.0.0.1:{blobs.server_address[1]}"
        self.addCleanup(setattr, AnonymousTokenHandler, "blob_host", None)
        head = self.registry.add_image("sha-a827f2c", HEAD)
        out = io.StringIO()
        with redirect_stdout(out), redirect_stderr(io.StringIO()):
            status = resolver.main([REPOSITORY, HEAD], registry_factory=self.factory)
        self.assertEqual((status, out.getvalue()), (0, f"{REPOSITORY}@{head}\n"))
        self.assertTrue(BlobHostHandler.authorizations)
        self.assertEqual(set(BlobHostHandler.authorizations), {None})

    def test_foreign_token_endpoint_is_refused(self):
        AnonymousTokenHandler.realm_host = "198.51.100.7"
        self.addCleanup(setattr, AnonymousTokenHandler, "realm_host", None)
        self.registry.add_image("sha-a827f2c", HEAD)
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            status = resolver.main([REPOSITORY, HEAD], registry_factory=self.factory)
        self.assertEqual(status, resolver.EXIT_REGISTRY)
        self.assertIn("unexpected token endpoint", err.getvalue())

    def test_forbidden_token_is_a_failure_not_a_wait(self):
        # GHCR answers 403 on the token endpoint for a missing or private package.
        AnonymousTokenHandler.token_status = 403
        self.addCleanup(setattr, AnonymousTokenHandler, "token_status", 200)
        clock = FakeClock()
        err = io.StringIO()
        with redirect_stdout(io.StringIO()), redirect_stderr(err):
            status = resolver.main([REPOSITORY, HEAD, "--wait-seconds", "900"], registry_factory=self.factory,
                                   sleep=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual((status, clock.sleeps), (resolver.EXIT_REGISTRY, []), err.getvalue())
        self.assertIn("HTTP 403 for the pull token", err.getvalue())

    def test_redirect_to_plain_http_is_refused(self):
        handler = resolver._SafeRedirects(allow_http=False)
        request = urllib.request.Request("https://ghcr.io/v2/x/blobs/sha256:" + "a" * 64)
        with self.assertRaises(resolver.RegistryError):
            handler.redirect_request(request, None, 307, "", {}, "http://storage.example/blob")

    def test_expired_pull_token_is_renewed_during_a_wait(self):
        # Docker Hub anonymous tokens last 300 s; a 900 s wait outlives them.
        AnonymousTokenHandler.issued = 0
        self.addCleanup(setattr, AnonymousTokenHandler, "token", "anonymous-pull")
        published = {}

        def expire_then_publish(count):
            AnonymousTokenHandler.token = f"anonymous-pull-{count}"
            if count == 2:
                published["digest"] = self.registry.add_image("sha-a827f2c", HEAD)
        clock = FakeClock(expire_then_publish)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            status = resolver.main([REPOSITORY, HEAD, "--wait-seconds", "900"], registry_factory=self.factory,
                                   sleep=clock.sleep, monotonic=clock.monotonic)
        self.assertEqual((status, out.getvalue()), (0, f"{REPOSITORY}@{published['digest']}\n"), err.getvalue())
        self.assertEqual(AnonymousTokenHandler.issued, 3)

    def test_plain_http_is_refused_outside_tests(self):
        with self.assertRaises(ValueError):
            resolver.HttpRegistry(self.base, "openresilienceinitiative/oriso-agencyservice")


if __name__ == "__main__":
    unittest.main()
