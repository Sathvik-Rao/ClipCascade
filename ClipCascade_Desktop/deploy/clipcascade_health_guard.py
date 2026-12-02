#!/usr/bin/env python3
"""Prove and monitor Glass <-> Samsung ClipCascade application-level P2P health.

A signaling WebSocket alone is not success: require a recent successful
bidirectional message challenge on an open RTC data channel. No clipboard
content, application credentials or authentication cookies are collected.
"""
from __future__ import annotations

import json
import logging
import re
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, build_opener, urlopen

STATUS_FILE = Path.home() / ".local/state/clipcascade-health-guard/status.json"
EVENT_LOG = STATUS_FILE.with_name("events.jsonl")
TARGET = "10.66.66.3:5555"
SERVICE = "clipcascade-server.service"
PROOF_MAX_AGE_SECONDS = 75.0
SNAPSHOT_MAX_AGE_SECONDS = 45.0
RESTART_COOLDOWN_SECONDS = 15 * 60


def record_event(event: str, **details: object) -> None:
    """Retain health metadata only; never clipboard payloads or credentials."""
    EVENT_LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = RotatingFileHandler(
        EVENT_LOG, maxBytes=2 * 1024 * 1024, backupCount=10, encoding="utf-8",
    )
    try:
        entry = {
            "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "event": event, **details,
        }
        handler.emit(logging.LogRecord(
            "clipcascade-health", logging.INFO, __file__, 0,
            json.dumps(entry, separators=(",", ":"), sort_keys=True), (), None,
        ))
    finally:
        handler.close()
    EVENT_LOG.chmod(0o600)


@dataclass(frozen=True)
class Telemetry:
    timestamp: float
    signaling_connected: bool
    remote_peer_count: int
    open_data_channels: int
    verified_data_channels: int
    seconds_since_last_datachannel_proof: float | None


def evaluate(metrics: Telemetry, *, android_running: bool | None, shizuku_running: bool | None,
             foreground_running: bool | None, recovery_running: bool | None,
             clipboard_listener_running: bool | None, release_build: bool | None,
             now: float) -> list[str]:
    failures: list[str] = []
    if now - metrics.timestamp > SNAPSHOT_MAX_AGE_SECONDS or metrics.timestamp > now + 10:
        failures.append("Glass telemetry stale: clipboard service may be hung")
    if not metrics.signaling_connected:
        failures.append("Glass is disconnected from ClipCascade signaling")
    if android_running is False:
        failures.append("Samsung ClipCascade process stopped")
    if shizuku_running is False:
        failures.append("Samsung Shizuku clipboard service stopped")
    if foreground_running is False:
        failures.append("Samsung ClipCascade foreground service stopped")
    if recovery_running is False:
        failures.append("Samsung native ClipCascade recovery supervisor absent")
    if clipboard_listener_running is False:
        failures.append("Samsung Shizuku clipboard listener process absent")
    if release_build is False:
        failures.append("Samsung has debug ClipCascade APK: deployment regression")
    if android_running and foreground_running:
        if metrics.remote_peer_count == 0:
            failures.append("Samsung missing from Glass signaling room")
        if metrics.open_data_channels == 0:
            failures.append("No open WebRTC data channel to Samsung")
        if metrics.verified_data_channels == 0:
            failures.append("No recently verified bidirectional WebRTC payload delivery")
        proof_age = metrics.seconds_since_last_datachannel_proof
        if proof_age is None or proof_age > PROOF_MAX_AGE_SECONDS:
            failures.append("No recent WebRTC application-level challenge/response")
    return failures


def invoke(argv: list[str], *, timeout: int = 12) -> str:
    result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        raise RuntimeError(f"{argv[0]} failed (exit {result.returncode})")
    return result.stdout


def parse_telemetry(raw: str) -> Telemetry:
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("Glass telemetry is not an object")
    proof_age = data.get("seconds_since_last_datachannel_proof")
    if proof_age is not None and not isinstance(proof_age, (int, float)):
        raise ValueError("Invalid probe age")
    for key in ("timestamp", "remote_peer_count", "open_data_channels", "verified_data_channels"):
        if not isinstance(data.get(key), (int, float)):
            raise ValueError(f"Invalid telemetry field {key}")
    if not isinstance(data.get("signaling_connected"), bool):
        raise ValueError("Invalid signaling status")
    return Telemetry(
        timestamp=float(data["timestamp"]),
        signaling_connected=data["signaling_connected"],
        remote_peer_count=int(data["remote_peer_count"]),
        open_data_channels=int(data["open_data_channels"]),
        verified_data_channels=int(data["verified_data_channels"]),
        seconds_since_last_datachannel_proof=float(proof_age) if proof_age is not None else None,
    )


class InspectRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, new_url):
        return None


