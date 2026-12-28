"""Unprivileged backend coordinator for an on-demand, isolated Samba service."""
from __future__ import annotations
import json
import os
import re
import subprocess
import threading
import time
import unicodedata
import uuid
from pathlib import Path
from photo_sync import lan_ip

SERVICE = "smart-thermostat-photo-share.service"
STATUS_DIR = Path("/run/smart-thermostat-photo-share")
USERNAME = "iha-photos"


def share_alias(name):
    normalized = unicodedata.normalize("NFKD", str(name)).encode("ascii","ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+","-",normalized).strip("-")[:48].rstrip("-") or "thermostat"
    return slug + "-photos.local"


def atomic_runtime(path, value, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.parent / (".tmp-" + uuid.uuid4().hex)
    try:
        fd = os.open(temp, os.O_WRONLY|os.O_CREAT|os.O_EXCL, mode)
        with os.fdopen(fd,"w") as f:
            json.dump(value,f)
        os.replace(temp,path)
    finally:
        temp.unlink(missing_ok=True)


def read_runtime(path):
    try:
        with Path(path).open(encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


class ShareController:
    def __init__(self, runtime_dir, status_dir=STATUS_DIR, systemctl=None, service_state=None):
        self.control = Path(runtime_dir)/"photo-share-control.json"
        self.status_dir = Path(status_dir)
        self.systemctl = systemctl or self._systemctl
        self.service_state = service_state or (self._service_state if systemctl is None else lambda: "active")
        self.retry_at = 0.0
        self.check_at = 0.0
        self.started_at = 0.0
        self._lock = threading.RLock()
        self.request = None
        self.fingerprint = None
        self.started = False
        self.message = ""

    @staticmethod
    def _systemctl(action):
        command = ["/usr/bin/systemctl", action, SERVICE]
        if action == "start":
            # Startup may involve systemd dependencies. Do not hold the
            # coordinator status lock while the full transaction completes.
            command.insert(1, "--no-block")
        if os.geteuid() != 0:
            command.insert(0,"/usr/bin/sudo")
            command.insert(1,"-n")
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, timeout=15, check=True, text=True)

    @staticmethod
    def _service_state():
        try:
            result = subprocess.run(["/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", SERVICE],
                                    capture_output=True, text=True, timeout=3, check=True)
            return result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return "unknown"

    @staticmethod
    def _start_failure(exc):
        if isinstance(exc, subprocess.TimeoutExpired):
            return "Network sharing startup timed out; retrying."
        # Classify known errors without displaying stderr (which may contain
        # local paths or unrelated system information).
        detail = str(getattr(exc, "stderr", "") or "").lower()
        if "not found" in detail or "not loaded" in detail or "masked" in detail:
            return "Photo share service missing or masked. Run Fetch Update/native installer."
        if "password" in detail or "not allowed" in detail or "not in the sudoers" in detail:
            return "Photo share start permission denied. Run Fetch Update/native installer."
        return "Network share could not start; retrying. Check photo-share service journal."

    def reconcile(self, enabled, name="", ip="", pin=""):
        with self._lock:
            if not enabled or not lan_ip(ip) or not isinstance(pin,str) or not re.fullmatch(r"[0-9]{4}",pin):
                reason = "Network sharing is disabled" if not enabled else "Waiting for a private LAN IPv4 address or valid Settings PIN"
                had_request = self.request is not None or self.started or self.control.exists()
                self.control.unlink(missing_ok=True)
                self.request = self.fingerprint = None
                if had_request:
                    try:
                        self.systemctl("stop")
                    except (OSError, subprocess.SubprocessError):
                        self.message = "Unable to confirm share stopped"
                        return
                self.started = False
                self.retry_at = self.check_at = 0.0
                self.message = reason
                return
            alias = share_alias(name)
            fingerprint = (alias,ip,pin)
            if fingerprint != self.fingerprint:
                self.request = {"id":uuid.uuid4().hex,"alias":alias,"ip":ip,"pin":pin}
                atomic_runtime(self.control,self.request)
                self.fingerprint = fingerprint
                self.retry_at = 0.0
            now = time.monotonic()
            # A successful systemctl start only queues/starts the supervisor;
            # it may later fail (e.g. a mount or dependency failure). Recover
            # from stopped/failed units, but don't interrupt a live supervisor.
            if self.started and now >= self.check_at:
                self.check_at = now + 30
                if self.service_state() in ("inactive", "failed"):
                    self.started = False
                    self.message = "Photo share service stopped; restarting."
            if not self.started and now >= self.retry_at:
                self.retry_at = now + 30
                try:
                    self.started_at = time.time()
                    self.systemctl("start")
                    self.started = True
                    self.check_at = now + 30
                    self.message = ""
                except (OSError, subprocess.SubprocessError) as exc:
                    self.message = self._start_failure(exc)
            # Root service watches this control record; no data is rewritten
            # when PIN, configured name and LAN address are unchanged.

    def status(self, enabled, name=""):
        with self._lock:
            info = read_runtime(self.status_dir/"service.json")
            worker = read_runtime(self.status_dir/"import"/"status.json")
            art_worker = read_runtime(self.status_dir/"import"/"artwork.json")
            req = self.request or {}
            alias = req.get("alias") or share_alias(name)
            ip = req.get("ip","")
            fresh = (isinstance(info.get("updatedAt"), (int,float)) and
                     self.started_at <= info["updatedAt"] and abs(time.time()-info["updatedAt"])<60)
            active = bool(enabled and self.started and info.get("id")==req.get("id") and fresh and
                          info.get("state") in ("ready","ip-only"))
            message = (info.get("message","") if enabled and fresh and (info.get("id")==req.get("id") or (self.started and info.get("id")=="" and info.get("state")=="error")) else "") or self.message
            if enabled and not active and info.get("state") in ("ready","ip-only") and info.get("id")==req.get("id"):
                message = self.message or "Network share heartbeat unavailable; retrying"
            if not message or (enabled and message=="Network sharing is disabled"):
                message = "Starting network share" if enabled else "Network sharing is disabled"
            host = alias if not (active and info.get("state")=="ip-only") else ip
            return {"enabled":bool(enabled),"active":active,"message":message,"username":USERNAME,
                    "windows":"\\\\"+host+"\\Photos","smbUrl":"smb://"+host+"/Photos",
                    "ipWindows":"\\\\"+ip+"\\Photos" if ip else "",
                    "ipSmbUrl":"smb://"+ip+"/Photos" if ip else "",
                    "artworkWindows":"\\\\"+host+"\\Artwork", "artworkSmbUrl":"smb://"+host+"/Artwork",
                    "artworkIpWindows":"\\\\"+ip+"\\Artwork" if ip else "", "artworkIpSmbUrl":"smb://"+ip+"/Artwork" if ip else "",
                    "lastImport":" · ".join(filter(None,(worker.get("message",""),art_worker.get("message","")))) if active else ""}
