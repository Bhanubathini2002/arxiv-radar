"""Tests for fetch_category retry/skip behavior on arXiv rate limits.

Regression: on 2026-12-24 the scheduled digest died on a single HTTP 429
from export.arxiv.org because fetch_category had no retry and main() let
one category's failure abort the whole run.
"""

import io
import sys
import unittest
import urllib.error
from email.message import Message
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parent.parent))

import arxiv_radar

ATOM_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <id>http://arxiv.org/abs/2512.01234v1</id>
    <title>A Test Paper</title>
    <summary>An abstract.</summary>
    <published>2025-12-24T00:00:00Z</published>
  </entry>
</feed>
"""


def http_error(code, retry_after=None):
    headers = Message()
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return urllib.error.HTTPError(
        url="https://export.arxiv.org/api/query",
        code=code,
        msg=f"HTTP {code}",
        hdrs=headers,
        fp=io.BytesIO(b""),
    )


class FakeResponse:
    def __init__(self, body):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class FetchCategoryRetryTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch.object(arxiv_radar.time, "sleep")
        self.sleep = patcher.start()
        self.addCleanup(patcher.stop)

    def test_429_then_success_retries_and_returns_papers(self):
        responses = [http_error(429), FakeResponse(ATOM_FEED)]
        with mock.patch.object(
            arxiv_radar.urllib.request, "urlopen", side_effect=responses
        ) as urlopen:
            papers = arxiv_radar.fetch_category("cs.CL", 10)
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(len(papers), 1)
        self.assertEqual(papers[0]["id"], "2512.01234")
        self.sleep.assert_called_once_with(arxiv_radar.FETCH_BACKOFF_BASE)

    def test_retry_after_header_is_honored_and_capped(self):
        responses = [http_error(429, retry_after=9999), FakeResponse(ATOM_FEED)]
        with mock.patch.object(
            arxiv_radar.urllib.request, "urlopen", side_effect=responses
        ):
            arxiv_radar.fetch_category("cs.CL", 10)
        self.sleep.assert_called_once_with(arxiv_radar.FETCH_MAX_WAIT)

    def test_persistent_429_raises_after_all_attempts(self):
        with mock.patch.object(
            arxiv_radar.urllib.request,
            "urlopen",
            side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(429)),
        ) as urlopen:
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                arxiv_radar.fetch_category("cs.CL", 10)
        self.assertEqual(ctx.exception.code, 429)
        self.assertEqual(urlopen.call_count, arxiv_radar.FETCH_ATTEMPTS)
        # Backoff doubles: 15, 30, 60
        waits = [c.args[0] for c in self.sleep.call_args_list]
        self.assertEqual(waits, [15, 30, 60])

    def test_5xx_is_retried(self):
        responses = [http_error(503), FakeResponse(ATOM_FEED)]
        with mock.patch.object(
            arxiv_radar.urllib.request, "urlopen", side_effect=responses
        ) as urlopen:
            papers = arxiv_radar.fetch_category("cs.IR", 10)
        self.assertEqual(urlopen.call_count, 2)
        self.assertEqual(len(papers), 1)

    def test_non_retryable_error_raises_immediately(self):
        with mock.patch.object(
            arxiv_radar.urllib.request,
            "urlopen",
            side_effect=lambda *a, **k: (_ for _ in ()).throw(http_error(404)),
        ) as urlopen:
            with self.assertRaises(urllib.error.HTTPError):
                arxiv_radar.fetch_category("cs.XX", 10)
        self.assertEqual(urlopen.call_count, 1)
        self.sleep.assert_not_called()


if __name__ == "__main__":
    unittest.main()
