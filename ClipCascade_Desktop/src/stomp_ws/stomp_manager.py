import json
import logging
import threading
import time

from interfaces.ws_interface import WSInterface
from utils import binary_protocol as binary
from utils.reconnect import ReconnectMixin
from stomp_ws.client import Client
from core.config import Config
from utils.cipher_manager import CipherManager
from utils.protocol_v2 import (
    CLOCK_SKEW_NOTICE,
    ClockSkewRejected,
    LegacyMessageRejected,
    ReplayCache,
    build_transport_frame,
    claim_clock_skew_notice,
    ensure_device_id,
    extract_transport_envelope,
    unwrap_inbound,
    wrap_outbound,
)
from clipboard.clipboard_manager import ClipboardManager
from utils.transfer_limits import (LIMIT_HEADER, SIZE_FIELD, receive_limit_header, valid_size,
                                  metadata_size, allows_content, receive_limit, content_size,
                                  frame_limit)
from utils.notification_manager import NotificationManager
from utils.request_manager import RequestManager
from utils.ssl_helper import websocket_sslopt_for_config
from core.constants import *

if PLATFORM.startswith(LINUX) and LINUX_USE_CLI_UI:
    from cli.tray import TaskbarPanel
else:
    from gui.tray import TaskbarPanel


class STOMPManager(ReconnectMixin, WSInterface):
    def __init__(self, config: Config, is_login_phase=True):
        self.config = config
        self._transfer_generation = 0
        self.clipboard_manager = ClipboardManager(self.config)
        self.cipher_manager = CipherManager(self.config)
        self.notification_manager = NotificationManager(self.config)
        self.replay_cache = ReplayCache()
        # One rejection notification per process; see _notify_rejection_once.
        self._rejection_notified = False
        self.sys_tray: TaskbarPanel = None
        self.first_conn_lost = True
        self.is_login_phase = is_login_phase
        self.client = None
        self.is_connected = False
        self.disconnected = False
        self.is_auto_reconnecting = False
        self._init_reconnect()

    def set_tray_ref(self, sys_tray: TaskbarPanel):
        """
        Sets the system tray reference.
        """
        self.sys_tray = sys_tray
        self.clipboard_manager.set_tray_ref(sys_tray)

    def get_total_timeout(self):
        """
        Returns the total timeout value in milliseconds."""
        return (RECONNECT_WS_TIMER * 1000) + WEBSOCKET_TIMEOUT

    def get_stats(self):
        if not self.is_connected:
            return "Disconnected" if self.disconnected else "Reconnecting…"
        loading = self.clipboard_manager.get_loading_status()
        if loading:
            return f"Connected | {loading}"
        return "Connected"

    def _connect_once(self) -> tuple[bool, str]:
        try:
            if self.is_connected:
                return True, ""
            if self.client is not None:
                self.client.disconnect()
            ensure_device_id(self.config.data)
            client = Client(
                self.config.data["websocket_url"],
                headers={
                    "Cookie": RequestManager.format_cookie(
                        self.config.data["cookie"]
                    )
                },
                on_close_callback=lambda: self._on_close(client),
                sslopt=websocket_sslopt_for_config(self.config),
                max_frame_bytes=lambda: frame_limit(self.clipboard_manager.incoming_size_limit()),
            )
            self.client = client
            client.connect(
                # Deliberately no x-clipcascade-binary (CCB1) and no
                # x-clipcascade-recipient-updates: binary frames carry no
                # protocol v2 envelope, and recipient snapshots only serve
                # binary routing. Every clipboard message stays on the JSON
                # path, where replay and metadata binding are enforced.
                headers={
                    "x-clipcascade-no-self-echo": "true",
                    LIMIT_HEADER: receive_limit_header(self.config),
                },
                timeout=WEBSOCKET_TIMEOUT,
                connectCallback=lambda _: client.subscribe(  # receive event
                    destination=SUBSCRIPTION_DESTINATION,
                    callback=lambda frame: self._receive(frame) if self.client is client and not self.disconnected else None,
                ),
            )
            if self.disconnected:
                self.disconnect()
                return False, "Websocket disconnected"

            # logging.info("Websocket connected")
            self.is_connected = True
            if not client.connected:
                raise ConnectionError("STOMP connection closed during handshake")
            self.is_auto_reconnecting = False
            self._reconnect_attempts = 0
            if not self.first_conn_lost:
                self.first_conn_lost = True
                self.notification_manager.notify(
                    title=f"{APP_NAME}: WebSocket Connection Restored 🔗",
                    message="Connection re-established",
                )

            # send event
            self.clipboard_manager.on_copy(self.send, self._on_local_change)
            return True, "Websocket connected"
        except Exception as e:
            self.is_connected = False
            if self.client is not None:
                try:
                    self.client.disconnect()
                except Exception:
                    logging.exception("Failed to close unsuccessful STOMP connection")
            msg = f"Failed to connect websocket: {e}"
            logging.error(msg)
            return False, msg

    def _on_close(self, client=None):
        if client is not None and client is not self.client:
            return
        self._transfer_generation += 1
        self.is_connected = False
        # Auto Reconnect
        if not self.is_login_phase and not self.disconnected:
            self.is_auto_reconnecting = True
            if self.first_conn_lost:
                self.notification_manager.notify(
                    title=f"{APP_NAME}: WebSocket Connection Lost ⛓️‍💥",
                    message="Check your internet connection. Retrying...",
                )
                self.first_conn_lost = False
            self._start_reconnect()

    def _on_local_change(self):
        self._transfer_generation += 1

    def send(self, payload: str, payload_type: str = "text", is_current=lambda: True, content_size_bytes=None):
        generation = self._transfer_generation
        client = self.client
        if not is_current() or not self.config.data.get("send_clipboard", True):
            return
        try:
            if self.is_connected:
                payload_hash = self.clipboard_manager.hash_clipboard(payload, payload_type)
                if payload_hash != self.clipboard_manager.previous_clipboard_hash:
                    if not valid_size(content_size_bytes):
                        content_size_bytes = content_size(payload, payload_type)
                    # Clipboard data leaves only as a protocol v2 envelope in a
                    # JSON frame; binary CCB1 is never sent (see _connect_once).
                    wire_payload = binary.legacy_content(payload, payload_type)
                    if (not is_current() or generation != self._transfer_generation or not self.is_connected
                            or client is not self.client or not self.config.data.get("send_clipboard", True)):
                        return
                    body = wrap_outbound(
                        payload=wire_payload,
                        payload_type=payload_type,
                        config_data=self.config.data,
                        cipher_manager=self.cipher_manager,
                        cipher_enabled=bool(self.config.data["cipher_enabled"]),
                    )
                    # Persist device_id / send_counter for durable replay resistance.
                    self.config.save()
                    # The server relays only {payload, type, metadata}, so the
                    # envelope travels inside payload or it does not arrive.
                    frame = build_transport_frame(body, payload_type=payload_type)
                    if valid_size(content_size_bytes):
                        # Lets the server skip receivers below their limit. The
                        # hint is not authenticated; receivers only ever drop on it.
                        frame["metadata"] = {SIZE_FIELD: content_size_bytes}
                    client.send(destination=SEND_DESTINATION, body=json.dumps(frame))
                    if generation == self._transfer_generation and client is self.client:
                        self.clipboard_manager.previous_clipboard_hash = payload_hash
        except Exception as e:
            logging.error(f"Failed to send data: {e}")

    def _receive(self, frame: any) -> str:
        # Only JSON text frames can carry a protocol v2 envelope. A binary
        # (CCB1) frame would skip replay, timestamp and metadata-binding checks,
        # so it is refused here, before anything decodes it. This client never
        # advertises CCB1, so a binary frame is unsolicited.
        if not isinstance(frame.body, str):
            logging.warning("Rejected binary STOMP frame: binary clipboard transfer is not supported")
            return
        generation = self._transfer_generation
        if not self.config.data.get("receive_clipboard", True):
            return
        # Taken before any parsing, so the skew check judges the frame by when
        # it arrived rather than by how long this device took to process it.
        received_at_ms = int(time.time() * 1000)
        try:
            if self.is_connected:
                body = json.loads(frame.body)
                if isinstance(body, dict) and "_cc_control" in body:
                    # Relay control messages are never clipboard data and must
                    # never reach decryption. This client does not request them.
                    return
                if isinstance(body, dict) and not allows_content(
                    receive_limit(self.config), metadata_size(body.get("metadata"))
                ):
                    # The size hint is unauthenticated and can only cause a drop.
                    logging.info("Incoming clipboard content exceeds the local size limit")
                    return
                # The opt-in is read once and applied at both steps: a frame
                # from a pre-3.2.0 device has no envelope to extract, so the
                # decision cannot be left to unwrap_inbound alone.
                allow_legacy = bool(self.config.data.get("allow_legacy_v1"))
                envelope = extract_transport_envelope(body, allow_legacy_v1=allow_legacy)
                payload, payload_type = unwrap_inbound(
                    envelope,
                    cipher_manager=self.cipher_manager,
                    cipher_enabled=bool(self.config.data["cipher_enabled"]),
                    replay_cache=self.replay_cache,
                    local_device_id=self.config.data.get("device_id") or None,
                    allow_legacy_v1=allow_legacy,
                    received_at_ms=received_at_ms,
                )
                payload = self.clipboard_manager.decode_inbound_content(payload, payload_type)
                if generation != self._transfer_generation:
                    return
                if self.clipboard_manager.has_clipboard_changed(payload, payload_type):
                    self._on_local_change()
                    generation = self._transfer_generation
                    self.clipboard_manager.cancel_preparation()
                    self.clipboard_manager.content_to_clipboard(
                        content=payload, type_=payload_type,
                        is_current=lambda: generation == self._transfer_generation
                    )
        except json.decoder.JSONDecodeError:
            logging.error(
                "If cipher is enabled, please make sure it is enabled on all devices"
            )
        except ValueError as e:
            logging.warning(f"Rejected inbound clipboard message: {e}")
            self._notify_rejection_once(e)
        except Exception as e:
            logging.error(f"Failed to receive data: {e}")

    def _notify_rejection_once(self, error: ValueError) -> None:
        """
        Surface a rejected-message reason to the user, once per connection.

        Every inbound message being refused looks exactly like "sync is quietly
        broken", which is how an envelope-stripping relay went unnoticed. A
        warning in a log file nobody reads is not enough for a failure that
        stops the product working.
        """
        if isinstance(error, ClockSkewRejected):
            self._notify_clock_skew_once()
            return
        # Matched by type, not by wording: the notice never fired while it
        # searched the refusal text for words the message did not contain.
        if self._rejection_notified or not isinstance(error, LegacyMessageRejected):
            return
        self._rejection_notified = True
        self.notification_manager.notify(
            title=f"{APP_NAME}: Incoming Clipboard Rejected ⚠️",
            message=(
                "Messages are arriving without protocol v2 metadata. Either a "
                "device is still below 3.2.0, or the server is dropping the "
                "envelope. Update every device, then reconnect."
            ),
        )

    def _notify_clock_skew_once(self) -> None:
        """
        Tell the user, once per run, that a device's clock is wrong.

        A device whose clock is more than ten minutes off has every message
        refused, which otherwise looks like sync silently not working.
        """
        if not claim_clock_skew_notice():
            return
        # Off the receive thread: showing a notification can block for seconds.
        threading.Thread(
            target=self.notification_manager.notify,
            kwargs={
                "title": f"{APP_NAME}: Clipboard Update Rejected ⚠️",
                "message": CLOCK_SKEW_NOTICE,
            },
            daemon=True,
        ).start()

    def disconnect(self):
        self._on_local_change()
        self._stop_reconnect()
        self.is_connected = False
        try:
            self.clipboard_manager.previous_clipboard_hash = 0
            self.disconnected = True
            self.first_conn_lost = True
            try:
                self.client.disconnect()
                self.is_connected = False
                logging.info("Websocket disconnected")
            except Exception as e:
                pass  # silent catch
            self.clipboard_manager.stop()
        except Exception as e:
            logging.error(f"Failed to disconnect websocket: {e}")
