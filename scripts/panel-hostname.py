#!/usr/bin/python3
"""Apply the configured thermostat name as the OS hostname, without touching IDs.

Installed as a root-owned, isolated systemd helper. Read only the persisted
thermostat record. Never invoke a shell, restart network services, or change
machine-id, MAC addresses, SSH keys or thermostat/HA configuration.
"""
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import sys
import tempfile
import unicodedata


def hostname_for_name(name):
    if not isinstance(name, str):
        return ""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", ascii_name).strip("-")[:63].rstrip("-")
    # Do not assign an identical factory hostname to all unconfigured clones.
    if slug in {"", "localhost", "localhost-localdomain", "iha-thermostat"}:
        return ""
    return slug


def configured_hostname(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return ""
            raw = handle.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            return ""
        value = json.loads(raw)
        return hostname_for_name(value["thermostat"]["name"])
    except (OSError, ValueError, KeyError, TypeError):
        return ""


def updated_hosts(original, previous, desired):
    """Replace only the device's Debian loopback canonical hostname.

    Keep localhost, manual IP bindings, comments and all unrelated aliases.
    Never rewrite a LAN address row. A missing 127.0.1.1 mapping is added.
    """
    lines = original.splitlines(keepends=True)
    previous = previous.casefold()
    for index, line in enumerate(lines):
        content, sep, comment = line.partition("#")
        cols = content.split()
        if len(cols) < 2 or cols[0] != "127.0.1.1" or cols[1].casefold() not in {previous, desired}:
            continue
        if cols[1] == desired:
            return original
        lines[index] = re.sub(r"^([ \t]*127\.0\.1\.1[ \t]+)\S+", lambda match: match.group(1) + desired, line, count=1)
        return "".join(lines)
    return original + ("" if not original or original.endswith("\n") else "\n") + f"127.0.1.1\t{desired}\n"


def atomic_replace(path, text):
    # Refuse unexpected symlinks/nonregular files rather than following them.
    attrs = path.lstat()
    if not stat.S_ISREG(attrs.st_mode):
        raise OSError("Expected a regular hosts file")
    fd, temp = tempfile.mkstemp(prefix=".iha-hosts-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            os.fchmod(handle.fileno(), stat.S_IMODE(attrs.st_mode))
            os.fchown(handle.fileno(), attrs.st_uid, attrs.st_gid)
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def reconcile(state, hosts=Path("/etc/hosts"), static=Path("/etc/hostname"),
              *, gethostname=socket.gethostname, run=subprocess.run, write=atomic_replace):
    desired = configured_hostname(state)
    if not desired:
        return False
    previous = gethostname()
    try:
        old_static = static.read_text(encoding="utf-8").strip()
    except OSError:
        old_static = previous
    if previous == desired and old_static == desired:
        return False
    original = hosts.read_text(encoding="utf-8")
    # If the transient name differed, the old static hostname is normally
    # the canonical /etc/hosts entry. Prefer it; preserve other entries.
    replaced = updated_hosts(original, old_static or previous, desired)
    if replaced != original:
        write(hosts, replaced)
    try:
        run(["/usr/bin/hostnamectl", "set-hostname", desired, "--static", "--transient"],
            check=True, capture_output=True, timeout=15)
    except (OSError, subprocess.SubprocessError):
        if replaced != original and hosts.read_text(encoding="utf-8") == replaced:
            write(hosts, original)
        raise
    print("Thermostat hostname reconciled.", flush=True)
    return True


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(2)
    try:
        reconcile(Path(sys.argv[1]))
    except (OSError, subprocess.SubprocessError, UnicodeError):
        print("Thermostat hostname could not be reconciled; will retry.", file=sys.stderr)
        sys.exit(1)
