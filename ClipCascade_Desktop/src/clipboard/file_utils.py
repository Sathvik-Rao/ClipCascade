"""File clipboard conversion without platform GUI dependencies."""
import base64
import json
import os
import re
import string
from urllib.parse import unquote, urlsplit

MAX_FILENAME_BYTES = 255
_MAX_EXTENSION_BYTES = 16
_RESERVED_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"]
    + [prefix + digit for prefix in ("COM", "LPT") for digit in "0123456789\u00b9\u00b2\u00b3"]
)
# Only ASCII letters compare without regard to case, as on mobile: str.upper()
# would also turn a dotless "ı" into "I" and so make "conın$" a device name.
_ASCII_UPPER = str.maketrans(string.ascii_lowercase, string.ascii_uppercase)
# Path and stream separators, the characters Windows forbids in a name, and
# control characters. C1 controls and lone surrogates are included: the first
# can drive a terminal that prints the name, the second cannot be encoded for
# the file system at all.
_UNSAFE_CHARACTERS = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f-\x9f\ud800-\udfff]')
# Bidirectional and other format controls. U+202E makes "report\u202etxt.exe"
# display as if it ended in ".txt".
_FORMAT_CONTROLS = re.compile(r"[\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]")


def _strip_edges(name):
    """Drop leading and trailing spaces and trailing dots, which Windows ignores."""
    while True:
        stripped = name.strip(" ").rstrip(".")
        if stripped == name:
            return name
        name = stripped


def _is_reserved(name):
    """A Windows device name; spaces before the first dot are ignored, as Windows does."""
    return name.split(".", 1)[0].rstrip(" ").translate(_ASCII_UPPER) in _RESERVED_DEVICE_NAMES


def _cut(text, limit):
    """The longest prefix of text that fits in limit UTF-8 bytes."""
    return text.encode("utf-8")[:max(limit, 0)].decode("utf-8", errors="ignore")


def fit_filename(stem, extension, suffix=""):
    """Join stem, suffix and extension, shortening the stem to keep the name within 255 bytes."""
    room = MAX_FILENAME_BYTES - len((suffix + extension).encode("utf-8"))
    if len(stem.encode("utf-8")) > room:
        stem = _strip_edges(_cut(stem, room)) or "file"
    return f"{stem}{suffix}{extension}"


def split_extension(name):
    """Split off a short final extension; a leading dot or a long suffix is part of the stem."""
    dot = name.rfind(".")
    if dot > 0 and len(name[dot:].encode("utf-8")) <= _MAX_EXTENSION_BYTES:
        return name[:dot], name[dot:]
    return name, ""


def sanitize_filename(filename):
    """
    Turn a received file name into one that is safe on every desktop platform.

    Names come from the sender and files travel between platforms, so the
    Windows rules apply everywhere: Windows opens a device for CON, NUL and
    the like whatever the extension, treats "name:stream" as an NTFS alternate
    data stream, and drops trailing dots and spaces, so "a.txt." would resolve
    to an existing "a.txt". Unsafe names are rewritten rather than refused:
    refusing one name used to discard every file sent along with it. The
    mobile client applies the same steps.
    """
    name = _UNSAFE_CHARACTERS.sub("_", str(filename))
    name = _FORMAT_CONTROLS.sub("", name)
    name = _strip_edges(name) or "file"
    if _is_reserved(name):
        name = "_" + name
    if len(name.encode("utf-8")) > MAX_FILENAME_BYTES:
        name = fit_filename(*split_extension(name))
        # Shortening can leave a reserved name behind: "CON", spaces, then more.
        if _is_reserved(name):
            name = "_" + name
    return name


