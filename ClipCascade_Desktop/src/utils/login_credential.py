"""
The value a client sends to the server to sign in (docs/LOGIN_FORMAT_2.md).

Format 2 is a slow, salted derivation of its own, kept apart from the
clipboard encryption key: the server learns nothing it could turn into the key
without guessing the password at the full PBKDF2 cost. Format 1, the unsalted
SHA3-512 digest, is only ever sent once, as the proof that moves an account
that still has it to format 2.
"""
import hashlib
import re

LOGIN_FORMAT = "2"
LOGIN_ITERATIONS = 664937
_SALT_LABEL = b"ClipCascade login 2\x00"
_CREDENTIAL_LABEL = b"ClipCascade login credential 2"
_CREDENTIAL_PATTERN = re.compile(r"[0-9a-f]{64}")
_LEGACY_PATTERN = re.compile(r"[0-9a-fA-F]{128}")


def derive_login_credential(username: str, password: str) -> str:
    """The format 2 credential: 64 lowercase hexadecimal characters."""
    stretched = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        _SALT_LABEL + username.encode("utf-8"),
        LOGIN_ITERATIONS,
        32,
    )
    return hashlib.pbkdf2_hmac("sha256", stretched, _CREDENTIAL_LABEL, 1, 32).hex()


def legacy_login_credential(password: str) -> str:
    """The format 1 value (SHA3-512), sent only to move an account to format 2."""
    return hashlib.sha3_512(password.encode("utf-8")).hexdigest()


def is_login_credential(value) -> bool:
    return isinstance(value, str) and _CREDENTIAL_PATTERN.fullmatch(value) is not None


def is_legacy_login_credential(value) -> bool:
    return isinstance(value, str) and _LEGACY_PATTERN.fullmatch(value) is not None
