import ast
import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from utils.link_policy import DONATE_UNAVAILABLE, allowed_donate_url, open_donate_link

SRC_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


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


class DonateOnDemandTests(unittest.TestCase):
    """The project metadata is requested when Donate is chosen, and at no other time."""

    def _open(self, fetch):
        opened, errors = [], []
        result = open_donate_link(fetch, opened.append, errors.append)
        return result, opened, errors

    def test_valid_link_is_opened(self):
        fetch = MagicMock(return_value="https://github.com/sponsors/someone")
        result, opened, errors = self._open(fetch)
        self.assertTrue(result)
        self.assertEqual(opened, ["https://github.com/sponsors/someone"])
        self.assertEqual(errors, [])
        fetch.assert_called_once_with()

    def test_link_outside_the_allow_list_is_not_opened(self):
        for value in ("https://evil.example/donate", "http://github.com/x", None, 7, {"url": "x"}):
            result, opened, errors = self._open(lambda: value)
            self.assertFalse(result)
            self.assertEqual(opened, [])
            self.assertEqual(errors, [DONATE_UNAVAILABLE])

    def test_failed_request_gives_a_short_message(self):
        def offline():
            raise OSError("network unreachable")

        with self.assertLogs(level="ERROR"):
            result, opened, errors = self._open(offline)
        self.assertFalse(result)
        self.assertEqual(opened, [])
        self.assertEqual(errors, [DONATE_UNAVAILABLE])

    @staticmethod
    def _calls(tree_node):
        names = set()
        for node in ast.walk(tree_node):
            if isinstance(node, ast.Call):
                target = node.func
                names.add(target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", ""))
        return names

    def test_nothing_fetches_the_metadata_at_startup(self):
        with open(os.path.join(SRC_ROOT, "core", "application.py"), encoding="utf-8") as stream:
            tree = ast.parse(stream.read())
        application = next(
            node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "Application"
        )
        callers = {
            method.name
            for method in application.body
            if isinstance(method, ast.FunctionDef)
            and self._calls(method) & {"get_donation_url", "get_metadata"}
        }
        # Only the on-demand lookup itself; run() merely hands it to the tray.
        self.assertEqual(callers, {"get_donation_url"})

    def test_only_the_donate_action_uses_the_lookup(self):
        for module in ("gui/tray.py", "cli/tray.py"):
            with open(os.path.join(SRC_ROOT, *module.split("/")), encoding="utf-8") as stream:
                tree = ast.parse(stream.read())
            panel = next(
                node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "TaskbarPanel"
            )
            users = {
                method.name
                for method in panel.body
                if isinstance(method, ast.FunctionDef) and "open_donate_link" in self._calls(method)
            }
            self.assertEqual(users, {"_open_donate"}, module)
            menu = next(
                method for method in panel.body
                if isinstance(method, ast.FunctionDef) and method.name == "create_menu"
            )
            # The entry is always in the menu; it does not depend on a link being known.
            self.assertIn("Donate", ast.dump(menu), module)
            self.assertNotIn("donation_url", ast.dump(menu), module)


if __name__ == "__main__":
    unittest.main()
