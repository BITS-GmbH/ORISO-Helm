"""Exercise the MongoDB and Synapse PostgreSQL backup writer against disposable kubectl and age fixtures."""

import gzip
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from render_signoz_dev_observability_test import by_key, render
from scripts import offsite_restore_test as restore


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "backup_datastores.py"
RECIPIENT = "age1" + "q" * 58
KUBECTL = """#!/usr/bin/env python3
import gzip, json, os, sys
args = sys.argv[1:]
open(os.environ["BACKUP_TEST_CALLS"], "a").write(json.dumps(args) + "\\n")
action = args[6]
scenario = os.environ["BACKUP_TEST_SCENARIO"]
if action == "wait":
    sys.exit(1 if scenario == "missing-pod" else 0)
if action == "get":
    print("synthetic-pod-uid", "False" if scenario == "not-ready" else "True")
    sys.exit(0)
if scenario == "empty-dump":
    sys.exit(0)
dumps = sum(1 for line in open(os.environ["BACKUP_TEST_CALLS"]) if '"exec"' in line)
data = ("synthetic dump of " + args[7 + 1] + "\\n").encode()
# Like pg_dump --compress, a dump that asks for compression writes gzip itself.
sys.stdout.buffer.write(gzip.compress(data) if "--compress=" in args[-1] else data)
sys.stdout.flush()
broken = scenario == "failed-dump" or (scenario == "flaky-dump" and dumps == 1)
sys.exit(1 if broken else 0)
"""
# The fixture "encrypts" by prefixing a marker, so a test can prove the stream went through age.
AGE = """#!/usr/bin/env python3
import sys
sys.stdout.buffer.write(b"AGE-FIXTURE\\n" + sys.stdin.buffer.read())
"""


