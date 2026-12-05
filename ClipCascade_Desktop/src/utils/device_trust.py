"""P2P device identity, signed signaling, and explicit trust/pairing."""

from __future__ import annotations

import base64
import json
import logging
import os
import time
import uuid
from typing import Any, Optional

from Crypto.Hash import SHA256
from Crypto.PublicKey import ECC
from Crypto.Signature import eddsa

TRUST_FILE_NAME = "trusted_peers.json"
SIGNING_CURVE = "Ed25519"
# Any device in the account's room can announce itself, so trust-on-first-use
# entries are capped and the file cannot grow without bound.
MAX_TRUSTED_PEERS = 64


class DeviceIdentity:
    def __init__(self, device_id: str, private_key: ECC.EccKey, public_key: ECC.EccKey):
        self.device_id = device_id
        self.private_key = private_key
        self.public_key = public_key

    @property
    def public_pem(self) -> str:
        return self.public_key.export_key(format="PEM")

    @property
    def fingerprint(self) -> str:
        digest = SHA256.new(self.public_pem.encode("utf-8")).digest()
        return digest[:8].hex()

    def sign(self, message: bytes) -> str:
        signer = eddsa.new(self.private_key, mode="rfc8032")
        return base64.b64encode(signer.sign(message)).decode("ascii")

    def verify(self, message: bytes, signature_b64: str) -> bool:
        try:
            sig = base64.b64decode(signature_b64)
            verifier = eddsa.new(self.public_key, mode="rfc8032")
            verifier.verify(message, sig)
            return True
        except Exception:
            return False


def _canonical_bytes(obj: dict) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")


def load_or_create_identity(keyring_backend, service: str, account: str) -> DeviceIdentity:
    """
    Load the Ed25519 identity from the keyring, or create and save a new one.

    Raises when the keyring cannot be read or the new identity cannot be
    saved: an identity that is not kept is replaced on the next start, and
    every peer would then be asked to trust a new device. With no
    keyring_backend at all the identity is a throwaway one (tests use this).
    """
    raw = None
    if keyring_backend is not None:
        try:
            raw = keyring_backend.get_password(service, account)
        except Exception as e:
            # A read error is not the same as "no identity yet". Minting a new
            # key here would hand every peer a new stranger on each launch, so
            # TOFU could never converge and signed signalling would quietly
            # degrade to nothing.
            raise RuntimeError(
                "Could not read the device identity from the OS keyring "
                f"({e}). Refusing to generate a replacement, which would "
                "invalidate this device's existing peer trust."
            ) from e

    if raw:
        try:
            data = json.loads(raw)
            private_key = ECC.import_key(data["private_pem"])
            public_key = ECC.import_key(data["public_pem"])
            return DeviceIdentity(data["device_id"], private_key, public_key)
        except Exception as e:
            logging.warning(f"Corrupt device identity, regenerating: {e}")

    private_key = ECC.generate(curve=SIGNING_CURVE)
    public_key = private_key.public_key()
    device_id = str(uuid.uuid4())
    identity = DeviceIdentity(device_id, private_key, public_key)
    blob = json.dumps(
        {
            "device_id": device_id,
            "private_pem": private_key.export_key(format="PEM"),
            "public_pem": public_key.export_key(format="PEM"),
        }
    )
    if keyring_backend is not None:
        try:
            keyring_backend.set_password(service, account, blob)
        except Exception as e:
            raise RuntimeError(
                f"Could not save the device identity to the OS keyring ({e})."
            ) from e
    return identity


def sign_signaling(identity: DeviceIdentity, message: dict) -> dict:
    """Attach deviceId, ts, and signature to a signaling message."""
    ts = int(time.time() * 1000)
    out = dict(message)
    out["deviceId"] = identity.device_id
    out["ts"] = ts
    to_sign = {k: v for k, v in out.items() if k != "sig"}
    out["sig"] = identity.sign(_canonical_bytes(to_sign))
    return out


