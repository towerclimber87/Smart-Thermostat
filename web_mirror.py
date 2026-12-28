"""HTTP backend side of the native thermostat mirror (stdlib only)."""
from __future__ import annotations

import json
import os
import socket
import struct
from pathlib import Path

MAX_FRAME = 8 * 1024 * 1024


def native_request(message, *, timeout=2.0):
    explicit = os.environ.get("SMART_THERMOSTAT_MIRROR_SOCKET")
    paths = [Path(explicit)] if explicit else [
        Path("/run/smart-thermostat-native/web-mirror.sock"),
        Path("/dev/shm/smart-thermostat-native/web-mirror.sock"),
    ]
    request = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8") + b"\n"
    if len(request) > (32 * 1024 if message.get("op") == "text" else 4096):
        raise ValueError("Mirror request is too large")
    for path in paths:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
                conn.settimeout(timeout)
                conn.connect(str(path))
                # On Linux the backend and native systemd units share APP_USER.
                # Reject an impersonated socket rather than exposing its contents.
                if hasattr(socket, "SO_PEERCRED"):
                    _, uid, _ = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12))
                    if uid != os.getuid():
                        raise PermissionError("Mirror socket is owned by a different user")
                conn.sendall(request)
                with conn.makefile("rb") as response:
                    raw = response.readline(4097)
                    if len(raw) > 4096 or not raw.endswith(b"\n"):
                        raise ValueError("Invalid native mirror response")
                    meta = json.loads(raw)
                    if not isinstance(meta, dict):
                        raise ValueError("Invalid native mirror response")
                    length = meta.pop("length", 0)
                    if type(length) is not int or not 0 <= length <= MAX_FRAME:
                        raise ValueError("Invalid mirror frame size")
                    body = response.read(length)
                    if len(body) != length:
                        raise ValueError("Incomplete mirror frame")
                    return meta, body
        except (FileNotFoundError, ConnectionRefusedError):
            continue
        except (OSError, ValueError, TypeError):
            break
    raise RuntimeError("Live touchscreen unavailable. Check smart-thermostat-native.service.")


def render(portal_data, template_path):
    # Raw JSON in a script data element: prevent embedded HTML/script injection
    # from the configurable thermostat name, hostname, or other system fields.
    boot = json.dumps(portal_data, ensure_ascii=True).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return template_path.read_text(encoding="utf-8").replace("__PANEL_BOOTSTRAP__", boot, 1)
