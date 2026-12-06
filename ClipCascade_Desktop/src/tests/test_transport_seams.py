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
import io
import json
import os
import shutil
import socket
import stat
import sys
import tempfile
import threading
import types
import unittest
import uuid
import warnings
from collections import OrderedDict
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

SRC_ROOT = Path(__file__).resolve().parents[1]
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

from utils.cipher_manager import CipherManager  # noqa: E402
from utils.protocol_v2 import build_transport_frame, wrap_outbound  # noqa: E402
from utils.transfer_limits import LIMIT_HEADER, capability_message, frame_limit  # noqa: E402
from utils import update_checker  # noqa: E402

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


def _from_project(module):
    """True for a module or package loaded from this source tree."""
    places = [getattr(module, "__file__", None)]
    places.extend(getattr(module, "__path__", None) or [])
    for place in places:
        if place and Path(place).resolve().is_relative_to(SRC_ROOT):
            return True
    return False


@contextlib.contextmanager
def _isolated_imports():
    """Import with stand-ins, then forget the stand-ins and the project modules
    that were imported with them.

    Third-party modules imported meanwhile stay loaded. Forgetting them splits
    a package in two: requests keeps the first http.cookiejar through its
    package attribute while a later import loads a second copy, and the cookie
    jars of the two copies no longer pass each other's isinstance checks.
    """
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
            if name in stubs or _from_project(sys.modules[name]):
                sys.modules.pop(name, None)
        sys.modules.update(saved)


def _load(module_name):
    with _isolated_imports():
        return importlib.import_module(module_name)


if importlib.util.find_spec("PIL") is not None:
    # Pillow registers format plugins lazily into whichever PIL.Image is in
    # sys.modules at that moment. Import it before the isolated loads so they
    # share one copy rather than one that is forgotten afterwards.
    import PIL.Image

    PIL.Image.init()

stomp_module = _load("stomp_ws.stomp_manager")
p2p_module = _load("p2p.p2p_manager")
clipboard_module = _load("clipboard.clipboard_manager")
discovery_module = _load("utils.server_discovery")
file_utils = _load("clipboard.file_utils")
stomp_client_module = _load("stomp_ws.client")
request_module = _load("utils.request_manager")
notification_module = _load("utils.notification_manager")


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
            def __init__(self, url, headers=None, on_close_callback=None, sslopt=None,
                         max_frame_bytes=None):
                captured["url"] = url
                captured["max_frame_bytes"] = max_frame_bytes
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
        self.assertTrue(callable(captured["max_frame_bytes"]))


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
    manager._held_signaling = {}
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
                    "totalFragments": 7, "combinedRawPayloadSizeInBytes": 50,
                    "wireSizeInBytes": 10 ** 9,
                },
            })

        # The cap is limit x FRAME_EXPANSION (800 bytes here), whatever the
        # sender declares: four 200-byte fragments fit, the fifth does not.
        for index in range(4):
            self.receiver._receive(fragment(index), "peer-A")
        self.assertIn(fragment_id, self.receiver.receiving_fragments)
        self.receiver._receive(fragment(4), "peer-A")
        self.assertNotIn(fragment_id, self.receiver.receiving_fragments)
        self.receiver._receive(fragment(5), "peer-A")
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
        for name in ("../../evil.txt", "/etc/passwd", "..\\..\\evil.txt", "a\x00b",
                     "..", ".", "", "../"):
            # Unsafe names are rewritten, not refused: see test_received_filenames.
            safe = clipboard_module.ClipboardManager.sanitize_received_filename(name, used)
            self.assertEqual(os.path.basename(safe), safe)
            self.assertNotIn("\\", safe)
            self.assertNotIn("/", safe)
            self.assertNotIn(safe, ("", ".", ".."))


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



