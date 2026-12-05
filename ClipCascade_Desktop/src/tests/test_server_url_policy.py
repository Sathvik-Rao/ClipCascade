"""Server URL grammar and cleartext allow-list (shared with the mobile client)."""

import os
import sys
import unittest
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

try:
    from urllib3.util import parse_url  # noqa: E402
except ImportError:  # the HTTP stack is not installed in every test environment
    parse_url = None

from core.config import Config  # noqa: E402
from core import server_url  # noqa: E402

REJECTED = [
    "http://evil.com\\.ts.net",
    "http://8.8.8.8\\.localhost",
    "http://evil.com%5C.ts.net",
    "http://a.ts.net@evil.com",
    "http://evil.com/.ts.net",
    "http://evil.com#.ts.net",
    "http://evil.com?.ts.net",
    "http://evil.com .ts.net",
    "http://evil.com\t.ts.net",
    "http://\uff45vil.ts.net",
    "http://169.254.169.254",
    "http://0.0.0.0",
    "http://198.18.0.5",
    "http://240.0.0.1",
    "http://[fe80::1]",
    "http://[2001:db8::1]",
    "http://[::ffff:8.8.8.8]",
    "http://192.168.1.010",
    "http://10.0.0.5:0",
    "http://10.0.0.5:65536",
    "http://evil.com.",
    # Only ASCII whitespace is trimmed: a byte order mark, NEL, a separator
    # control or a no-break space at either end is refused by both clients.
    "\ufeffhttp://10.0.0.5:8080",
    "http://10.0.0.5:8080\x85",
    "http://10.0.0.5:8080\x1c",
    "\u00a0http://10.0.0.5:8080",
    "http://10.0.0.5:8080\u2028",
]

ACCEPTED = {
    "http://100.90.78.115:8080": "http://100.90.78.115:8080",
    "http://10.0.0.5:8080/": "http://10.0.0.5:8080",
    "http://dalresin.tail1234.ts.net:8080": "http://dalresin.tail1234.ts.net:8080",
    "http://localhost:8080": "http://localhost:8080",
    "HTTP://LocalHost:8080": "http://localhost:8080",
    "https://clip.example.com": "https://clip.example.com",
    "https://clip.example.com:8443/": "https://clip.example.com:8443",
    " \t\r\n\v\fhttp://10.0.0.5:8080/ \t\r\n\v\f": "http://10.0.0.5:8080",
    "http://[fd7a:115c:a1e0::1]:8080": "http://[fd7a:115c:a1e0::1]:8080",
    "http://[::1]:8080": "http://[::1]:8080",
}


