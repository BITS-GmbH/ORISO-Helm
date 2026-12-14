#!/usr/bin/env python3
"""Print the image built from a branch HEAD as repository@sha256:<index digest>.

Helm #183: deploy scripts resolved the mutable branch tag (`:dev`, `:pre-dev`)
and pinned whatever digest it named. Two publishes seconds apart once left
that tag on the older image, and the deploy reported success with old code.

This resolver ignores the mutable tag for the decision. It reads the per-commit
`sha-<first 7 of commit>` tag that every service publish already pushes (a
rebuild of the same commit moves it, so it is pinned by digest here), checks
the body against its digest, and requires every runnable platform's
`org.opencontainers.image.revision` label to equal the full expected commit.
If the image for that commit is missing or names another commit, it prints
nothing and exits non-zero, so the calling deploy stops before `kubectl`.

With --wait-seconds, a missing HEAD image is re-checked every 60 s until the
limit; only then does it exit 3 (Frank, 10 Dec: wait about 15 minutes, then
skip the service and log it).

Exit codes: 0 pinned, 2 usage, 3 not published yet, 4 wrong or missing
revision, 5 registry or network failure.
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

EXIT_NOT_PUBLISHED = 3
EXIT_WRONG_REVISION = 4
EXIT_REGISTRY = 5

REVISION_LABEL = "org.opencontainers.image.revision"
INDEX_TYPES = {
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
}
MANIFEST_TYPES = {
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
}
ACCEPT_MANIFEST = ", ".join(sorted(INDEX_TYPES | MANIFEST_TYPES))
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# host/path without tag or digest, lowercase as registries require.
REPOSITORY = re.compile(r"(?P<host>[a-z0-9.-]+\.[a-z]{2,}(?::[0-9]+)?)/(?P<path>[a-z0-9._/-]+)")
TIMEOUT_SECONDS = 20
POLL_SECONDS = 60
MAX_WAIT_SECONDS = 3600
# Token endpoints the anonymous flow may use besides the registry host itself.
KNOWN_TOKEN_HOSTS = {"auth.docker.io"}
MAX_DOCUMENT_BYTES = 4 * 1024 * 1024


class NotFound(Exception):
    """The registry has no manifest or blob at this reference."""


class RegistryError(Exception):
    """The registry answered in a way that cannot be trusted or used."""


class TransientRegistryError(RegistryError):
    """Rate limit, server error or expired access: worth retrying while waiting."""


class NoRunnablePlatform(Exception):
    """A well-formed index lists only attestation or unknown-platform entries."""


def _http_failure(error: urllib.error.HTTPError, what: str) -> RegistryError:
    if error.code in (401, 408, 429) or error.code >= 500:
        return TransientRegistryError(f"registry answered HTTP {error.code} for {what}")
    return RegistryError(f"registry answered HTTP {error.code} for {what}")


class _SafeRedirects(urllib.request.HTTPRedirectHandler):
    """Follow blob redirects without leaking the token or downgrading to HTTP."""

    def __init__(self, allow_http: bool):
        super().__init__()
        self.allow_http = allow_http

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urllib.parse.urlsplit(newurl)
        if target.scheme != "https" and not (self.allow_http and target.scheme == "http"):
            raise RegistryError("registry redirected to a non-HTTPS location")
        # The bearer token is added as an unredirected header, so urllib does not copy it here.
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class _NoRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise RegistryError("registry token endpoint redirected")


class HttpRegistry:
    """Registry v2 reads with the anonymous bearer-token flow (GHCR, Docker Hub)."""

    def __init__(self, base_url: str, repository: str, *, allow_insecure_for_tests: bool = False):
        if not base_url.startswith("https://") and not allow_insecure_for_tests:
            raise ValueError("registry access must use HTTPS")
        self.base_url = base_url.rstrip("/")
        self.host = urllib.parse.urlsplit(self.base_url).netloc
        self.repository = repository
        self.allow_http = allow_insecure_for_tests
        self.token: str | None = None
        self.opener = urllib.request.build_opener(_SafeRedirects(allow_insecure_for_tests))
        self.token_opener = urllib.request.build_opener(_NoRedirects())

    def _open(self, url: str, accept: str):
        request = urllib.request.Request(url, headers={"Accept": accept})
        if self.token:
            # Unredirected: never sent to the blob storage host a registry redirects to.
            request.add_unredirected_header("Authorization", f"Bearer {self.token}")
        return self.opener.open(request, timeout=TIMEOUT_SECONDS)

    def _fetch_token(self, challenge: str) -> None:
        if not challenge.lower().startswith("bearer "):
            raise RegistryError("registry requires an unsupported authentication scheme")
        fields = dict(re.findall(r'(\w+)="([^"]*)"', challenge))
        realm = urllib.parse.urlsplit(fields.pop("realm", ""))
        secure = realm.scheme == "https" or (self.allow_http and realm.scheme == "http")
        if not secure or realm.netloc not in {self.host} | KNOWN_TOKEN_HOSTS:
            raise RegistryError("registry named an unexpected token endpoint")
        query = urllib.parse.parse_qsl(realm.query)
        query += [(name, value) for name, value in fields.items() if name == "service"]
        query.append(("scope", f"repository:{self.repository}:pull"))
        url = urllib.parse.urlunsplit(realm._replace(query=urllib.parse.urlencode(query), fragment=""))
        try:
            with self.token_opener.open(url, timeout=TIMEOUT_SECONDS) as answer:
                payload = json.loads(answer.read(MAX_DOCUMENT_BYTES))
        except urllib.error.HTTPError as error:
            # 403/404 here means a missing or private package: not worth waiting for.
            raise _http_failure(error, "the pull token") from None
        except (ValueError, RecursionError):
            raise RegistryError("registry token endpoint did not answer with JSON") from None
        token = payload.get("token") or payload.get("access_token") if isinstance(payload, dict) else None
        if not isinstance(token, str) or not token:
            raise RegistryError("registry returned no pull token")
        self.token = token

    def get(self, path: str, accept: str) -> tuple[dict[str, str], bytes]:
        url = f"{self.base_url}/v2/{self.repository}/{path}"
        for attempt in (1, 2):
            try:
                with self._open(url, accept) as answer:
                    return dict(answer.headers.items()), answer.read(MAX_DOCUMENT_BYTES + 1)
            except urllib.error.HTTPError as error:
                if error.code == 404:
                    raise NotFound(path) from None
                if error.code == 401 and attempt == 1:
                    # First request, or a pull token that expired during a long wait.
                    self.token = None
                    self._fetch_token(error.headers.get("WWW-Authenticate", ""))
                    continue
                raise _http_failure(error, path) from None
        raise RegistryError(f"registry refused {path}")


def registry_for(host: str, repository: str) -> HttpRegistry:
    base = "https://registry-1.docker.io" if host == "docker.io" else f"https://{host}"
    return HttpRegistry(base, repository)


def _document(registry, reference: str, accept: str, *, manifest: bool) -> tuple[str, dict, str]:
    """Fetch a manifest or blob, verify its sha256, and return (digest, json, media type)."""
    headers, body = registry.get(f"{'manifests' if manifest else 'blobs'}/{reference}", accept)
    if len(body) > MAX_DOCUMENT_BYTES:
        raise RegistryError(f"{reference} is larger than expected")
    actual = "sha256:" + hashlib.sha256(body).hexdigest()
    headers = {name.lower(): value for name, value in headers.items()}
    by_digest = bool(DIGEST.fullmatch(reference))
    if by_digest and reference != actual:
        raise RegistryError(f"{reference} does not match its content")
    # A tag lookup must name its digest; a digest lookup is already proven above.
    claimed = headers.get("docker-content-digest", actual if by_digest else "")
    if claimed != actual:
        raise RegistryError(f"{reference} does not match the digest the registry reported")
    try:
        document = json.loads(body)
    except (ValueError, RecursionError):
        raise RegistryError(f"{reference} is not JSON") from None
    if not isinstance(document, dict):
        raise RegistryError(f"{reference} is not a JSON object")
    media_type = document.get("mediaType") or headers.get("content-type", "").split(";")[0].strip()
    if not isinstance(media_type, str):
        raise RegistryError(f"{reference} has an invalid media type")
    return actual, document, media_type


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _revisions(registry, reference: str) -> tuple[str, set[str]]:
    """Return the manifest digest and the revision labels of every runnable platform.

    Only a missing top-level tag raises NotFound. A missing child manifest or
    config blob behind an existing tag is a broken image, not a pending publish."""
    digest, document, media_type = _document(registry, reference, ACCEPT_MANIFEST, manifest=True)
    try:
        return digest, _platform_revisions(registry, reference, document, media_type)
    except NotFound as missing:
        raise RegistryError(f"{reference} refers to missing content {missing}") from None


def _platform_revisions(registry, reference: str, document: dict, media_type: str) -> set[str]:
    if media_type in INDEX_TYPES:
        entries = document.get("manifests")
        if not isinstance(entries, list) or not all(
                isinstance(entry, dict) and isinstance(entry.get("platform", {}), dict) for entry in entries):
            raise RegistryError(f"{reference} is not a valid image index")
        children = [entry for entry in entries
                    if entry.get("platform", {}).get("os") not in (None, "unknown")]
        if not children:
            raise NoRunnablePlatform(f"{reference} lists no image for a real platform")
        manifests = []
        for child in children:
            child_digest = child.get("digest", "")
            if not isinstance(child_digest, str) or not DIGEST.fullmatch(child_digest):
                raise RegistryError(f"{reference} lists an invalid digest")
            manifests.append(_document(registry, child_digest, ACCEPT_MANIFEST, manifest=True)[1])
    elif media_type in MANIFEST_TYPES:
        manifests = [document]
    else:
        raise RegistryError(f"{reference} has unsupported media type {media_type!r}")

    revisions = set()
    for manifest in manifests:
        config_digest = _mapping(manifest.get("config")).get("digest", "")
        if not isinstance(config_digest, str) or not DIGEST.fullmatch(config_digest):
            raise RegistryError(f"{reference} has an invalid config digest")
        config = _document(registry, config_digest, "*/*", manifest=False)[1]
        labels = _mapping(_mapping(config.get("config")).get("Labels"))
        revisions.add(str(labels.get(REVISION_LABEL, "")))
    return revisions


def _wait_seconds(value: str) -> int:
    try:
        seconds = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number of seconds") from None
    if not 0 <= seconds <= MAX_WAIT_SECONDS:
        raise argparse.ArgumentTypeError(f"must be between 0 and {MAX_WAIT_SECONDS}")
    return seconds


def main(argv: list[str] | None = None,
         registry_factory: Callable[[str, str], object] = registry_for,
         sleep: Callable[[float], None] = time.sleep,
         monotonic: Callable[[], float] = time.monotonic) -> int:
    # `python3 -OO` strips docstrings, so do not depend on __doc__ here.
    parser = argparse.ArgumentParser(description="Print the image built from a branch HEAD, pinned by digest.")
    parser.add_argument("repository", help="image repository without tag, e.g. ghcr.io/org/oriso-agencyservice")
    parser.add_argument("commit", help="full 40-character branch HEAD commit the deploy must run")
    parser.add_argument("--mutable-tag", help="branch tag (dev, pre-dev) to compare and report; never deployed")
    parser.add_argument("--wait-seconds", type=_wait_seconds, default=0,
                        help="while the HEAD image is missing, re-check every 60 s for up to this long (max 3600)")
    args = parser.parse_args(argv)

    repository = REPOSITORY.fullmatch(args.repository)
    if not repository:
        parser.error("repository must be host/path without a tag or digest")
    if not COMMIT.fullmatch(args.commit) or args.commit == "0" * 40:
        parser.error("commit must be the full 40-character lowercase commit")
    if args.mutable_tag is not None and not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", args.mutable_tag):
        parser.error("mutable tag is not a valid tag")

    registry = registry_factory(repository["host"], repository["path"])
    commit_tag = f"sha-{args.commit[:7]}"
    deadline = monotonic() + args.wait_seconds
    seen_missing = False
    try:
        while True:
            try:
                digest, revisions = _revisions(registry, commit_tag)
                break
            except (NotFound, TransientRegistryError, OSError, http.client.HTTPException) as error:
                # Keep waiting through a missing image and through brief registry or network
                # trouble; content that fails verification is never retried.
                seen_missing = seen_missing or isinstance(error, NotFound)
                remaining = deadline - monotonic()
                if remaining < 1:
                    # A registry hiccup on the last check does not turn a missing image into a failure.
                    if not seen_missing:
                        raise
                    waited = f" after waiting {args.wait_seconds} s" if args.wait_seconds else ""
                    print(f"No image for {args.commit}{waited}: {args.repository}:{commit_tag} is missing. "
                          "Its publish is still running, failed or never ran; nothing was deployed.",
                          file=sys.stderr)
                    return EXIT_NOT_PUBLISHED
                pause = min(POLL_SECONDS, remaining)
                reason = "not published yet" if isinstance(error, NotFound) else f"unreachable ({error})"
                print(f"{args.repository}:{commit_tag} {reason}; retrying in "
                      f"{pause:.0f} s ({remaining:.0f} s left).", file=sys.stderr)
                sleep(pause)
            except NoRunnablePlatform as error:
                print(f"Refusing {args.repository}:{commit_tag}: {error}.", file=sys.stderr)
                return EXIT_WRONG_REVISION
        if revisions != {args.commit}:
            found = ", ".join(sorted(revision or "<no revision label>" for revision in revisions))
            print(f"Refusing {args.repository}:{commit_tag}: it was built from {found}, "
                  f"not {args.commit}.", file=sys.stderr)
            return EXIT_WRONG_REVISION
    except (RegistryError, OSError, ValueError, http.client.HTTPException) as error:
        print(f"Could not verify {args.repository}: {error}", file=sys.stderr)
        return EXIT_REGISTRY

    if args.mutable_tag:
        # Informational only: the HEAD image is already verified and is what gets printed.
        try:
            mutable_digest, mutable_revisions = _revisions(registry, args.mutable_tag)
            described = ", ".join(sorted(revision or "<no revision label>" for revision in mutable_revisions))
        except (NotFound, NoRunnablePlatform):
            mutable_digest, described = "", "no usable image"
        except Exception as error:  # noqa: BLE001 - informational only, must never block the verified HEAD
            mutable_digest, described = None, f"an unreadable image ({error})"
        if mutable_digest is None or mutable_digest != digest:
            if mutable_digest and mutable_revisions == {args.commit}:
                detail = f"points at a different build of the same commit {args.commit}"
            else:
                detail = f"points at {described}, not the branch HEAD {args.commit}"
            print(f"Note: {args.repository}:{args.mutable_tag} {detail}. "
                  f"Pinning the verified HEAD image (Helm #183).", file=sys.stderr)

    print(f"{args.repository}@{digest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