class P2PAuthenticationTests(unittest.TestCase):
    def setUp(self):
        self.key = os.urandom(32)
        self.sender = _bare_p2p(FakeConfig(self.key, "device-A"))
        self.receiver = _bare_p2p(FakeConfig(self.key, "device-B"))
        self.channel = FakeChannel()
        self.sender.data_channels = {"peer-B": self.channel}

    def _send(self, text, sender=None):
        sender = sender or self.sender
        channel = next(iter(sender.data_channels.values()))
        channel.sent.clear()
        asyncio.run(sender._send(text, "text"))
        self.assertTrue(channel.sent, "sender produced no messages")
        return list(channel.sent)

    def _delivered(self, manager=None):
        manager = manager or self.receiver
        return [
            call.kwargs.get("content")
            for call in manager.clipboard_manager.content_to_clipboard.call_args_list
        ]

    def test_plain_message_without_envelope_is_refused_with_cipher_off(self):
        self.receiver.config.data["cipher_enabled"] = False
        body = json.dumps({"payload": "hello", "type": "text"})
        self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), [])
        self.receiver.config.data["allow_legacy_v1"] = True
        self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), ["hello"])

    def test_cipher_off_still_applies_replay_and_self_checks(self):
        for manager in (self.sender, self.receiver):
            manager.config.data["cipher_enabled"] = False
        bodies = self._send("hello")
        for _ in range(2):
            for body in bodies:
                self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), ["hello"])
        for body in bodies:
            self.sender._receive(body, "peer-B")
        self.assertEqual(self._delivered(self.sender), [])

    def test_message_without_metadata_is_held_to_one_fragment(self):
        bodies = self._send("x" * 40000)
        self.assertGreater(len(bodies), 1)
        wire = "".join(json.loads(body)["payload"] for body in bodies)
        self.receiver._receive(json.dumps({"payload": wire, "type": "text"}), "peer-A")
        self.assertEqual(self._delivered(), [])

    def test_unauthenticated_message_does_not_cancel_an_outgoing_transfer(self):
        self.receiver._send_generation = 7
        self.receiver.sending_fragment_id = "outgoing"
        forger = _bare_p2p(FakeConfig(os.urandom(32), "device-A"))
        forger.data_channels = {"peer-B": FakeChannel()}
        for body in self._send("forged", sender=forger):
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), [])
        self.assertEqual(self.receiver._send_generation, 7)
        self.assertEqual(self.receiver.sending_fragment_id, "outgoing")
        self.receiver.clipboard_manager.cancel_preparation.assert_not_called()

        for body in self._send("hello"):
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self._delivered(), ["hello"])
        self.assertEqual(self.receiver._send_generation, 8)
        self.assertEqual(self.receiver.sending_fragment_id, "")
        self.receiver.clipboard_manager.cancel_preparation.assert_called_once()

    def test_first_fragment_alone_does_not_cancel_an_outgoing_transfer(self):
        bodies = self._send("x" * 40000)
        self.receiver._send_generation = 3
        self.receiver._receive(bodies[0], "peer-A")
        self.assertEqual(self.receiver._send_generation, 3)
        for body in bodies[1:]:
            self.receiver._receive(body, "peer-A")
        self.assertEqual(self.receiver._send_generation, 4)
        self.assertEqual(self._delivered(), ["x" * 40000])

    def test_outbound_limit_is_exactly_what_send_accepts_for_images(self):
        sender = _bare_p2p(FakeConfig(
            self.key, "device-A", cipher_enabled=False, max_clipboard_size_local_limit_bytes=400
        ))
        channel = FakeChannel()
        sender.data_channels = {"peer-B": channel}
        limit = sender.outbound_content_limit()
        self.assertEqual(limit, 300)
        asyncio.run(sender._send(b"\0" * (limit + 1), "image"))
        self.assertEqual(channel.sent, [])
        asyncio.run(sender._send(b"\0" * limit, "image"))
        self.assertTrue(channel.sent)


