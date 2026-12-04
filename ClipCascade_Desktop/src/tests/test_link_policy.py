import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.link_policy import allowed_donate_url


class DonateUrlTests(unittest.TestCase):
    def test_https_links_to_listed_hosts_are_allowed(self):
        for url in (
            "https://www.paypal.com/donate/?hosted_button_id=ABC",
            "https://github.com/sponsors/someone",
            "https://ko-fi.com/someone#top",
            "https://PayPal.com",
        ):
            self.assertEqual(allowed_donate_url(url), url)

    def test_everything_else_is_refused(self):
        for value in (
            None,
            42,
            "",
            "http://www.paypal.com/donate",
            "file:///C:/Windows/System32/calc.exe",
            r"C:\Windows\System32\calc.exe",
            "https://evil.example/donate",
            "https://www.paypal.com.evil.example/",
            "https://user@www.paypal.com/",
            "https://www.paypal.com:8443/",
            "https://www.paypal.com\\@evil.example/",
            "https://www.paypal.com/ donate",
            " https://www.paypal.com/",
            "javascript:alert(1)",
        ):
            self.assertIsNone(allowed_donate_url(value), value)


if __name__ == "__main__":
    unittest.main()
