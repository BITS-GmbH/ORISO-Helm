#!/usr/bin/env python3
"""Real EICAR proof for the Dev media scanner (ORISO-Helm#672, ADR-019).

The render guards (`render_media_scanner*_test.py`) prove what the chart
writes. They cannot prove that the written pipeline actually stops a virus:
every earlier test mocked ClamAV. This test runs the pipeline for real, with
the files the Dev overlay deploys:

  * the matrix-content-scanner and ClamAV images, by the digests that
    `values-dev.yaml` renders,
  * `config.yaml` and `scan.py` exactly as the chart renders them for Dev
    (only the homeserver URL points at a local stand-in for Synapse),
  * the users, groups, dropped capabilities, read-only root filesystem,
    memory limits, command and arguments of the rendered pod.

Then it asks the scanner for files the way the Frontend does
(`src/services/mediaContentScanner.ts`): POST `download_encrypted` with a bearer
token, so the scanner fetches over authenticated media. One difference: the
Frontend seals the request body for the scanner's public key; this test sends
the same `file` object unsealed, which the scanner accepts as well. Checks:

  1. A clean PDF and a clean DOCX are released unchanged.
  2. A DOCX carrying the EICAR test string is blocked with
     MCS_MEDIA_NOT_CLEAN, and ClamAV (not the MIME allowlist) is what found it.
  3. With ClamAV stopped, a clean file is blocked (fail-closed).
  4. That outage verdict is not cached: once ClamAV is back, the same clean
     file is released.

Needs Docker. It never contacts a cluster. A missing Docker fails when
ORISO_REQUIRE_MEDIA_SCANNER_DOCKER=1 (as in CI) instead of passing silently.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
import zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import yaml  # noqa: E402

from render_media_scanner_test import (  # noqa: E402
    CHART_DIR,
    build_minimal_chart,
    get,
    render,
)

DEV_VALUES = os.path.join(CHART_DIR, "values-dev.yaml")
SERVER_NAME = "scanner-test.invalid"
MOCK_HOMESERVER_PORT = 8008
CLAMD_READY_SECONDS = 240
SCANNER_READY_SECONDS = 90

# The EICAR anti-virus test string, assembled at run time so this file is not
# itself flagged by a developer's virus scanner. It is harmless by design.
EICAR = (
    "X5O!P%@AP[4\\PZX54(P^)7CC)7}$"
    + "EICAR-STANDARD-ANTIVIRUS-TEST-FILE!$H+H*"
).encode("ascii")

MOCK_HOMESERVER = r'''
import http.server, os, sys, urllib.parse
ROOT = "/media"
class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if not path.startswith("/_matrix/client/v1/media/download/"):
            self.send_response(404)
            self.end_headers()
            return
        # Like Synapse's authenticated media: no forwarded token, no file.
        if self.headers.get("Authorization") != "Bearer scanner-test":
            self.send_response(401)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"errcode":"M_MISSING_TOKEN"}')
            return
        media_id = path.rstrip("/").rsplit("/", 1)[-1]
        path = os.path.join(ROOT, os.path.basename(media_id))
        if not os.path.isfile(path):
            self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"errcode":"M_NOT_FOUND"}')
            return
        with open(path, "rb") as handle:
            body = handle.read()
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *args):
        pass
http.server.ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
'''

CLAMD_PING = r'''
import socket, sys
try:
    with socket.create_connection(("127.0.0.1", int(sys.argv[1])), 3) as s:
        s.sendall(b"zPING\0")
        sys.exit(0 if s.recv(16).startswith(b"PONG") else 1)
except OSError:
    sys.exit(1)
'''


DOCKER_TIMEOUT_SECONDS = 300

# Requests go to 127.0.0.1 directly, never through an HTTP(S)_PROXY from the
# developer's environment.
URL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def docker(*args: str, check: bool = True,
           timeout: float = DOCKER_TIMEOUT_SECONDS) -> subprocess.CompletedProcess:
    # Bounded, so a stalled Docker daemon fails the proof with a message (and
    # cleanup still runs) instead of hanging until the CI step is killed.
    result = subprocess.run(["docker", *args], capture_output=True, text=True,
                            check=False, timeout=timeout)
    if check and result.returncode:
        raise AssertionError("docker %s failed (%d): %s" % (
            " ".join(args[:2]), result.returncode, result.stderr.strip()[-2000:]))
    return result


def docker_memory(quantity: str) -> str:
    """Kubernetes memory quantity (e.g. 2Gi, 512Mi, 2G, 2147483648) in bytes."""
    units = {None: 1, "k": 10**3, "M": 10**6, "G": 10**9, "T": 10**12,
             "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40}
    match = re.fullmatch(r"(\d+)(k|M|G|T|Ki|Mi|Gi|Ti)?", str(quantity))
    assert match, "unsupported memory quantity %r" % quantity
    return "%db" % (int(match.group(1)) * units[match.group(2)])


def hardening_flags(pod_context: dict, container: dict) -> list[str]:
    """Docker flags for the rendered pod and container securityContext."""
    context = {**pod_context, **container.get("securityContext", {})}
    user = str(context["runAsUser"])
    if "runAsGroup" in context:
        user += ":%d" % context["runAsGroup"]
    flags = ["--user", user]
    if "fsGroup" in pod_context:
        flags += ["--group-add", str(pod_context["fsGroup"])]
    for capability in context.get("capabilities", {}).get("drop", []):
        flags += ["--cap-drop", capability]
    if context.get("allowPrivilegeEscalation") is False:
        flags += ["--security-opt", "no-new-privileges"]
    if context.get("readOnlyRootFilesystem"):
        flags.append("--read-only")
    limit = container.get("resources", {}).get("limits", {}).get("memory")
    if limit:
        # Same value for --memory-swap: otherwise Docker grants as much swap
        # again, and a runner with swap would hide an OOM the pod would hit
        # (Kubernetes nodes run without swap).
        flags += ["--memory", docker_memory(limit), "--memory-swap", docker_memory(limit)]
    return flags


def docker_available() -> bool:
    if shutil.which("docker") is None:
        return False
    return docker("info", check=False).returncode == 0


def b64_unpadded(data: bytes, urlsafe: bool = False) -> str:
    encoded = base64.urlsafe_b64encode(data) if urlsafe else base64.b64encode(data)
    return encoded.decode("ascii").rstrip("=")


def encrypt_attachment(plaintext: bytes, media_id: str) -> tuple[bytes, dict]:
    """Matrix v2 attachment encryption (AES-256-CTR), as the Frontend sends it."""
    key = os.urandom(32)
    iv = os.urandom(8) + b"\0" * 8
    ciphertext = subprocess.run(
        ["openssl", "enc", "-aes-256-ctr", "-nosalt", "-K", key.hex(), "-iv", iv.hex()],
        input=plaintext,
        capture_output=True,
        check=True,
    ).stdout
    assert len(ciphertext) == len(plaintext)
    file_info = {
        "v": "v2",
        "url": "mxc://%s/%s" % (SERVER_NAME, media_id),
        "key": {
            "kty": "oct",
            "alg": "A256CTR",
            "ext": True,
            "k": b64_unpadded(key, urlsafe=True),
            "key_ops": ["encrypt", "decrypt"],
        },
        "iv": b64_unpadded(iv),
        "hashes": {"sha256": b64_unpadded(hashlib.sha256(ciphertext).digest())},
    }
    return ciphertext, file_info


def minimal_pdf() -> bytes:
    return (
        b"%PDF-1.4\n1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        b"2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        b"3 0 obj<</Type/Page/Parent 2 0 R/MediaBox[0 0 200 200]>>endobj\n"
        b"trailer<</Root 1 0 R>>\n%%EOF\n"
    )


def minimal_docx(extra: dict[str, bytes] | None = None) -> bytes:
    """A small Word file; `extra` adds parts, e.g. an embedded EICAR payload."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/'
            'vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        archive.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/'
            '2006/relationships/officeDocument" Target="word/document.xml"/>'
            "</Relationships>",
        )
        archive.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
            "<w:body><w:p><w:r><w:t>Hallo</w:t></w:r></w:p></w:body></w:document>",
        )
        for name, data in (extra or {}).items():
            archive.writestr(name, data)
    return buffer.getvalue()