class P2PSignalingTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()
        self.trust_path = os.path.join(self.directory, "trusted_peers.json")
        self.manager = _bare_p2p(FakeConfig(os.urandom(32), "device-B"))
        self.manager._trust_store = p2p_module.PeerTrustStore(self.trust_path)
        self.manager._pending_public_keys = OrderedDict()
        self.manager._peer_id_to_device = OrderedDict()
        self.manager.my_peer_id = None
        self.manager._pending_peer_list = None
        self.manager._handle_peer_list = AsyncMock()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _deliver(self, message):
        asyncio.run(self.manager._on_ws_message_async(json.dumps(message)))

    @staticmethod
    def _announce(identity):
        peer_id = str(uuid.uuid4())
        return p2p_module.sign_signaling(identity, {
            "type": "DEVICE_ANNOUNCE",
            "fromPeerId": peer_id,
            "peerId": peer_id,
            "publicKey": identity.public_pem,
        })

    def test_peer_list_is_bounded_and_validated(self):
        peers = [str(uuid.uuid4()) for _ in range(self.manager.MAX_ROOM_PEERS)]
        self._deliver({"type": "PEER_LIST", "peers": peers})
        self.manager._handle_peer_list.assert_awaited_once_with(peers)
        for bad in (peers + [str(uuid.uuid4())], ["../peer"], ["p" * 129], [""], [7], "peer"):
            self.manager._handle_peer_list.reset_mock()
            self._deliver({"type": "PEER_LIST", "peers": bad})
            self.manager._handle_peer_list.assert_not_awaited()

    def test_assigned_id_must_be_a_short_plain_id(self):
        self._deliver({"type": "ASSIGNED_ID", "peerId": "p" * 129})
        self.assertIsNone(self.manager.my_peer_id)

    def test_invalid_device_id_is_refused_before_trust(self):
        identity = p2p_module.load_or_create_identity(None, "service", "account")
        announce = self._announce(identity)
        announce["deviceId"] = "../" + identity.device_id
        self.assertFalse(self.manager._is_signed_peer_allowed(announce))
        self.assertEqual(self.manager._trust_store.list_peers(), {})

    def test_announced_devices_are_bounded_in_memory_and_on_disk(self):
        self.manager.MAX_KNOWN_DEVICES = 3
        self.manager._trust_store = p2p_module.PeerTrustStore(self.trust_path, max_peers=3)
        identities = [
            p2p_module.load_or_create_identity(None, "service", "account") for _ in range(5)
        ]
        for identity in identities:
            self.assertTrue(self.manager._is_signed_peer_allowed(self._announce(identity)))
        newest = [identity.device_id for identity in identities[-3:]]
        self.assertEqual(list(self.manager._pending_public_keys), newest)
        with open(self.trust_path, encoding="utf-8") as stream:
            self.assertEqual(list(json.load(stream)["peers"]), newest)
        self.assertEqual(list(p2p_module.PeerTrustStore(self.trust_path).list_peers()), newest)

    def test_oversized_trust_file_is_trimmed_on_load(self):
        peers = {f"device-{i}": {"public_pem": "pem", "label": "tofu", "trusted_at": i} for i in range(5)}
        with open(self.trust_path, "w", encoding="utf-8") as stream:
            json.dump({"peers": peers}, stream)
        store = p2p_module.PeerTrustStore(self.trust_path, max_peers=3)
        self.assertEqual(list(store.list_peers()), ["device-2", "device-3", "device-4"])


class StompFrameLimitTests(unittest.TestCase):
    @staticmethod
    def _frame(body):
        return (
            "MESSAGE\nsubscription:sub-0\nmessage-id:1\n"
            f"destination:/user/queue/cliptext\n\n{body}\x00"
        )

    def _client(self, limit):
        client = stomp_client_module.Client(
            "ws://127.0.0.1:9/clipsocket", {}, max_frame_bytes=lambda: limit
        )
        callback = MagicMock()
        client.subscriptions["sub-0"] = callback
        return client, callback

    def test_frame_over_the_limit_is_dropped_before_parsing(self):
        client, callback = self._client(200)
        with patch.object(stomp_client_module.Frame, "unmarshall_single") as parse:
            client._on_message(None, self._frame("x" * 300))
        parse.assert_not_called()
        client._on_message(None, self._frame("x" * 10))
        callback.assert_called_once()

    def test_frame_size_is_counted_in_bytes(self):
        client, callback = self._client(200)
        frame = self._frame("é" * 90)
        self.assertLess(len(frame), 200)
        client._on_message(None, frame)
        callback.assert_not_called()

    def test_worst_case_legitimate_frame_fits_the_limit(self):
        # Control characters expand the most: JSON escapes each one to six
        # bytes, and the relay frame or encryption adds more.
        limit = 100_000
        for cipher in (True, False):
            config = FakeConfig(os.urandom(32), "device-A", cipher_enabled=cipher)
            envelope = wrap_outbound(
                payload="\x01" * limit, payload_type="text", config_data=config.data,
                cipher_manager=CipherManager(config), cipher_enabled=cipher,
            )
            frame = self._frame(json.dumps(build_transport_frame(envelope, payload_type="text")))
            size = len(frame.encode("utf-8"))
            self.assertGreater(size, limit * 6)
            self.assertLessEqual(size, frame_limit(limit))


