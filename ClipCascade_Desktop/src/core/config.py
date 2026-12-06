import base64
import json
import logging
import os
import re
import tempfile
from core.constants import *
from core import server_url
from utils import secret_storage


class Config:
    SECRET_FIELDS = frozenset({"hashed_password", "cookie", "csrf_token", "password"})
    KEYRING_SERVICE = "ClipCascade"
    # Settings that may be saved on their own, without touching the login.
    # Credential storage is not among them: secrets always go to the OS
    # keyring, so there is no plaintext-on-disk mode to switch to.
    DEVICE_PREFERENCE_FIELDS = frozenset({
        "notification", "update_notifications", "download_notifications", "clipboard_notifications", "save_password",
        "max_clipboard_size_local_limit_bytes", "clipboard_limit_display",
        "enable_image_sharing", "enable_file_sharing", "default_file_download_location",
        "send_clipboard", "receive_clipboard",
        "hide_login_success_dialog",
    })

    def __init__(self, file_name=DATA_FILE_NAME, keyring_backend=None):
        self.file_name = file_name
        self._keyring_backend = keyring_backend
        self.data = {
            "cipher_enabled": True,
            "server_url": "http://localhost:8080",
            "websocket_url": "",
            "username": "",
            "hashed_password": None,
            "cookie": None,
            "maxsize": None,
            "hash_rounds": 664937,
            "salt": "",
            "csrf_token": "",
            "notification": True,
            "update_notifications": True,
            "download_notifications": True,
            "clipboard_notifications": False,
            "hide_login_success_dialog": False,
            "save_password": False,
            "password": "",
            "max_clipboard_size_local_limit_bytes": MAX_SIZE,
            "clipboard_limit_display": None,
            "send_clipboard": True,
            "receive_clipboard": True,
            "enable_image_sharing": False,
            "enable_file_sharing": False,
            "default_file_download_location": "",
            "server_mode": "P2S",
            "stun_url": "",
            "ssl_ca_bundle": "",
            "device_id": "",
            "send_counter": 0,
            # Accept pre-3.2.0 (v1 / un-bound) messages. Off by default: v1 has
            # no counter, timestamp, or metadata binding, so allowing it lets
            # anyone who can inject into the transport strip the envelope and
            # replay old clipboard content. Enable only while some device in
            # the fleet still runs < 3.2.0.
            "allow_legacy_v1": False,
            # "<server URL>\n<username>" of every account this device has
            # signed in to with login format 2. Such an account is never moved
            # again: a server asking for the old format for it is refused.
            "login_format_2_accounts": [],
        }
        # Secrets exactly as they were found in the DATA file (pre-keyring
        # installs). They are written back verbatim until the keyring holds
        # them, and never replaced by newer values: a secret that did not
        # reach the keyring must not newly land on disk in plaintext.
        self._disk_secrets = {}
        # Set when the keyring could not be read. Empty in-memory secrets then
        # mean "unknown", not "logged out", so keyring entries are kept.
        self._credentials_unavailable = False
        self.credential_load_error = None
        # The platform credential store, once it has been opened.
        self._store = None
        # What each keyring entry is known to hold: the serialized value, or
        # None for "no entry". A key that is missing here has not been read or
        # written yet. save() runs on every clipboard send (it persists the
        # send counter), and without this record each send rewrote all four
        # entries, which on a locked keychain means an OS prompt per copy.
        self._keyring_state = {}
        # Cleared secrets whose keyring entry could not be removed. save()
        # does not try again by itself (that could mean an OS prompt on every
        # clipboard send); the next logout or a new value for the key does.
        self._unremoved_secrets = set()
        self._unremoved_reported = set()
        # Values that could not be written to the keyring in this run, by key.
        # The same value is not tried again on every save for the same reason;
        # a new value, a logout or the next start tries again.
        self._unwritten_secrets = {}
        self._missing_store_reported = False
        # Account of the single keyring entry written by builds that had an
        # optional "use keyring" mode, until its content has been moved to
        # the per-secret accounts and the entry deleted.
        self._legacy_secret_ref = None
        self._legacy_entry_read = False
        # Values that apply to this run only: key -> (saved value, value in use).
        self._runtime_overrides = {}

    @property
    def credentials_use_keyring(self):
        """Saved login secrets live in the OS keyring whenever one is available."""
        return self._keyring() is not None

    def save(self, *, commit_storage=False):
        """
        Persist non-secret settings to DATA file and secrets to the OS keyring.

        Only secrets that actually reached the keyring are stripped from the
        DATA file. Stripping unconditionally made the migration destructive:
        on a machine with no keyring backend (a headless Linux box, typically)
        the secrets went nowhere and were deleted from disk in the same pass,
        silently ending a working login with nothing but a warning in a log.

        Returns False when the settings could not be written, when a secret
        held in memory could not be stored in the keyring (the login will then
        not survive a restart), or when a secret that was cleared could not be
        removed from the keyring. commit_storage is accepted for callers
        written against the optional-storage API and has no effect: there is
        no plaintext storage mode to commit to.
        """
        try:
            persisted = self._save_secrets()
            unsaved = [
                key
                for key in self.SECRET_FIELDS
                if key not in persisted and not self._is_empty_secret(key, self.data.get(key))
            ]
            if not unsaved:
                self._retire_legacy_entry()
            temp = {
                key: self.saved_value(key)
                for key in self.data
                if key not in self.SECRET_FIELDS
            }
            for key in self.SECRET_FIELDS:
                if key not in persisted and key in self._disk_secrets:
                    temp[key] = self._disk_secrets[key]
            if self._legacy_secret_ref is not None:
                # Still names an entry that has not been moved; keep the
                # pointer so the next start can try again.
                temp["secret_ref"] = self._legacy_secret_ref
            self._write_data_file(temp)
            for key in persisted:
                self._disk_secrets.pop(key, None)
        except Exception as e:
            logging.error(f"Failed to save data: {e}")
            return False
        if unsaved:
            logging.warning(
                "Login secrets were not stored in the OS keyring: %s", ", ".join(sorted(unsaved))
            )
            return False
        if self._unremoved_secrets:
            if self._unremoved_reported != self._unremoved_secrets:
                # Once per change, not once per clipboard send.
                self._unremoved_reported = set(self._unremoved_secrets)
                logging.warning(
                    "Cleared login secrets could not be removed from the OS keyring: %s",
                    ", ".join(sorted(self._unremoved_secrets)),
                )
            return False
        self._unremoved_reported = set()
        return True

    def save_preferences(self, updates):
        """
        Persist device preferences only, leaving the saved login untouched.

        Reads the DATA file as it is on disk rather than writing self.data, so a
        login being typed into the form is not saved early, and no secret is
        ever written by this path.
        """
        if not updates.keys() <= self.DEVICE_PREFERENCE_FIELDS:
            raise ValueError("Only device preferences can be saved independently")
        try:
            if os.path.isfile(self.file_name):
                with open(self.file_name, "r") as source:
                    saved = json.load(source)
                if not isinstance(saved, dict):
                    raise ValueError("DATA file does not contain a settings object")
            else:
                saved = {
                    key: self.saved_value(key)
                    for key in self.data
                    if key not in self.SECRET_FIELDS
                }
            saved.update(updates)
            self._write_data_file(saved)
        except Exception as error:
            logging.error("Could not save device preferences (%s)", type(error).__name__)
            return False
        self.set_user_values(updates)
        if updates.get("save_password") is False and not self._credentials_unavailable:
            # Turning the option off removes the stored password now, not at
            # the next login. The in-memory value may still be needed for a
            # login that is being typed.
            if self._keyring_state.get("password", "") is not None:
                keyring = self._keyring()
                if keyring is not None:
                    self._remove_secret(keyring, "password")
        return True

    def apply_runtime_override(self, key, value):
        """
        Use value for key during this run without changing the saved setting.

        Readers of self.data see the value in use; save() keeps writing what
        the user chose.
        """
        self._runtime_overrides[key] = (self.saved_value(key), value)
        self.data[key] = value

    def clear_runtime_override(self, key):
        """Go back to the saved setting for key."""
        saved = self.saved_value(key)
        if self._runtime_overrides.pop(key, None) is not None:
            self.data[key] = saved

    def saved_value(self, key):
        """The user's own setting for key, ignoring a value that applies to this run only."""
        override = self._runtime_overrides.get(key)
        if override is not None and self.data.get(key) == override[1]:
            return override[0]
        return self.data.get(key)

    def set_user_values(self, updates):
        """Record settings the user chose; they replace any run-only value."""
        for key in updates:
            self._runtime_overrides.pop(key, None)
        self.data.update(updates)

    def _write_data_file(self, data):
        """Replace DATA atomically; the file is created owner-only (0600)."""
        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w", dir=os.path.dirname(os.path.abspath(self.file_name)), delete=False,
            ) as target:
                temporary_path = target.name
                json.dump(data, target, indent=4)
            os.replace(temporary_path, self.file_name)
            temporary_path = None
            try:
                os.chmod(self.file_name, 0o600)
            except Exception:
                pass
        finally:
            if temporary_path and os.path.exists(temporary_path):
                os.unlink(temporary_path)

    def load(self):
        """
        Load non-secret settings from DATA file and secrets from the OS keyring.

        Legacy secrets still present in the DATA file are migrated into the keyring
        and scrubbed from disk on the next successful save.

        Returns False when there is nothing to load, or when saved data could
        not be read. In the second case credential_load_error says why, so the
        caller can offer to retry, sign in, or exit.
        """
        self.credential_load_error = None
        if os.path.isfile(self.file_name):
            try:
                with open(self.file_name, "r") as f:
                    file_data = json.load(f)
                if not isinstance(file_data, dict):
                    raise ValueError("DATA file does not contain a settings object")
                # Left by the optional credential-storage mode of other builds.
                # secret_ref names the one keyring entry such a build kept the
                # whole login in; it is moved to this build's entries below.
                secret_ref = file_data.pop("secret_ref", None)
                file_data.pop("use_keyring", None)
                self._legacy_secret_ref = (
                    secret_ref if isinstance(secret_ref, str) and secret_ref else None
                )
                self._legacy_entry_read = False

                legacy_secrets = {
                    key: file_data[key] for key in self.SECRET_FIELDS if key in file_data
                }
                self._disk_secrets = dict(legacy_secrets)

                for key, value in file_data.items():
                    if key not in self.SECRET_FIELDS:
                        self.data[key] = value

                # Seed memory from legacy on-disk secrets (pre-keyring installs).
                if legacy_secrets.get("hashed_password"):
                    hashed = legacy_secrets["hashed_password"]
                    if isinstance(hashed, str):
                        self.data["hashed_password"] = base64.b64decode(hashed)
                    elif isinstance(hashed, bytes):
                        self.data["hashed_password"] = hashed
                for key in ("cookie", "csrf_token", "password"):
                    if key in legacy_secrets:
                        self.data[key] = legacy_secrets[key]
            except Exception as e:
                logging.error(f"Failed to load data: {e}")
                self.credential_load_error = (
                    "The saved DATA file could not be read or contains invalid login data."
                )
                return False

            # Keyring values take precedence over legacy file secrets.
            try:
                self._load_secrets()
                self._load_legacy_entry()
            except Exception as e:
                self._credentials_unavailable = True
                self.credential_load_error = (
                    "The credential service is unavailable."
                    if secret_storage.is_service_unavailable(e)
                    else "Saved login data could not be read from the OS credential store. "
                    "It may be locked, or access may have been denied or cancelled."
                )
                logging.warning(
                    "Could not load saved ClipCascade credentials (%s)", type(e).__name__
                )
                return False
            self._credentials_unavailable = False

            if legacy_secrets or self._legacy_secret_ref is not None:
                # Migrate: write secrets to keyring and rewrite DATA without them.
                if self.save():
                    logging.info(
                        "Migrated desktop secrets from DATA file into OS keyring"
                    )

            return True
        return False

    def clear_secrets(self):
        """
        Log out: clear secrets in memory, in the OS keyring and (at the next
        save) in the DATA file.

        This also applies when the keyring could not be read at startup. The
        user asked for the login to be removed, so plaintext secrets an older
        install left in the DATA file are dropped rather than written back,
        and the keyring entries are deleted without having been read.

        Returns False when an entry could not be removed from the keyring, or
        its removal could not be confirmed.
        """
        self.data["hashed_password"] = None
        self.data["cookie"] = None
        self.data["csrf_token"] = ""
        self.data["password"] = ""
        self._disk_secrets = {}
        self._credentials_unavailable = False
        self._unwritten_secrets = {}
        return self._delete_all_secrets()

    @property
    def unremoved_secrets(self):
        """Names of cleared secrets that are still, or may still be, in the OS keyring."""
        return frozenset(self._unremoved_secrets)

    def _secret_account(self, key: str) -> str:
        return f"{os.path.abspath(self.file_name)}:{key}"

    def _keyring(self):
        """
        The credential store for this app, or None when there is none.

        Always the platform store pinned by utils.secret_storage, never the
        backend python-keyring would select by itself.
        """
        if self._keyring_backend is not None:
            return self._keyring_backend
        if self._store is None:
            try:
                self._store = secret_storage.backend()
            except Exception as error:
                logging.debug("OS credential store unavailable (%s)", type(error).__name__)
                return None
        return self._store

    def _open_keyring(self):
        """
        Like _keyring(), but waits briefly for a credential service that is
        still starting (autostart can run before it), and raises when there is
        no store to read.
        """
        if self._keyring_backend is not None:
            return self._keyring_backend
        if self._store is None:
            self._store = secret_storage.available_backend()
        return self._store

    def _is_empty_secret(self, key: str, value) -> bool:
        if value is None:
            return True
        if key == "password" and value == "":
            return True
        if key == "csrf_token" and value == "":
            return True
        if key == "cookie" and value in (None, "", {}):
            return True
        if key == "hashed_password" and value in (None, "", b""):
            return True
        return False

    def _serialize_secret(self, key: str, value) -> str:
        if key == "hashed_password":
            if isinstance(value, bytes):
                return base64.b64encode(value).decode("utf-8")
            if isinstance(value, str):
                # Already base64-encoded AES key material.
                return value
            raise TypeError(f"hashed_password must be bytes or str, got {type(value)}")
        return json.dumps(value)

    def _deserialize_secret(self, key: str, value: str):
        if key == "hashed_password":
            return base64.b64decode(value)
        return json.loads(value)

    def _save_secrets(self) -> set:
        """
        Bring the OS keyring in line with the secrets held in memory.

        Only entries whose value changed since they were last read or written
        are touched. Returns the keys that are safe to remove from the DATA
        file: those the keyring holds, plus those that are empty and so have
        nothing to lose. A key missing from this set means the secret is NOT
        in the keyring, and the caller must leave whatever is on disk alone
        rather than deleting the only copy.
        """
        persisted = set()
        keyring = None
        looked_up = False
        for key in sorted(self.SECRET_FIELDS):
            value = self.data.get(key)
            empty = self._is_empty_secret(key, value)
            if empty and self._credentials_unavailable:
                # The keyring could not be read, so an empty value here is
                # not a logout. Deleting would destroy a login we never saw.
                continue
            wanted = None if empty else self._serialize_secret(key, value)
            if key in self._keyring_state and self._keyring_state[key] == wanted:
                persisted.add(key)
                continue
            if empty and key in self._unremoved_secrets:
                # Removal already failed in this run; see _unremoved_secrets.
                persisted.add(key)
                continue
            if not empty and self._unwritten_secrets.get(key) == wanted:
                # Writing this value already failed in this run.
                continue
            if not looked_up:
                keyring = self._keyring()
                looked_up = True
            if keyring is None:
                if empty:
                    # Cleared on purpose; an old copy on disk must not come back.
                    persisted.add(key)
                continue
            if empty:
                self._unwritten_secrets.pop(key, None)
                self._remove_secret(keyring, key)
                persisted.add(key)
                continue
            try:
                keyring.set_password(self.KEYRING_SERVICE, self._secret_account(key), wanted)
            except Exception as e:
                self._keyring_state.pop(key, None)
                self._unwritten_secrets[key] = wanted
                logging.error(
                    f"Could not save {key} to the OS keyring ({type(e).__name__}). Leaving "
                    f"the existing on-disk value in place rather than losing it. Not "
                    f"retried in this run until the value changes or you log out."
                )
                continue
            self._keyring_state[key] = wanted
            self._unwritten_secrets.pop(key, None)
            self._unremoved_secrets.discard(key)
            persisted.add(key)
        held = {
            key for key in self.SECRET_FIELDS
            if not self._is_empty_secret(key, self.data.get(key))
        }
        if (
            held and not held <= persisted and looked_up and keyring is None
            and not self._missing_store_reported
        ):
            # Once per run: save() runs on every clipboard send.
            self._missing_store_reported = True
            logging.error(
                "OS keyring unavailable: secrets cannot be stored securely. "
                "Install a keyring backend (for example gnome-keyring or "
                "kwallet); until then existing secrets are left as they are "
                "on disk rather than being discarded."
            )
        if held and held <= persisted:
            # A fresh login reached the keyring, so it is readable again.
            self._credentials_unavailable = False
        return persisted

    def _load_secrets(self):
        """
        Read secrets from the OS keyring.

        A read error is raised rather than skipped: carrying on would look like
        "no saved login" and the next save would delete entries that were only
        unreadable for the moment (a locked keychain, a denied prompt).
        """
        keyring = self._open_keyring()
        for key in sorted(self.SECRET_FIELDS):
            account = self._secret_account(key)
            value = secret_storage.get_password(account, store=keyring)
            self._keyring_state[key] = value
            if value is None:
                continue
            try:
                self.data[key] = self._deserialize_secret(key, value)
            except Exception as e:
                logging.warning(f"Could not decode {key} from OS keyring ({type(e).__name__})")

    def _load_legacy_entry(self):
        """
        Take over the login saved by a build with the optional keyring mode.

        Such a build kept one keyring entry, named by "secret_ref" in the DATA
        file, holding a JSON object with the server URL, the user name and all
        four secrets. Its content is used only when this build has no entries
        of its own and the entry belongs to the configured login. The entry is
        deleted by _retire_legacy_entry() once the secrets are stored under
        this build's accounts. Values are never logged.
        """
        if self._legacy_secret_ref is None:
            return
        value = secret_storage.get_password(self._legacy_secret_ref, store=self._open_keyring())
        self._legacy_entry_read = True
        if value is None:
            self._legacy_secret_ref = None  # Nothing left to move.
            return
        if any(self._keyring_state.get(key) is not None for key in self.SECRET_FIELDS):
            return  # A newer login exists; the old entry is only removed.
        try:
            entry = json.loads(value)
            if (
                entry["server_url"] != self.data["server_url"]
                or entry["username"] != self.data["username"]
            ):
                return  # Saved for a different login.
            secrets = entry["secrets"]
            imported = {}
            hashed = secrets.get("hashed_password")
            if isinstance(hashed, str) and hashed:
                imported["hashed_password"] = base64.b64decode(hashed, validate=True)
            if isinstance(secrets.get("cookie"), dict) and secrets["cookie"]:
                imported["cookie"] = secrets["cookie"]
            for key in ("password", "csrf_token"):
                if isinstance(secrets.get(key), str) and secrets[key]:
                    imported[key] = secrets[key]
        except Exception as e:
            logging.warning(
                "The login saved by an earlier version could not be read (%s)", type(e).__name__
            )
            return
        self.data.update(imported)
        logging.info("Found a login saved by an earlier version in the OS keyring")

    def _retire_legacy_entry(self):
        """Delete the old single entry once nothing depends on it any more."""
        if self._legacy_secret_ref is None or not self._legacy_entry_read:
            # Never read (the keyring was unavailable): it may hold the only
            # copy of the login, so it stays until a later start has seen it.
            return
        keyring = self._keyring()
        if keyring is not None and self._remove_entry(keyring, self._legacy_secret_ref):
            self._legacy_secret_ref = None
        else:
            # Leave it for the next start rather than asking on every save.
            self._legacy_entry_read = False

    def _remove_entry(self, keyring, account: str) -> bool:
        """Delete one keyring entry; True when it is gone or was never there."""
        try:
            keyring.delete_password(self.KEYRING_SERVICE, account)
            return True
        except Exception:
            # Backends raise the same error for "no such entry" and for a
            # refused deletion, so look whether the entry is still there.
            try:
                return keyring.get_password(self.KEYRING_SERVICE, account) is None
            except Exception as error:
                logging.warning(
                    "Could not confirm removal of a credential-store entry (%s)",
                    type(error).__name__,
                )
                return False

    def _remove_secret(self, keyring, key: str) -> bool:
        if self._remove_entry(keyring, self._secret_account(key)):
            self._keyring_state[key] = None
            self._unremoved_secrets.discard(key)
            return True
        self._keyring_state.pop(key, None)
        self._unremoved_secrets.add(key)
        return False

    def _delete_all_secrets(self) -> bool:
        pending = [key for key in sorted(self.SECRET_FIELDS) if self._keyring_state.get(key, "") is not None]
        if not pending and self._legacy_secret_ref is None:
            return True
        keyring = self._keyring()
        if keyring is None:
            # No store to ask. Entries may exist in one that is not running.
            self._unremoved_secrets.update(pending)
            return False
        for key in pending:
            self._remove_secret(keyring, key)
        if self._legacy_secret_ref is not None:
            if self._remove_entry(keyring, self._legacy_secret_ref):
                self._legacy_secret_ref = None
            else:
                self._unremoved_secrets.add("login saved by an earlier version")
        return not self._unremoved_secrets

    @staticmethod
    def _is_private_or_mesh_host(host: str) -> bool:
        """
        True for hosts that may be reached over plain HTTP: loopback, RFC1918
        LAN, Tailscale CGNAT / MagicDNS and IPv6 unique-local addresses.
        """
        if not host or not isinstance(host, str):
            return False
        try:
            parsed = server_url.parse_server_url(
                f"http://[{host}]" if ":" in host else f"http://{host}"
            )
        except ValueError:
            return False
        return server_url.is_private_or_mesh_host(parsed)

    @staticmethod
    def normalize_server_url(input_url: str) -> str:
        """
        Validate a server URL and return it as scheme://host[:port].

        Every request and the WebSocket URL are built from this form, so the
        text that was checked is the text that is used.
        """
        return server_url.normalize_server_url(input_url)

    @staticmethod
    def validate_server_url(input_url: str):
        server_url.normalize_server_url(input_url)

    @staticmethod
    def convert_to_websocket_url(input_url: str, endpoint: str = None) -> str:
        normalized = server_url.normalize_server_url(input_url)
        # "http" -> "ws", "https" -> "wss"
        ws_url = "ws" + normalized[len("http"):]
        if endpoint is not None:
            # Append the WebSocket endpoint and remove any trailing slash
            ws_url = re.sub(r"/+$", "", ws_url + endpoint)
        return ws_url