def verify_auth_redirect() -> bool:
    """An expired phone session must reach the same HTTPS login endpoint."""
    endpoint = "https://clipcascade.presley.nz:8443/clipcascade"
    try:
        with build_opener(InspectRedirect()).open(endpoint + "/validate-session", timeout=7):
            return False  # This request deliberately carries no authentication.
    except HTTPError as response:
        return response.code == 302 and response.headers.get("Location") == endpoint + "/login"


def audit(observations: dict[str, object] | None = None) -> tuple[list[str], Telemetry | None]:
    failures: list[str] = []
    snapshot: Telemetry | None = None
    try:
        snapshot = parse_telemetry(Path("/run/user/1000/clipcascade-health.json").read_text())
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError, subprocess.TimeoutExpired):
        failures.append("Cannot retrieve ClipCascade Glass health telemetry")
    signaling_service = tls_endpoint = None
    try:
        signaling_service = invoke(["systemctl", "--user", "is-active", SERVICE]).strip() == "active"
        if not signaling_service:
            failures.append("Local ClipCascade signaling service inactive")
    except (OSError, RuntimeError, subprocess.TimeoutExpired):
        failures.append("Local ClipCascade signaling service unavailable")
    try:
        with urlopen("https://clipcascade.presley.nz:8443/clipcascade/login", timeout=7) as response:
            tls_endpoint = response.status == 200
            if not tls_endpoint:
                failures.append(f"ClipCascade TLS login returned HTTP {response.status}")
    except OSError:
        tls_endpoint = False
        failures.append("ClipCascade TLS endpoint unavailable")

    try:
        if not verify_auth_redirect():
            failures.append("ClipCascade expired-session redirect does not preserve HTTPS endpoint")
    except OSError:
        failures.append("Cannot verify ClipCascade expired-session redirect")

    android_running = shizuku_running = foreground_running = recovery_running = release_build = clipboard_listener_running = None
    adb_prefixes = (["adb", "-s", TARGET],)
    adb_source = None
    for adb_prefix in adb_prefixes:
        try:
            process_output = invoke([*adb_prefix, "shell", "ps", "-A"], timeout=14)
            process_names = {row.split()[-1] for row in process_output.splitlines()[1:] if row.split()}
            services = invoke([*adb_prefix, "shell", "dumpsys", "activity", "services", "com.clipcascade"], timeout=18)
            package = invoke([*adb_prefix, "shell", "dumpsys", "package", "com.clipcascade"], timeout=16)
            android_running = "com.clipcascade" in process_names
            shizuku_running = "shizuku_server" in process_names
            clipboard_listener_running = "com.clipcascade:clipboard" in process_names
            foreground_record = next(
                (record for record in services.split("  * ServiceRecord{")
                 if " com.clipcascade/app.notifee.core.ForegroundService " in record.split("\n", 1)[0]),
                "",
            )
            foreground_id = re.search(
                r"(?m)^\s*isForeground=true foregroundId=(-?\d+)\b", foreground_record
            )
            foreground_running = foreground_id is not None
            recovery_running = "com.clipcascade/.RecoveryService" in services
            release_build = "versionName=" in package and not bool(re.search(r"\bDEBUGGABLE\b", package))
            adb_source = "glass"
            break
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            continue
    else:
        failures.append("Samsung ADB health inspection unavailable on Glass")

    if observations is not None:
        observations.update({
            "adb_source": adb_source, "android_running": android_running,
            "shizuku_running": shizuku_running,
            "foreground_running": foreground_running,
            "recovery_running": recovery_running,
            "clipboard_listener_running": clipboard_listener_running,
            "release_build": release_build,
            "local_signaling_service": signaling_service, "tls_endpoint": tls_endpoint,
        })
    if snapshot is not None:
        failures.extend(evaluate(snapshot, android_running=android_running,
                                 shizuku_running=shizuku_running,
                                 foreground_running=foreground_running,
                                 recovery_running=recovery_running,
                                 clipboard_listener_running=clipboard_listener_running,
                                 release_build=release_build,
                                 now=time.time()))
    return failures, snapshot


CLIPBOARD_LISTENER_FAILURE = "Samsung Shizuku clipboard listener process absent"


