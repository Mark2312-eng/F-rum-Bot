import hashlib
import hmac
import os
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from community_content import _panel_user, _safe_url, _slug, _telegram_handle, _text
from telegraph_api import build_telegraph_content


class ContentValidationTests(unittest.TestCase):
    def test_slug_accepts_lowercase_url_safe_values(self):
        self.assertEqual(_slug("news-update-2"), "news-update-2")

    def test_slug_rejects_spaces_and_path_separators(self):
        for value in ("bad slug", "../admin", "A B", "x"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _slug(value)

    def test_text_enforces_required_and_max_length(self):
        self.assertEqual(_text("  Hello  ", 10, required=True), "Hello")
        with self.assertRaises(ValueError):
            _text(" ", 10, required=True)
        with self.assertRaises(ValueError):
            _text("123456", 5)

    def test_url_requires_safe_https_urls(self):
        self.assertEqual(_safe_url("https://example.com/image.png"), "https://example.com/image.png")
        for value in ("http://example.com/image.png", "javascript:alert(1)", "data:text/html,hi", "//example.com/a", "https:///missing-host"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _safe_url(value)

    def test_telegram_handle_normalizes_and_accepts_valid_names(self):
        self.assertEqual(_telegram_handle("@Example_123"), "@example_123")
        self.assertEqual(_telegram_handle("user123"), "@user123")

    def test_telegram_handle_rejects_invalid_names(self):
        for value in ("abc", "name with spaces", "bad-name", "user.name", "@"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    _telegram_handle(value)

    def test_panel_cookie_signature_and_expiry(self):
        secret = "unit-test-panel-secret-long-enough-to-sign"
        user_id = 123456789
        expiry = int(time.time()) + 600
        payload = f"{user_id}.{expiry}"
        signature = hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).hexdigest()
        request = SimpleNamespace(cookies={"panel_session": f"{payload}.{signature}"})
        with patch.dict(os.environ, {"PANEL_SESSION_SECRET": secret}):
            self.assertEqual(_panel_user(request), user_id)
            tampered = SimpleNamespace(cookies={"panel_session": f"{user_id + 1}.{expiry}.{signature}"})
            self.assertIsNone(_panel_user(tampered))

    def test_expired_panel_cookie_is_rejected(self):
        secret = "unit-test-panel-secret-long-enough-to-sign"
        user_id = 123456789
        expiry = int(time.time()) - 1
        payload = f"{user_id}.{expiry}"
        signature = hmac.new(secret.encode(), payload.encode("ascii"), hashlib.sha256).hexdigest()
        request = SimpleNamespace(cookies={"panel_session": f"{payload}.{signature}"})
        with patch.dict(os.environ, {"PANEL_SESSION_SECRET": secret}):
            self.assertIsNone(_panel_user(request))


    def test_telegraph_content_preserves_paragraphs_and_cover(self):
        content = build_telegraph_content(
            "First line\\nSecond line\\n\\nSecond paragraph",
            excerpt="Short intro",
            cover_url="https://example.com/cover.jpg",
        )
        self.assertEqual(content[0], {"tag": "img", "attrs": {"src": "https://example.com/cover.jpg"}})
        self.assertEqual(content[1], {"tag": "p", "children": ["Short intro"]})
        self.assertEqual(content[2]["children"], ["First line", {"tag": "br"}, "Second line"])
        self.assertEqual(content[3]["children"], ["Second paragraph"])

    def test_telegraph_content_rejects_empty_body(self):
        with self.assertRaises(ValueError):
            build_telegraph_content("  ")

if __name__ == "__main__":
    unittest.main()
