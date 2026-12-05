"""Use the platform credential store without selecting a plaintext backend."""

import logging
import sys
import time

SERVICE = "ClipCascade"


def is_service_unavailable(error):
    """Recognize availability failures, not evidence that startup is in progress."""
    seen = set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        if sys.platform == "win32" and getattr(error, "winerror", None) == 1312:
            return True  # ERROR_NO_SUCH_LOGON_SESSION
        if sys.platform.startswith("linux"):
            try:
                from secretstorage.exceptions import SecretServiceNotAvailableException
            except ImportError:
                pass
            else:
                if isinstance(error, SecretServiceNotAvailableException):
                    return True
            # keyring's priority check raises this without a chained exception.
            if isinstance(error, RuntimeError) and str(error) == (
                "The Secret Service daemon is neither running nor activatable through D-Bus"
            ):
                return True
        error = error.__cause__ or error.__context__
    return False


def _with_retry(operation):
    """Allow normal OS prompts; retry only recognized service availability errors."""
    delays = (1, 2)
    for attempt in range(len(delays) + 1):
        try:
            return operation()
        except Exception as error:
            if attempt == len(delays) or not is_service_unavailable(error):
                raise
            logging.info("Credential service unavailable; retrying saved credential access")
            time.sleep(delays[attempt])


def get_password(ref, store=None):
    """Read one entry, waiting briefly for a credential service that is still starting."""
    return _with_retry(
        lambda: (store if store is not None else backend()).get_password(SERVICE, ref)
    )


def available_backend():
    """backend(), waiting briefly for a credential service that is still starting."""
    return _with_retry(backend)


def _platform_backends():
    """
    The credential stores this app may use.

    The list is fixed per platform. python-keyring's own selection is not
    consulted, so neither PYTHON_KEYRING_BACKEND, a keyringrc file nor an
    installed third-party backend (keyrings.alt keeps passwords in a plain
    file) can redirect login secrets somewhere unencrypted.
    """
    if sys.platform == "darwin":
        from keyring.backends.macOS import Keyring

        return [Keyring]
    if sys.platform == "win32":
        from keyring.backends.Windows import WinVaultKeyring

        return [WinVaultKeyring]
    from keyring.backends.SecretService import Keyring

    stores = [Keyring]
    try:
        # KDE sessions, where KWallet may be the only store or the preferred one.
        from keyring.backends import kwallet

        stores.append(kwallet.DBusKeyring)
    except Exception:
        pass
    return stores


def backend():
    """
    The usable store with the highest priority among the platform's stores.

    Between the two Linux stores this is the one python-keyring would pick
    too, so logins saved by earlier versions stay where they are found.
    """
    best = None
    first_error = None
    for store_class in _platform_backends():
        try:
            store = store_class()
            if store.priority > 0 and (best is None or store.priority > best.priority):
                best = store
        except Exception as error:
            # The first store's error says whether the service is merely not
            # ready yet, which is what the startup retry looks for.
            first_error = first_error or error
    if best is not None:
        return best
    if first_error is not None:
        raise first_error
    raise RuntimeError("Platform credential store is unavailable")
