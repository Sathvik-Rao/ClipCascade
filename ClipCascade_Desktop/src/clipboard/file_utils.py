"""File clipboard conversion without platform GUI dependencies."""
import base64
import json
import os
from urllib.parse import unquote, urlsplit

_RESERVED_DEVICE_NAMES = frozenset(
    ["CON", "PRN", "AUX", "NUL"]
    + [prefix + digit for prefix in ("COM", "LPT") for digit in "123456789\u00b9\u00b2\u00b3"]
)


def check_portable_filename(filename):
    """
    Refuse a received file name that is unsafe on any desktop platform.

    Windows opens a device for CON, NUL and the like whatever the extension,
    treats "name:stream" as an NTFS alternate data stream, and drops trailing
    dots and spaces, so "a.txt." would resolve to an existing "a.txt". Files
    travel between platforms, so the same rules apply everywhere.
    """
    if not isinstance(filename, str) or not filename or filename in (".", ".."):
        raise ValueError(f"Invalid file name: {filename!r}")
    if any(c in filename for c in ("/", "\\", ":")):
        raise ValueError(f"File name contains a path or stream separator: {filename!r}")
    if any(ord(c) < 32 or 0x7F <= ord(c) <= 0x9F for c in filename):
        raise ValueError(f"File name contains control characters: {filename!r}")
    if filename[-1] in ". ":
        raise ValueError(f"File name ends with a dot or space: {filename!r}")
    if filename.split(".", 1)[0].rstrip(" ").upper() in _RESERVED_DEVICE_NAMES:
        raise ValueError(f"File name is a reserved device name: {filename!r}")


def save_download_file(directory, filename, content, reserved_names=()):
    """Save a new copy without replacing an existing file, even between sessions."""
    try:
        check_portable_filename(filename)
    except ValueError as error:
        raise ValueError(f"Invalid download filename: {filename!r}") from error
    if os.path.basename(filename) != filename:
        # On Windows "C:name" carries a drive and is not a bare file name.
        raise ValueError(f"Invalid download filename: {filename!r}")
    reserved = {name.casefold() for name in reserved_names}
    stem, extension = os.path.splitext(filename)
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
                candidate = f"{stem} ({number}){extension}"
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
