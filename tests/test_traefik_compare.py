"""Offline checks of scripts/traefik_compare.py (ORISO-Helm#667)."""

import importlib.util
import sys
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "traefik_compare.py"
spec = importlib.util.spec_from_file_location("traefik_compare", SCRIPT)
compare_module = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = compare_module  # dataclasses resolve their module
spec.loader.exec_module(compare_module)


def result(head, body=""):
    return compare_module.parse(head, body)


class TraefikCompareTest(unittest.TestCase):
    def test_parse_keeps_last_status_and_lowercase_headers(self):
        parsed = result("HTTP/1.1 100 Continue\r\n\r\nHTTP/2 301\r\nLocation: https://h/room/\r\n")
        self.assertEqual(parsed.status, 301)
        self.assertEqual(parsed.headers["location"], "https://h/room/")

    def test_probes_are_read_only(self):
        for probe in compare_module.probes("dev.example.org", "realm"):
            self.assertIn(probe.method, {"GET", "HEAD", "OPTIONS"}, probe.name)
            self.assertFalse(any(h.lower().startswith("authorization") for h in probe.headers), probe.name)

    def test_check_flags_wrong_status_header_and_public_synapse_admin(self):
        probes = {p.name: p for p in compare_module.probes("dev.example.org", "realm")}
        bad = result("HTTP/1.1 200 OK\r\n")
        self.assertTrue(compare_module.check(probes["call host redirects into the app"], bad))
        good = result("HTTP/1.1 301 Moved\r\nLocation: https://dev.example.org/room/\r\n")
        self.assertFalse(compare_module.check(probes["call host redirects into the app"], good))
        leak = result("HTTP/1.1 200 OK\r\n", '{"server_version": "1.0"}')
        self.assertTrue(compare_module.check(probes["synapse admin api stays private"], leak))

    def test_compare_reports_differences_but_ignores_forwarded_ports(self):
        traefik = result("HTTP/1.1 301 x\r\nLocation: https://h:30443/a\r\nStrict-Transport-Security: max-age=31536000; includeSubDomains\r\n")
        nginx = result("HTTP/1.1 301 x\r\nLocation: https://h:443/a\r\nStrict-Transport-Security: max-age=31536000; includeSubDomains\r\n")
        self.assertEqual(compare_module.compare(traefik, nginx), [])
        nginx_other = result("HTTP/1.1 200 x\r\n")
        problems = compare_module.compare(traefik, nginx_other)
        self.assertTrue(any(p.startswith("status") for p in problems))
        self.assertTrue(any(p.startswith("strict-transport-security") for p in problems))
        nginx_moved = result("HTTP/1.1 302 x\r\nLocation: https://h/b\r\n")
        self.assertTrue(any(p.startswith("location") for p in compare_module.compare(traefik, nginx_moved)))

    def test_compare_accepts_equivalent_answers(self):
        probes = {p.name: p for p in compare_module.probes("dev.example.org", "realm")}
        # 301 and 308 both redirect permanently; headers on redirects other than Location do not matter.
        traefik = result("HTTP/1.1 301 x\r\nLocation: https://h/a\r\n")
        nginx = result("HTTP/1.1 308 x\r\nLocation: https://h/a\r\nAccess-Control-Allow-Origin: *\r\n")
        self.assertEqual(compare_module.compare(traefik, nginx), [])
        # Both refuse the Synapse admin API, with different codes and headers.
        denied = result("HTTP/1.1 403 x\r\nStrict-Transport-Security: max-age=31536000; includeSubDomains\r\n")
        self.assertEqual(compare_module.compare(denied, result("HTTP/1.1 404 x\r\n")), [])
        # Preflight: 200 and 204 are alike, and a literal "*" makes allow-credentials irrelevant.
        preflight = probes["userservice cors preflight"]
        traefik = result("HTTP/1.1 200 x\r\nAccess-Control-Allow-Origin: *\r\n")
        nginx = result("HTTP/1.1 204 x\r\nAccess-Control-Allow-Origin: *\r\nAccess-Control-Allow-Credentials: true\r\n")
        self.assertEqual(compare_module.compare(traefik, nginx, preflight), [])
        self.assertTrue(compare_module.compare(traefik, nginx))  # 200 vs 204 only for preflights
        # An echoed origin is not the same as nginx's "*".
        echoed = result("HTTP/1.1 200 x\r\nAccess-Control-Allow-Origin: https://other.invalid\r\nAccess-Control-Allow-Credentials: true\r\n")
        self.assertTrue(compare_module.compare(echoed, nginx, preflight))


if __name__ == "__main__":
    unittest.main()