def container_spec(deployment: dict, name: str) -> dict:
    containers = deployment["spec"]["template"]["spec"]["containers"]
    return next(container for container in containers if container["name"] == name)


class ScannerStack:
    """The Dev scanner pod, rebuilt from the rendered chart with plain Docker."""

    def __init__(self, workdir: str, documents: list[dict]) -> None:
        self.workdir = workdir
        self.suffix = uuid.uuid4().hex[:8]
        self.netns = "mcs-netns-" + self.suffix
        self.clamav = "mcs-clamav-" + self.suffix
        self.scanner = "mcs-scanner-" + self.suffix
        self.port = 0  # chosen by Docker in start()

        configmap = get(documents, "ConfigMap", "media-scanner-config")
        deployment = get(documents, "Deployment", "media-scanner")
        self.scanner_spec = container_spec(deployment, "content-scanner")
        self.clamav_spec = container_spec(deployment, "clamav")
        self.pod_context = deployment["spec"]["template"]["spec"]["securityContext"]
        self.clamav_port = self.clamav_spec["ports"][0]["containerPort"]

        config = yaml.safe_load(configmap["data"]["config.yaml"])
        # The only deviation from Dev: a local stand-in answers for Synapse.
        config["download"]["base_homeserver_url"] = "http://127.0.0.1:%d" % MOCK_HOMESERVER_PORT
        self.allowed_mimetypes = config["scan"]["allowed_mimetypes"]

        self.config_dir = self._dir("config")
        self.scripts_dir = self._dir("scripts")
        self.crypto_dir = self._dir("crypto")
        self.media_dir = self._dir("media")
        self.mock_dir = self._dir("mock")
        self._write(self.config_dir, "config.yaml", yaml.safe_dump(config), 0o444)
        self._write(self.scripts_dir, "scan.py", configmap["data"]["scan.py"], 0o555)
        self._write(self.scripts_dir, "ai-check.py", configmap["data"]["ai-check.py"], 0o555)
        # Same shape as the Dev Secret: base64 text of 32 random bytes.
        self._write(self.crypto_dir, "request-secret", base64.b64encode(os.urandom(32)).decode(), 0o444)
        self._write(self.mock_dir, "homeserver.py", MOCK_HOMESERVER, 0o444)
        self._write(self.mock_dir, "clamd_ping.py", CLAMD_PING, 0o444)

    def _dir(self, name: str) -> str:
        path = os.path.join(self.workdir, name)
        os.makedirs(path)
        os.chmod(path, 0o755)
        return path

    @staticmethod
    def _write(directory: str, name: str, body: str, mode: int) -> None:
        path = os.path.join(directory, name)
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        os.chmod(path, mode)

    def add_media(self, media_id: str, data: bytes) -> None:
        path = os.path.join(self.media_dir, media_id)
        with open(path, "wb") as handle:
            handle.write(data)
        os.chmod(path, 0o444)

    # -- lifecycle -------------------------------------------------------

    def start(self) -> None:
        image = self.scanner_spec["image"]
        # Network namespace owner, also serving the stand-in homeserver.
        docker(
            "run", "-d", "--name", self.netns,
            # Docker picks a free host port; read back below (no bind race).
            "-p", "127.0.0.1::8080",
            "--user", "1000:1000",
            "-v", "%s:/mock:ro" % self.mock_dir,
            "-v", "%s:/media:ro" % self.media_dir,
            "--entrypoint", "python",
            image, "/mock/homeserver.py", str(MOCK_HOMESERVER_PORT),
        )
        published = docker("port", self.netns, "8080/tcp").stdout.split()[0]
        self.port = int(published.rsplit(":", 1)[1])
        self.start_clamav()
        self.wait_for_clamd()

        command = [
            "run", "-d", "--name", self.scanner, "--network", "container:" + self.netns,
            *hardening_flags(self.pod_context, self.scanner_spec),
            # The pod's emptyDir; owned like fsGroup would make it.
            "--tmpfs", "/tmp/mcs:uid=%d,gid=%d,mode=0770" % (
                self.pod_context["runAsUser"],
                self.pod_context.get("fsGroup", self.pod_context.get("runAsGroup", 0))),
            "-v", "%s:/config:ro" % self.config_dir,
            "-v", "%s:/scripts:ro" % self.scripts_dir,
            "-v", "%s:/crypto:ro" % self.crypto_dir,
        ]
        # Kubernetes `command` replaces the image ENTRYPOINT and `args` its
        # CMD; Docker's `--entrypoint` takes one word, the rest follows the image.
        pod_command = self.scanner_spec.get("command")
        if pod_command:
            command += ["--entrypoint", pod_command[0], image, *pod_command[1:]]
        else:
            command.append(image)
        command += self.scanner_spec.get("args", [])
        docker(*command)
        self.wait_for_scanner()

    def start_clamav(self) -> None:
        docker(
            "run", "-d", "--name", self.clamav,
            "--network", "container:" + self.netns,
            *hardening_flags(self.pod_context, self.clamav_spec),
            # Scan with the baked-in signatures only: every CI run updating
            # from shared runner IPs would risk the ClamAV CDN's rate limit.
            "-e", "CLAMAV_NO_FRESHCLAMD=true",
            "--entrypoint", self.clamav_spec["command"][0],
            self.clamav_spec["image"],
            *self.clamav_spec["command"][1:],
            *self.clamav_spec.get("args", []),
        )

    def stop_clamav(self) -> None:
        docker("rm", "-f", self.clamav)

    def clamd_answers(self, timeout: float = 15) -> bool:
        try:
            result = docker(
                "exec", self.netns, "python", "/mock/clamd_ping.py", str(self.clamav_port),
                check=False, timeout=timeout,
            )
        except subprocess.TimeoutExpired:
            return False
        return result.returncode == 0

    def wait_for_clamd(self) -> None:
        deadline = time.monotonic() + CLAMD_READY_SECONDS
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            # A PONG that only arrives after the deadline does not count.
            if self.clamd_answers(timeout=max(1.0, min(15.0, remaining))) and (
                    time.monotonic() <= deadline):
                return
            time.sleep(3)
        raise AssertionError("clamd did not answer within %ds:\n%s" % (
            CLAMD_READY_SECONDS, self.logs(self.clamav)[-4000:]))

    def wait_for_scanner(self) -> None:
        url = "http://127.0.0.1:%d/_matrix/media_proxy/unstable/public_key" % self.port
        deadline = time.monotonic() + SCANNER_READY_SECONDS
        while time.monotonic() < deadline:
            try:
                with URL_OPENER.open(url, timeout=5) as response:
                    if response.status == 200:
                        return
            except (urllib.error.URLError, OSError):
                pass
            time.sleep(2)
        raise AssertionError("scanner did not become ready:\n%s" % self.logs(self.scanner)[-4000:])

    def logs(self, name: str) -> str:
        """Full container log (stdout and stderr), so assertions never miss a
        line; callers shorten it only for error messages."""
        try:
            result = docker("logs", name, check=False, timeout=30)
        except subprocess.TimeoutExpired:
            return "(docker logs %s timed out)" % name
        return result.stdout + result.stderr

    def stop(self) -> list[str]:
        """Remove every container; return the ones that could not be removed."""
        failures = []
        for name in (self.scanner, self.clamav, self.netns):
            try:
                result = docker("rm", "-f", name, check=False, timeout=60)
            except subprocess.TimeoutExpired:
                failures.append("%s: docker rm timed out" % name)
                continue
            if result.returncode and "No such container" not in result.stderr:
                failures.append("%s: %s" % (name, result.stderr.strip()[-300:]))
        return failures

    # -- requests --------------------------------------------------------

    def download_encrypted(self, file_info: dict) -> tuple[int, bytes]:
        request = urllib.request.Request(
            "http://127.0.0.1:%d/_matrix/media_proxy/unstable/download_encrypted" % self.port,
            data=json.dumps({"file": file_info}).encode("utf-8"),
            # Like the Frontend: a bearer token makes the scanner fetch over
            # the authenticated media route (/_matrix/client/v1/media/...).
            headers={"Content-Type": "application/json", "Authorization": "Bearer scanner-test"},
            method="POST",
        )
        try:
            with URL_OPENER.open(request, timeout=120) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as error:
            return error.code, error.read()