class ServerUrlPolicyTests(unittest.TestCase):
    def setUp(self):
        self._saved = {
            name: os.environ.pop(name, None)
            for name in ("CLIPCASCADE_ALLOW_INSECURE_HTTP", "CLIPCASCADE_ALLOW_PRIVATE_HTTP")
        }

    def tearDown(self):
        for name, value in self._saved.items():
            os.environ.pop(name, None)
            if value is not None:
                os.environ[name] = value

    def test_required_vectors_are_rejected(self):
        for url in REJECTED:
            with self.subTest(url=url), self.assertRaises(ValueError):
                Config.validate_server_url(url)

    def test_required_vectors_are_accepted_and_normalised(self):
        for url, normalized in ACCEPTED.items():
            with self.subTest(url=url):
                Config.validate_server_url(url)
                self.assertEqual(Config.normalize_server_url(url), normalized)

    @unittest.skipIf(parse_url is None, "urllib3 is not installed")
    def test_backslash_host_is_the_host_the_http_stack_would_contact(self):
        # The reason the grammar exists: the HTTP stack reads this as evil.com.
        self.assertEqual(parse_url("http://evil.com\\.ts.net").host, "evil.com")
        with self.assertRaises(ValueError):
            Config.convert_to_websocket_url("http://evil.com\\.ts.net", "/clipsocket")

    @unittest.skipIf(parse_url is None, "urllib3 is not installed")
    def test_a_host_the_http_stack_reads_differently_is_refused(self):
        from unittest.mock import patch

        other = parse_url("https://other.example.com")
        with patch.object(server_url, "parse_url", return_value=other):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                Config.validate_server_url("https://clip.example.com")
        with patch.object(server_url, "parse_url", side_effect=RuntimeError("cannot parse")):
            with self.assertRaisesRegex(ValueError, "ambiguous"):
                Config.validate_server_url("https://clip.example.com")

    def test_grammar_rejects_malformed_urls_even_over_https(self):
        for url in (
            "", "   ", None, 5, "clip.example.com", "ftp://clip.example.com",
            "https://", "https:///", "https://clip.example.com//",
            "https://clip.example.com/login", "https://user@clip.example.com",
            "https://user:pw@clip.example.com", "https://clip.example.com?x=1",
            "https://clip.example.com#x", "https://clip.example.com\\",
            "https://clip..example.com", "https://-clip.example.com",
            "https://clip-.example.com", "https://clip_host.example.com",
            "https://clip.example.com:", "https://clip.example.com:080",
            "https://clip.example.com:99999", "https://clip.example.com:-1",
            "https://" + "a" * 64 + ".example.com",
            "https://" + ".".join(["a" * 60] * 5),
            "https://1.2.3", "https://1.2.3.4.5", "https://256.1.1.1", "https://01.2.3.4",
            "https://[::1", "https://::1", "https://[1.2.3.4]", "https://[fe80::1%25eth0]",
            "https://[::1]x", "https://[zz::1]",
            "https://clip.example\ncom", "https://clip.example\u0000.com",
            "https://cl\u0131p.example.com", "http\u017f://clip.example.com",
            "https://clip.example.com\u212a",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Config.validate_server_url(url)

    def test_surrounding_whitespace_is_trimmed_before_the_check(self):
        self.assertEqual(
            Config.normalize_server_url("  https://Clip.Example.com/ \n"),
            "https://clip.example.com",
        )
        with self.assertRaises(ValueError):
            Config.validate_server_url(" http://evil.example.com")

    def test_cleartext_ranges(self):
        allowed = (
            "127.0.0.1", "127.255.255.254", "10.0.0.1", "172.16.0.1", "172.31.255.254",
            "192.168.0.1", "100.64.0.1", "100.127.255.254", "[::1]", "[fc00::1]",
            "[fdff:ffff::1]", "localhost", "nas.localhost", "box.ts.net", "a.b.ts.net",
        )
        refused = (
            "8.8.8.8", "172.15.255.255", "172.32.0.1", "100.63.255.255", "100.128.0.1",
            "169.254.1.1", "0.0.0.0", "0.1.2.3", "198.18.0.1", "198.19.255.255",
            "192.0.2.1", "198.51.100.1", "203.0.113.1", "224.0.0.1", "239.255.255.255",
            "240.0.0.1", "255.255.255.255", "192.0.0.1", "192.88.99.1",
            "[fe80::1]", "[::]", "[::ffff:10.0.0.1]", "[::ffff:127.0.0.1]", "[::10.0.0.1]",
            "[2001::1]", "[2002:0a00:0001::1]", "[64:ff9b::a00:1]", "[2001:db8::1]",
            "[ff02::1]", "[fec0::1]", "[2606:4700::1111]",
            "ts.net", "evilts.net", "box.ts.net.evil.com", "localhost.evil.com",
            "notlocalhost", "example.com",
        )
        for host in allowed:
            with self.subTest(host=host):
                Config.validate_server_url(f"http://{host}:8080")
        for host in refused:
            with self.subTest(host=host):
                with self.assertRaises(ValueError):
                    Config.validate_server_url(f"http://{host}:8080")
                # HTTPS is never subject to the cleartext list.
                Config.validate_server_url(f"https://{host}:8443")

    def test_overrides_are_unchanged_and_never_skip_the_grammar(self):
        os.environ["CLIPCASCADE_ALLOW_INSECURE_HTTP"] = "true"
        Config.validate_server_url("http://example.com:8080")
        for url in ("http://evil.com\\.ts.net", "http://a.ts.net@evil.com", "http://evil.com/x"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Config.validate_server_url(url)
        os.environ.pop("CLIPCASCADE_ALLOW_INSECURE_HTTP")
        os.environ["CLIPCASCADE_ALLOW_PRIVATE_HTTP"] = "false"
        for url in ("http://localhost:8080", "http://127.0.0.1:8080", "http://[::1]:8080"):
            Config.validate_server_url(url)
        for url in ("http://10.0.0.5:8080", "http://box.ts.net", "http://nas.localhost",
                    "http://[fd7a:115c:a1e0::1]:8080"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                Config.validate_server_url(url)

    def test_websocket_url_is_built_from_the_normalised_form(self):
        self.assertEqual(
            Config.convert_to_websocket_url(" HTTPS://Clip.Example.com/ ", "/clipsocket"),
            "wss://clip.example.com/clipsocket",
        )
        self.assertEqual(
            Config.convert_to_websocket_url("http://[FD7A:115C:A1E0::1]:8080", "/p2psignaling"),
            "ws://[fd7a:115c:a1e0::1]:8080/p2psignaling",
        )
        self.assertEqual(Config.convert_to_websocket_url("http://localhost:8080"), "ws://localhost:8080")

    def test_host_helper(self):
        self.assertTrue(Config._is_private_or_mesh_host("fd7a:115c:a1e0::1"))
        self.assertFalse(Config._is_private_or_mesh_host("::ffff:192.168.1.1"))
        self.assertFalse(Config._is_private_or_mesh_host("evil.com\\.ts.net"))
        self.assertFalse(Config._is_private_or_mesh_host(""))
        self.assertIsNone(server_url.parse_server_url("https://clip.example.com").port)


if __name__ == "__main__":
    unittest.main()