@unittest.skipUnless(importlib.util.find_spec("websocket"), "websocket-client is not installed")
class WebSocketRedirectTests(unittest.TestCase):
    def test_both_transports_disable_redirects_at_import(self):
        for module in (stomp_client_module, p2p_module):
            self.assertEqual(module.websocket._core.SUPPORTED_REDIRECT_STATUSES, ())
            self.assertEqual(module.websocket._handshake.SUPPORTED_REDIRECT_STATUSES, ())

    def test_handshake_redirect_is_not_followed(self):
        websocket = stomp_client_module.websocket
        target = socket.socket()
        redirector = socket.socket()
        try:
            for listener in (target, redirector):
                listener.bind(("127.0.0.1", 0))
                listener.listen(1)
            target.settimeout(0.5)
            redirector.settimeout(5)
            target_port = target.getsockname()[1]

            def answer_with_redirect():
                connection, _ = redirector.accept()
                with connection:
                    connection.settimeout(5)
                    request = b""
                    while b"\r\n\r\n" not in request:
                        chunk = connection.recv(4096)
                        if not chunk:
                            break
                        request += chunk
                    connection.sendall(
                        b"HTTP/1.1 302 Found\r\n"
                        + f"Location: ws://127.0.0.1:{target_port}/clipsocket\r\n".encode()
                        + b"Content-Length: 0\r\n\r\n"
                    )

            server = threading.Thread(target=answer_with_redirect, daemon=True)
            server.start()
            client = websocket.WebSocket()
            with self.assertRaises(websocket.WebSocketException):
                client.connect(
                    f"ws://127.0.0.1:{redirector.getsockname()[1]}/clipsocket",
                    header={"Cookie": "JSESSIONID=secret;"},
                    timeout=5,
                )
            client.close()
            server.join(5)
            with self.assertRaises(socket.timeout):
                target.accept()
        finally:
            target.close()
            redirector.close()


class _Response:
    def __init__(self, status_code, location=None, text=""):
        self.status_code = status_code
        self.headers = {"Location": location} if location is not None else {}
        self.text = text

    @property
    def is_redirect(self):
        return "Location" in self.headers and self.status_code in (301, 302, 303, 307, 308)


class _Session:
    def __init__(self, post_response, get_response=None):
        self.get_response = get_response or _Response(200, text="<form></form>")
        self.post_response = post_response
        self.calls = []
        self.cookies = types.SimpleNamespace(get_dict=lambda: {"JSESSIONID": "authenticated"})

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        return self.get_response

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        return self.post_response


class LoginRedirectTests(unittest.TestCase):
    def _login(self, session):
        config = types.SimpleNamespace(data={
            "server_url": "https://clip.example.com", "username": "u", "password": "a" * 64,
            "ssl_ca_bundle": "",
        })
        fields = {"_csrf": {"value": "csrf-token"}, "login_format": {"value": "2"}}
        page = types.SimpleNamespace(find=lambda _tag, attrs: fields.get(attrs["name"]))
        with patch.object(request_module.requests, "Session", lambda: session), patch.object(
            request_module, "BeautifulSoup", lambda *_: page
        ):
            result = request_module.RequestManager(config).login()
        for _, _, kwargs in session.calls:
            self.assertIs(kwargs.get("allow_redirects"), False)
        return result

    def test_redirect_home_on_the_same_origin_is_a_successful_login(self):
        for location in ("/", "https://clip.example.com/", "https://CLIP.example.com:443/"):
            session = _Session(_Response(302, location))
            ok, _, cookie = self._login(session)
            self.assertTrue(ok, location)
            self.assertEqual(cookie, {"JSESSIONID": "authenticated"})
            self.assertEqual([call[0] for call in session.calls], ["GET", "POST"])

    def test_redirect_back_to_the_login_page_is_a_failed_login(self):
        ok, _, cookie = self._login(_Session(_Response(302, "/login?error")))
        self.assertFalse(ok)
        self.assertIsNone(cookie)

    def test_redirect_to_another_origin_is_refused_and_not_followed(self):
        for status, location in ((302, "https://evil.example.com/"),
                                 (307, "https://evil.example.com/login"),
                                 (302, "http://clip.example.com/"),
                                 (302, "https://clip.example.com:8443/")):
            session = _Session(_Response(status, location))
            ok, _, cookie = self._login(session)
            self.assertFalse(ok, location)
            self.assertIsNone(cookie)
            self.assertEqual([call[0] for call in session.calls], ["GET", "POST"])

    def test_redirected_login_page_is_not_followed(self):
        session = _Session(None, get_response=_Response(301, "https://evil.example.com/login"))
        ok, message, _ = self._login(session)
        self.assertFalse(ok)
        self.assertIn("evil.example.com", message)
        self.assertEqual([call[0] for call in session.calls], ["GET"])