class DatastoreBackupTest(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.output = root / "backups"
        self.calls = root / "calls.jsonl"
        self.recipients = root / "recipients.txt"
        self.recipients.write_text(f"# test\n{RECIPIENT}\n")
        self.kubeconfig = root / "kubeconfig"
        self.kubeconfig.write_text("apiVersion: v1\n")
        bin_dir = root / "bin"
        bin_dir.mkdir()
        for name, body in (("kubectl", KUBECTL), ("age", AGE)):
            (bin_dir / name).write_text(body)
            (bin_dir / name).chmod(0o700)
        self.bin_dir = bin_dir

    def run_backup(self, datastore, scenario="ok", *options, with_output=True):
        env = {
            **os.environ, "PATH": f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}",
            "BACKUP_TEST_CALLS": str(self.calls), "BACKUP_TEST_SCENARIO": scenario,
        }
        command = [sys.executable, str(SCRIPT), str(self.kubeconfig), "audit-dev", "caritas", datastore]
        if with_output:
            command.append(str(self.output))
        return subprocess.run(command + list(options), env=env, text=True, capture_output=True, timeout=30)

    def published(self):
        return sorted(p.name for p in self.output.iterdir()) if self.output.exists() else []

    def test_pods_match_the_rendered_dev_statefulsets(self):
        rendered = by_key(render("values-dev.yaml"))
        script = SCRIPT.read_text()
        pods = re.findall(r'"pod": "pod/([^"]+)"', script)
        self.assertEqual(sorted(pods), ["matrix-postgres-0", "mongodb-0"])
        for pod in pods:
            self.assertIn(("StatefulSet", pod.rsplit("-", 1)[0]), rendered)

    def test_each_datastore_publishes_one_encrypted_run(self):
        expected = {"mongodb": "mongodb.archive.gz.age", "matrix-postgres": "synapse.sql.gz.age"}
        for datastore, artifact in expected.items():
            result = self.run_backup(datastore, "ok", "--age-recipients-file", str(self.recipients))
            self.assertEqual(result.returncode, 0, result.stderr)
            run = next(self.output.glob(f"{datastore}-*"))
            self.assertRegex(run.name, rf"^{datastore}-\d{{8}}T\d{{6}}Z-")
            self.assertEqual([p.name for p in run.iterdir()], [artifact])
            self.assertEqual(stat.S_IMODE((run / artifact).stat().st_mode), 0o600)
            blob = (run / artifact).read_bytes()
            self.assertTrue(blob.startswith(b"AGE-FIXTURE\n"))
            self.assertIn(b"synthetic dump", gzip.decompress(blob.removeprefix(b"AGE-FIXTURE\n")))
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)

    def test_credentials_stay_inside_the_pod(self):
        self.run_backup("matrix-postgres", "ok", "--age-recipients-file", str(self.recipients))
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        dump = next(c for c in calls if c[6] == "exec")
        self.assertIn("pod/matrix-postgres-0", dump)
        self.assertIn('PGPASSWORD="$POSTGRES_PASSWORD"', dump[-1])
        self.assertNotIn("secret", " ".join(dump).lower().replace("credential", ""))

    def test_postgres_dump_excludes_only_synapse_one_time_key_data(self):
        result = self.run_backup("matrix-postgres", "ok", "--age-recipients-file", str(self.recipients))
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        dump = next(c for c in calls if c[6] == "exec")[-1]
        exclusions = [argument for argument in dump.split() if argument.startswith("--exclude-table")]
        self.assertEqual(exclusions, ["--exclude-table-data=public.e2e_one_time_keys_json"])

    def test_postgres_compresses_in_the_pod_and_is_not_gzipped_twice(self):
        result = self.run_backup("matrix-postgres", "ok", "--age-recipients-file", str(self.recipients))
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertIn("--compress=6", next(c for c in calls if c[6] == "exec")[-1].split())
        blob = next(self.output.glob("matrix-postgres-*/synapse.sql.gz.age")).read_bytes()
        # One gzip layer: restores run age --decrypt | gunzip | psql.
        self.assertTrue(gzip.decompress(blob.removeprefix(b"AGE-FIXTURE\n")).startswith(b"synthetic dump of "))

    def test_a_broken_dump_stream_is_retried_once(self):
        for datastore in ("matrix-postgres", "mongodb"):
            with self.subTest(datastore=datastore):
                self.calls.unlink(missing_ok=True)
                result = self.run_backup(datastore, "flaky-dump", "--age-recipients-file", str(self.recipients))
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("retrying once", result.stderr)
                calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
                self.assertEqual(sum(c[6] == "exec" for c in calls), 2)
                run = next(self.output.glob(f"{datastore}-*"))
                self.assertEqual(len(list(run.iterdir())), 1)

    def test_a_second_failure_publishes_nothing(self):
        result = self.run_backup("matrix-postgres", "failed-dump", "--age-recipients-file", str(self.recipients))
        self.assertEqual(result.returncode, 1)
        self.assertIn("Dump for synapse.sql.gz.age failed", result.stderr)
        self.assertNotIn("MariaDB", result.stderr)
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        self.assertEqual(sum(c[6] == "exec" for c in calls), 2)
        self.assertEqual(self.published(), [])

    def test_mongodb_password_is_not_a_command_line_argument(self):
        self.run_backup("mongodb", "ok", "--age-recipients-file", str(self.recipients))
        calls = [json.loads(line) for line in self.calls.read_text().splitlines()]
        script = next(c for c in calls if c[6] == "exec")[-1]
        self.assertNotIn("--password", script)
        self.assertIn("umask 077", script)
        self.assertIn("--config=", script)
        self.assertIn("rm -f", script)

    def test_failures_publish_nothing(self):
        for scenario in ("missing-pod", "not-ready", "failed-dump", "empty-dump"):
            result = self.run_backup("mongodb", scenario, "--age-recipients-file", str(self.recipients))
            self.assertEqual(result.returncode, 1, scenario)
            self.assertEqual([n for n in self.published() if not n.startswith(".")], [], scenario)
            self.assertEqual(self.published(), [], scenario)

    def test_a_backup_requires_recipients_and_an_output_folder(self):
        self.assertEqual(self.run_backup("mongodb").returncode, 2)
        bad = Path(self.recipients.parent / "bad.txt")
        bad.write_text("not-a-recipient\n")
        result = self.run_backup("mongodb", "ok", "--age-recipients-file", str(bad))
        self.assertEqual(result.returncode, 1)
        self.assertEqual(self.published(), [])
        self.assertEqual(self.run_backup("mongodb", "ok", "--check-target", with_output=False).returncode, 0)

    def test_target_check_reads_no_data(self):
        result = self.run_backup("matrix-postgres", "ok", "--check-target", with_output=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("matrix-postgres target ready", result.stdout)
        actions = [json.loads(line)[6] for line in self.calls.read_text().splitlines()]
        self.assertEqual(actions, ["wait", "get"])



class DatastoreBackupUnitsTest(unittest.TestCase):
    def test_units_check_the_target_then_back_up_into_a_private_folder(self):
        import configparser
        import shlex
        for datastore in ("mongodb", "matrix-postgres"):
            parser = configparser.ConfigParser(strict=False, interpolation=None)
            parser.optionxform = str
            parser.read(ROOT / "runbooks" / "systemd" / f"oriso-{datastore}-backup.service")
            service = parser["Service"]
            self.assertEqual(service["UMask"], "0077")
            pre, run = shlex.split(service["ExecStartPre"]), shlex.split(service["ExecStart"])
            self.assertEqual(pre[:3], ["/usr/bin/python3", "-I", "/opt/oriso/datastore-backup/backup_datastores.py"])
            self.assertEqual(pre[3:7], ["/etc/rancher/k3s/k3s.yaml", "default", "caritas", datastore])
            self.assertEqual(pre[7:], ["--check-target"])
            self.assertEqual(run[3:8], pre[3:7] + [f"/root/db-backups/{datastore}-helm"])
            self.assertEqual(run[8:], ["--age-recipients-file", "/etc/oriso/backup.age-recipients"])
            timer = configparser.ConfigParser(strict=False, interpolation=None)
            timer.optionxform = str
            timer.read(ROOT / "runbooks" / "systemd" / f"oriso-{datastore}-backup.timer")
            self.assertRegex(timer["Timer"]["OnCalendar"], r"^\*-\*-\* 02:\d\d:00 UTC$")
            self.assertEqual(timer["Timer"]["Persistent"], "true")

class MariadbRestoreTest(unittest.TestCase):
    def restore(self, restored_tables, present, defines_tables):
        def query(*args, **kwargs):
            sql = args[-1]
            if "information_schema.tables" in sql:
                return PostgresRestoreTest.output("".join(f"{s}\t{n}\n" for s, n in restored_tables.items()))
            if "information_schema.schemata" in sql:
                return PostgresRestoreTest.output("\n".join(present))
            self.fail(f"Unexpected MariaDB command: {args}")

        files = [Path(f"{s}.sql.gz.age") for s in ("userservice", "caritas")]
        with (
            patch.object(restore, "docker", side_effect=query),
            patch.object(restore, "start"),
            patch.object(restore, "wait_until"),
            patch.object(restore, "pipe_into"),
            patch.object(restore, "dump_defines_tables", side_effect=lambda path, identity: defines_tables[path.name]) as inspect,
        ):
            evidence = restore.restore_mariadb(files, Path("synthetic-identity"), None, "restore-fixture")
        return evidence, inspect

    def test_an_empty_schema_passes_only_when_its_dump_defines_no_tables(self):
        evidence, inspect = self.restore({"userservice": 140}, ["userservice", "caritas"], {"caritas.sql.gz.age": False})
        self.assertEqual(evidence["tablesPerSchema"], {"userservice": 140})
        self.assertEqual(evidence["emptySchemas"], ["caritas"])
        # Only the empty schema's dump is read a second time.
        self.assertEqual([c.args[0].name for c in inspect.call_args_list], ["caritas.sql.gz.age"])

    def test_a_dump_with_tables_that_restores_none_fails(self):
        with self.assertRaisesRegex(RuntimeError, "schemas without restored tables: caritas"):
            self.restore({"userservice": 140}, ["userservice", "caritas"], {"caritas.sql.gz.age": True})

    def test_a_schema_missing_after_restore_fails(self):
        with self.assertRaisesRegex(RuntimeError, "schemas missing after restore: caritas"):
            self.restore({"userservice": 140}, ["userservice"], {})

    def test_dump_inspection_reads_the_decrypted_statements(self):
        for dump, expected in ((b"CREATE DATABASE `caritas`;\nUSE `caritas`;\n", False),
                               (b"CREATE DATABASE `x`;\nCREATE TABLE `t` (id int);\n", True)):
            with self.subTest(expected=expected):
                def stream(path, identity, dump=dump):
                    age = subprocess.Popen([sys.executable, "-c", "pass"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    plain = subprocess.Popen([sys.executable, "-c", f"import sys; sys.stdout.buffer.write({dump!r})"],
                                             stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                    return age, plain
                with patch.object(restore, "decrypted_stream", side_effect=stream):
                    self.assertIs(restore.dump_defines_tables(Path("x.sql.gz.age"), Path("id")), expected)


class PostgresRestoreTest(unittest.TestCase):
    def test_restored_synapse_one_time_keys_are_cleared_before_reporting_evidence(self):
        for archived_keys in (3, 0, None):
            with self.subTest(archived_keys=archived_keys):
                keys = archived_keys
                queries = []

                def query(*args, **kwargs):
                    nonlocal keys
                    sql = args[-1]
                    queries.append(sql)
                    if "to_regclass" in sql:
                        return self.output("f" if keys is None else "t")
                    if "TRUNCATE TABLE public.e2e_one_time_keys_json" in sql:
                        self.assertIsNotNone(keys)
                        keys = 0
                    if "COUNT(*) FROM public.e2e_one_time_keys_json" in sql:
                        return self.output(str(keys))
                    if "information_schema.tables" in sql:
                        return self.output("1" if keys is None else "2")
                    if "FROM fixture_marker" in sql:
                        return self.output("7")
                    self.fail(f"Unexpected PostgreSQL command: {args}")

                archive = Path("synapse.sql.gz.age")
                identity = Path("synthetic-identity")
                with (
                    patch.object(restore, "docker", side_effect=query),
                    patch.object(restore, "start"),
                    patch.object(restore, "wait_until"),
                    patch.object(restore.time, "sleep"),
                    patch.object(restore, "pipe_into") as load,
                ):
                    evidence = restore.restore_postgres([archive], identity, "fixture_marker", "restore-fixture")
                load.assert_called_once()
                self.assertEqual(evidence["markerRows"], 7)
                if archived_keys is None:
                    self.assertNotIn("oneTimeKeyRows", evidence)
                    self.assertFalse(any("TRUNCATE" in sql for sql in queries))
                else:
                    self.assertEqual(keys, 0)
                    self.assertEqual(evidence.get("oneTimeKeyRows"), 0)

    @staticmethod
    def output(text):
        return subprocess.CompletedProcess([], 0, stdout=text)


if __name__ == "__main__":
    unittest.main()
