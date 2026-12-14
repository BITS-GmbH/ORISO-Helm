#!/usr/bin/env python3
"""Keep the ingress access log path-only in the chart and the Dev runbooks (Helm#637).

Dev's public traffic goes through an external ingress-nginx controller that
the chart does not manage (``nginxController.enabled: false``). Its
configuration record is runbooks/dev-ingress-controller.md, and
runbooks/dev-ingress-http2.md holds the patch that applies the format. The
chart's own controller ConfigMap carries the reviewed path-only format.

Magic-link and password-reset tokens travel as query parameters, so a format
that logs ``$request``, ``$request_uri`` or ``$args`` writes them to the log.
This test fails when the copies drift apart, or when any of them logs a
variable outside the reviewed allowlist (query string, client address,
cookies, headers, regex captures and other request identifiers).

Every occurrence of the key in the repository must be one this test reads:
an unread copy (another file, another spelling of a kubectl command, a second
code block) fails instead of passing unchecked.

Out of scope: the NGINX error log. On upstream errors NGINX writes the client
address and the full request line there, independent of this format; how the
controller's error log is collected and retained is an operator decision.
"""

import json
import os
import re
import shlex
import textwrap
import unittest
from pathlib import Path

import yaml

from render_ingress_snippet_shutdown_chart_test import SHUTDOWN, settings
from render_signoz_dev_observability_test import by_key, render

ROOT = Path(__file__).resolve().parents[1]
CHART_CONFIGMAP = ROOT / "templates/nginx/ingress-nginx-controller-configmap.yaml"
CONTROLLER_RUNBOOK = ROOT / "runbooks/dev-ingress-controller.md"
PATCH_RUNBOOK = ROOT / "runbooks/dev-ingress-http2.md"
RUNBOOKS = (CONTROLLER_RUNBOOK, PATCH_RUNBOOK)
CONTROLLER_SECTION = "## ConfigMap `ingress-nginx/ingress-nginx-controller`"

KEY = "log-format-upstream"
# Every variable the reviewed format may log. An allowlist, because the
# leaking variables are open-ended ($arg_*, $cookie_*, $http_*,
# $sent_http_location, $upstream_http_*, $proxy_protocol_addr, regex captures
# such as $1, ...). nginx lowercases variable names, so names are compared in
# lower case.
ALLOWED = {
    "time_local",
    "time_iso8601",
    "request_method",
    "uri",
    "server_protocol",
    "status",
    "body_bytes_sent",
    "bytes_sent",
    "request_length",
    "request_time",
    "proxy_upstream_name",
    "proxy_alternative_upstream_name",
    "upstream_addr",
    "upstream_status",
    "upstream_response_time",
    "upstream_response_length",
    "req_id",
}
REQUIRED = {"uri", "status", "req_id"}
# Digits included, so numeric regex captures ($1) are extracted and rejected.
VARIABLE = re.compile(r"\$\{?([A-Za-z0-9_]+)")
# Fenced code blocks, also indented ones inside list items.
FENCE = re.compile(r"^([ \t]*)(`{3,}|~{3,})([^\n]*)\n(.*?)^[ \t]*\2[ \t]*$", re.S | re.M)
# A prose mention of the key name carries no value.
PROSE_MENTION = f"`{KEY}`"
# .worktrees holds nested git worktrees (other checkouts), not this tree.
SKIPPED_DIRS = {".git", ".worktrees", "tests", "__pycache__", "node_modules"}


def variables(log_format: str) -> list[str]:
    return [name.lower() for name in VARIABLE.findall(log_format)]


def offending_variables(log_format: str) -> list[str]:
    return [name for name in variables(log_format) if name not in ALLOWED]


def chart_format() -> str:
    """Read the YAML scalar from the template; it must be literal and defined once."""
    template = CHART_CONFIGMAP.read_text(encoding="utf-8")
    lines = template.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip().startswith(f"{KEY}:")]
    if len(starts) != 1 or template.count(KEY) != 1:
        raise AssertionError(f"{KEY} must be defined exactly once in {CHART_CONFIGMAP.name}")
    start = starts[0]
    indent = len(lines[start]) - len(lines[start].lstrip())
    block = [lines[start]]
    for line in lines[start + 1 :]:
        # Blank lines belong to a block scalar; the value ends at the next key.
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            break
        block.append(line)
    text = "\n".join(block)
    if "{{" in text:
        raise AssertionError(f"{KEY} in the chart must stay a literal value")
    return yaml.safe_load(text)[KEY]


def yaml_values(body: str) -> list[str]:
    """Every value of KEY in a YAML block, at any depth, duplicates included."""
    values = []
    pending = [node for node in yaml.compose_all(body, Loader=yaml.SafeLoader) if node]
    while pending:
        node = pending.pop()
        if isinstance(node, yaml.MappingNode):
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode) and key.value == KEY:
                    if not isinstance(value, yaml.ScalarNode):
                        raise AssertionError(f"{KEY} must be a plain string")
                    values.append(value.value)
                pending.append(value)
        elif isinstance(node, yaml.SequenceNode):
            pending.extend(node.value)
    return values


def json_values(document: str) -> list[str]:
    """Every value of KEY in a JSON patch, duplicates included."""
    values = []

    def collect(pairs):
        values.extend(value for key, value in pairs if key == KEY)
        return dict(pairs)

    json.loads(document, object_pairs_hook=collect)
    return values


def single_quoted(body: str, position: int) -> bool:
    return any(span.start() < position < span.end() for span in re.finditer(r"'[^']*'", body))