def put_encrypted(stack: ScannerStack, plaintext: bytes) -> dict:
    media_id = uuid.uuid4().hex
    ciphertext, file_info = encrypt_attachment(plaintext, media_id)
    stack.add_media(media_id, ciphertext)
    return file_info


def assert_released(stack: ScannerStack, plaintext: bytes, label: str) -> dict:
    file_info = put_encrypted(stack, plaintext)
    status, body = stack.download_encrypted(file_info)
    assert status == 200, "%s was not released (%d): %r\n%s" % (
        label, status, body[:300], stack.logs(stack.scanner)[-4000:])
    # The encrypted route returns the ciphertext the client then decrypts.
    assert hashlib.sha256(body).digest() == base64.b64decode(
        file_info["hashes"]["sha256"] + "=="), "%s came back altered" % label
    return file_info


def assert_blocked(stack: ScannerStack, file_info: dict, label: str) -> dict:
    status, body = stack.download_encrypted(file_info)
    assert status == 403, "%s was not blocked (%d): %r" % (label, status, body[:300])
    payload = json.loads(body)
    assert payload.get("reason") == "MCS_MEDIA_NOT_CLEAN", (
        "%s blocked for the wrong reason: %r" % (label, payload))
    return payload


def run(stack: ScannerStack) -> None:
    for mimetype in (
        "application/pdf",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    ):
        assert mimetype in stack.allowed_mimetypes, (
            "Dev allowlist no longer contains %s; update this test with it" % mimetype)

    # 1. Clean files pass.
    assert_released(stack, minimal_pdf(), "clean PDF")
    assert_released(stack, minimal_docx(), "clean DOCX")
    print("ok: clean PDF and DOCX are released")

    # 2. EICAR inside an allowed type: ClamAV, not the allowlist, must stop it.
    infected = put_encrypted(stack, minimal_docx({"word/media/eicar.com": EICAR}))
    assert_blocked(stack, infected, "EICAR DOCX")
    logs = stack.logs(stack.scanner)
    # scan.py logs `clamav: <reply> FOUND -> block`; ClamAV names EICAR
    # `Eicar-Signature`, `Eicar-Test-Signature` or `Win.Test.EICAR_HDB-1`.
    assert re.search(r"clamav: .*eicar.*FOUND -> block", logs, re.IGNORECASE), (
        "the EICAR file was blocked, but not by ClamAV:\n%s" % logs[-4000:])
    # The pinned scanner logs an allowlist rejection with this exact phrase.
    assert "MIME type for file is forbidden" not in logs, (
        "the MIME allowlist blocked the EICAR DOCX:\n%s" % logs[-4000:])
    print("ok: EICAR DOCX is blocked by ClamAV (MCS_MEDIA_NOT_CLEAN)")

    # 3. ClamAV unreachable: a clean file is blocked, never released unscanned.
    stack.stop_clamav()
    outage_file = put_encrypted(stack, minimal_pdf() + b"%" + uuid.uuid4().hex.encode() + b"\n")
    assert_blocked(stack, outage_file, "clean PDF during a ClamAV outage")
    assert "clamd unreachable" in stack.logs(stack.scanner), (
        "the outage block did not come from the fail-closed scan script")
    print("ok: with ClamAV down a clean file is blocked (fail-closed)")

    # 4. The outage verdict (exit 2) is not cached.
    stack.start_clamav()
    stack.wait_for_clamd()
    status, body = stack.download_encrypted(outage_file)
    assert status == 200, (
        "the clean file stayed blocked after ClamAV recovered (%d): %r" % (status, body[:300]))
    print("ok: after ClamAV recovers the same clean file is released (outage not cached)")


