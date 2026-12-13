import time
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from types import SimpleNamespace
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase

from chat.utils import (
    CHAT_RATE_LIMIT,
    CHAT_RATE_WINDOW_SECONDS,
    check_chat_rate_limit,
    format_compact_relative_time,
    linkify_message_text,
    record_chat_message,
)


class LinkifyMessageTextTests(TestCase):
    def test_plain_text_without_urls(self):
        text = "Hello world! How are you?"
        result = linkify_message_text(text)
        self.assertEqual(result, "Hello world! How are you?")

    def test_linkify_https_and_http_urls(self):
        text = "Visit https://example.com and http://test.org/page?query=1&var=2 today!"
        result = linkify_message_text(text)
        expected = (
            'Visit <a href="https://example.com" target="_blank" rel="noopener noreferrer">https://example.com</a> '
            'and <a href="http://test.org/page?query=1&amp;var=2" target="_blank" rel="noopener noreferrer">http://test.org/page?query=1&amp;var=2</a> today!'
        )
        self.assertEqual(result, expected)

    def test_reject_dangerous_schemes(self):
        text = "javascript:alert(1) data:text/html,bad file:///etc/passwd"
        result = linkify_message_text(text)
        self.assertNotIn("<a ", result)
        self.assertIn("javascript:alert(1)", result)

    def test_html_escaping_and_xss_protection(self):
        text = "<script>alert('xss')</script> <b>bold</b> https://safe.com/test?a=1&b=2"
        result = linkify_message_text(text)
        self.assertNotIn("<script>", result)
        self.assertIn("&lt;script&gt;alert(&#x27;xss&#x27;)&lt;/script&gt;", result)
        self.assertNotIn("<b>", result)
        self.assertIn("&lt;b&gt;bold&lt;/b&gt;", result)
        self.assertIn(
            '<a href="https://safe.com/test?a=1&amp;b=2" target="_blank" rel="noopener noreferrer">https://safe.com/test?a=1&amp;b=2</a>',
            result,
        )

    def test_urls_with_trailing_punctuation(self):
        text = "Check this out (https://example.com/item). Wow, look at https://example.org/test!"
        result = linkify_message_text(text)
        self.assertIn('href="https://example.com/item"', result)
        self.assertTrue(result.endswith("!"))
        self.assertIn("(<a href=", result)


class ChatRateLimitingTests(TestCase):
    def setUp(self):
        cache.clear()

    def tearDown(self):
        cache.clear()

    def test_sliding_window_allows_up_to_limit(self):
        user_id = 999
        ip = "192.168.1.1"

        for i in range(CHAT_RATE_LIMIT):
            allowed, remaining = check_chat_rate_limit(user_id=user_id, ip=ip)
            self.assertTrue(allowed, f"Message {i+1} should be allowed")
            record_chat_message(user_id=user_id, ip=ip)

        # 31st message should be blocked
        allowed, remaining = check_chat_rate_limit(user_id=user_id, ip=ip)
        self.assertFalse(allowed)
        self.assertGreater(remaining, 0)
        self.assertLessEqual(remaining, CHAT_RATE_WINDOW_SECONDS)

    def test_sliding_window_expires(self):
        user_id = 888
        ip = "192.168.1.2"

        # Record messages at T - 65 seconds
        past_time = time.time() - 65
        with patch("chat.utils.time.time", return_value=past_time):
            for _ in range(CHAT_RATE_LIMIT):
                record_chat_message(user_id=user_id, ip=ip)

        # At current time, limit should not be exceeded
        allowed, remaining = check_chat_rate_limit(user_id=user_id, ip=ip)
        self.assertTrue(allowed)
        self.assertEqual(remaining, 0)

    def test_rate_limit_fails_open_on_cache_error(self):
        with patch("chat.utils.cache.get", side_effect=Exception("Redis down")):
            allowed, remaining = check_chat_rate_limit(user_id=1, ip="1.2.3.4")
            self.assertTrue(allowed)
            self.assertEqual(remaining, 0)


class CompactRelativeTimeTests(TestCase):
    def test_compact_relative_time_ranges_and_timezone_date_fallback(self):
        now = datetime(2026, 12, 13, 15, 0, tzinfo=dt_timezone.utc)
        user_ny = SimpleNamespace(timezone="America/New_York")
        user_tehran = SimpleNamespace(timezone="Asia/Tehran")

        self.assertEqual(format_compact_relative_time(None, now=now), "")
        self.assertEqual(
            format_compact_relative_time(now - timedelta(seconds=20), now=now),
            "Just now",
        )
        self.assertEqual(
            format_compact_relative_time(now - timedelta(minutes=12), now=now),
            "12m ago",
        )
        self.assertEqual(
            format_compact_relative_time(now - timedelta(hours=4), now=now),
            "4h ago",
        )
        self.assertEqual(
            format_compact_relative_time(now - timedelta(days=5), now=now),
            "5d ago",
        )

        # 2026-12-05 22:00 UTC (>7 days before Dec 13) == Dec 5 in NY (-5h), Dec 6 in Tehran (+3:30h)
        older = datetime(2026, 12, 5, 22, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(
            format_compact_relative_time(older, user=user_ny, now=now), "Dec 5"
        )
        self.assertEqual(
            format_compact_relative_time(older, user=user_tehran, now=now), "Dec 6"
        )

        # Previous year includes year
        prev_year = datetime(2025, 11, 4, 12, 0, tzinfo=dt_timezone.utc)
        self.assertEqual(
            format_compact_relative_time(prev_year, user=user_ny, now=now),
            "Nov 4, 2025",
        )