def verify_signaling(
    message: dict, public_pem: str, max_skew_ms: int = 10 * 60 * 1000
) -> bool:
    try:
        device_id = message.get("deviceId")
        ts = message.get("ts")
        sig = message.get("sig")
        if not device_id or not isinstance(ts, int) or not sig:
            return False
        now = int(time.time() * 1000)
        if abs(now - ts) > max_skew_ms:
            return False
        to_sign = {k: v for k, v in message.items() if k != "sig"}
        public_key = ECC.import_key(public_pem)
        verifier = eddsa.new(public_key, mode="rfc8032")
        verifier.verify(_canonical_bytes(to_sign), base64.b64decode(sig))
        return True
    except Exception:
        return False


class PeerTrustStore:
    """Persists trusted peer public keys (non-secret) next to the DATA file."""

    def __init__(self, path: str, max_peers: int = MAX_TRUSTED_PEERS):
        self.path = path
        self.max_peers = max_peers
        self._peers: dict[str, dict] = {}
        self.load()

    def load(self):
        if os.path.isfile(self.path):
            try:
                with open(self.path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                peers = data.get("peers", {}) if isinstance(data, dict) else {}
                if not isinstance(peers, dict):
                    peers = {}
                self._peers = {
                    device_id: peer for device_id, peer in peers.items()
                    if isinstance(peer, dict) and isinstance(peer.get("public_pem"), str)
                }
                self._evict_over_limit()
            except Exception as e:
                # Every device becomes a stranger again and is re-trusted on
                # first use, so this must not pass unnoticed.
                logging.warning(
                    "Trusted P2P device list %s could not be read (%s). "
                    "Device trust was reset: every device will be trusted "
                    "again on first use.",
                    self.path, e,
                )
                self._peers = {}

    def _evict_over_limit(self) -> None:
        """Forget the least recently trusted devices; entries are kept in trust order."""
        while len(self._peers) > self.max_peers:
            device_id = next(iter(self._peers))
            logging.info("Forgetting least recently trusted P2P device %s", device_id)
            del self._peers[device_id]

    def save(self):
        """
        Replace the trust file atomically.

        Writing in place meant a crash mid-write left invalid JSON, which the
        next load treats as "no trusted devices". The new content goes to a
        temporary file in the same directory, created owner-only from the
        start (never briefly with umask permissions), and is moved over the
        old file only once it is fully on disk.
        """
        directory = os.path.dirname(os.path.abspath(self.path))
        temporary = os.path.join(
            directory, f".{os.path.basename(self.path)}.{uuid.uuid4().hex}.tmp"
        )
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump({"peers": self._peers}, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(temporary, self.path)
            except BaseException:
                try:
                    os.unlink(temporary)
                except OSError:
                    pass
                raise
        except Exception as e:
            logging.warning(f"Failed to save trust store: {e}")

    def is_trusted(self, device_id: str) -> bool:
        return device_id in self._peers

    def get_public_pem(self, device_id: str) -> Optional[str]:
        peer = self._peers.get(device_id)
        return peer.get("public_pem") if peer else None

    def trust(self, device_id: str, public_pem: str, label: str = ""):
        # Re-inserting moves the device to the end, so it is evicted last.
        self._peers.pop(device_id, None)
        self._peers[device_id] = {
            "public_pem": public_pem,
            "label": label,
            "trusted_at": int(time.time()),
        }
        self._evict_over_limit()
        self.save()

    def untrust(self, device_id: str):
        if device_id in self._peers:
            del self._peers[device_id]
            self.save()

    def list_peers(self) -> dict[str, dict]:
        return dict(self._peers)

    def accept_announce(
        self, device_id: str, public_pem: str, auto_trust: bool = False
    ) -> bool:
        """
        Record an announce. Returns True if peer is trusted (or auto-trusted).
        """
        if self.is_trusted(device_id):
            # Update key if it matches or replace on first-seen key rotation policy: keep existing.
            return True
        if auto_trust:
            self.trust(device_id, public_pem, label="auto")
            return True
        return False


def trust_store_path_for_data_file(data_file: str) -> str:
    directory = os.path.dirname(os.path.abspath(data_file)) or "."
    return os.path.join(directory, TRUST_FILE_NAME)
