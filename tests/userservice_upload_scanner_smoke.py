#!/usr/bin/env python3
"""Exercise the Dev upload sidecar offline with the same benign fixtures as the media gate.

Run this after pulling the chart's pinned ClamAV image. No port is published. Only the
test disables signature updates so that no external service is contacted during the run.
"""
from pathlib import Path
import re
import struct
import sys
import signal
import subprocess
import tempfile
import uuid

from media_scanner_eicar_test import EICAR, hardening_flags, minimal_docx, minimal_pdf, _exit_on_sigterm
from render_userservice_upload_scanner_test import DEV, SCANNER, pod, render


def docker(*args, data=b"", timeout=60, check=True):
    return subprocess.run(["docker", *args], input=data, capture_output=True,
                          timeout=timeout, check=check)


def run_command(spec, container):
    command = container["command"]
    return ["--network", "none", "--pull", "never",
            *hardening_flags(spec["securityContext"], container),
            "--entrypoint", command[0]]


def verdict(name, payload):
    chunks = [payload[n:n + 8192] for n in range(0, len(payload), 8192)]
    request = (b"zINSTREAM\0" + b"".join(struct.pack("!I", len(chunk)) + chunk
                                         for chunk in chunks) + bytes(4))
    return docker("exec", "-i", name, "nc", "-w", "10", "127.0.0.1", "3310",
                  data=request, timeout=20).stdout


def test_local_upload_scanner():
    docs = render(DEV)
    spec = pod(docs)["spec"]
    init, = spec["initContainers"]
    scanner = spec["containers"][1]
    name = "oriso-upload-scan-" + uuid.uuid4().hex
    with tempfile.TemporaryDirectory() as folder:
        root = Path(folder)
        db = root / "db"
        db.mkdir()
        # The parent stays private. Only the throwaway database is mounted writable.
        db.chmod(0o777)
        config = root / "clamd.conf"
        config.write_text(docs["ConfigMap", SCANNER]["data"]["clamd.conf"] + "\n")
        config.chmod(0o444)
        docker("run", "--rm", *run_command(spec, init), "-v", f"{db}:/bootstrap",
               init["image"], *init["command"][1:], timeout=120)
        assert (db / "main.cvd").is_file()
        try:
            docker("run", "-d", "--name", name, *run_command(spec, scanner),
                   "--tmpfs", "/tmp:rw,nosuid,nodev,size=256m,mode=1777",
                   "--tmpfs", "/var/log/clamav:rw,nosuid,nodev,size=32m,mode=1777",
                   "-v", f"{db}:/var/lib/clamav", "-v", f"{config}:/etc/clamav/clamd.conf:ro",
                   "-e", "CLAMAV_NO_FRESHCLAMD=true", scanner["image"])
            docker("exec", name, "clamdscan", "--ping=120:1", timeout=150)
            docker("exec", name, *scanner["livenessProbe"]["exec"]["command"])
            lines = docker("exec", name, "netstat", "-ln").stdout.splitlines()
            listeners = [line.split()[3] for line in lines if line.startswith(b"tcp")]
            assert listeners == [b"127.0.0.1:3310"], "Expected one loopback-only listener"
            assert verdict(name, minimal_pdf()) == b"stream: OK\0"
            for payload in [EICAR, minimal_docx({"word/sample.txt": EICAR})]:
                assert re.fullmatch(rb"stream: [A-Za-z0-9_.() -]{1,200} FOUND\x00",
                                    verdict(name, payload)), "Expected a blocked test fixture"
            assert verdict(name, minimal_docx()) == b"stream: OK\0"
            print("PASS local scanner, loopback only, PDF and DOCX accepted, both test fixtures blocked")
        finally:
            result = docker("rm", "-f", name, check=False)
            if result.returncode and b"No such container" not in result.stderr:
                raise RuntimeError("Could not remove the temporary scanner " + name)


if __name__ == "__main__":
    if sys.flags.optimize:
        raise SystemExit("Run without -O so the checks cannot be skipped")
    signal.signal(signal.SIGTERM, _exit_on_sigterm)
    test_local_upload_scanner()