def shell_values(body: str, where: str) -> list[str]:
    """Every value of KEY a shell block writes through a JSON argument."""
    for match in re.finditer(re.escape(KEY), body):
        # Single quotes keep the shell from expanding $uri and friends to "".
        if not single_quoted(body, match.start()):
            raise AssertionError(f"{where}: the {KEY} patch must pass its JSON in single quotes")
    lexer = shlex.shlex(body, posix=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    values = []
    for token in lexer:
        if KEY not in token:
            continue
        document = re.sub(r"^(?:--patch|-p)=", "", token)
        try:
            values.extend(json_values(document))
        except json.JSONDecodeError as error:
            raise AssertionError(f"{where}: cannot read the {KEY} value from {token!r}: {error}")
    return values


def runbook_values(path: Path) -> list[tuple[str, str]]:
    """(block label, value) for every KEY value in a runbook's code blocks.

    Fails when the file mentions the key anywhere this function cannot read,
    so no copy an operator might apply escapes the checks.
    """
    text = path.read_text(encoding="utf-8")
    values = []
    for block in FENCE.finditer(text):
        body = textwrap.dedent(block.group(4))
        if KEY not in body:
            continue
        line = text.count("\n", 0, block.start()) + 1
        language = block.group(3).strip().lower()
        where = f"{path.name}:{line}"
        if language in ("yaml", "yml"):
            found = yaml_values(body)
            label = "yaml"
        else:
            found = shell_values(body, where)
            label = "patch"
        if len(found) != body.count(KEY):
            raise AssertionError(f"{where}: the block mentions {KEY} in a form this test cannot read")
        values.extend((f"{label} {where}", value) for value in found)
    unread = text.count(KEY) - text.count(PROSE_MENTION) - len(values)
    if unread:
        raise AssertionError(f"{path.name}: {unread} mention(s) of {KEY} outside a readable code block")
    return values


def controller_section_values() -> list[str]:
    """The values in the yaml blocks of the controller runbook's ConfigMap section."""
    text = CONTROLLER_RUNBOOK.read_text(encoding="utf-8")
    if CONTROLLER_SECTION not in text:
        raise AssertionError(f"{CONTROLLER_RUNBOOK.name} lost the heading {CONTROLLER_SECTION!r}")
    section = re.split(r"^## ", text.split(CONTROLLER_SECTION, 1)[1], maxsplit=1, flags=re.M)[0]
    return [
        value
        for block in FENCE.finditer(section)
        if block.group(3).strip().lower() in ("yaml", "yml")
        for value in yaml_values(textwrap.dedent(block.group(4)))
    ]


def rendered_formats() -> list[tuple[str, str]]:
    """The value the chart renders, with snippets allowed and with the snippet shutdown."""
    profiles = (
        ("default", (), ("--set", "nginxController.enabled=true")),
        ("dev with snippet shutdown", ("values-dev.yaml",), (*settings(), *SHUTDOWN)),
    )
    formats = []
    for name, overlays, arguments in profiles:
        docs = by_key(render(*overlays, helm_args=arguments))
        formats.append((f"rendered {name}", docs[("ConfigMap", "ingress-nginx-controller")]["data"][KEY]))
    return formats


class IngressAccessLogFormatTest(unittest.TestCase):
    copies: list[tuple[str, str]] = []

    @classmethod
    def setUpClass(cls) -> None:
        cls.copies = [
            ("chart", chart_format()),
            *rendered_formats(),
            *(copy for runbook in RUNBOOKS for copy in runbook_values(runbook)),
        ]

    def test_key_lives_only_in_the_checked_files(self) -> None:
        checked = {CHART_CONFIGMAP, *RUNBOOKS}
        unexpected = []
        for directory, subdirectories, files in os.walk(ROOT):
            subdirectories[:] = [name for name in subdirectories if name not in SKIPPED_DIRS]
            for name in files:
                path = Path(directory, name)
                try:
                    content = path.read_text(encoding="utf-8")
                except (UnicodeDecodeError, OSError):
                    continue
                if KEY in content and path not in checked:
                    unexpected.append(str(path.relative_to(ROOT)))
        self.assertEqual(unexpected, [], f"extend this test before setting {KEY} elsewhere")

    def test_runbooks_apply_the_chart_format(self) -> None:
        expected = chart_format()
        self.assertTrue(controller_section_values(), "the controller runbook's ConfigMap has no format")
        patches = [label for label, _ in runbook_values(PATCH_RUNBOOK) if label.startswith("patch ")]
        self.assertTrue(patches, f"{PATCH_RUNBOOK.name} has no ConfigMap patch for {KEY}")
        for source, log_format in self.copies:
            with self.subTest(source=source):
                self.assertEqual(log_format, expected)

    def test_format_logs_the_path_only(self) -> None:
        for source, log_format in self.copies:
            with self.subTest(source=source):
                self.assertEqual(offending_variables(log_format), [])
                self.assertTrue(REQUIRED <= set(variables(log_format)))

    def test_checker_rejects_the_ingress_nginx_default(self) -> None:
        # The upstream controller default, shortened to its identifying fields.
        default = (
            '$remote_addr - $remote_user [$time_local] "$request" $status '
            '$body_bytes_sent "$http_referer" "$http_user_agent" $request_length '
            "$request_time [$proxy_upstream_name] $req_id"
        )
        self.assertEqual(
            offending_variables(default),
            ["remote_addr", "remote_user", "request", "http_referer", "http_user_agent"],
        )
        self.assertEqual(
            offending_variables(
                "$Request_URI ${args} $arg_token $sent_http_location $proxy_protocol_addr $1"
            ),
            ["request_uri", "args", "arg_token", "sent_http_location", "proxy_protocol_addr", "1"],
        )


if __name__ == "__main__":
    unittest.main()
