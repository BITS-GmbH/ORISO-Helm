"""Behaviour of the Synapse upload limit module (ORISO-Helm#99), without Synapse."""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest
from unittest import mock

MODULE = pathlib.Path(__file__).resolve().parents[1] / "files/matrix/oriso_upload_rate_limit.py"


class LimitExceededError(Exception):
    def __init__(self, limiter_name, retry_after_ms=None):
        super().__init__(limiter_name)
        self.retry_after_ms = retry_after_ms


def load_module():
    errors = types.ModuleType("synapse.api.errors")
    errors.LimitExceededError = LimitExceededError
    stubs = {
        "synapse": types.ModuleType("synapse"),
        "synapse.api": types.ModuleType("synapse.api"),
        "synapse.api.errors": errors,
    }
    spec = importlib.util.spec_from_file_location("oriso_upload_rate_limit", MODULE)
    module = importlib.util.module_from_spec(spec)
    with mock.patch.dict(sys.modules, stubs):
        spec.loader.exec_module(module)
    return module


upload_limit = load_module()


class UploadLimiterTest(unittest.TestCase):
    def setUp(self):
        self.now = 1000.0
        self.limiter = upload_limit.UploadLimiter(3, clock=lambda: self.now)

    def upload(self, user="@guest:oriso", times=1):
        return [self.limiter.retry_after_seconds(user) for _ in range(times)]

    def test_allows_the_limit_and_refuses_the_next_file(self):
        self.assertEqual(self.upload(times=3), [0, 0, 0])
        self.assertEqual(self.upload(), [60.0])

    def test_one_users_uploads_do_not_limit_another(self):
        self.upload(times=3)
        self.assertEqual(self.upload(user="@other:oriso"), [0])

    def test_a_place_frees_up_one_minute_after_the_oldest_upload(self):
        self.upload()
        self.now += 40
        self.upload(times=2)
        self.assertEqual(self.upload(), [20.0])
        self.now += 20
        self.assertEqual(self.upload(), [0])
        self.assertEqual(self.upload(), [40.0])

    def test_refused_tries_do_not_extend_the_wait(self):
        self.upload(times=3)
        self.now += 59
        self.upload(times=50)
        self.now += 1
        self.assertEqual(self.upload(), [0])

    def test_users_without_recent_uploads_are_forgotten(self):
        for guest in range(200):
            self.upload(user=f"@guest{guest}:oriso")
        self.now += 60
        self.upload(user="@late:oriso")
        self.assertEqual(list(self.limiter._uploads), ["@late:oriso"])


class UploadRateLimitModuleTest(unittest.TestCase):
    def test_registers_the_upload_callback_and_answers_429_with_the_wait(self):
        api = mock.Mock()
        upload_limit.UploadRateLimit(1, api)
        check = api.register_media_repository_callbacks.call_args.kwargs[
            "is_user_allowed_to_upload_media_of_size"
        ]
        self.assertIs(asyncio.run(check("@guest:oriso", 10)), True)
        with self.assertRaises(LimitExceededError) as refused:
            asyncio.run(check("@guest:oriso", 10))
        self.assertGreater(refused.exception.retry_after_ms, 0)
        self.assertLessEqual(refused.exception.retry_after_ms, 60_000)

    def test_refuses_a_limit_that_is_not_a_positive_whole_number(self):
        for value in (None, 0, -1, 2.5, "20", True):
            with self.subTest(value=value), self.assertRaises(ValueError):
                upload_limit.UploadRateLimit.parse_config({"files_per_minute": value})
        self.assertEqual(upload_limit.UploadRateLimit.parse_config({"files_per_minute": 20}), 20)


if __name__ == "__main__":
    unittest.main()
