"""
Seams where upstream transport features meet the protocol v2 hardening.

Upstream added a binary (CCB1) clipboard format, relay control frames, server
discovery and a new clipboard content model. Each one is a new way for data to
reach the clipboard or for the session cookie to leave the device, so each one
is pinned here: binary is refused at both receive entry points, control frames
never reach decryption, discovery honours the cleartext/mesh policy, and
inbound content is size-checked before it is decoded.

The transport modules import GUI, clipboard and WebRTC packages that the CI
job does not install, so those are replaced by inert stand-ins for the
duration of the import only.
"""

import asyncio
import base64
import contextlib
import importlib
import importlib.util
import json
import os
import shutil
import stat
import sys
import tempfile
import types
import unittest
import uuid
from pathlib import Path
from unittest.mock import MagicMock, patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils.cipher_manager import CipherManager  # noqa: E402
from utils.protocol_v2 import build_transport_frame, wrap_outbound  # noqa: E402
from utils.transfer_limits import LIMIT_HEADER, capability_message  # noqa: E402

# Third-party packages that are stubbed only when they are not installed.
_OPTIONAL_PACKAGES = (
    "websocket", "requests", "bs4", "PIL", "PIL.Image", "xxhash", "plyer",
    "pyperclip", "pasteboard", "win32clipboard", "certifi", "aiortc",
)


class _StubModule(types.ModuleType):
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        value = type(name, (), {"__init__": lambda self, *args, **kwargs: None})
        setattr(self, name, value)
        return value


def _stub(name, **attrs):
    module = _StubModule(name)
    module.__path__ = []
    module.__dict__.update(attrs)
    return module


class _TaskbarPanel:
    pass


@contextlib.contextmanager
def _isolated_imports():
    """Import with stand-ins, then forget every module imported meanwhile."""
    before = set(sys.modules)
    stubs = {
        "gui.tray": _stub("gui.tray", TaskbarPanel=_TaskbarPanel),
        "cli.tray": _stub("cli.tray", TaskbarPanel=_TaskbarPanel),
        "clipboard.clipboard_monitor_linux": _stub("clipboard.clipboard_monitor_linux"),
        "clipboard.clipboard_monitor_mac": _stub("clipboard.clipboard_monitor_mac"),
        "clipboard.clipboard_monitor_win": _stub("clipboard.clipboard_monitor_win"),
        "utils.aioice_compat": _stub(
            "utils.aioice_compat", install_stun_retry_guard=lambda: None
        ),
    }
    for name in _OPTIONAL_PACKAGES:
        if name in sys.modules:
            continue
        top = name.split(".")[0]
        if top in stubs or importlib.util.find_spec(top) is None:
            stubs[name] = _stub(name)
    if "PIL" in stubs and "PIL.Image" in stubs:
        stubs["PIL"].Image = stubs["PIL.Image"]
    if "certifi" in stubs:
        stubs["certifi"].where = lambda: os.devnull
    saved = {name: sys.modules[name] for name in stubs if name in sys.modules}
    sys.modules.update(stubs)
    try:
        yield
    finally:
        for name in set(sys.modules) - before:
            sys.modules.pop(name, None)
        sys.modules.update(saved)


def _load(module_name):
    with _isolated_imports():
        return importlib.import_module(module_name)


stomp_module = _load("stomp_ws.stomp_manager")
p2p_module = _load("p2p.p2p_manager")
clipboard_module = _load("clipboard.clipboard_manager")
discovery_module = _load("utils.server_discovery")
file_utils = _load("clipboard.file_utils")


class FakeConfig:
    file_name = "unused"

    def __init__(self, key, device_id, **overrides):
        self.data = {
            "cipher_enabled": True,
            "hashed_password": key,
            "username": "u",
            "salt": "s",
            "hash_rounds": 1,
            "device_id": device_id,
            "send_counter": 0,
            "allow_legacy_v1": False,
            "receive_clipboard": True,
            "send_clipboard": True,
            "max_clipboard_size_local_limit_bytes": 1048576,
            "maxsize": None,
            "websocket_url": "ws://localhost:8080/clipsocket",
            "server_url": "http://localhost:8080",
            "cookie": {"JSESSIONID": "session"},
            "ssl_ca_bundle": "",
        }
        self.data.update(overrides)

    def save(self, **_):
        return True