def unique_received_filename(filename, used_names, suffixes=None):
    """
    Reduce a received name to a safe bare file name, unique within its batch.

    An unsafe name is rewritten, never refused, so one odd name cannot cost
    the user the other files of the same clipboard item. used_names collects
    the names given out so far; they are compared without regard to case, as
    Windows and macOS do. suffixes remembers the next free number per name
    across one batch, so many colliding names cost linear rather than
    quadratic time.
    """
    safe_name = sanitize_filename(filename)
    candidate = safe_name
    if candidate.casefold() in used_names:
        if suffixes is None:
            suffixes = {}
        key = safe_name.casefold()
        stem, extension = split_extension(safe_name)
        counter = suffixes.get(key, 1)
        candidate = fit_filename(stem, extension, f"_{counter}")
        while candidate.casefold() in used_names:
            counter += 1
            candidate = fit_filename(stem, extension, f"_{counter}")
        suffixes[key] = counter + 1
    used_names.add(candidate.casefold())
    return candidate


def check_portable_filename(filename):
    """Refuse a file name that sanitize_filename() would have to change."""
    if not isinstance(filename, str) or sanitize_filename(filename) != filename:
        raise ValueError(f"Invalid file name: {filename!r}")


def save_download_file(directory, filename, content, reserved_names=()):
    """
    Save a new copy without replacing an existing file, even between sessions.

    Received names are sanitized when the clipboard item arrives, for the
    whole batch at once. Anything else is refused here, before a path is built.
    """
    try:
        check_portable_filename(filename)
    except ValueError as error:
        raise ValueError(f"Invalid download filename: {filename!r}") from error
    if os.path.basename(filename) != filename:
        # On Windows "C:name" carries a drive and is not a bare file name.
        raise ValueError(f"Invalid download filename: {filename!r}")
    reserved = {name.casefold() for name in reserved_names}
    stem, extension = split_extension(filename)
    candidate = filename
    number = 1
    root = os.path.abspath(directory)
    while True:
        path = os.path.join(directory, candidate)
        if os.path.dirname(os.path.abspath(path)) != root:
            raise ValueError(f"Invalid download filename: {filename!r}")
        try:
            # Exclusive creation also protects against concurrent downloads.
            # Received files are readable by the owner only, and O_BINARY keeps
            # Windows from translating line endings in the written bytes.
            fd = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0),
                0o600,
            )
            stream = os.fdopen(fd, "wb")
        except FileExistsError:
            while True:
                candidate = fit_filename(stem, extension, f" ({number})")
                number += 1
                if candidate.casefold() not in reserved:
                    break
        else:
            with stream:
                stream.write(content)
            return path


def local_file_paths(paths):
    """Decode local file URLs; never turn remote hosts into local paths."""
    result = []
    for path in paths:
        if path.startswith("#"):
            continue  # text/uri-list comment
        if path.startswith("file:"):
            url = urlsplit(path)
            if url.netloc.lower() not in ("", "localhost"):
                raise ValueError(f"Remote file URL is unsupported: {path}")
            path = unquote(url.path, encoding="utf-8", errors="strict")
        result.append(path)
    return result


def encode_files(file_paths, check_current=lambda: None, with_size=False, raw=False):
    paths = [path for path in file_paths if os.path.isfile(path)]
    reserved = {os.path.basename(path).casefold() for path in paths}
    used = set()
    encoded = {}
    total_size = 0
    for path in paths:
        check_current()
        name = os.path.basename(path)
        stem, extension = os.path.splitext(name)
        candidate = name
        index = 1
        if candidate.casefold() in used:
            while True:
                candidate = f"{stem} ({index}){extension}"
                index += 1
                if candidate.casefold() not in used | reserved:
                    break
        used.add(candidate.casefold())
        with open(path, "rb") as stream:
            parts = []
            # Multiples of three keep concatenated Base64 identical to the
            # legacy whole-file encoding, with no padding between reads.
            while True:
                check_current()
                block = stream.read(3 * 256 * 1024)
                if not block:
                    break
                total_size += len(block)
                parts.append(block if raw else base64.b64encode(block).decode("ascii"))
            encoded[candidate] = b"".join(parts) if raw else "".join(parts)
            del parts
    check_current()
    payload = encoded if raw else json.dumps(encoded)
    return (payload, total_size) if with_size else payload
