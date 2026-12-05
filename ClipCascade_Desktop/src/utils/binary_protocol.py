"""Clipboard content adapters between the legacy JSON wire form and raw bytes."""
import base64
import json


def original_content(payload, kind):
    """Normalize legacy input once at ingress; modern adapters already return bytes."""
    if kind == "text":
        return payload
    if kind == "image":
        return payload if isinstance(payload, bytes) else base64.b64decode("".join(payload.split()), validate=True)
    if kind == "files":
        if isinstance(payload, dict):
            return payload
        return {name: base64.b64decode("".join(value.split()), validate=True)
                for name, value in json.loads(payload).items()}
    raise ValueError("Unsupported content type")


def legacy_content(payload, kind):
    if kind == "text" or isinstance(payload, str):
        return payload
    if kind == "image":
        return base64.b64encode(payload).decode("ascii")
    return json.dumps({name: base64.b64encode(value).decode("ascii") for name, value in payload.items()})


def content_parts(payload, kind):
    payload = original_content(payload, kind)
    if kind == "text":
        return {"type": kind, "files": None}, [payload.encode("utf-8")]
    if kind == "image":
        return {"type": kind, "files": None}, [payload]
    return {"type": kind, "files": [[name, len(value)] for name, value in payload.items()]}, list(payload.values())