def recover_missing_android_listener(
    failures: list[str], consecutive: int, state: dict[str, object],
) -> bool:
    """One bounded recovery per phone boot, without clearing app data or unlocking.

    After Samsung boots, ClipCascade's foreground service can stay alive even
    when Shizuku starts later and its background clipboard listener never binds.
    Launching the existing app recreates the listener. Only do this when the
    rest of transport is healthy and the foreground UI can be restored safely.
    """
    if failures != [CLIPBOARD_LISTENER_FAILURE] or consecutive < 3:
        return False
    adb = ["adb", "-s", TARGET, "shell"]
    try:
        boot_id = invoke([*adb, "cat", "/proc/sys/kernel/random/boot_id"]).strip()
        if not re.fullmatch(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", boot_id):
            return False
        if state.get("phone_listener_recovery_boot") == boot_id:
            return False
        # Never wake an unattended/locked phone just for clipboard recovery.
        power = invoke([*adb, "dumpsys", "power"], timeout=15)
        if "mWakefulness=Awake" not in power:
            return False
        activity = invoke([*adb, "dumpsys", "activity", "activities"], timeout=15)
        match = re.search(r"topResumedActivity=.*?\bu0\s+([\w.$]+/[\w.$]+)", activity)
        if match is None:
            return False
        previous_activity = match.group(1)
        previous_package = previous_activity.split("/", maxsplit=1)[0]
        # Never interrupt media playback, calls, or another unknown foreground app.
        if previous_package not in {"com.openai.chatgpt", "com.sec.android.app.launcher", "com.clipcascade"}:
            return False

        # Record the attempt before the first mutation to prevent restart loops.
        state["phone_listener_recovery_boot"] = boot_id
        state["last_phone_listener_recovery_at"] = time.time()
        record_event("android_listener_recovery_started", boot_id=boot_id, foreground_app=previous_package)
        print("ClipCascade: recovering missing Samsung clipboard listener (one attempt per boot)")
        try:
            invoke([*adb, "am", "force-stop", "com.clipcascade"], timeout=15)
            invoke([*adb, "am", "start", "-n", "com.clipcascade/.MainActivity"], timeout=15)
            time.sleep(6)
        finally:
            if previous_package != "com.clipcascade":
                # Return the user to the same app/task that was visible.
                invoke([*adb, "am", "start", "-n", previous_activity], timeout=15)
        time.sleep(3)
        record_event("android_listener_recovery_finished", boot_id=boot_id)
        return True
    except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
        record_event("android_listener_recovery_failed", error=type(error).__name__)
        print(f"ClipCascade: Android recovery failed: {type(error).__name__}", file=sys.stderr)
        return False


def run_guard() -> int:
    started = time.monotonic()
    observations: dict[str, object] = {}
    failures, snapshot = audit(observations)
    try:
        state = json.loads(STATUS_FILE.read_text())
    except (OSError, ValueError):
        state = {}
    consecutive = int(state.get("consecutive_failures", 0)) + 1 if failures else 0
    if recover_missing_android_listener(failures, consecutive, state):
        observations.clear()
        failures, snapshot = audit(observations)
        consecutive = int(state.get("consecutive_failures", 0)) + 1 if failures else 0
    last_restart = float(state.get("last_glass_restart", 0))
    if consecutive >= 3 and time.time() - last_restart > RESTART_COOLDOWN_SECONDS:
        # Only restart Glass when its own transport has failed. Never clear
        # Samsung app data, force-unlock the device or rotate credentials.
        glass_fault = snapshot is None or (snapshot.remote_peer_count > 0 and (
            snapshot.open_data_channels == 0 or snapshot.verified_data_channels == 0))
        if glass_fault:
            try:
                invoke(["systemctl", "--user", "restart", "clipcascade-headless.service"], timeout=35)
                print("ClipCascade: restarted unhealthy Glass headless service")
                record_event("glass_restarted", reason="unhealthy_transport", failures=failures)
                last_restart = time.time()
            except (OSError, RuntimeError, subprocess.TimeoutExpired) as error:
                record_event("glass_restart_failed", error=type(error).__name__)
                failures.append("Unable to restart Glass headless clipboard service")

    if state.get("failures") != failures:
        record_event("transition", previous_failures=state.get("failures", []), failures=failures)
    record_event("check", healthy=not failures, failures=failures,
                 consecutive_failures=consecutive, android=observations,
                 glass=vars(snapshot) if snapshot else None,
                 duration_ms=round((time.monotonic() - started) * 1000))

    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    STATUS_FILE.write_text(json.dumps({
        "updated_at": time.time(), "healthy": not failures, "failures": failures,
        "consecutive_failures": consecutive,
        "last_glass_restart": last_restart,
        "phone_listener_recovery_boot": state.get("phone_listener_recovery_boot"),
        "last_phone_listener_recovery_at": state.get("last_phone_listener_recovery_at", 0),
    }, indent=2) + "\n")
    STATUS_FILE.chmod(0o600)
    if failures:
        for failure in failures:
            print("CLIPCASCADE_HEALTH_FAIL:", failure, file=sys.stderr)
        return 1
    print("ClipCascade: verified Android foreground, Shizuku, TLS, and bidirectional WebRTC payload")
    return 0


if __name__ == "__main__":
    if sys.argv[1:] == ["--check-only"]:
        errors, _ = audit()
        for error in errors:
            print("CLIPCASCADE_HEALTH_FAIL:", error, file=sys.stderr)
        if not errors:
            print("ClipCascade foreground service and transport verified")
        raise SystemExit(bool(errors))
    raise SystemExit(run_guard())