def _v2_frame(key, text="hello", device_id="device-A", counter=0):
    config = FakeConfig(key, device_id, send_counter=counter)
    envelope = wrap_outbound(
        payload=text,
        payload_type="text",
        config_data=config.data,
        cipher_manager=CipherManager(config),
        cipher_enabled=True,
    )
    return build_transport_frame(envelope, payload_type="text")


def _legacy_blob(key, text="hello"):
    cipher = CipherManager(FakeConfig(key, "device-A"))
    return CipherManager.encode_to_json_string(**cipher.encrypt(text))


def _passthrough_clipboard():
    clipboard = MagicMock()
    clipboard.decode_inbound_content.side_effect = lambda payload, kind: payload
    clipboard.has_clipboard_changed.return_value = True
    clipboard.previous_clipboard_hash = 0
    clipboard.hash_clipboard.return_value = 1
    return clipboard


class StompReceiveSeamTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)
        self.config = FakeConfig(self.key, "device-B")
        with patch.object(stomp_module, "ClipboardManager", MagicMock()), patch.object(
            stomp_module, "NotificationManager", MagicMock()
        ):
            self.manager = stomp_module.STOMPManager(self.config, is_login_phase=False)
        self.manager.is_connected = True
        self.manager.clipboard_manager = _passthrough_clipboard()
        self.manager.notification_manager = MagicMock()
        self.cipher = MagicMock(wraps=CipherManager(self.config))
        self.manager.cipher_manager = self.cipher

    @staticmethod
    def _frame(body):
        return types.SimpleNamespace(body=body)

    def _delivered(self):
        return [
            call.kwargs.get("content")
            for call in self.manager.clipboard_manager.content_to_clipboard.call_args_list
        ]

    def test_v2_frame_reaches_the_clipboard(self):
        self.manager._receive(self._frame(json.dumps(_v2_frame(self.key))))
        self.assertEqual(self._delivered(), ["hello"])

    def test_binary_frame_is_refused_before_any_decoding(self):
        body = json.dumps(_v2_frame(self.key)).encode("utf-8")
        self.manager._receive(self._frame(b"CCB1" + body))
        self.manager._receive(self._frame(body))
        self.assertEqual(self.manager.clipboard_manager.mock_calls, [])
        self.assertEqual(self.cipher.mock_calls, [])
        self.manager.notification_manager.notify.assert_not_called()

    def test_control_frame_is_never_decrypted(self):
        frame = _v2_frame(self.key)
        control = dict(frame, _cc_control={"type": "recipients", "count": 2})
        self.manager._receive(self._frame(json.dumps(control)))
        self.assertEqual(self.cipher.mock_calls, [])
        self.assertEqual(self._delivered(), [])
        # Replay state was not touched, so the same message still arrives once.
        self.manager._receive(self._frame(json.dumps(frame)))
        self.assertEqual(self._delivered(), ["hello"])

    def test_legacy_blob_is_refused_by_default(self):
        body = {"payload": _legacy_blob(self.key), "type": "text"}
        self.manager._receive(self._frame(json.dumps(body)))
        self.assertEqual(self._delivered(), [])
        self.cipher.decrypt.assert_not_called()
        self.cipher.decrypt_bytes.assert_not_called()

    def test_replayed_frame_is_refused(self):
        body = json.dumps(_v2_frame(self.key))
        self.manager._receive(self._frame(body))
        self.manager._receive(self._frame(body))
        self.assertEqual(self._delivered(), ["hello"])

    def test_size_hint_can_only_drop(self):
        frame = _v2_frame(self.key)
        frame["metadata"] = {"contentSizeBytes": 10 ** 9}
        self.manager._receive(self._frame(json.dumps(frame)))
        self.assertEqual(self._delivered(), [])
        self.assertEqual(self.cipher.mock_calls, [])


