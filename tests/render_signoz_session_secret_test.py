"""Helm#706: SigNoz signs sessions with a stable key from a Secret."""

import base64
import unittest

from render_signoz_dev_observability_test import by_key, render

SECRET = ("Secret", "oriso-signoz-session")
REF = {"secretKeyRef": {"name": "oriso-signoz-session", "key": "jwt-secret"}}


def signoz_env(docs):
    pod = docs[("StatefulSet", "caritas-signoz")]["spec"]["template"]["spec"]
    return {item["name"]: item for item in pod["containers"][0]["env"]}


class SessionSecretTest(unittest.TestCase):
    def test_dev_reads_the_key_from_a_kept_generated_secret(self):
        docs = by_key(render("values-dev.yaml"))
        env = signoz_env(docs)["SIGNOZ_TOKENIZER_JWT_SECRET"]
        self.assertEqual(env, {"name": "SIGNOZ_TOKENIZER_JWT_SECRET", "valueFrom": REF})
        secret = docs[SECRET]
        self.assertEqual(secret["metadata"]["annotations"]["helm.sh/resource-policy"], "keep")
        key = base64.b64decode(secret["data"]["jwt-secret"]).decode()
        self.assertEqual(len(key), 64)
        # The key lives only in the Secret: no ConfigMap or plain env value carries it.
        for (kind, _), doc in docs.items():
            if kind != "Secret":
                self.assertNotIn(key, str(doc))

    def test_create_false_keeps_the_reference_without_rendering_a_secret(self):
        docs = by_key(render("values-dev.yaml", helm_args=(
            "--set", "signoz.orisoSessionSecret.create=false",
        )))
        self.assertNotIn(SECRET, docs)
        self.assertEqual(signoz_env(docs)["SIGNOZ_TOKENIZER_JWT_SECRET"]["valueFrom"], REF)

    def test_values_without_the_block_still_get_the_secret(self):
        # Hand-kept values files that predate the key must still get one.
        docs = by_key(render("values-dev.yaml", helm_args=(
            "--set", "signoz.orisoSessionSecret=null",
        )))
        self.assertIn(SECRET, docs)

    def test_no_secret_while_signoz_is_disabled(self):
        self.assertNotIn(SECRET, by_key(render()))


if __name__ == "__main__":
    unittest.main()
