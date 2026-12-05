import json
import logging
import re
import time
import websocket
import asyncio
import uuid
from collections import OrderedDict

from threading import Lock, Thread
from typing import Dict, List, Optional
from core.config import Config
from interfaces.ws_interface import WSInterface
from utils import binary_protocol as binary
from utils.reconnect import ReconnectMixin
from utils.transfer_flow import send_shared_fragments, TransferSuperseded
from utils.transfer_limits import (valid_size, receive_limit, capability_message,
                                  read_capability, allows_content, metadata_size, content_size,
                                  FRAME_EXPANSION)
from utils.cipher_manager import CipherManager
from clipboard.clipboard_manager import ClipboardManager
from utils.notification_manager import NotificationManager
from utils.request_manager import RequestManager
from utils.ssl_helper import websocket_sslopt_for_config
from utils.websocket_redirects import disable_handshake_redirects
from utils.aioice_compat import install_stun_retry_guard
from utils.protocol_v2 import (
    CLOCK_SKEW_NOTICE,
    ClockSkewRejected,
    ReplayCache,
    claim_clock_skew_notice,
    decrypt_legacy_blob,
    ensure_device_id,
    is_nested_envelope,
    wrap_outbound,
    unwrap_inbound,
)
from utils.device_trust import (
    load_or_create_identity,
    sign_signaling,
    verify_signaling,
    PeerTrustStore,
    trust_store_path_for_data_file,
)
from core.constants import *
from aiortc import (
    RTCPeerConnection,
    RTCIceServer,
    RTCIceCandidate,
    RTCSessionDescription,
    RTCConfiguration,
    RTCDataChannel,
)

if PLATFORM.startswith(LINUX) and LINUX_USE_CLI_UI:
    from cli.tray import TaskbarPanel
else:
    from gui.tray import TaskbarPanel

disable_handshake_redirects()

# Peer ids are server-assigned UUIDs and device ids are UUIDs; anything else in
# signaling is malformed or hostile.
_SIGNALING_ID = re.compile(r"[A-Za-z0-9_-]{1,128}")

# Peer-originated signaling, always signed. The server relays the first group
# to one peer and broadcasts the second to the whole room.
_DIRECTED_SIGNALING = frozenset({"OFFER", "ANSWER", "ICE_CANDIDATE"})
_ROOM_SIGNALING = frozenset({"DEVICE_ANNOUNCE", "PAIR_REQUEST", "PAIR_ACCEPT", "PAIR_REJECT"})
_SIGNED_SIGNALING = _DIRECTED_SIGNALING | _ROOM_SIGNALING


def is_valid_signaling_id(value) -> bool:
    return isinstance(value, str) and _SIGNALING_ID.fullmatch(value) is not None


def _remember(mapping: OrderedDict, key, value, limit: int) -> None:
    mapping[key] = value
    mapping.move_to_end(key)
    while len(mapping) > limit:
        mapping.popitem(last=False)