class StompConnectSeamTests(unittest.TestCase):
    def test_connect_requests_neither_binary_nor_recipient_updates(self):
        captured = {}

        class FakeClient:
            def __init__(self, url, headers=None, on_close_callback=None, sslopt=None):
                captured["url"] = url
                self.connected = False

            def connect(self, headers=None, timeout=0, connectCallback=None, **_):
                captured["headers"] = dict(headers or {})
                self.connected = True

            def disconnect(self):
                self.connected = False

        config = FakeConfig(os.urandom(32), "device-B")
        with patch.object(stomp_module, "ClipboardManager", MagicMock()), patch.object(
            stomp_module, "NotificationManager", MagicMock()
        ):
            manager = stomp_module.STOMPManager(config, is_login_phase=False)
        with patch.object(stomp_module, "Client", FakeClient), patch.object(
            stomp_module, "websocket_sslopt_for_config", lambda _: None
        ):
            ok, message = manager._connect_once()
        self.assertTrue(ok, message)
        headers = captured["headers"]
        self.assertNotIn("x-clipcascade-binary", headers)
        self.assertNotIn("x-clipcascade-recipient-updates", headers)
        self.assertEqual(headers.get("x-clipcascade-no-self-echo"), "true")
        self.assertEqual(headers.get(LIMIT_HEADER), "1048576")


class StompSendSeamTests(unittest.TestCase):
    def test_frame_carries_v2_envelope_and_only_server_modelled_fields(self):
        config = FakeConfig(os.urandom(32), "device-A")
        with patch.object(stomp_module, "ClipboardManager", MagicMock()), patch.object(
            stomp_module, "NotificationManager", MagicMock()
        ):
            manager = stomp_module.STOMPManager(config, is_login_phase=False)
        manager.clipboard_manager = _passthrough_clipboard()
        manager.is_connected = True
        manager.client = MagicMock()
        manager.send("héllo")
        manager.client.send.assert_called_once()
        frame = json.loads(manager.client.send.call_args.kwargs["body"])
        self.assertLessEqual(set(frame), {"payload", "type", "metadata"})
        self.assertEqual(frame["metadata"], {"contentSizeBytes": len("héllo".encode("utf-8"))})
        envelope = json.loads(frame["payload"])
        self.assertEqual(envelope.get("v"), 2)
        self.assertEqual(envelope.get("senderDeviceId"), "device-A")
        self.assertNotIn("héllo", frame["payload"])


class FakeChannel:
    readyState = "open"
    bufferedAmount = 0

    def __init__(self):
        self.sent = []

    def send(self, body):
        self.sent.append(body)


def _bare_p2p(config):
    """A P2PManager with its transfer state but no event loop or signaling."""
    from collections import OrderedDict
    from threading import Lock

    manager = p2p_module.P2PManager.__new__(p2p_module.P2PManager)
    manager.config = config
    manager.clipboard_manager = _passthrough_clipboard()
    manager.cipher_manager = CipherManager(config)
    manager.notification_manager = MagicMock()
    manager.replay_cache = p2p_module.ReplayCache()
    manager.disconnected = False
    manager._send_generation = 0
    manager._preparation_lock = asyncio.Lock()
    manager._discarded_fragments = OrderedDict()
    manager._peer_receive_limits = {}
    manager.sending_fragment_id = ""
    manager.receiving_fragments = {}
    manager.sending_fragment_stats = None
    manager.receiving_fragment_stats = None
    manager._stream_received_bytes = {}
    manager._envelope_lock = Lock()
    manager.data_channels = {}
    return manager


