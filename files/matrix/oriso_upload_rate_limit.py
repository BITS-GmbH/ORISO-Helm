"""Limit how many files one Matrix user may upload per minute (ORISO-Helm#99).

Synapse ships rate limits for messages and logins but none for media uploads.
Every ORISO live-chat guest is their own Matrix user with one conversation, so a
limit per user is a limit per session. The answer is Synapse's own 429
M_LIMIT_EXCEEDED with Retry-After, which Matrix clients already understand.

The timestamps are kept in the memory of the Synapse process: nothing is stored
about who uploaded what, and a restart starts every user from zero.
"""

import math
import time
from collections import deque

from synapse.api.errors import LimitExceededError

WINDOW_SECONDS = 60


class UploadLimiter:
    """A sliding one-minute window per user."""

    def __init__(self, files_per_minute, clock=time.monotonic):
        self._limit = files_per_minute
        self._clock = clock
        self._uploads = {}
        self._next_sweep = clock() + WINDOW_SECONDS

    def retry_after_seconds(self, user_id):
        """Count one upload and return 0, or return the seconds until one is allowed."""
        now = self._clock()
        self._sweep(now)
        uploads = self._uploads.setdefault(user_id, deque())
        self._drop_old(uploads, now)
        if len(uploads) >= self._limit:
            # A refused try is not counted, so waiting always helps.
            return uploads[0] + WINDOW_SECONDS - now
        uploads.append(now)
        return 0

    @staticmethod
    def _drop_old(uploads, now):
        while uploads and uploads[0] + WINDOW_SECONDS <= now:
            uploads.popleft()

    def _sweep(self, now):
        """Forget users without a recent upload, so guests do not add up in memory."""
        if now < self._next_sweep:
            return
        self._next_sweep = now + WINDOW_SECONDS
        for user_id in list(self._uploads):
            self._drop_old(self._uploads[user_id], now)
            if not self._uploads[user_id]:
                del self._uploads[user_id]


class UploadRateLimit:
    """The Synapse module named in homeserver.yaml."""

    @staticmethod
    def parse_config(config):
        files_per_minute = config.get("files_per_minute")
        if type(files_per_minute) is not int or files_per_minute < 1:
            raise ValueError("files_per_minute must be a whole number of at least 1")
        return files_per_minute

    def __init__(self, files_per_minute, api):
        self._limiter = UploadLimiter(files_per_minute)
        api.register_media_repository_callbacks(
            is_user_allowed_to_upload_media_of_size=self.check_upload
        )

    async def check_upload(self, user_id, _size):
        retry_after = self._limiter.retry_after_seconds(user_id)
        if retry_after > 0:
            # Returning False would answer 413 "too large", which is wrong here.
            raise LimitExceededError(
                limiter_name="oriso_uploads_per_user",
                retry_after_ms=math.ceil(retry_after * 1000),
            )
        return True