class P2PManager(ReconnectMixin, WSInterface):
    MAX_RECEIVING_FRAGMENTS = 4096
    MAX_FRAGMENT_ID_LENGTH = 64
    # One account's devices share a room; signaling beyond this is refused.
    MAX_ROOM_PEERS = 64
    MAX_KNOWN_DEVICES = 64
    MAX_PUBLIC_KEY_LENGTH = 1024
    # Peers joining in a burst are answered with one announce, not one each.
    ANNOUNCE_MIN_INTERVAL_SEC = 5
    # Directed signaling kept per peer while it waits for that announce.
    MAX_HELD_SIGNALING = 64

    def __init__(self, config: Config, is_login_phase=True):
        install_stun_retry_guard()
        self.config = config
        self.clipboard_manager = ClipboardManager(self.config)
        self.cipher_manager = CipherManager(self.config)
        self.notification_manager = NotificationManager(self.config)
        self.replay_cache = ReplayCache()
        self.sys_tray: TaskbarPanel = None
        self.first_conn_lost = True
        self.is_login_phase = is_login_phase
        self.ws_client = None
        self.is_connected = False
        self.disconnected = False
        self.is_auto_reconnecting = False
        self.is_clipboard_monitoring_on = False
        self._init_reconnect()
        self._disconnect_future = None

        # Fragment variables
        self._send_generation = 0
        self._preparation_lock = asyncio.Lock()
        self._discarded_fragments = OrderedDict()
        self._peer_receive_limits = {}
        self.sending_fragment_id = ""  # The id of the fragment currently being sent
        # Mapping: fragment_id:str -> {"last_received_at": float, "fragments": list[str]}
        # Refresh the timestamp on each fragment so a dropped final
        # fragment doesn't leak memory forever.
        self.receiving_fragments: dict = {}
        self.sending_fragment_stats: str = None
        self.receiving_fragment_stats: str = None
        self._stream_received_bytes: dict = {}  # stream_id -> assembled byte count
        # Allocating a counter and persisting it must not interleave between
        # two concurrent sends, or both would carry the same counter.
        self._envelope_lock = Lock()

        # Device identity + trust (signed signaling)
        self._identity = None
        # Set while the identity cannot be loaded; retrying cannot fix that.
        self.permanent_failure = None
        self._identity_failure_reported = False
        # Room members that were present when this device last announced.
        self._announced_peers: set = set()
        self._last_announce_at: Optional[float] = None
        self._announce_timer: Optional[asyncio.TimerHandle] = None
        # Offers, answers and ICE candidates for peers that have not had this
        # device's announce yet. They would refuse them as coming from an
        # unknown device, so they are sent right after the delayed announce.
        self._held_signaling: dict = {}
        self._trust_store = PeerTrustStore(
            trust_store_path_for_data_file(self.config.file_name)
        )
        self._peer_id_to_device: OrderedDict[str, str] = OrderedDict()
        self._pending_public_keys: OrderedDict[str, str] = OrderedDict()  # device_id -> public_pem

        # p2p variables
        self.my_peer_id: str = None  # Own peer id assigned by the server
        self.peers: set[str] = set()  # All peers in this 'room'
        self.peer_connections: dict[str, RTCPeerConnection] = (
            {}
        )  # Mapping: peer_id -> RTCPeerConnection
        self.data_channels: dict[str, RTCDataChannel] = {}  # Mapping: peer_id -> DataChannel
        self.live_connections: int = 0  # Number of open data channels (derived; see _sync)
        self._live_connections_lock = Lock()
        # If PEER_LIST arrives before ASSIGNED_ID (e.g. right after signaling reconnect), mesh setup waits.
        self._pending_peer_list: Optional[List[str]] = None

        # True during full P2P teardown (logout / signaling reconnect prep); suppresses ICE recovery.
        self._p2p_shutting_down: bool = False
        # Serialize recover + offer handling per peer (same asyncio loop as signaling handlers).
        self._peer_recovery_locks: Dict[str, asyncio.Lock] = {}
        self._peer_retry_attempts: dict[str, int] = {}
        self._peer_connection_deadlines: dict[str, asyncio.TimerHandle] = {}
        self._pending_ice: dict[str, list] = {}
        self._dc_heartbeat_handle: Optional[asyncio.TimerHandle] = None

        # Event loop for asyncio
        self.loop = asyncio.new_event_loop()
        self.loop_thread = Thread(
            target=self.loop.run_forever, name="P2PManagerEventLoopThread", daemon=True
        )
        self.loop_thread.start()

    def schedule_task(self, coro):
        """Submit an async function to the manager's event loop thread."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop)

    def _cancel_dc_heartbeat(self) -> None:
        if self._dc_heartbeat_handle is not None:
            self._dc_heartbeat_handle.cancel()
            self._dc_heartbeat_handle = None

    def _dc_heartbeat_tick(self) -> None:
        self._dc_heartbeat_handle = None
        if self.disconnected or self._p2p_shutting_down or not self.is_connected:
            return
        self._prune_stale_receiving_fragments()
        ping = capability_message(self.config)
        for ch in list(self.data_channels.values()):
            try:
                if getattr(ch, "readyState", "") == "open":
                    ch.send(ping)
            except Exception:
                pass
        self._schedule_next_dc_heartbeat()

    def _schedule_next_dc_heartbeat(self) -> None:
        if self.disconnected or self._p2p_shutting_down or not self.is_connected:
            return
        self._cancel_dc_heartbeat()
        self._dc_heartbeat_handle = self.loop.call_later(
            P2P_DC_HEARTBEAT_INTERVAL_SEC, self._dc_heartbeat_tick
        )

    def _restart_dc_heartbeat(self) -> None:
        self._cancel_dc_heartbeat()
        if not self.disconnected and not self._p2p_shutting_down and self.is_connected:
            self._schedule_next_dc_heartbeat()

    def set_tray_ref(self, sys_tray: TaskbarPanel):
        """
        Sets the system tray reference.
        """
        self.sys_tray = sys_tray
        self.clipboard_manager.set_tray_ref(sys_tray)

    def _sync_live_connections_count(self):
        """Set live_connections from open data channels (avoids +/- drift and negatives)."""
        with self._live_connections_lock:
            self.live_connections = sum(
                1 for ch in list(self.data_channels.values()) if getattr(ch, "readyState", "") == "open"
            )

    def get_stats(self) -> str:
        self._sync_live_connections_count()
        with self._live_connections_lock:
            n = self.live_connections
        if not self.is_connected and (self.disconnected or n == 0):
            return "Disconnected" if self.disconnected else "Reconnecting…"
        stats = f"📊 Peers: {n}"
        if not self.is_connected:
            stats += " | Signaling: Reconnecting…"
        loading = self.clipboard_manager.get_loading_status()
        if loading:
            stats += f" | {loading}"
        if self.sending_fragment_stats is not None:
            stats += f" | Sending: {self.sending_fragment_stats}"
        if self.receiving_fragment_stats is not None:
            stats += f" | Receiving: {self.receiving_fragment_stats}"
        return stats

    def get_total_timeout(self):
        """
        Returns the total timeout value in milliseconds."""
        return (RECONNECT_WS_TIMER * 1000) + WEBSOCKET_TIMEOUT

    def _connect_once(self) -> tuple[bool, str]:
        """
        Connects to the P2P websocket signaling server.
        """
        try:
            if self._disconnect_future is not None:
                self._disconnect_future.result(timeout=90)
                self._disconnect_future = None
            if self.ws_client is not None:
                if self.is_connected:
                    return True, ""
                self.ws_close()

            # Every signaling message is signed, so without the device
            # identity nothing useful can be sent. Find that out here, once,
            # rather than on every message after the socket is open.
            if self._identity_or_none() is None:
                return False, self.permanent_failure

            # Cleanup must finish before starting the socket: doing this in
            # on_open can consume the entire WebSocket handshake timeout.
            self.schedule_task(self._prepare_reconnect_bootstrap()).result(timeout=90)
            if self.disconnected:
                return False, "Websocket disconnected"
            self.ws_client = websocket.WebSocketApp(
                url=self.config.data["websocket_url"],
                header={"Cookie": RequestManager.format_cookie(self.config.data["cookie"])},
                on_open=self._on_ws_open,
                on_error=self._on_ws_error,
                on_message=self._on_ws_message,
                on_close=self._on_ws_close,
            )

            ws_run_kw = {
                "ping_interval": P2P_WS_PING_INTERVAL_SEC,
                "ping_timeout": P2P_WS_PING_TIMEOUT_SEC,
            }
            ws_sslopt = websocket_sslopt_for_config(self.config)
            if ws_sslopt:
                ws_run_kw["sslopt"] = ws_sslopt
            Thread(
                target=self.ws_client.run_forever,
                kwargs=ws_run_kw,
                daemon=True,
            ).start()

            if not self.is_clipboard_monitoring_on:
                # Start clipboard monitoring
                self.is_clipboard_monitoring_on = True
                self.clipboard_manager.on_copy(
                    self.send, self._on_local_change, self.can_send_content, self.outbound_content_limit
                )

            total_ms = 0
            while self.is_connected is False:
                if self.disconnected:
                    self.ws_close()
                    return False, "Websocket disconnected"
                time.sleep(0.25)
                total_ms += 250
                if 0 < WEBSOCKET_TIMEOUT < total_ms:
                    self.ws_close()
                    raise TimeoutError(
                        f"Connection to {self.config.data['websocket_url']} timed out"
                    )

            return True, "Websocket connected"
        except Exception as e:
            self.is_connected = False
            msg = f"Failed to connect websocket: {e}"
            logging.error(msg)
            try:
                self.ws_close()
            except Exception:
                pass
            return False, msg

    def _on_ws_close(self, ws, *args):
        if ws is not self.ws_client:
            return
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

    def _on_ws_message(self, ws, message):
        if ws is not self.ws_client:
            return
        self.schedule_task(self._on_ws_message_async(message))

    def _ensure_identity(self):
        if self._identity is not None:
            return self._identity
        ensure_device_id(self.config.data)
        # _open_keyring raises when there is no credential store at all, where
        # _keyring() returns None. An identity made without a store is never
        # saved, so every start would show each peer a new device to trust.
        keyring = self.config._open_keyring()
        account = f"{self.config._secret_account('device_identity')}"
        self._identity = load_or_create_identity(
            keyring, Config.KEYRING_SERVICE, account
        )
        # Align config device_id with signing identity when possible.
        if self._identity.device_id:
            self.config.data["device_id"] = self._identity.device_id
        return self._identity

    def _identity_or_none(self):
        """
        The device identity, or None when it cannot be loaded.

        A keyring that cannot be read (for example a headless Linux session
        without a Secret Service) fails the same way on every attempt. The
        failure is logged and shown to the user once, and recorded in
        permanent_failure so the transport stops retrying.
        """
        try:
            identity = self._ensure_identity()
        except Exception as error:
            message = (
                "P2P mode needs the operating system keyring to hold this "
                f"device's identity, and it could not be used ({error}). "
                "Install or unlock a keyring service (for example "
                "gnome-keyring or KWallet), then reconnect."
            )
            self.permanent_failure = message
            if not self._identity_failure_reported:
                self._identity_failure_reported = True
                logging.error(message)
                if not self.is_login_phase:
                    # During login the caller shows the returned message itself.
                    Thread(
                        target=self.notification_manager.notify,
                        kwargs={
                            "title": f"{APP_NAME}: P2P Unavailable ⚠️",
                            "message": message,
                        },
                        daemon=True,
                    ).start()
            return None
        self.permanent_failure = None
        return identity

    def _cancel_pending_announce(self) -> None:
        if self._announce_timer is not None:
            self._announce_timer.cancel()
            self._announce_timer = None

    def _announce_device(self, present_peers=()):
        """
        Broadcast this device's signed identity to the room.

        present_peers are the room members known to be connected right now;
        they receive this announce, so they need no further one.
        """
        self._cancel_pending_announce()
        identity = self._identity_or_none()
        if identity is None or self.my_peer_id is None:
            return
        self._last_announce_at = time.monotonic()
        self._announced_peers = set(present_peers) - {self.my_peer_id}
        self.ws_send({
            "type": "DEVICE_ANNOUNCE",
            "publicKey": identity.public_pem,
            "fingerprint": identity.fingerprint,
        })
        held, self._held_signaling = self._held_signaling, {}
        for peer_id, messages in held.items():
            if peer_id in self._announced_peers:
                for message in messages:
                    self.ws_send(message)

    def _hold_until_announced(self, data: dict) -> bool:
        """
        Keep directed signaling for a peer that has not had this device's
        announce yet, while that announce waits for its interval. Sent now,
        the offer would reach the peer before this device's key and be
        refused, and the pair would connect only after the 90 s recovery.
        """
        peer_id = data.get("toPeerId")
        if (
            data.get("type") not in _DIRECTED_SIGNALING
            or self._announce_timer is None
            or peer_id in self._announced_peers
        ):
            return False
        held = self._held_signaling.setdefault(peer_id, [])
        if len(held) < self.MAX_HELD_SIGNALING:
            held.append(data)
        return True

    def _announce_to_new_peers(self, peer_list) -> None:
        """
        Announce again when the room gains a member that has not seen us.

        The server does not replay earlier announces, so a device that joins
        later would never learn this device's key and would refuse its signed
        offers. Announces are coalesced to one per ANNOUNCE_MIN_INTERVAL_SEC.
        """
        if self.my_peer_id is None:
            return  # The announce sent on ASSIGNED_ID will cover this list.
        current = set(peer_list) - {self.my_peer_id}
        self._announced_peers &= current
        if not current - self._announced_peers:
            return
        elapsed = (
            None if self._last_announce_at is None
            else time.monotonic() - self._last_announce_at
        )
        if elapsed is None or elapsed >= self.ANNOUNCE_MIN_INTERVAL_SEC:
            self._announce_device(current)
        elif self._announce_timer is None:
            self._announce_timer = self.loop.call_later(
                self.ANNOUNCE_MIN_INTERVAL_SEC - elapsed, self._announce_after_delay
            )

    def _announce_after_delay(self) -> None:
        self._announce_timer = None
        if self.disconnected or self._p2p_shutting_down or not self.is_connected:
            return
        self._announce_device(self.peers)

    def _sign_outbound(self, data: dict) -> Optional[dict]:
        """
        Sign a peer-originated signaling message, or return None to drop it.

        The server stamps every relayed message with the sender's assigned
        peer id ("fromPeerId", and "peerId" on room-wide messages). The
        signature covers every field, so those fields must already hold that
        id when the message is signed; otherwise the relayed copy differs
        from what was signed and every receiver rejects it. It also means the
        signature binds the message to the peer id the server assigned.
        Nothing can be signed before that id is known.
        """
        if self.my_peer_id is None:
            logging.debug("Dropping %s: no peer id assigned yet", data.get("type"))
            return None
        identity = self._identity_or_none()
        if identity is None:
            return None
        message = {key: value for key, value in data.items() if key != "sig"}
        message["fromPeerId"] = self.my_peer_id
        if message.get("type") in _ROOM_SIGNALING:
            message["peerId"] = self.my_peer_id
        if message.get("type") == "DEVICE_ANNOUNCE" and "publicKey" not in message:
            message["publicKey"] = identity.public_pem
        return sign_signaling(identity, message)

    def _is_signed_peer_allowed(self, data: dict) -> bool:
        """Verify signature and trust for signaling messages from peers."""
        msg_type = data.get("type")
        if msg_type in {"ASSIGNED_ID", "PEER_LIST"}:
            return True

        device_id = data.get("deviceId")
        if not is_valid_signaling_id(device_id):
            logging.warning("Rejecting signaling message type=%s with an invalid device id", msg_type)
            return False
        for field in ("fromPeerId", "peerId"):
            if field in data and not is_valid_signaling_id(data[field]):
                logging.warning("Rejecting signaling message type=%s with an invalid %s", msg_type, field)
                return False
        # The sender signs its own server-assigned peer id and the server
        # stamps the same fields on relay, so a message that verifies below
        # really came from the session with that peer id.
        from_peer = data.get("fromPeerId")
        if not is_valid_signaling_id(from_peer) or from_peer == self.my_peer_id:
            logging.warning("Rejecting signaling message type=%s without a sender peer id", msg_type)
            return False
        if msg_type in _ROOM_SIGNALING and data.get("peerId") != from_peer:
            logging.warning("Rejecting signaling message type=%s with mismatched peer ids", msg_type)
            return False
        if (msg_type in _DIRECTED_SIGNALING and self.my_peer_id is not None
                and data.get("toPeerId") != self.my_peer_id):
            logging.warning("Rejecting signaling message type=%s addressed to another peer", msg_type)
            return False

        if msg_type == "DEVICE_ANNOUNCE":
            announced_pem = data.get("publicKey")
            if (not isinstance(announced_pem, str) or not announced_pem
                    or len(announced_pem) > self.MAX_PUBLIC_KEY_LENGTH):
                logging.warning("Rejecting DEVICE_ANNOUNCE without a valid identity")
                return False
            if self._trust_store.is_trusted(device_id):
                stored = self._trust_store.get_public_pem(device_id)
                if stored != announced_pem:
                    logging.warning(
                        "Rejecting DEVICE_ANNOUNCE key change for trusted device %s",
                        device_id,
                    )
                    return False
                if not verify_signaling(data, stored):
                    logging.warning("Rejecting DEVICE_ANNOUNCE with bad signature")
                    return False
            else:
                if not verify_signaling(data, announced_pem):
                    logging.warning("Rejecting DEVICE_ANNOUNCE with bad signature")
                    return False
                # TOFU: first valid announce is trusted (same logged-in account room).
                self._trust_store.trust(device_id, announced_pem, label="tofu")
                logging.info(
                    "Trusted new P2P device %s (fp=%s)",
                    device_id,
                    data.get("fingerprint"),
                )
            _remember(self._pending_public_keys, device_id, announced_pem, self.MAX_KNOWN_DEVICES)
            _remember(self._peer_id_to_device, from_peer, device_id, self.MAX_ROOM_PEERS)
            return True

        # OFFER/ANSWER/ICE/PAIR_*: pin verification to trusted/pending store PEM only.
        # Never trust publicKey from the message body (prevents key-injection spoofing).
        public_pem = self._trust_store.get_public_pem(device_id) or self._pending_public_keys.get(
            device_id
        )
        if not public_pem:
            logging.warning(
                "Rejecting unsigned/untrusted signaling message type=%s", msg_type
            )
            return False
        if not verify_signaling(data, public_pem):
            logging.warning(
                "Rejecting signaling with invalid signature type=%s", msg_type
            )
            return False
        if not self._trust_store.is_trusted(device_id):
            logging.warning("Rejecting signaling from untrusted device %s", device_id)
            return False
        _remember(self._peer_id_to_device, from_peer, device_id, self.MAX_ROOM_PEERS)
        return True

    def _is_valid_peer_list(self, peers) -> bool:
        return (
            isinstance(peers, list)
            and len(peers) <= self.MAX_ROOM_PEERS
            and all(is_valid_signaling_id(peer) for peer in peers)
        )

    async def _on_ws_message_async(self, message):
        try:
            logging.debug("\n<<< " + str(message))
            data = json.loads(message)
            msg_type = data.get("type")

            if msg_type == "ASSIGNED_ID":
                if not is_valid_signaling_id(data.get("peerId")):
                    logging.warning("Ignoring ASSIGNED_ID with an invalid peer id")
                    return
                if self.my_peer_id is not None and self.my_peer_id != data["peerId"]:
                    await self._cleanup_peer_connections()
                self.my_peer_id = data["peerId"]
                # Everyone in a room list received so far is connected and
                # gets this announce; later arrivals get their own.
                self._announce_device(self.peers)
                if self._pending_peer_list is not None:
                    pending = self._pending_peer_list
                    self._pending_peer_list = None
                    await self._handle_peer_list(pending)
            elif msg_type == "PEER_LIST":
                if not self._is_valid_peer_list(data.get("peers")):
                    logging.warning("Ignoring PEER_LIST that is malformed or larger than %s peers",
                                    self.MAX_ROOM_PEERS)
                    return
                # Before any offer goes out, so a new member learns this
                # device's key ahead of the signed offer that depends on it.
                self._announce_to_new_peers(data["peers"])
                await self._handle_peer_list(data["peers"])
            elif msg_type in {
                "OFFER",
                "ANSWER",
                "ICE_CANDIDATE",
                "DEVICE_ANNOUNCE",
                "PAIR_REQUEST",
                "PAIR_ACCEPT",
            }:
                if not self._is_signed_peer_allowed(data):
                    return
                if msg_type == "DEVICE_ANNOUNCE":
                    return
                if msg_type == "OFFER":
                    await self._handle_offer(data["fromPeerId"], data["offer"])
                elif msg_type == "ANSWER":
                    await self._handle_answer(data["fromPeerId"], data["answer"])
                elif msg_type == "ICE_CANDIDATE":
                    await self._handle_ice_candidate(
                        data["fromPeerId"], data["candidate"]
                    )
                elif msg_type == "PAIR_REQUEST":
                    # Auto-accept pair requests that already verified above.
                    identity = self._identity_or_none()
                    if identity is not None:
                        self.ws_send({
                            "type": "PAIR_ACCEPT",
                            "toPeerId": data.get("fromPeerId"),
                            "publicKey": identity.public_pem,
                        })
                elif msg_type == "PAIR_ACCEPT":
                    device_id = data.get("deviceId")
                    pem = data.get("publicKey")
                    if (device_id and isinstance(pem, str) and pem
                            and len(pem) <= self.MAX_PUBLIC_KEY_LENGTH):
                        self._trust_store.trust(device_id, pem, label="paired")

        except Exception:
            logging.exception("Failed to handle websocket message")

    async def _prepare_reconnect_bootstrap(self):
        """
        Runs on the asyncio signaling loop thread.
        Resets bootstrap state and tears down old mesh without clobbering newer
        ASSIGNED_ID / PEER_LIST values that may arrive during cleanup.
        """
        self.my_peer_id = None
        self._pending_peer_list = None
        self._cancel_pending_announce()
        self._announced_peers = set()
        self._held_signaling = {}
        await self._cleanup_peer_connections(clear_bootstrap_state=False)

    def _on_ws_open(self, ws, *args):
        if ws is not self.ws_client:
            return
        try:
            if self.disconnected:
                self.disconnect()
                return

            if ws is not self.ws_client or self.disconnected:
                return
            self.is_connected = True
            self.is_auto_reconnecting = False
            self._reconnect_attempts = 0
            self.loop.call_soon_threadsafe(self._restart_dc_heartbeat)
            if not self.first_conn_lost:
                self.first_conn_lost = True
                self.notification_manager.notify(
                    title=f"{APP_NAME}: WebSocket Connection Restored 🔗",
                    message="Connection re-established",
                )
        except Exception as e:
            logging.error(f"Failed to open P2P signaling session: {e}")

    def _on_ws_error(self, ws, error, *args):
        logging.debug(error)

    def ws_send(self, data: dict):
        try:
            if self.ws_client is None or not self.is_connected:
                return
            if self._hold_until_announced(data):
                return

            # Sign peer-originated signaling (not server-only types).
            if data.get("type") in _SIGNED_SIGNALING:
                data = self._sign_outbound(data)
                if data is None:
                    return

            message = json.dumps(data)
            logging.debug("\n>>> " + message)
            self.ws_client.send(message)
        except Exception as e:
            logging.error(f"Failed to send websocket message: {e}")

    def ws_close(self):
        if self.ws_client is not None:
            ws = self.ws_client
            self.ws_client = None
            ws.close()

    def disconnect(self):
        self._stop_reconnect()
        self.is_connected = False
        self._disconnect_future = self.schedule_task(self._disconnect())

    def shutdown(self, timeout=5):
        """Finish pending disconnect work and stop the loop at application exit.

        Called from the shutdown worker, never from AppKit or the asyncio loop.
        Ordinary tray Disconnect keeps the loop alive for reconnection.
        """
        self._stop_reconnect()
        deadline = time.monotonic() + timeout
        try:
            if self._disconnect_future is not None:
                self._disconnect_future.result(timeout=timeout * 0.8)
        finally:
            try:
                # Signaling/ICE tasks can still be alive after peers close.
                # Cancel them on their own loop before releasing the loop.
                self.schedule_task(self._cancel_shutdown_tasks()).result(
                    timeout=max(0, deadline - time.monotonic())
                )
            finally:
                self.loop.call_soon_threadsafe(self.loop.stop)
                self.loop_thread.join(timeout=max(0, deadline - time.monotonic()))
                if not self.loop_thread.is_alive():
                    self.loop.close()

    async def _cancel_shutdown_tasks(self):
        tasks = [task for task in asyncio.all_tasks() if task is not asyncio.current_task()]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def _disconnect(self):
        """
        Stops the clipboard manager, closes the WebSocket,
        closes all data channels, clears all peer-related data,
        and resets P2P tracking variables.
        """
        try:
            self.clipboard_manager.previous_clipboard_hash = 0
            self.first_conn_lost = True

            # Close the websocket
            try:
                self.ws_close()
                self.is_connected = False
                logging.info("Websocket disconnected")
            except Exception as e:
                pass  # silent catch

            # Cleanup peer connections
            await self._cleanup_peer_connections()

            # Stop the clipboard manager
            self.clipboard_manager.stop()
            self.is_clipboard_monitoring_on = False
        except Exception as e:
            logging.error(f"Failed to disconnect websocket: {e}")

    async def _cleanup_peer_connections(self, clear_bootstrap_state: bool = True):
        self._p2p_shutting_down = True
        for peer_id in list(self._peer_connection_deadlines):
            self._cancel_peer_connection_deadline(peer_id)
        self._cancel_dc_heartbeat()
        self._cancel_pending_announce()
        self._announced_peers = set()
        self._held_signaling = {}
        self.reset_sending_fragment_id()
        self.clipboard_manager.cancel_preparation()
        self.reset_receiving_fragments()
        self._peer_receive_limits.clear()
        try:
            try:
                for dc in list(self.data_channels.values()):
                    try:
                        dc.close()
                    except Exception:
                        pass

                for pc in list(self.peer_connections.values()):
                    try:
                        await asyncio.wait_for(self._close_peer_connection(pc), timeout=P2P_PC_CLOSE_TIMEOUT_SEC)
                    except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                        pass
            finally:
                if clear_bootstrap_state:
                    self.my_peer_id = None
                self.peers.clear()
                self.peer_connections.clear()
                self.data_channels.clear()
                if clear_bootstrap_state:
                    self._pending_peer_list = None
                self._peer_recovery_locks.clear()
                self._peer_retry_attempts.clear()
                self._pending_ice.clear()
                with self._live_connections_lock:
                    self.live_connections = 0
        finally:
            self._p2p_shutting_down = False

    async def _handle_peer_list(self, peer_list):
        """
        The server has told us about the entire set of peer IDs in this 'room'.
        We create connections or data channels accordingly.
        """
        updated_peers = set(peer_list)
        # Keep room membership in sync before closing stale PCs so ICE recovery does not
        # treat removed peers as still present when data-channel close handlers run.
        self.peers = updated_peers
        await self._remove_stale_peers(updated_peers)

        if self.my_peer_id is None:
            self._pending_peer_list = list(peer_list)
            return

        # 3) For each peer, if we have no RTCPeerConnection, create one
        for pid in list(self.peers):
            if pid == self.my_peer_id:
                continue  # Ignore self

            async with self._get_peer_lock(pid):
                if self._p2p_shutting_down or pid not in self.peers or self.my_peer_id is None:
                    continue
                if pid not in self.peer_connections:
                    pc = self._create_peer_connection(pid)
                    self.peer_connections[pid] = pc

                    # TIE-BREAKER logic:
                    # We only createOffer if we are the "lesser" peer ID (i.e. myPeerId < pid).
                    # This helps avoid collisions where both sides create an offer simultaneously.
                    if self.my_peer_id < pid:
                        # We are the "offerer"
                        channel = pc.createDataChannel("cliptext")
                        self.data_channels[pid] = channel
                        self._setup_data_channel(pid, channel)
                        await self._create_offer(pid)

    async def _remove_stale_peers(self, updated_peers):
        """
        Close connections and data channels for peers that no longer exist in updated_peers.
        """
        # Find which peers are no longer present
        stale_ids = set(self.peer_connections.keys()) - updated_peers
        for old_pid in stale_ids:
            self._cancel_peer_connection_deadline(old_pid)
            logging.debug(f"Removing stale peer: {old_pid}")
            self._peer_recovery_locks.pop(old_pid, None)
            self._peer_retry_attempts.pop(old_pid, None)
            self._pending_ice.pop(old_pid, None)
            # Close data channel
            self._drop_peer_fragments(old_pid)
            dc = self.data_channels.pop(old_pid, None)
            if dc is not None:
                try:
                    dc.close()
                except Exception:
                    pass

            # Close RTCPeerConnection
            pc = self.peer_connections.pop(old_pid, None)
            if pc is not None:
                try:
                    await asyncio.wait_for(self._close_peer_connection(pc), timeout=P2P_PC_CLOSE_TIMEOUT_SEC)
                except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                    pass

        self._sync_live_connections_count()

    def _get_peer_lock(self, peer_id: str) -> asyncio.Lock:
        lock = self._peer_recovery_locks.get(peer_id)
        if lock is None:
            lock = asyncio.Lock()
            self._peer_recovery_locks[peer_id] = lock
        return lock

    async def _close_peer_connection(self, pc) -> None:
        # aioice 0.9 (used by aiortc 1.10) cancels ICE checks without
        # awaiting them. Drain them before closing UDP sockets so their STUN
        # retry timers cannot run against a disposed transport. This private
        # compatibility access is optional for other aiortc versions.
        sctp = getattr(pc, "sctp", None)
        dtls = getattr(sctp, "transport", None)
        ice = getattr(dtls, "transport", None)
        connection = getattr(ice, "_connection", None)
        tasks = [
            check.task for check in getattr(connection, "_check_list", [])
            if check.task is not None and not check.task.done()
        ]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await pc.close()

    async def _dispose_peer_connection(self, peer_id: str) -> None:
        """Close and drop one peer's DC/PC without changing self.peers (used by recovery and offer handling)."""
        self._cancel_peer_connection_deadline(peer_id)
        self._pending_ice.pop(peer_id, None)
        # Invalidate both objects before close callbacks can request recovery.
        pc = self.peer_connections.pop(peer_id, None)
        self._drop_peer_fragments(peer_id)
        dc = self.data_channels.pop(peer_id, None)
        if dc is not None:
            try:
                dc.close()
            except Exception:
                pass
        if pc is not None:
            try:
                await asyncio.wait_for(self._close_peer_connection(pc), timeout=P2P_PC_CLOSE_TIMEOUT_SEC)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass
        self._sync_live_connections_count()

    async def _recover_peer_transport(
        self, remote_peer_id: str, dead_pc: Optional[RTCPeerConnection] = None
    ) -> None:
        """
        Re-establish WebRTC to a peer that is still in the room after ICE failure or data-channel loss.
        Signaling WebSocket stays up; no server change required.
        """
        if self._p2p_shutting_down or self.disconnected or self.is_login_phase:
            return
        if self.my_peer_id is None or remote_peer_id not in self.peers:
            return
        if dead_pc is None:
            dead_pc = self.peer_connections.get(remote_peer_id)
        if dead_pc is None or self.peer_connections.get(remote_peer_id) is not dead_pc:
            return

        # Keep failed networks from producing a tight reconnect loop. Sleeping
        # outside the peer lock lets a remote offer repair the connection first.
        attempt = self._peer_retry_attempts.get(remote_peer_id, 0)
        await asyncio.sleep(min(2 ** min(attempt, 5), 30))

        lock = self._get_peer_lock(remote_peer_id)
        async with lock:
            if self._p2p_shutting_down or self.disconnected or self.my_peer_id is None:
                return
            if remote_peer_id not in self.peers:
                return
            if dead_pc is not None and self.peer_connections.get(remote_peer_id) is not dead_pc:
                return
            ch = self.data_channels.get(remote_peer_id)
            # A failed transport can leave its channel reporting open. Only
            # suppress a queued retry when the transport has actually recovered.
            if (
                ch is not None
                and getattr(ch, "readyState", "") == "open"
                and dead_pc.connectionState == "connected"
                and dead_pc.iceConnectionState in ("connected", "completed")
            ):
                return

            self._peer_retry_attempts[remote_peer_id] = min(attempt + 1, 5)
            logging.info("P2P: recovering WebRTC transport to peer %s", remote_peer_id)

            await self._dispose_peer_connection(remote_peer_id)

            if (
                self._p2p_shutting_down
                or self.my_peer_id is None
                or remote_peer_id not in self.peers
            ):
                return

            pc = self._create_peer_connection(remote_peer_id)
            self.peer_connections[remote_peer_id] = pc

            if self.my_peer_id < remote_peer_id:
                channel = pc.createDataChannel("cliptext")
                self.data_channels[remote_peer_id] = channel
                self._setup_data_channel(remote_peer_id, channel)
                await self._create_offer(remote_peer_id)

    def _cancel_peer_connection_deadline(self, peer_id: str) -> None:
        handle = self._peer_connection_deadlines.pop(peer_id, None)
        if handle is not None:
            handle.cancel()

    def _peer_connection_timed_out(self, peer_id: str, pc: RTCPeerConnection) -> None:
        # A replaced connection's timer must never touch its successor.
        if self.peer_connections.get(peer_id) is not pc:
            return
        self._peer_connection_deadlines.pop(peer_id, None)
        if self._p2p_shutting_down or self.disconnected or peer_id not in self.peers:
            return
        channel = self.data_channels.get(peer_id)
        if channel is not None and channel.readyState == "open":
            return
        logging.warning(
            "P2P: peer %s data channel did not open within %ss "
            "(connection=%s, ice=%s, signaling=%s); scheduling recovery",
            peer_id, P2P_CONNECTION_TIMEOUT_SEC,
            pc.connectionState, pc.iceConnectionState, pc.signalingState,
        )
        self.schedule_task(self._recover_peer_transport(peer_id, pc))

    def _create_peer_connection(self, remote_peer_id: str) -> RTCPeerConnection:
        """
        Create and return a new RTCPeerConnection, wired up with ICE-candidate and data-channel handling.
        """
        pc = RTCPeerConnection(
            configuration=RTCConfiguration(
                iceServers=[RTCIceServer(urls=[self.config.data["stun_url"]])]
            )
        )

        @pc.on("icecandidate")
        def on_icecandidate(candidate: RTCIceCandidate):
            # This fires when the local side gathers an ICE candidate
            if candidate is not None:
                candidate_line = P2PManager.dict_to_ice_candidate_line(
                    {
                        "component": candidate.component,
                        "foundation": candidate.foundation,
                        "ip": candidate.ip,
                        "port": candidate.port,
                        "priority": candidate.priority,
                        "protocol": candidate.protocol,
                        "type": candidate.type,
                        "raddr": candidate.relatedAddress,
                        "rport": candidate.relatedPort,
                        "tcptype": candidate.tcpType,
                    }
                )
                self.ws_send(
                    {
                        "type": "ICE_CANDIDATE",
                        "fromPeerId": self.my_peer_id,
                        "toPeerId": remote_peer_id,
                        "candidate": {
                            "candidate": candidate_line,
                            "sdpMid": candidate.sdpMid,
                            "sdpMLineIndex": candidate.sdpMLineIndex,
                        },
                    }
                )

        @pc.on("connectionstatechange")
        def on_connectionstatechange():
            try:
                state = pc.connectionState
            except Exception:
                return
            if state in ("failed", "closed"):
                self.schedule_task(self._recover_peer_transport(remote_peer_id, pc))

        @pc.on("datachannel")
        def on_datachannel(channel):
            if self.peer_connections.get(remote_peer_id) is not pc:
                channel.close()
                return
            # This fires when the remote side creates a datachannel
            self.data_channels[remote_peer_id] = channel
            self._setup_data_channel(remote_peer_id, channel)

        self._cancel_peer_connection_deadline(remote_peer_id)
        self._peer_connection_deadlines[remote_peer_id] = self.loop.call_later(
            P2P_CONNECTION_TIMEOUT_SEC, self._peer_connection_timed_out, remote_peer_id, pc
        )
        return pc

    async def _create_offer(self, remote_peer_id: str):
        """
        Create an SDP offer for the specified remote peer and send it out via signaling.
        """
        pc = self.peer_connections[remote_peer_id]
        offer = await pc.createOffer()
        await pc.setLocalDescription(offer)

        self.ws_send(
            {
                "type": "OFFER",
                "fromPeerId": self.my_peer_id,
                "toPeerId": remote_peer_id,
                "offer": {
                    "type": pc.localDescription.type,
                    "sdp": pc.localDescription.sdp,
                },
            }
        )

    async def _handle_offer(self, from_peer_id: str, offer: dict):
        """
        Respond to an incoming OFFER from a remote peer.
        Replaces any negotiated RTCPeerConnection before applying the SDP:
        recovery sends a full new offer; applying it on an already-connected
        PC leaves ICE/datachannel mismatched (remote shows Peers: 1, local 0).
        """
        if self._p2p_shutting_down:
            return
        # Ignore delayed/stale OFFERs for peers no longer present in the latest PEER_LIST.
        # Startup guard: allow early signaling before ASSIGNED_ID/PEER_LIST is established.
        if self.my_peer_id is not None and self.peers and from_peer_id not in self.peers:
            logging.debug("Ignoring stale OFFER for removed peer: %s", from_peer_id)
            return
        lock = self._get_peer_lock(from_peer_id)
        async with lock:
            # TOCTOU guard: PEER_LIST can change after the outer fast-path check.
            if self.my_peer_id is not None and self.peers and from_peer_id not in self.peers:
                logging.debug("Ignoring stale OFFER for removed peer (in-lock): %s", from_peer_id)
                return
            pc = self.peer_connections.get(from_peer_id)
            # Keep the untouched room-list placeholder and its early candidates.
            if pc is not None and not (
                pc.signalingState == "stable"
                and pc.remoteDescription is None
                and pc.connectionState == "new"
            ):
                await self._dispose_peer_connection(from_peer_id)
                pc = None
            if pc is None:
                pc = self._create_peer_connection(from_peer_id)
                self.peer_connections[from_peer_id] = pc

            desc = RTCSessionDescription(sdp=offer["sdp"], type=offer["type"])
            await pc.setRemoteDescription(desc)
            await self._flush_pending_ice(from_peer_id, pc)

            answer = await pc.createAnswer()
            await pc.setLocalDescription(answer)

            self.ws_send(
                {
                    "type": "ANSWER",
                    "fromPeerId": self.my_peer_id,
                    "toPeerId": from_peer_id,
                    "answer": {
                        "type": pc.localDescription.type,
                        "sdp": pc.localDescription.sdp,
                    },
                }
            )

    async def _handle_answer(self, from_peer_id: str, answer: dict):
        async with self._get_peer_lock(from_peer_id):
            await self._apply_answer(from_peer_id, answer)

    async def _apply_answer(self, from_peer_id: str, answer: dict):
        """
        Handle an incoming ANSWER to our previously sent OFFER.
        """
        pc = self.peer_connections.get(from_peer_id)
        if not pc:
            logging.warning(f"No peer connection exists for id={from_peer_id}, ignoring ANSWER.")
            return
        if getattr(pc, "connectionState", "") in ("failed", "closed"):
            logging.debug("Ignoring ANSWER for dead peer connection: %s", from_peer_id)
            return
        if pc.signalingState != "have-local-offer":
            return
        desc = RTCSessionDescription(sdp=answer["sdp"], type=answer["type"])
        await pc.setRemoteDescription(desc)
        await self._flush_pending_ice(from_peer_id, pc)

    async def _handle_ice_candidate(self, from_peer_id: str, candidate_data: dict):
        async with self._get_peer_lock(from_peer_id):
            await self._apply_ice_candidate(from_peer_id, candidate_data)

    async def _flush_pending_ice(self, peer_id, pc):
        for candidate in self._pending_ice.pop(peer_id, []):
            await pc.addIceCandidate(candidate)

    async def _apply_ice_candidate(self, from_peer_id: str, candidate_data: dict):
        """
        Handle an incoming ICE candidate from the remote peer.
        """
        pc = self.peer_connections.get(from_peer_id)
        if not pc:
            logging.warning(
                f"No peer connection exists for id={from_peer_id}, ignoring ICE_CANDIDATE."
            )
            return
        if getattr(pc, "connectionState", "") in ("failed", "closed"):
            logging.debug("Ignoring ICE candidate for dead peer connection: %s", from_peer_id)
            return

        parsed_candidate = P2PManager.parse_ice_candidate_line(candidate_data.get("candidate"))
        ice_candidate = RTCIceCandidate(
            component=parsed_candidate.get("component"),
            foundation=parsed_candidate.get("foundation"),
            ip=parsed_candidate.get("ip"),
            port=parsed_candidate.get("port"),
            priority=parsed_candidate.get("priority"),
            protocol=parsed_candidate.get("protocol"),
            type=parsed_candidate.get("type"),
            relatedAddress=parsed_candidate.get("raddr"),
            relatedPort=parsed_candidate.get("rport"),
            sdpMid=candidate_data.get("sdpMid"),
            sdpMLineIndex=candidate_data.get("sdpMLineIndex"),
            tcpType=parsed_candidate.get("tcptype"),
        )
        if pc.remoteDescription is None:
            pending = self._pending_ice.setdefault(from_peer_id, [])
            if len(pending) < 256:
                pending.append(ice_candidate)
            return
        await pc.addIceCandidate(ice_candidate)

    def _setup_data_channel(self, remote_peer_id: str, channel: RTCDataChannel):
        """
        Set up handlers for an RTCDataChannel (open, message, close, error).
        """

        @channel.on("open")
        def on_open():
            if self.data_channels.get(remote_peer_id) is not channel:
                return
            self._cancel_peer_connection_deadline(remote_peer_id)
            self._peer_retry_attempts.pop(remote_peer_id, None)
            self._sync_live_connections_count()
            channel.send(capability_message(self.config))

        if channel.readyState == "open":
            on_open()

        @channel.on("message")
        def on_message(message):
            if self.data_channels.get(remote_peer_id) is not channel:
                return
            self._receive(message, remote_peer_id)

        @channel.on("close")
        def on_close():
            if self.data_channels.get(remote_peer_id) is not channel:
                return
            self._drop_peer_fragments(remote_peer_id)
            pc = self.peer_connections.get(remote_peer_id)
            self._sync_live_connections_count()
            self.schedule_task(self._recover_peer_transport(remote_peer_id, pc))

        @channel.on("error")
        def on_error(e):
            logging.error(f"[data] Data channel error with {remote_peer_id}: {e}")
            self._sync_live_connections_count()

    def _on_local_change(self):
        # Called on the clipboard monitor thread. Invalidate sends immediately;
        # mutate receive buffers on their owning asyncio loop.
        self.reset_sending_fragment_id()
        self.loop.call_soon_threadsafe(self.reset_receiving_fragments)

    def outbound_content_limit(self) -> int:
        """
        Largest original content, in bytes, that _send can possibly deliver.

        _send refuses a wire payload above the local limit and an envelope that
        needs more than MAX_RECEIVING_FRAGMENTS fragments. Base64 turns every 3
        bytes into 4, once for images and files and again after encryption, so
        larger content is always refused; checking first avoids reading it.
        """
        def base64_input_limit(encoded_limit):
            return encoded_limit // 4 * 3

        wire_limit = self.MAX_RECEIVING_FRAGMENTS * FRAGMENT_SIZE
        if self.config.data.get("cipher_enabled"):
            wire_limit = base64_input_limit(wire_limit)
        return base64_input_limit(min(self._incoming_size_limit(), wire_limit))

    def can_send_content(self, size):
        return any(channel.readyState == "open" and allows_content(self._peer_receive_limits.get(peer), size)
                   for peer, channel in self.data_channels.copy().items())

    def send(self, payload: str, payload_type: str = "text", is_current=lambda: True, content_size_bytes=None):
        self.schedule_task(self._send(payload, payload_type, self._send_generation, is_current, content_size_bytes))

    def reset_sending_fragment_id(self):
        self._send_generation += 1
        self.sending_fragment_id = ""
        self.sending_fragment_stats = None

    async def _send(self, payload: str, payload_type: str = "text", generation=None, is_current=lambda: True,
                    content_size_bytes=None):
        if generation is None:
            generation = self._send_generation

        def check_current():
            if (not is_current() or generation != self._send_generation or self.disconnected
                    or not self.config.data.get("send_clipboard", True)):
                raise TransferSuperseded()

        transfer_id = str(uuid.uuid4())
        try:
            if payload_type == "image":
                logging.info("P2P image %s: send requested (%s bytes, encryption=%s)",
                             transfer_id, content_size_bytes, bool(self.config.data["cipher_enabled"]))
            check_current()
            if not valid_size(content_size_bytes):
                content_size_bytes = await asyncio.to_thread(content_size, payload, payload_type)
            check_current()
            if not self.can_send_content(content_size_bytes):
                logging.info("No connected peer accepts this clipboard content size")
                return
            # Hash/encode/encrypt can be large. Keep the receive loop available.
            payload_hash = await asyncio.to_thread(self.clipboard_manager.hash_clipboard, payload, payload_type)
            check_current()
            if payload_hash == self.clipboard_manager.previous_clipboard_hash:
                logging.info("P2P %s %s: skipped duplicate clipboard content", payload_type, transfer_id)
                return
            self.reset_receiving_fragments()

            recipients = [ch for peer, ch in self.data_channels.items()
                          if ch.readyState == "open" and allows_content(self._peer_receive_limits.get(peer), content_size_bytes)]
            recipient_ids = {id(ch): peer for peer, ch in self.data_channels.items()}

            def prepare():
                # Clipboard data leaves this device only as a protocol v2
                # envelope in the JSON fragment format. Binary CCB1 is never
                # sent: it has no envelope, so a receiver could not apply
                # replay or metadata-binding checks to it.
                wire_payload = binary.legacy_content(payload, payload_type)
                raw_size = len(wire_payload.encode("utf-8"))
                max_size = self._incoming_size_limit()
                if raw_size > max_size:
                    logging.warning("Outbound payload %s bytes exceeds limit %s", raw_size, max_size)
                    return None
                check_current()
                with self._envelope_lock:
                    envelope = wrap_outbound(
                        payload=wire_payload,
                        payload_type=payload_type,
                        config_data=self.config.data,
                        cipher_manager=self.cipher_manager,
                        cipher_enabled=bool(self.config.data["cipher_enabled"]),
                    )
                    # Persist device_id / send_counter for durable replay resistance.
                    self.config.save()
                wire = json.dumps(envelope)
                fragments = self.fragment_string(wire, check_current=check_current)
                check_current()
                return envelope, fragments, raw_size, len(wire.encode("utf-8"))

            if payload_type == "text" and len(payload) <= 65536:
                prepared = await asyncio.to_thread(prepare)
            else:
                async with self._preparation_lock:
                    check_current()
                    prepared = await asyncio.to_thread(prepare)
            check_current()
            payload = None
            if prepared is None:
                return
            envelope, fragments, raw_size, wire_size = prepared
            if len(fragments) > self.MAX_RECEIVING_FRAGMENTS:
                logging.warning("P2P %s %s: %s fragments exceed the receiver limit of %s",
                                payload_type, transfer_id, len(fragments), self.MAX_RECEIVING_FRAGMENTS)
                return
            self.sending_fragment_id = transfer_id

            def progress(index, total):
                if self.sending_fragment_id == transfer_id and generation == self._send_generation:
                    self.sending_fragment_stats = f"{index}/{total}"

            metadata = dict(id=transfer_id, stream=True, isFragmented=len(fragments) > 1,
                            index=0, totalFragments=len(fragments),
                            combinedRawPayloadSizeInBytes=raw_size, wireSizeInBytes=wire_size,
                            contentSizeBytes=content_size_bytes)
            version = envelope.get("v", 2)

            def encode(fragment, fragment_metadata):
                return json.dumps({"payload": fragment, "type": payload_type,
                                   "metadata": fragment_metadata, "v": version})

            completed = await send_shared_fragments(
                fragments, recipients, metadata, payload_type, check_current, progress,
                lambda ch: self.data_channels.get(recipient_ids[id(ch)]) is ch
                    and allows_content(self._peer_receive_limits.get(recipient_ids[id(ch)]), content_size_bytes),
                encode,
            )
            if not completed:
                logging.warning("P2P %s %s: no peer completed sending", payload_type, transfer_id)
                return
            check_current()
            self.clipboard_manager.previous_clipboard_hash = payload_hash
            if payload_type == "image":
                logging.info("P2P image %s: sent to %s peer(s)", transfer_id, completed)
        except TransferSuperseded:
            logging.info("P2P %s %s: transfer canceled by newer clipboard content or connection state", payload_type, transfer_id)
        except Exception as e:
            logging.error(f"Failed to send data: {e}")
        finally:
            if self.sending_fragment_id == transfer_id:
                self.sending_fragment_id = ""
                self.sending_fragment_stats = None

    def _discard_fragment_id(self, fragment_id):
        self._discarded_fragments[fragment_id] = None
        self._discarded_fragments.move_to_end(fragment_id)
        while len(self._discarded_fragments) > 1024:
            self._discarded_fragments.popitem(last=False)

    def _forget_fragment(self, fragment_id):
        self.receiving_fragments.pop(fragment_id, None)
        self._stream_received_bytes.pop(fragment_id, None)
        self._discard_fragment_id(fragment_id)

    def reset_receiving_fragments(self):
        for fragment_id in self.receiving_fragments:
            self._discard_fragment_id(fragment_id)
        self.receiving_fragments.clear()
        self.receiving_fragment_stats = None
        self._stream_received_bytes = {}

    def _drop_peer_fragments(self, peer_id):
        self._peer_receive_limits.pop(peer_id, None)
        for fid, entry in list(self.receiving_fragments.items()):
            if entry.get("peer") == peer_id:
                self._forget_fragment(fid)
        if not self.receiving_fragments:
            self.receiving_fragment_stats = None

    def _prune_stale_receiving_fragments(self) -> None:
        """Drop partial fragment buffers idle for P2P_FRAGMENT_TTL_SEC.
        Why: if a peer disconnects mid-transfer, the final fragment never arrives
        and the buffer would leak indefinitely otherwise.
        """
        if not self.receiving_fragments:
            return
        now = time.monotonic()
        stale = [
            fid
            for fid, entry in self.receiving_fragments.items()
            if isinstance(entry, dict)
            and (now - entry.get("last_received_at", now)) > P2P_FRAGMENT_TTL_SEC
        ]
        for fid in stale:
            logging.debug("P2P: dropping stale fragment buffer %s", fid)
            self._forget_fragment(fid)
        if not self.receiving_fragments:
            self.receiving_fragment_stats = None

    def _incoming_size_limit(self) -> int:
        local_limit = self.config.data.get("max_clipboard_size_local_limit_bytes")
        if local_limit is not None and local_limit > 0:
            return int(local_limit)
        return MAX_SIZE

    def _is_valid_fragment_metadata(self, metadata: dict, payload: str) -> bool:
        if not isinstance(metadata, dict):
            return False
        fragment_id = metadata.get("id")
        is_fragmented = metadata.get("isFragmented")
        index = metadata.get("index")
        total_fragments = metadata.get("totalFragments")
        raw_size = metadata.get("combinedRawPayloadSizeInBytes", 0)
        if not isinstance(fragment_id, str) or len(fragment_id) > self.MAX_FRAGMENT_ID_LENGTH:
            return False
        try:
            uuid.UUID(fragment_id)
        except ValueError:
            return False
        if not isinstance(is_fragmented, bool):
            return False
        if not isinstance(index, int) or not isinstance(total_fragments, int):
            return False
        if total_fragments < 1 or total_fragments > self.MAX_RECEIVING_FRAGMENTS:
            return False
        if index < 0 or index >= total_fragments:
            return False
        if not isinstance(raw_size, int) or raw_size < 0:
            return False
        local_limit = self.config.data.get("max_clipboard_size_local_limit_bytes")
        if local_limit is not None and local_limit > 0 and raw_size > local_limit:
            return False
        return self._fits_one_fragment(payload)

    @staticmethod
    def _fits_one_fragment(payload) -> bool:
        # A character is at least one UTF-8 byte, so the length check alone
        # refuses oversized strings before anything is encoded.
        return (isinstance(payload, str) and len(payload) <= FRAGMENT_SIZE * 2
                and len(payload.encode("utf-8")) <= FRAGMENT_SIZE * 2)

    def _receive(self, frame: any, peer_id=None) -> str:
        generation = self._send_generation
        # When this message started to arrive. For a fragmented transfer it is
        # replaced below by the arrival time of the first fragment.
        received_at_ms = int(time.time() * 1000)
        try:
            # Only JSON text messages can carry a protocol v2 envelope. A binary
            # (CCB1) message would skip replay, timestamp and metadata-binding
            # checks, so it is refused before anything decodes it. This client
            # never advertises CCB1, so a binary message is unsolicited.
            if not isinstance(frame, str):
                logging.warning("Rejected binary P2P message: binary clipboard transfer is not supported")
                return
            body = json.loads(frame)
            if not isinstance(body, dict):
                raise ValueError("P2P message is not a JSON object")
            if body.get("_cc_keepalive") is True:
                read_capability(body, self._peer_receive_limits, peer_id)
                return
            if not self.config.data.get("receive_clipboard", True):
                self.reset_receiving_fragments()
                return
            payload = body["payload"]
            payload_type = body.get("type", "text")
            metadata = body.get("metadata")
            if metadata is None and not self._fits_one_fragment(payload):
                # Without metadata none of the fragment or stream caps below
                # apply, so such a message is held to the size of one fragment.
                logging.warning("Rejected oversized P2P message without fragment metadata")
                return
            if metadata is not None and not self._is_valid_fragment_metadata(metadata, payload):
                self.reset_receiving_fragments()
                logging.warning("Rejected invalid P2P fragment metadata")
                return
            if metadata is not None:
                fid = metadata["id"]
                if fid in self._discarded_fragments:
                    return
                if fid not in self.receiving_fragments and metadata["index"] != 0:
                    return  # Canceled/expired tails cannot resurrect a transfer.

            # Original-content size hint. It is unauthenticated, so it can only
            # ever cause a drop; the checks below bound what is accepted.
            if not allows_content(receive_limit(self.config), metadata_size(metadata)):
                if metadata:
                    self._forget_fragment(metadata["id"])
                if not self.receiving_fragments:
                    self.receiving_fragment_stats = None
                logging.debug("Incoming clipboard content exceeds the local size limit")
                return

            # Check if the payload exceeds the maximum size: first layer protection
            limit = self._incoming_size_limit()
            if (
                metadata is not None
                and metadata.get("combinedRawPayloadSizeInBytes", 0) > limit
            ):
                self.reset_receiving_fragments()
                logging.debug(
                    f"Payload size limit exceeded: {metadata['combinedRawPayloadSizeInBytes']} bytes exceeds {limit} bytes"
                )
                return

            # Track assembled wire size for stream caps
            if metadata is not None:
                stream_id = metadata["id"]
                chunk_bytes = len(payload.encode("utf-8"))
                prev = self._stream_received_bytes.get(stream_id, 0)
                new_total = prev + chunk_bytes
                # The declared wire size is peer-supplied, so it can only ever
                # lower the cap, never raise it. Trusting it outright let a
                # sender set the very limit that was meant to bound it.
                declared = metadata.get("wireSizeInBytes")
                # The same expansion factor as the STOMP frame cap, so text
                # that expands heavily when escaped and encrypted is not
                # accepted by one transport and dropped by the other.
                hard_limit = limit * FRAME_EXPANSION
                if isinstance(declared, int) and not isinstance(declared, bool) and declared > 0:
                    wire_limit = min(declared, hard_limit)
                else:
                    wire_limit = hard_limit
                if new_total > max(wire_limit, limit):
                    self.reset_receiving_fragments()
                    logging.warning("Stream wire size cap exceeded for %s", stream_id)
                    return
                self._stream_received_bytes[stream_id] = new_total

            # Fragmented message handling
            if metadata is not None and metadata["isFragmented"]:
                self._prune_stale_receiving_fragments()
                self.receiving_fragment_stats = (
                    f"{metadata['index'] + 1}/{metadata['totalFragments']}"
                )
                if metadata["id"] in self.receiving_fragments:
                    entry = self.receiving_fragments[metadata["id"]]
                    if (entry["peer"] != peer_id or len(entry["fragments"]) != metadata["totalFragments"]
                            or entry["type"] != payload_type):
                        self.reset_receiving_fragments()
                        return
                    if entry["generation"] != self._send_generation:
                        self.reset_receiving_fragments()
                        return
                    generation = entry["generation"]
                    entry["fragments"][metadata["index"]] = payload
                    entry["last_received_at"] = time.monotonic()
                    if metadata["index"] == metadata["totalFragments"] - 1:
                        if all(s != "" for s in entry["fragments"]):
                            payload = "".join(entry["fragments"])
                            received_at_ms = entry["received_at_ms"]
                            self._forget_fragment(metadata["id"])
                        else:
                            self.reset_receiving_fragments()
                            logging.error(
                                "Failed to receive: One or more fragments are missing or clipboard has changed."
                            )
                            return
                    else:
                        return
                else:
                    received = self._stream_received_bytes.get(metadata["id"])
                    self.reset_receiving_fragments()
                    if received is not None:
                        self._stream_received_bytes[metadata["id"]] = received
                    self.receiving_fragments[metadata["id"]] = {
                        "last_received_at": time.monotonic(),
                        # The clock-skew check uses this, not the time the last
                        # fragment lands: a long transfer is not a stale one.
                        "received_at_ms": received_at_ms,
                        "peer": peer_id, "type": payload_type, "generation": generation,
                        "fragments": [""] * metadata["totalFragments"],
                    }
                    self.receiving_fragments[metadata["id"]]["fragments"][
                        metadata["index"]
                    ] = payload
                    return

            if generation != self._send_generation:
                return

            try:
                payload, payload_type = self._unwrap_received(payload, payload_type, received_at_ms)
            except ValueError as e:
                logging.warning(f"Rejected inbound P2P message: {e}")
                if isinstance(e, ClockSkewRejected):
                    self._notify_clock_skew_once()
                return

            payload = self.clipboard_manager.decode_inbound_content(payload, payload_type)
            if generation != self._send_generation:
                return
            # Only authenticated content may supersede what this device is
            # sending; an unverified first fragment must not cancel it.
            self.reset_receiving_fragments()
            self.reset_sending_fragment_id()
            self.clipboard_manager.cancel_preparation()
            generation = self._send_generation
            if self.clipboard_manager.has_clipboard_changed(payload, payload_type):
                self.reset_receiving_fragments()
                self.clipboard_manager.content_to_clipboard(
                    content=payload, type_=payload_type,
                    is_current=lambda: generation == self._send_generation
                )
        except json.decoder.JSONDecodeError:
            self.reset_receiving_fragments()
            logging.error("If cipher is enabled, please make sure it is enabled on all devices")
        except Exception as e:
            self.reset_receiving_fragments()
            logging.error(f"Failed to receive data: {e}")

    def _notify_clock_skew_once(self) -> None:
        """Tell the user, once per run, that a device's clock is wrong."""
        if not claim_clock_skew_notice():
            return
        # Off the event loop: showing a notification can block for seconds.
        Thread(
            target=self.notification_manager.notify,
            kwargs={
                "title": f"{APP_NAME}: Clipboard Update Rejected ⚠️",
                "message": CLOCK_SKEW_NOTICE,
            },
            daemon=True,
        ).start()

    def _unwrap_received(self, payload: str, payload_type: str,
                         received_at_ms: Optional[int] = None) -> tuple[str, str]:
        """
        Authenticate a reassembled message. Raises ValueError when it is refused.

        Every message goes through unwrap_inbound, with or without encryption,
        so version, replay, timestamp and self-origin checks always apply.
        Anything without a protocol v2 envelope is legacy and needs the
        allow_legacy_v1 opt-in.
        """
        allow_legacy = bool(self.config.data.get("allow_legacy_v1"))
        envelope = None
        if payload.startswith("{"):
            try:
                envelope = json.loads(payload)
            except ValueError:
                envelope = None
        if is_nested_envelope(envelope):
            return unwrap_inbound(
                envelope,
                cipher_manager=self.cipher_manager,
                cipher_enabled=bool(self.config.data["cipher_enabled"]),
                replay_cache=self.replay_cache,
                local_device_id=self.config.data.get("device_id") or None,
                allow_legacy_v1=allow_legacy,
                received_at_ms=received_at_ms,
            )
        if not allow_legacy:
            raise ValueError(
                "Rejected P2P message without a protocol v2 envelope. "
                "Upgrade all devices to 3.2.0+, or set allow_legacy_v1."
            )
        if self.config.data["cipher_enabled"]:
            # Bare {nonce,ciphertext,tag} from a pre-3.2.0 peer.
            payload = decrypt_legacy_blob(
                payload, cipher_manager=self.cipher_manager, allow_legacy_v1=True
            )
        return payload, payload_type

    @staticmethod
    def fragment_string(s: str, fragment_size: int = FRAGMENT_SIZE, check_current=lambda: None) -> list[str]:
        """
        Splits a string into a list of fragments, each with a maximum size of `fragment_size` bytes,
        never splitting a UTF-8 code point.

        Args:
            s (str): The string to fragment.
            fragment_size (int): The maximum size of each fragment in bytes.

        Returns:
            list[str]: A list of string fragments.
        """
        if fragment_size < 4:
            raise ValueError("fragment_size must allow a complete UTF-8 character (at least 4 bytes)")
        encoded = s.encode("utf-8")
        fragments = []
        start = 0
        while start < len(encoded):
            check_current()
            end = min(start + fragment_size, len(encoded))
            while end < len(encoded) and encoded[end] & 0xC0 == 0x80:
                end -= 1
            fragments.append(encoded[start:end].decode("utf-8"))
            start = end
        return fragments

    @staticmethod
    def parse_ice_candidate_line(candidate_line: str) -> dict:
        """
        Parse a full ICE candidate line into its constituent fields.

        Returns a dict with keys:
            foundation, component, protocol, priority,
            ip, port, type,
            raddr, rport, tcptype, generation, ufrag, network-id, network-cost,
            plus any other unrecognized "key value" pairs.

        Example ICE candidate line:
            "candidate:3365442476 1 udp 2113939711 4c76248e-9690-49db-9043-6cd01cc3a9b4.local 59478 typ host generation 0 ufrag HoZP network-cost 999"
        """
        candidate_line = candidate_line.strip()
        tokens = candidate_line.split()

        # 1) Must start with something like "candidate:..."
        if not tokens or not tokens[0].startswith("candidate:"):
            raise ValueError("Not a valid ICE candidate line (must start with 'candidate:').")

        # 2) Basic mandatory fields (RFC 5245)
        #
        #    candidate:<foundation> <component> <protocol> <priority> <ip> <port> typ <candType>
        #    e.g.:
        #    "candidate:3365442476 1 udp 2113939711 192.168.1.10 5000 typ host ..."
        foundation = tokens[0].split(":", 1)[1]
        component = int(tokens[1])
        protocol = tokens[2].lower()
        priority = int(tokens[3])
        ip = tokens[4]
        port = int(tokens[5])

        # Next token should be "typ"
        if tokens[6] != "typ":
            raise ValueError(
                f"Expected 'typ' after port but found '{tokens[6]}' in ICE candidate line."
            )

        candidate_type = tokens[7]

        # 3) Optional fields come after index 8, usually as "key value" pairs
        #    e.g. "raddr 1.2.3.4 rport 1234 tcptype active generation 0 ufrag ABCD network-cost 999"
        extras = {}
        idx = 8
        while idx < len(tokens):
            key = tokens[idx]
            # If there's no "value" after this key, store None and break.
            if idx + 1 >= len(tokens):
                extras[key] = None
                break
            value = tokens[idx + 1]

            # Store it
            extras[key] = value
            idx += 2

        # 4) Pull out commonly known keys if they exist in extras
        raddr = extras.pop("raddr", None)
        rport = extras.pop("rport", None)
        tcptype = extras.pop("tcptype", None)
        generation = extras.pop("generation", None)
        ufrag = extras.pop("ufrag", None)
        network_id = extras.pop("network-id", None)
        network_cost = extras.pop("network-cost", None)

        # 5) Build final dictionary
        candidate_dict = {
            "foundation": foundation,
            "component": component,
            "protocol": protocol,
            "priority": priority,
            "ip": ip,
            "port": port,
            "type": candidate_type,
            "raddr": raddr,
            "rport": rport,
            "tcptype": tcptype,
            "generation": generation,
            "ufrag": ufrag,
            "network-id": network_id,
            "network-cost": network_cost,
            # Put anything else we didn't explicitly handle into 'extras'
            "extras": extras,
        }

        return candidate_dict

    @staticmethod
    def dict_to_ice_candidate_line(candidate_dict: dict) -> str:
        """
        Convert a dictionary of ICE candidate fields back into the ICE candidate line string.

        Expects a dict with at least the following keys:
            - foundation (str)
            - component (int)
            - protocol (str)
            - priority (int)
            - ip (str)
            - port (int)
            - type (str)

        The known optional keys are:
            - raddr, rport, tcptype, generation, ufrag
            - network-id, network-cost
        These will be appended as "key value" pairs if they exist (and are not None).

        Additionally, any leftover entries in candidate_dict["extras"] are appended at the end.

        Returns a line starting with "candidate:..."
        """
        foundation = candidate_dict["foundation"]
        component = candidate_dict["component"]
        protocol = candidate_dict["protocol"]
        priority = candidate_dict["priority"]
        ip = candidate_dict["ip"]
        port = candidate_dict["port"]
        candidate_type = candidate_dict["type"]

        line_parts = [
            f"candidate:{foundation}",
            str(component),
            protocol.lower(),
            str(priority),
            ip,
            str(port),
            "typ",
            candidate_type,
        ]

        # Append known optional fields if present.
        # (Only add if the value is not None)
        if candidate_dict.get("raddr") is not None:
            line_parts += ["raddr", str(candidate_dict["raddr"])]

        if candidate_dict.get("rport") is not None:
            line_parts += ["rport", str(candidate_dict["rport"])]

        if candidate_dict.get("tcptype") is not None:
            line_parts += ["tcptype", str(candidate_dict["tcptype"])]

        if candidate_dict.get("generation") is not None:
            line_parts += ["generation", str(candidate_dict["generation"])]

        if candidate_dict.get("ufrag") is not None:
            line_parts += ["ufrag", str(candidate_dict["ufrag"])]

        if candidate_dict.get("network-id") is not None:
            line_parts += ["network-id", str(candidate_dict["network-id"])]

        if candidate_dict.get("network-cost") is not None:
            line_parts += ["network-cost", str(candidate_dict["network-cost"])]

        # Finally, any 'extras' are appended at the end
        extras = candidate_dict.get("extras", {})
        for k, v in extras.items():
            line_parts.append(str(k))
            if v is not None:
                line_parts.append(str(v))

        return " ".join(line_parts)