class P2PSeamTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)
        self.sender = _bare_p2p(FakeConfig(self.key, "device-A"))
        self.receiver = _bare_p2p(FakeConfig(self.key, "device-B"))
        self.channel = FakeChannel()
        self.sender.data_channels = {"peer-B": self.channel}

    def _send(self, text):
        self.channel.sent.clear()
        asyncio.run(self.sender._send(text, "text"))
        self.assertTrue(self.channel.sent, "sender produced no messages")
        return list(self.channel.sent)

    def _delivered(self):
        return [
            call.kwargs.get("content")
            for call in self.receiver.clipboard_manager.content_to_clipboard.call_args_list
        ]

    def test_capability_message_advertises_no_binary_format(self):
        message = json.loads(capability_message(FakeConfig(self.key, "device-A")))
        self.assertEqual(message["capabilities"]["transferFormats"], [])

    def test_sender_emits_json_v2_only(self):
        for body in self._send("hello"):
            self.assertIsInstance(body, str)
            message = json.loads(body)
            envelope = json.loads(message["payload"])
            self.assertEqual(envelope.get("v"), 2)
            self.assertEqual(envelope.get("senderDeviceId"), "device-A")

    def test_round_trip_and_replay(self):
        bodies = self._send("hello")
        for body in bodies:
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), ["hello"])
        for body in bodies:
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), ["hello"])

    def test_fragmented_round_trip(self):
        text = "x" * 40000
        bodies = self._send(text)
        self.assertGreater(len(bodies), 1)
        for body in bodies:
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), [text])

    def test_binary_message_is_refused(self):
        for body in self._send("hello"):
            self.receiver._receive(body.encode("utf-8"), "peer-A")
        self.assertEqual(self._delivered(), [])
        self.assertEqual(self.receiver.clipboard_manager.mock_calls, [])

    def test_legacy_blob_is_refused_by_default(self):
        body = json.dumps({"payload": _legacy_blob(self.key), "type": "text"})
        self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), [])

    def test_declared_wire_size_cannot_raise_the_cap(self):
        self.receiver.config.data["max_clipboard_size_local_limit_bytes"] = 100
        fragment_id = str(uuid.uuid4())

        def fragment(index):
            return json.dumps({
                "payload": "y" * 200,
                "type": "text",
                "metadata": {
                    "id": fragment_id, "isFragmented": True, "index": index,
                    "totalFragments": 5, "combinedRawPayloadSizeInBytes": 50,
                    "wireSizeInBytes": 10 ** 9,
                },
            })

        self.receiver._receive(fragment(0), "peer-A")
        self.receiver._receive(fragment(1), "peer-A")
        self.assertIn(fragment_id, self.receiver.receiving_fragments)
        self.receiver._receive(fragment(2), "peer-A")
        self.assertNotIn(fragment_id, self.receiver.receiving_fragments)
        self.receiver._receive(fragment(3), "peer-A")
        self.assertEqual(self.receiver.receiving_fragments, {})
        self.assertEqual(self._delivered(), [])


class ServerDiscoveryPolicyTests(unittest.TestCase):
    def _config(self, **data):
        return types.SimpleNamespace(data=dict({"cookie": {"JSESSIONID": "s"}}, **data))

    def test_public_cleartext_server_is_refused_before_any_request(self):
        requests = MagicMock()
        config = self._config(server_url="http://example.com:8080")
        with self.assertRaises(ValueError):
            discovery_module.discover_server(config, requests)
        requests.get.assert_not_called()

    def test_missing_endpoint_rebuilds_socket_url_from_server_url(self):
        not_found = Exception("404")
        not_found.response = types.SimpleNamespace(status_code=404)
        requests = MagicMock()
        requests.get.side_effect = not_found
        config = self._config(
            server_url="https://clip.example.com",
            server_mode="P2S",
            websocket_url="ws://attacker.example.com/clipsocket",
        )
        discovery_module.discover_server(config, requests)
        self.assertTrue(config.data["websocket_url"].startswith("wss://clip.example.com"))

    def test_p2p_without_local_limit_gets_a_bounded_default(self):
        responses = {"/server-mode": {"mode": "P2P"}, "/stun-url": {"url": "stun:stun.example.com:3478"}}
        requests = MagicMock()
        requests.get.side_effect = lambda url, **_: types.SimpleNamespace(
            status_code=200, json=lambda: responses[url.rsplit("8080", 1)[-1]]
        )
        config = self._config(
            server_url="http://192.168.1.5:8080", max_clipboard_size_local_limit_bytes=None
        )
        discovery_module.discover_server(config, requests)
        self.assertEqual(config.data["server_mode"], "P2P")
        self.assertEqual(
            config.data["max_clipboard_size_local_limit_bytes"], discovery_module.MAX_SIZE
        )
        for call in requests.get.call_args_list:
            self.assertTrue(call.kwargs["url"].startswith("http://192.168.1.5:8080/"))