def _exit_on_sigterm(signum, frame):  # noqa: ARG001
    # Turn `timeout`/`kill` into SystemExit so `finally` removes the containers.
    raise SystemExit(128 + signum)


def main() -> int:
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    if sys.flags.optimize:
        # `python -O` strips every assert below and would report green.
        print("FAIL: run without -O / PYTHONOPTIMIZE; the checks are asserts", file=sys.stderr)
        return 1
    if not docker_available():
        message = "Docker is not available; the real EICAR proof did not run"
        if os.environ.get("ORISO_REQUIRE_MEDIA_SCANNER_DOCKER") == "1":
            print("FAIL: " + message, file=sys.stderr)
            return 1
        print("SKIP: " + message)
        return 0
    if shutil.which("openssl") is None:
        print("FAIL: openssl is required to encrypt the test attachments", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory() as temporary:
        chart = os.path.join(temporary, "chart")
        build_minimal_chart(chart)
        documents = render(chart, DEV_VALUES)
        workdir = os.path.join(temporary, "stack")
        os.makedirs(workdir)
        stack = ScannerStack(workdir, documents)
        try:
            stack.start()
            run(stack)
        finally:
            # Reported after the test result, so a cleanup problem never hides
            # an earlier failure, but a leftover container never reads as green.
            leftovers = stack.stop()
            if leftovers:
                print("FAIL: test containers were not removed:\n  " + "\n  ".join(leftovers),
                      file=sys.stderr)
        if leftovers:
            return 1
    print("media scanner EICAR proof passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
