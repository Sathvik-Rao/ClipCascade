import base64
import io
import json
import logging
import os
import posixpath
from contextlib import contextmanager
import xxhash


from PIL import EpsImagePlugin, Image
from clipboard.file_utils import check_portable_filename, encode_files, local_file_paths
from clipboard.update_worker import ClipboardUpdateWorker, ClipboardSuperseded
from core.constants import *
from core.config import Config
from utils.notification_manager import NotificationManager
from utils.transfer_limits import content_size
from utils import binary_protocol as binary

# 50 megapixels: room for a full-resolution phone camera photo, which earlier
# releases accepted too (Pillow only warned below twice its old 25 MP limit).
MAX_IMAGE_PIXELS = 50_000_000
Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
# Pillow hands EPS to Ghostscript. Nothing here ever needs that, and a
# received image must never start an external interpreter.
EpsImagePlugin.gs_binary = False
EpsImagePlugin.gs_windows_binary = False
# Formats a clipboard image arrives in. Anything else is refused before its
# decoder runs.
IMAGE_FORMATS = ("PNG", "JPEG", "GIF", "BMP", "DIB", "TIFF", "WEBP")


def open_image(stream) -> Image.Image:
    """
    Decode clipboard image data, refusing other formats and oversized images.

    Pillow only warns between MAX_IMAGE_PIXELS and twice that, so the pixel
    count is checked here, before load() allocates anything.
    """
    img = Image.open(stream, formats=IMAGE_FORMATS)
    width, height = img.size
    if width * height > MAX_IMAGE_PIXELS:
        img.close()
        raise ValueError(f"Image is too large: {width}x{height} pixels")
    img.load()
    return img

if PLATFORM.startswith(LINUX) and LINUX_USE_CLI_UI:
    from cli.tray import TaskbarPanel
else:
    from gui.tray import TaskbarPanel

if PLATFORM == WINDOWS or PLATFORM == MACOS:
    import pyperclip


if PLATFORM == WINDOWS:
    import win32clipboard
    from clipboard import clipboard_monitor_win as clipboard_monitor
elif PLATFORM == MACOS:
    import pasteboard
    from clipboard import clipboard_monitor_mac as clipboard_monitor
elif PLATFORM.startswith(LINUX):
    from clipboard import clipboard_monitor_linux as clipboard_monitor
    import subprocess