class UpdateCheckTests(unittest.TestCase):
    def test_nothing_is_fetched_while_update_notifications_are_off(self):
        fetch = MagicMock(return_value=[True, "9.9.9", "1.0.0", "url"])
        enabled = {"value": False}
        checker = update_checker.UpdateChecker(fetch, enabled=lambda: enabled["value"])
        self.assertEqual(checker._check_once(), update_checker.DISABLED_INTERVAL)
        fetch.assert_not_called()
        enabled["value"] = True
        self.assertEqual(checker._check_once(), update_checker.CHECK_INTERVAL)
        fetch.assert_called_once()

    def test_update_check_and_release_page_belong_to_this_project(self):
        from core import constants

        self.assertTrue(constants.VERSION_URL.startswith(
            "https://raw.githubusercontent.com/Sathvik-Rao/ClipCascade/"))
        self.assertTrue(constants.RELEASE_URL.startswith(
            "https://github.com/Sathvik-Rao/ClipCascade/"))


class TerminalEchoTests(unittest.TestCase):
    def test_control_characters_are_stripped(self):
        self.assertEqual(
            notification_module.strip_control_characters("a\x1b[31mb\x9bc\x07d\ne\x7f"),
            "a[31mbcde",
        )


class LinuxImageMimeTests(unittest.TestCase):
    def test_only_allow_listed_image_types_are_forwarded(self):
        monitor = importlib.import_module("clipboard.clipboard_monitor_linux")
        self.assertEqual(monitor.convert_mime_to_generic_type(["image/svg+xml", "text/plain"]), "text")
        self.assertEqual(monitor.convert_mime_to_generic_type(["image/x-eps"]), "unknown")
        mimes = ["image/svg+xml", "image/jpeg"]
        self.assertEqual(monitor.convert_mime_to_generic_type(mimes), "image")
        self.assertEqual(monitor.select_image_mime(mimes), "image/jpeg")
        self.assertEqual(monitor.select_image_mime(["image/webp", "image/png"]), "image/png")


def _manager_with_limits(local_limit=None, outbound_limit=None):
    manager = clipboard_module.ClipboardManager.__new__(clipboard_module.ClipboardManager)
    manager.config = FakeConfig(b"k" * 32, "device-B", max_clipboard_size_local_limit_bytes=local_limit)
    manager._can_send_content = None
    manager._outbound_limit = outbound_limit
    manager._attachment_loading = None
    manager.notification_manager = MagicMock()
    return manager


class OutboundFilesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.directory, ignore_errors=True)

    def _files(self, count, size):
        paths = []
        for index in range(count):
            path = os.path.join(self.directory, f"f{index}.bin")
            with open(path, "wb") as stream:
                stream.write(b"x" * size)
            paths.append(path)
        return paths

    def test_files_over_the_transport_limit_are_never_read(self):
        paths = self._files(2, 100)
        manager = _manager_with_limits(outbound_limit=lambda: 150)
        callback = MagicMock()
        with patch.object(clipboard_module, "encode_files") as encode:
            manager.prepare_clipboard(callback, paths, "files")
        encode.assert_not_called()
        callback.assert_not_called()
        manager._outbound_limit = lambda: 200
        manager.prepare_clipboard(callback, paths, "files")
        callback.assert_called_once()

    def test_more_files_than_receivers_accept_are_never_read(self):
        manager = _manager_with_limits()
        callback = MagicMock()
        with patch.object(clipboard_module, "encode_files") as encode:
            manager.prepare_clipboard(callback, self._files(1001, 0), "files")
        encode.assert_not_called()
        callback.assert_not_called()