class InboundContentTests(unittest.TestCase):
    def _manager(self, limit):
        manager = clipboard_module.ClipboardManager.__new__(clipboard_module.ClipboardManager)
        manager.config = FakeConfig(b"k" * 32, "device-B", max_clipboard_size_local_limit_bytes=limit)
        return manager

    def test_oversize_image_is_refused_before_decoding(self):
        manager = self._manager(10)
        payload = base64.b64encode(os.urandom(100)).decode("ascii")
        with patch.object(clipboard_module.binary, "original_content") as decode:
            with self.assertRaises(ValueError):
                manager.decode_inbound_content(payload, "image")
        decode.assert_not_called()

    def test_oversize_files_are_refused_before_decoding(self):
        manager = self._manager(10)
        payload = json.dumps({"a.bin": base64.b64encode(os.urandom(100)).decode("ascii")})
        with patch.object(clipboard_module.binary, "original_content") as decode:
            with self.assertRaises(ValueError):
                manager.decode_inbound_content(payload, "files")
        decode.assert_not_called()

    def test_files_within_limit_decode_to_bytes(self):
        manager = self._manager(1024)
        payload = json.dumps({"a.txt": base64.b64encode(b"hi").decode("ascii")})
        self.assertEqual(manager.decode_inbound_content(payload, "files"), {"a.txt": b"hi"})

    def test_non_text_payload_and_unknown_type_are_refused(self):
        manager = self._manager(1024)
        with self.assertRaises(ValueError):
            manager.decode_inbound_content(b"raw", "image")
        with self.assertRaises(ValueError):
            manager.decode_inbound_content("x", "binary")

    def test_received_file_names_cannot_leave_the_folder(self):
        used = set()
        for name in ("../../evil.txt", "/etc/passwd", "..\\..\\evil.txt", "a\x00b"):
            try:
                safe = clipboard_module.ClipboardManager.sanitize_received_filename(name, used)
            except ValueError:
                continue
            self.assertEqual(os.path.basename(safe), safe)
            self.assertNotIn("\\", safe)
            self.assertNotIn(safe, ("", ".", ".."))
        for name in ("..", ".", "", "../"):
            with self.assertRaises(ValueError):
                clipboard_module.ClipboardManager.sanitize_received_filename(name, set())


class SaveDownloadFileTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def test_path_components_are_refused(self):
        for name in ("../evil.txt", "a/b.txt", "a\\b.txt", "..", ".", "", "x\0y"):
            with self.assertRaises(ValueError):
                file_utils.save_download_file(self.directory, name, b"data")
        self.assertEqual(os.listdir(self.directory), [])

    def test_existing_file_is_never_replaced(self):
        first = file_utils.save_download_file(self.directory, "a.txt", b"one")
        second = file_utils.save_download_file(self.directory, "a.txt", b"two")
        self.assertNotEqual(first, second)
        with open(first, "rb") as stream:
            self.assertEqual(stream.read(), b"one")
        with open(second, "rb") as stream:
            self.assertEqual(stream.read(), b"two")

    @unittest.skipIf(os.name == "nt", "POSIX permission bits")
    def test_received_file_is_owner_only(self):
        path = file_utils.save_download_file(self.directory, "a.txt", b"one")
        self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