class ClipboardManager:
    def __init__(self, config: Config):
        self.config = config
        self.notification_manager = NotificationManager(config)
        self.previous_clipboard_hash = 0
        self.sys_tray: TaskbarPanel = None
        self.is_files_download_enabled = False
        self._update_worker = None
        self._remote_text = None
        self._can_send_content = None
        self._outbound_limit = None
        self._attachment_loading = None

        if PLATFORM.startswith(LINUX) and XMODE:
            self.is_x_clipboard_owner = clipboard_monitor.is_x_clipboard_owner()

    def set_tray_ref(self, sys_tray: TaskbarPanel):
        """
        Sets the system tray reference.
        """
        self.sys_tray = sys_tray

    def reset_files_download(self):
        """
        Clear pending files and any completed download status for the old clipboard item.
        """
        self.is_files_download_enabled = False
        if self.sys_tray:
            self.sys_tray.disable_files_download()

    @staticmethod
    def hash_clipboard(clipboard, kind="text") -> int:
        header, parts = binary.content_parts(clipboard, kind)
        digest = xxhash.xxh64()
        digest.update(json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        for part in parts:
            for offset in range(0, len(part), 1024 * 1024):
                digest.update(memoryview(part)[offset:offset + 1024 * 1024])
        return digest.intdigest()

    def is_clipboard_size_within_limit(
        self, clipboard_content: any, type_: str = "text"
    ) -> bool:
        if clipboard_content is None:
            raise ValueError("Clipboard content cannot be None")

        content_size_in_bytes = None
        if type_ == "text":
            content_size_in_bytes = len(clipboard_content.encode("utf-8"))
        elif type_ == "image":
            content_size_in_bytes = ClipboardManager.get_image_size(
                img=clipboard_content
            )
        elif type_ == "files":
            content_size_in_bytes = ClipboardManager.calculate_cumulative_file_size(
                files=clipboard_content
            )

        return self.is_content_size_within_limit(content_size_in_bytes)

    def is_content_size_within_limit(self, content_size_in_bytes):
        # Check if the content size exceeds the server limit
        max_allowed_size = self.config.data["maxsize"]
        if (
            max_allowed_size is not None
            and max_allowed_size >= 0
            and content_size_in_bytes > max_allowed_size
        ):
            logging.warning(
                "Clipboard content size exceeds the maximum allowed limit. "
                f"Allowed: {max_allowed_size} bytes, Found: {content_size_in_bytes} bytes."
            )
            return False

        # Check if the content size exceeds the local limit
        local_clipboard_size_limit = self.config.data[
            "max_clipboard_size_local_limit_bytes"
        ]
        if local_clipboard_size_limit is not None and local_clipboard_size_limit >= 0:
            if content_size_in_bytes > local_clipboard_size_limit:
                logging.warning(
                    "Clipboard content size exceeds the local allowed limit. "
                    f"Allowed: {local_clipboard_size_limit} bytes, Found: {content_size_in_bytes} bytes."
                )
                return False

        return True

    def has_clipboard_changed(self, payload, kind="text") -> bool:
        """
        Check if the clipboard content has changed by comparing the current hash
        with the previous clipboard hash.

        Parameters:
        - payload: The current clipboard content.

        Returns:
        - True if the clipboard content has changed, False otherwise.
        """
        current_clipboard_hash = ClipboardManager.hash_clipboard(payload, kind)
        if current_clipboard_hash != self.previous_clipboard_hash:
            self.previous_clipboard_hash = current_clipboard_hash
            return True
        return False

    def on_copy(self, copy_callback, on_change=None, can_send_content=None, outbound_limit=None):
        """
        outbound_limit, when given, returns the largest original content size
        in bytes the transport can deliver, so files above it are never read.
        """
        self._can_send_content = can_send_content
        self._outbound_limit = outbound_limit
        if self._update_worker is not None:
            self._update_worker.stop()
        worker = ClipboardUpdateWorker(
            self.prepare_clipboard,
            lambda payload, kind, current, size: copy_callback(
                payload, kind, is_current=current, content_size_bytes=size),
        )
        self._update_worker = worker

        def enqueue(kind, content):
            if kind == "text" and content == self._remote_text:
                self._remote_text = None
                return  # An OS notification for our own received text write.
            self._remote_text = None
            worker.invalidate()
            if on_change:
                on_change()
            self.reset_files_download()
            if self.config.data.get("send_clipboard", True):
                worker.submit(kind, content)

        clipboard_monitor.on_update(
            callback=enqueue,
            enable_image_monitoring=self.config.data["enable_image_sharing"],
            enable_file_monitoring=self.config.data["enable_file_sharing"],
        )

    def get_loading_status(self):
        loading = self._attachment_loading
        if loading is not None:
            message, check_current = loading
            try:
                check_current()
                return message
            except ClipboardSuperseded:
                pass
        return None

    @contextmanager
    def _loading_attachment(self, message, check_current):
        check_current()
        loading = (message, check_current)
        self._attachment_loading = loading
        try:
            yield
        finally:
            if self._attachment_loading is loading:
                self._attachment_loading = None

    def prepare_clipboard(self, callback, content: any, type_: str = "text"):
        if not self.config.data.get("send_clipboard", True):
            return
        try:
            check_current = getattr(callback, "check_current", lambda: None)
            check_current()
            type_ = type_.lower()
            if type_ == "text":
                if self.is_clipboard_size_within_limit(content, type_):
                    callback(content, type_, content_size_bytes=content_size(content, type_))

            elif type_ == "image":
                if isinstance(content, list):
                    if content is None or len(content) == 0:
                        raise ValueError(
                            "Clipboard image content cannot be None or empty"
                        )

                    content = open_image(content[0])
                with self._loading_attachment("Loading image…", check_current):
                    if isinstance(content, bytes):
                        raw = content
                    else:
                        with io.BytesIO() as output:
                            content.save(output, format=content.format or "PNG")
                            raw = output.getvalue()
                check_current()
                if self.is_content_size_within_limit(len(raw)) and self.is_within_outbound_limit(len(raw)):
                    callback(raw, type_, content_size_bytes=len(raw))

            elif type_ == "files":
                if PLATFORM.startswith(LINUX):
                    content = local_file_paths(content or [])

                # Sizes come from the file system, so every limit is checked
                # before a single file is read into memory.
                size = self.calculate_cumulative_file_size(content)
                file_count = sum(1 for path in content if os.path.isfile(path))
                if self.is_content_size_within_limit(size) and self.is_within_outbound_limit(size, file_count):
                    if self._can_send_content and not self._can_send_content(size):
                        logging.info("No connected peer accepts this file's content size")
                        return
                    with self._loading_attachment("Loading files…", check_current):
                        content_str, size = encode_files(content, check_current, with_size=True, raw=True)
                    check_current()
                    # Recheck actual bytes read in case a file grew during preparation.
                    if bool(content_str) and self.is_content_size_within_limit(size):
                        callback(content_str, type_, content_size_bytes=size)
        except ClipboardSuperseded:
            pass
        except Exception as e:
            logging.error(f"Failed to prepare clipboard data: {e}")

    def is_within_outbound_limit(self, size, file_count=0) -> bool:
        if file_count > MAX_TRANSFER_FILES:
            logging.warning(
                f"Clipboard holds {file_count} files; at most {MAX_TRANSFER_FILES} can be sent."
            )
            return False
        limit = self._outbound_limit() if self._outbound_limit is not None else None
        if limit is not None and size > limit:
            logging.warning(
                "Clipboard content exceeds what the connection can send. "
                f"Allowed: {limit} bytes, Found: {size} bytes."
            )
            return False
        return True

    def cancel_preparation(self):
        if self._update_worker is not None:
            self._update_worker.invalidate()

    def content_to_clipboard(self, content: str | bytes | dict, type_: str = "text", is_current=lambda: True):
        if not self.config.data.get("receive_clipboard", True):
            return
        try:
            if type_ == "text":
                txt = content
                if self.is_clipboard_size_within_limit(txt, type_):
                    if is_current() and self.paste(txt, type_):
                        self.notification_manager.notify_clipboard_received(txt, type_)
            elif type_ == "image":
                raw = binary.original_content(content, type_)
                if self.is_content_size_within_limit(len(raw)):
                    img = open_image(io.BytesIO(raw))
                    if is_current() and self.paste(img, type_):
                        self.notification_manager.notify_clipboard_received(img, type_)
            elif type_ == "files":
                # Names come from the sender. Reduce each to a bare file name
                # before anything can use it as part of a path.
                used_names, suffixes = set(), {}
                file_objects = {}
                files = binary.original_content(content, type_)
                if len(files) > MAX_TRANSFER_FILES:
                    raise ValueError(f"Incoming clipboard holds more than {MAX_TRANSFER_FILES} files")
                for name, value in files.items():
                    safe_name = ClipboardManager.sanitize_received_filename(name, used_names, suffixes)
                    file_objects[safe_name] = io.BytesIO(value)
                if self.is_clipboard_size_within_limit(file_objects, type_):
                    if is_current() and self.paste(file_objects, type_):
                        self.notification_manager.notify_clipboard_received(file_objects, type_)
        except Exception as e:
            logging.error(f"Failed to apply clipboard content: {e}")

    def decode_inbound_content(self, payload, type_: str):
        """
        Turn a verified wire payload (text, base64 image, or JSON of base64
        files) into clipboard content.

        The size is checked on the encoded form first, so an oversized image or
        file set is refused before it is decoded into memory.
        """
        if not isinstance(payload, str):
            raise ValueError("Clipboard payload must be a string")
        if type_ == "image":
            if not self.is_inbound_base64_size_within_limit(payload):
                raise ValueError("Incoming image exceeds the local size limit")
        elif type_ == "files":
            try:
                files = json.loads(payload)
            except ValueError as error:
                raise ValueError("Incoming files are not valid JSON") from error
            if not isinstance(files, dict):
                raise ValueError("Incoming files must be a JSON object")
            if len(files) > MAX_TRANSFER_FILES:
                raise ValueError(f"Incoming clipboard holds more than {MAX_TRANSFER_FILES} files")
            if not self.is_inbound_files_size_within_limit(files):
                raise ValueError("Incoming files exceed the local size limit")
        elif type_ != "text":
            raise ValueError(f"Unsupported clipboard type: {type_!r}")
        return binary.original_content(payload, type_)

    def incoming_size_limit(self) -> int:
        """Largest clipboard content accepted from the network, in bytes."""
        local_limit = self.config.data.get("max_clipboard_size_local_limit_bytes")
        server_limit = self.config.data.get("maxsize")
        if local_limit is not None and local_limit > 0:
            return int(local_limit)
        if server_limit is not None and server_limit > 0:
            return int(server_limit)
        return MAX_SIZE

    def is_inbound_base64_size_within_limit(self, base64_string: str) -> bool:
        return ClipboardManager.calculate_base64_decoded_length(base64_string) <= self.incoming_size_limit()

    def is_inbound_files_size_within_limit(self, base64_files: dict) -> bool:
        try:
            total_size = 0
            for encoded_content in base64_files.values():
                total_size += ClipboardManager.calculate_base64_decoded_length(encoded_content)
                if total_size > self.incoming_size_limit():
                    return False
            return True
        except Exception:
            return False

    @staticmethod
    def execute_command(*args, input_data):
        """
        Execute a command with input data.

        Parameters:
        - *args: Positional arguments for the command.
        - input_data: Input data to be passed to the command.
        """
        if PLATFORM.startswith(LINUX):
            try:
                subprocess.run(
                    args,
                    input=input_data,
                    check=True,
                )
            except Exception as e:
                logging.error(f"Failed to execute command: {e}")
                raise

    def paste(self, payload: any, payload_type: str = "text") -> bool:
        """Apply received content, returning whether it was accepted locally."""
        if not self.config.data.get("receive_clipboard", True):
            return False
        try:
            if payload_type != "text":
                self._remote_text = None
            self.reset_files_download()

            if payload_type == "text":
                self._remote_text = payload
                if PLATFORM == MACOS:
                    clipboard_monitor.write_to_pasteboard(payload, pasteboard.String)
                elif PLATFORM == WINDOWS:
                    pyperclip.copy(payload)
                elif PLATFORM.startswith(LINUX):
                    if XMODE and self.is_x_clipboard_owner:
                        ClipboardManager.execute_command(
                            "xclip",
                            "-selection",
                            "clipboard",
                            input_data=payload.encode("utf-8"),
                        )
                    else:
                        ClipboardManager.execute_command(
                            "wl-copy",
                            input_data=payload.encode("utf-8"),
                        )

            elif payload_type == "image":
                if PLATFORM == WINDOWS:
                    # Save the image to a binary buffer in BMP format
                    with io.BytesIO() as output:
                        payload.convert("RGB").save(output, format="BMP")
                        bmp_data = output.getvalue()[14:]  # Skip BMP header (14 bytes)

                    win32clipboard.OpenClipboard()
                    win32clipboard.EmptyClipboard()
                    clipboard_monitor.enable_block_image_once()  # Block image copy to prevent deadlock
                    win32clipboard.SetClipboardData(win32clipboard.CF_DIB, bmp_data)
                    win32clipboard.CloseClipboard()
                elif PLATFORM == MACOS:
                    # Save the image to a binary buffer in TIFF format
                    with io.BytesIO() as output:
                        payload.convert("RGB").save(output, format="TIFF")
                        tiff_data = output.getvalue()

                    clipboard_monitor.write_to_pasteboard(tiff_data, pasteboard.TIFF)
                elif PLATFORM.startswith(LINUX):
                    # Save the image to a binary buffer in PNG format
                    with io.BytesIO() as output:
                        payload.convert("RGB").save(output, format="PNG")
                        png_data = output.getvalue()

                    clipboard_monitor.enable_block_image_once()  # Block image copy to prevent deadlock
                    if XMODE and self.is_x_clipboard_owner:
                        ClipboardManager.execute_command(
                            "xclip",
                            "-selection",
                            "clipboard",
                            "-t",
                            "image/png",
                            input_data=png_data,
                        )
                    else:
                        ClipboardManager.execute_command(
                            "wl-copy",
                            "--type",
                            "image/png",
                            input_data=png_data,
                        )

            elif payload_type == "files":
                if (
                    payload is not None
                    and isinstance(payload, dict)
                    and len(payload) > 0
                ):
                    if self.sys_tray is not None:
                        self.is_files_download_enabled = True
                        self.sys_tray.enable_files_download(files=payload)
                        return True
                return False
            else:
                return False

            return True

        except Exception as e:
            logging.error(f"Failed to copy data to clipboard: {e}")
            raise

    def stop(self):
        if self._update_worker is not None:
            self._update_worker.stop()
            self._update_worker = None
        self.reset_files_download()
        clipboard_monitor.stop()

    @staticmethod
    def calculate_cumulative_file_size(files: tuple | list | dict) -> int:
        """
        Calculate the cumulative size of a list of files.

        Args:
            files (tuple or list): A tuple of file paths.
            files (dict): A dictionary of files with file names as keys and file object as values.

        Returns:
            int: The cumulative size of the files in bytes.

        Raises:
            IOError: If a file cannot be read or processed.
        """
        cumulative_size = 0
        if isinstance(files, tuple | list):
            for file_path in files:
                try:
                    if os.path.isfile(file_path):
                        cumulative_size += os.path.getsize(file_path)
                except Exception as e:
                    raise IOError(
                        f"Failed to calculate size for file '{file_path}' {e}."
                    ) from e

        if isinstance(files, dict):
            for file_name, file_object in files.items():
                try:
                    cumulative_size += file_object.getbuffer().nbytes
                except Exception as e:
                    raise IOError(
                        f"Failed to calculate size for file '{file_name}' {e}."
                    ) from e

        return cumulative_size

    @staticmethod
    def convert_files_to_base64(file_paths: tuple | list) -> str:
        """
        Converts a list of files to base64-encoded strings and returns them as a JSON string.

        Args:
            file_paths (tuple or list): A tuple of file paths to be converted.

        Returns:
            str: A JSON string where file names are keys and base64-encoded content is values.

        Raises:
            IOError: If a file cannot be read or processed.
        """
        return encode_files(file_paths)

    @staticmethod
    def calculate_base64_decoded_length(base64_str: str) -> int:
        if not isinstance(base64_str, str):
            return 0
        padding = len(base64_str) - len(base64_str.rstrip("="))
        return max(0, (len(base64_str) * 3) // 4 - padding)

    @staticmethod
    def sanitize_received_filename(file_name: str, used_names: set, suffixes: dict | None = None) -> str:
        """
        Reduce a received name to a safe, unique bare file name.

        suffixes remembers the next free number per name across one batch, so
        many colliding names cost linear rather than quadratic time.
        """
        # posixpath, not os.path: on Windows a "c:" prefix would be taken as a
        # drive and silently dropped instead of refused below.
        safe_name = posixpath.basename(str(file_name).replace("\\", "/")).strip()
        check_portable_filename(safe_name)

        candidate = safe_name
        if candidate in used_names:
            if suffixes is None:
                suffixes = {}
            root, ext = os.path.splitext(safe_name)
            counter = suffixes.get(safe_name, 1)
            candidate = f"{root}_{counter}{ext}"
            while candidate in used_names:
                counter += 1
                candidate = f"{root}_{counter}{ext}"
            suffixes[safe_name] = counter + 1
        used_names.add(candidate)
        return candidate

    @staticmethod
    def convert_base64_to_files(base64_json: dict) -> dict:
        """
        Converts a JSON string with base64-encoded file content to a dictionary of file-like objects.

        Args:
            base64_json (str): A JSON string where file names are keys and base64-encoded content is values.

        Returns:
            dict: A dictionary where keys are file names, and values are BytesIO objects containing the decoded file data.
        """
        file_objects = {}
        try:
            base64_data = json.loads(base64_json)
            used_names, suffixes = set(), {}
            for file_name, encoded_content in base64_data.items():
                safe_name = ClipboardManager.sanitize_received_filename(
                    file_name, used_names, suffixes
                )
                decoded_content = base64.b64decode(encoded_content)
                file_objects[safe_name] = io.BytesIO(decoded_content)
        except Exception as e:
            raise IOError(f"Error processing base64 JSON. {e}") from e

        return file_objects

    @staticmethod
    def get_image_size(img: Image.Image | bytes) -> int:
        """
        Calculate the size of an image in bytes.

        Args:
            img (Image.Image | bytes): The image to calculate the size for.

        Returns:
            int: The size of the image in bytes.

        Raises:
            IOError: If the image cannot be processed or saved.
        """
        try:
            if isinstance(img, bytes):
                size_in_bytes = len(img)
            if isinstance(img, Image.Image):
                with io.BytesIO() as buffer:
                    img.save(buffer, format=img.format or "PNG")
                    size_in_bytes = buffer.tell()

            return size_in_bytes
        except Exception as e:
            raise IOError(f"Failed to calculate the image size. {e}") from e

    @staticmethod
    def convert_image_to_base64(img: Image.Image | bytes) -> str:
        """
        Converts an image to a base64-encoded string.

        Args:
            img (Image.Image | bytes): The image to be converted.

        Returns:
            str: The base64-encoded string representation of the image.

        Raises:
            IOError: If the image cannot be processed or saved.
        """
        try:
            if isinstance(img, bytes):
                base64_string = base64.b64encode(img).decode("utf-8")
            if isinstance(img, Image.Image):
                with io.BytesIO() as buffered:
                    img.save(buffered, format=img.format or "PNG")
                    base64_string = base64.b64encode(buffered.getvalue()).decode(
                        "utf-8"
                    )

            return base64_string
        except Exception as e:
            raise IOError(f"Failed to convert the image to base64. {e}") from e

    @staticmethod
    def convert_base64_to_image(base64_img: str) -> Image.Image:
        """
        Converts a base64-encoded string to a PIL Image object.

        Args:
            base64_img (str): The base64-encoded string to be converted.

        Returns:
            Image.Image: A PIL Image object representing the decoded image.

        Raises:
            ValueError: If the base64 string is invalid.
            IOError: If the image cannot be processed.
        """
        try:
            # Decode the base64 string
            image_data = base64.b64decode(base64_img)
        except base64.binascii.Error as e:
            raise ValueError("Invalid base64 string.") from e

        try:
            # Load the image from the decoded bytes
            with io.BytesIO(image_data) as image_stream:
                return open_image(image_stream)
        except IOError as e:
            raise IOError(f"Failed to process the image. {e}") from e
