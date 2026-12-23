#!/usr/bin/env python3
"""Offline regression checks for the external Dev controller's configuration record."""
import json
from pathlib import Path
import subprocess
import sys
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[1]
CHECK = ROOT / "scripts/check_dev_ingress_tls.py"
BASE = yaml.safe_load((ROOT / "runbooks/dev-ingress-tls.yaml").read_text())["data"]


def readback(text):
    return subprocess.run([sys.executable, str(CHECK)], input=text, capture_output=True,
                          text=True, timeout=10)


class DevTlsTest(unittest.TestCase):
    def test_baseline_and_stricter_configurations(self):
        self.assertEqual(set(BASE), {"ssl-protocols", "ssl-ciphers", "ssl-session-tickets",
                                     "hsts", "hsts-max-age"})
        self.assertEqual(BASE["ssl-protocols"], "TLSv1.2 TLSv1.3")
        self.assertEqual(BASE["hsts"], "true")
        self.assertEqual(BASE["hsts-max-age"], "31536000")
        self.assertEqual(BASE["ssl-session-tickets"], "false")
        allowed = {"ECDHE-" + identity + "-" + suite for identity in ("RSA", "ECDSA")
                   for suite in ("AES128-GCM-SHA256", "AES256-GCM-SHA384", "CHACHA20-POLY1305")}
        self.assertEqual(set(BASE["ssl-ciphers"].split(":")), allowed)
        for change in [{}, {"ssl-protocols": "TLSv1.3", "ssl-ciphers": ""},
                       {"hsts-max-age": "63072000"}, {"ssl-ciphers": sorted(allowed)[0]}]:
            result = readback(json.dumps({**BASE, **change}))
            self.assertEqual(result.returncode, 0)
            self.assertIn("fields only", result.stdout)

    def test_missing_and_unapproved_fields(self):
        for key in BASE:
            other = BASE.copy()
            del other[key]
            result = readback(json.dumps(other))
            self.assertEqual(result.returncode, 1, key)
            self.assertIn(key, result.stdout)
            result = readback(json.dumps({**BASE, key: "unexpected-value"}))
            self.assertEqual(result.returncode, 1, key)
            self.assertIn(key, result.stdout)
            self.assertNotIn("unexpected-value", result.stdout)

    def test_rejects_bad_input_without_echo(self):
        for text in ['{"hsts":"true","hsts":"true"}', '[1]', '{"hsts":true}',
                     '{"other":"private-marker"}', 'private-marker', " " * 4097]:
            result = readback(text)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn("private-marker", result.stdout + result.stderr)

    def test_explicit_controls(self):
        for key, value in [("hsts-max-age", "31535999"), ("hsts-max-age", "-31536000"),
                           ("ssl-protocols", "TLSv1.2"), ("hsts", "false"),
                           ("ssl-session-tickets", "true"), ("ssl-ciphers", BASE["ssl-ciphers"] + ":")]:
            result = readback(json.dumps({**BASE, key: value}))
            self.assertEqual(result.returncode, 1)
            self.assertIn(key, result.stdout)


if __name__ == "__main__":
    unittest.main()
