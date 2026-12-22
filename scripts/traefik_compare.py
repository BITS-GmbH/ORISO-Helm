#!/usr/bin/env python3
"""Compare the public routes of two ingress controllers for one ORISO host (ORISO-Helm#667).

Sends the same read-only requests (GET, HEAD, OPTIONS and WebSocket upgrades,
no credentials, no logins) to the Traefik address and, optionally, the
ingress-nginx address, with the real host name and SNI, and compares status,
redirect target and the security headers. Live DNS is never changed and no
request carries a body, so neither controller's rate limits are exhausted.

  scripts/traefik_compare.py --domain dev.example.org --traefik 127.0.0.1:443 \
      --nginx 203.0.113.10:443 --realm online-beratung

Exit code 1 when a Traefik expectation fails or the controllers disagree.
Needs curl.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from dataclasses import dataclass, field

# Headers whose value must match between the controllers.
COMPARED_HEADERS = ("location", "strict-transport-security", "permissions-policy",
                    "access-control-allow-origin", "access-control-allow-credentials", "www-authenticate")


@dataclass
class Probe:
    name: str
    path: str
    host: str = "main"          # "main" or "call"
    scheme: str = "https"
    method: str = "GET"
    headers: tuple[str, ...] = ()
    expect: tuple[int, ...] = ()  # accepted Traefik statuses; empty = anything but 5xx/404 from a missing route
    expect_header: dict[str, str] = field(default_factory=dict)  # header -> regex


@dataclass
class Result:
    status: int
    headers: dict[str, str]
    body: str


def probes(domain: str, realm: str) -> list[Probe]:
    ws = ("Connection: Upgrade", "Upgrade: websocket", "Sec-WebSocket-Version: 13",
          "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==")
    hsts = {"strict-transport-security": r"max-age=31536000; includeSubDomains"}
    return [
        Probe("app shell", "/", expect=(200,), expect_header=hsts),
        Probe("http redirects to https", "/service/users", scheme="http", expect=(301, 308),
              expect_header={"location": rf"^https://{re.escape(domain)}(:\d+)?/service/users$"}),
        Probe("keycloak discovery", f"/auth/realms/{realm}/.well-known/openid-configuration", expect=(200,)),
        Probe("admin app", "/admin/", expect=(200, 301, 302, 304)),
        Probe("matrix client versions", "/_matrix/client/versions", expect=(200,)),
        Probe("matrix server discovery", "/.well-known/matrix/server", expect=(200,)),
        Probe("synapse admin api stays private", "/_synapse/admin/v1/server_version",
              expect=(403, 404)),
        Probe("tenant public api", "/service/tenant/public", expect=(200, 401, 403, 404)),
        Probe("userservice cors preflight", "/service/users/data", method="OPTIONS",
              headers=(f"Origin: https://{domain}", "Access-Control-Request-Method: PUT",
                       "Access-Control-Request-Headers: x-tenant-id"),
              expect=(200, 204), expect_header={"access-control-allow-origin": rf"^https://{re.escape(domain)}$"}),
        Probe("livekit jwt cors preflight", "/livekit/jwt/sfu/get", method="OPTIONS",
              headers=(f"Origin: https://{domain}", "Access-Control-Request-Method: POST"),
              expect=(200, 204), expect_header={"access-control-allow-origin": rf"^https://{re.escape(domain)}$"}),
        Probe("livekit signaling websocket", "/livekit/sfu/rtc", headers=ws, expect=(101, 400, 401, 403)),
        Probe("element call config", "/config.json", expect=(200,)),
        Probe("call host redirects into the app", "/any", host="call", expect=(301,),
              expect_header={"location": rf"^https://{re.escape(domain)}/room/$"}),
        Probe("legacy room link", "/sessions/x/room/y", expect=(301,),
              expect_header={"location": r"^https://acme"}),
        Probe("direct media download blocked", "/_matrix/media/v3/download/x/y", expect=(403, 404)),
        Probe("health dashboard", "/health/", expect=(200, 401)),
        Probe("signoz bare path", "/signoz", expect=(301, 302, 404)),
    ]


def run(probe: Probe, domain: str, address: str, http_port: int = 80) -> Result:
    host = domain if probe.host == "main" else f"acme{domain}"
    ip, _, port = address.rpartition(":")
    if probe.scheme == "http":
        port = str(http_port)
    command = ["curl", "-sk", "--http1.1", "-o", "-", "-D", "/dev/stderr", "--max-time", "6",
               "-X", probe.method, "--resolve", f"{host}:{port}:{ip}",
               f"{probe.scheme}://{host}:{port}{probe.path}"]
    for header in probe.headers:
        command += ["-H", header]
    proc = subprocess.run(command, capture_output=True, text=True, errors="replace", check=False)
    return parse(proc.stderr, proc.stdout)


def parse(head: str, body: str) -> Result:
    statuses = re.findall(r"^HTTP/\S+ (\d{3})", head, re.M)
    headers = {k.lower(): v.strip() for k, v in re.findall(r"^([A-Za-z0-9-]+):[ \t]*(.*)$", head, re.M)}
    return Result(int(statuses[-1]) if statuses else 0, headers, body[:2000])


def check(probe: Probe, result: Result) -> list[str]:
    problems = []
    if probe.expect and result.status not in probe.expect:
        problems.append(f"status {result.status}, expected {probe.expect}")
    if not probe.expect and (result.status == 0 or result.status >= 500):
        problems.append(f"status {result.status}")
    for header, pattern in probe.expect_header.items():
        if not re.search(pattern, result.headers.get(header, "")):
            problems.append(f"{header}={result.headers.get(header)!r} does not match {pattern!r}")
    if probe.name == "synapse admin api stays private" and "server_version" in result.body:
        problems.append("Synapse admin API answered publicly")
    return problems


# Status pairs that browsers treat alike: permanent redirects (Traefik answers GET with
# 301, nginx with 308), refusals, and preflight answers (Traefik 200, nginx 204).
EQUIVALENT_STATUSES = ({301, 308}, {403, 404})
EQUIVALENT_PREFLIGHT = {200, 204}


def same_status(traefik: int, nginx: int, method: str = "GET") -> bool:
    if traefik == nginx:
        return True
    if method == "OPTIONS" and {traefik, nginx} <= EQUIVALENT_PREFLIGHT:
        return True
    return any({traefik, nginx} <= pair for pair in EQUIVALENT_STATUSES)


def compare(traefik: Result, nginx: Result, probe: Probe | None = None) -> list[str]:
    problems = []
    if not same_status(traefik.status, nginx.status, probe.method if probe else "GET"):
        problems.append(f"status traefik={traefik.status} nginx={nginx.status}")
    headers = COMPARED_HEADERS
    if 300 <= traefik.status < 400 and 300 <= nginx.status < 400:
        headers = ("location",)  # headers on a redirect are never used by the browser
    elif traefik.status >= 400 and nginx.status >= 400:
        headers = ("www-authenticate",)
    if traefik.headers.get("access-control-allow-origin") == "*" == nginx.headers.get("access-control-allow-origin"):
        # With a literal "*" browsers refuse credentials whatever allow-credentials says.
        headers = tuple(h for h in headers if h != "access-control-allow-credentials")
    for header in headers:
        left, right = traefik.headers.get(header), nginx.headers.get(header)
        if header == "location" and left and right:
            # Ports differ when one controller is reached through a port-forward.
            left, right = re.sub(r":\d+/", "/", left), re.sub(r":\d+/", "/", right)
        if left != right:
            problems.append(f"{header} traefik={left!r} nginx={right!r}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--domain", required=True, help="public host, e.g. dev.example.org")
    parser.add_argument("--traefik", required=True, help="IP:PORT of Traefik's HTTPS entry point")
    parser.add_argument("--nginx", help="IP:PORT of ingress-nginx's HTTPS entry point, to compare")
    parser.add_argument("--traefik-http-port", type=int, default=80, help="Traefik's plain HTTP port on the same IP")
    parser.add_argument("--nginx-http-port", type=int, default=80, help="ingress-nginx's plain HTTP port on the same IP")
    parser.add_argument("--realm", default="online-beratung", help="Keycloak realm")
    args = parser.parse_args(argv)

    failed = 0
    for probe in probes(args.domain, args.realm):
        result = run(probe, args.domain, args.traefik, args.traefik_http_port)
        problems = check(probe, result)
        if args.nginx:
            problems += compare(result, run(probe, args.domain, args.nginx, args.nginx_http_port), probe)
        failed += bool(problems)
        print(f"{'FAIL' if problems else 'ok  '} {probe.name:38} {result.status}" + "".join(f"\n       {p}" for p in problems))
    print(f"\n{failed} probe(s) failed" if failed else "\nall probes passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