class InboundFilesTests(unittest.TestCase):
    def test_more_than_the_file_cap_is_refused_before_decoding(self):
        manager = _manager_with_limits(local_limit=10 ** 6)
        with patch.object(clipboard_module.binary, "original_content") as decode:
            with self.assertRaises(ValueError):
                manager.decode_inbound_content(json.dumps({f"f{i}": "" for i in range(1001)}), "files")
        decode.assert_not_called()
        files = manager.decode_inbound_content(json.dumps({f"f{i}": "" for i in range(1000)}), "files")
        self.assertEqual(len(files), 1000)

    def test_colliding_names_are_numbered_in_linear_time(self):
        class CountingSet(set):
            lookups = 0

            def __contains__(self, item):
                CountingSet.lookups += 1
                return super().__contains__(item)

        used, suffixes = CountingSet(), {}
        names = [
            clipboard_module.ClipboardManager.sanitize_received_filename("a.txt", used, suffixes)
            for _ in range(2000)
        ]
        self.assertEqual(names[:3], ["a.txt", "a_1.txt", "a_2.txt"])
        self.assertEqual(len(set(names)), 2000)
        self.assertLess(CountingSet.lookups, 3 * 2000)

        used, suffixes = set(), {}
        names = [
            clipboard_module.ClipboardManager.sanitize_received_filename(name, used, suffixes)
            for name in ("a.txt", "a_1.txt", "a.txt", "A.TXT")
        ]
        self.assertEqual(names, ["a.txt", "a_1.txt", "a_2.txt", "A_3.TXT"])

    UNSAFE_NAMES = (
        "CON", "con.txt", "Lpt1.tar.gz", "COM9", "aux .txt", "NUL", "com¹.log",
        "a:b.txt", "notes:secret", "report.txt.", "bell\x07.txt", "csi\x9b.txt", "del\x7f",
    )
    SAFE_NAMES = ("console.txt", "COM10.txt", "aux_file.txt", "nul-device.md", ".hidden", "a.b.c")

    def test_names_unsafe_on_windows_are_rewritten_everywhere(self):
        for name in self.UNSAFE_NAMES:
            safe = clipboard_module.ClipboardManager.sanitize_received_filename(name, set())
            self.assertNotEqual(safe, name)
            file_utils.check_portable_filename(safe)
        for name in self.SAFE_NAMES:
            self.assertEqual(
                clipboard_module.ClipboardManager.sanitize_received_filename(name, set()), name
            )

    def test_unsafe_names_are_never_written(self):
        directory = tempfile.mkdtemp()
        try:
            for name in self.UNSAFE_NAMES + ("report.txt ",):
                with self.assertRaises(ValueError, msg=name):
                    file_utils.save_download_file(directory, name, b"data")
            self.assertEqual(os.listdir(directory), [])
        finally:
            shutil.rmtree(directory, ignore_errors=True)


@unittest.skipUnless(importlib.util.find_spec("PIL"), "Pillow is not installed")
class InboundImageTests(unittest.TestCase):
    EPS = b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 10 10\n0 0 moveto\n"

    def test_eps_is_never_decoded(self):
        self.assertIs(clipboard_module.EpsImagePlugin.gs_binary, False)
        with self.assertRaises(OSError):
            clipboard_module.open_image(io.BytesIO(self.EPS))

    def test_received_eps_never_reaches_the_clipboard(self):
        manager = _manager_with_limits(local_limit=10 ** 6)
        manager.paste = MagicMock()
        manager.content_to_clipboard(self.EPS, "image")
        manager.paste.assert_not_called()

    def test_supported_image_is_decoded(self):
        image_module = clipboard_module.Image
        with io.BytesIO() as buffer:
            image_module.new("RGB", (4, 3)).save(buffer, format="PNG")
            data = buffer.getvalue()
        self.assertEqual(clipboard_module.open_image(io.BytesIO(data)).size, (4, 3))

    def test_decompression_bomb_is_refused_before_it_is_decoded(self):
        image_module = clipboard_module.Image
        with io.BytesIO() as buffer:
            image_module.new("1", (8000, 7000)).save(buffer, format="PNG")
            data = buffer.getvalue()
        with patch.object(image_module.Image, "load") as load:
            # Whatever the process-wide warning filters say (test runners
            # replace them), the pixel check refuses the image before load().
            for action in ("ignore", "error"):
                with warnings.catch_warnings():
                    warnings.simplefilter(action, image_module.DecompressionBombWarning)
                    with self.assertRaises((ValueError, image_module.DecompressionBombWarning)):
                        clipboard_module.open_image(io.BytesIO(data))
        load.assert_not_called()


if __name__ == "__main__":
    unittest.main()
