#!/usr/bin/env python3
"""Compare the five public Dev ingress policy fields with the approved profile offline.

Only field names can appear in the report. No host discovery, traffic or cluster access.
"""
import json
from pathlib import Path
import sys

import yaml


PROFILE = Path(__file__).resolve().parents[1] / "runbooks/dev-ingress-tls.yaml"


def check(projection):
    baseline = yaml.safe_load(PROFILE.read_text())["data"]
    if not isinstance(projection, dict) or set(projection) - set(baseline):
        raise ValueError("use the five-field projection only")
    if any(not isinstance(value, str) for value in projection.values()):
        raise ValueError("expected ConfigMap strings")
    protocols = projection.get("ssl-protocols", "").split()
    errors = []
    if sorted(protocols) not in [sorted(baseline["ssl-protocols"].split()), ["TLSv1.3"]]:
        errors.append("ssl-protocols")
    if "TLSv1.2" in protocols:
        allowed = set(baseline["ssl-ciphers"].split(":"))
        suites = projection.get("ssl-ciphers", "").split(":")
        if not set(suites) <= allowed or len(set(suites)) != len(suites):
            errors.append("ssl-ciphers")
    for field in ("ssl-session-tickets", "hsts"):
        if projection.get(field) != baseline[field]:
            errors.append(field)
    age = projection.get("hsts-max-age", "")
    if not age.isascii() or not age.isdecimal() or len(age) > 10 or int(age) < int(baseline["hsts-max-age"]):
        errors.append("hsts-max-age")
    return errors


def reject_duplicates(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("duplicate key")
    return fields


def main():
    try:
        text = sys.stdin.read(4097)
        if len(text) > 4096:
            raise ValueError("oversized input")
        errors = check(json.loads(text, object_pairs_hook=reject_duplicates))
    except (OSError, ValueError, RecursionError, yaml.YAMLError):
        print("INCOMPLETE Dev TLS configuration. Supply only the documented JSON projection.")
        return 2
    if errors:
        print("CHECK " + ", ".join(errors))
        return 1
    print("PASS Dev configuration fields only. Running controller and client acceptance still required.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
