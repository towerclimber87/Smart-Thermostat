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
    def __init__(self, runtime_dir, status_dir=STATUS_DIR, systemctl=None):
        self.control = Path(runtime_dir)/"photo-share-control.json"
        self.status_dir = Path(status_dir)
        self.systemctl = systemctl or self._systemctl
        self._lock = threading.RLock()
        self.request = None
        self.fingerprint = None
        self.started = False
        self.message = ""

    @staticmethod
    def _systemctl(action):
        command = ["/usr/bin/systemctl", action, SERVICE]
        if os.geteuid() != 0:
            command.insert(0,"/usr/bin/sudo")
            command.insert(1,"-n")
        subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15, check=True)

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
                self.message = reason
                return
            alias = share_alias(name)
            fingerprint = (alias,ip,pin)
            if fingerprint != self.fingerprint:
                self.request = {"id":uuid.uuid4().hex,"alias":alias,"ip":ip,"pin":pin}
                atomic_runtime(self.control,self.request)
                self.fingerprint = fingerprint
            if not self.started:
                try:
                    self.systemctl("start")
                    self.started = True
                    self.message = ""
                except (OSError, subprocess.SubprocessError):
                    self.message = "Unable to start network share. Run the native installer and check Samba."
            # Root service watches this control record; no data is rewritten
            # when PIN, configured name and LAN address are unchanged.

    def status(self, enabled, name=""):
        with self._lock:
            info = read_runtime(self.status_dir/"service.json")
            worker = read_runtime(self.status_dir/"import"/"status.json")
            req = self.request or {}
            alias = req.get("alias") or share_alias(name)
            ip = req.get("ip","")
            fresh = isinstance(info.get("updatedAt"),(int,float)) and abs(time.time()-info["updatedAt"])<60
            active = bool(enabled and self.started and info.get("id")==req.get("id") and fresh and
                          info.get("state") in ("ready","ip-only"))
            message = (info.get("message","") if enabled and (info.get("id")==req.get("id") or (self.started and info.get("id")=="" and info.get("state")=="error")) else "") or self.message
            if enabled and not active and info.get("state") in ("ready","ip-only") and info.get("id")==req.get("id"):
                message = "Network share heartbeat unavailable; retrying"
            if not message or (enabled and message=="Network sharing is disabled"):
                message = "Starting network share" if enabled else "Network sharing is disabled"
            host = alias if not (active and info.get("state")=="ip-only") else ip
            return {"enabled":bool(enabled),"active":active,"message":message,"username":USERNAME,
                    "windows":"\\\\"+host+"\\Photos","smbUrl":"smb://"+host+"/Photos",
                    "ipWindows":"\\\\"+ip+"\\Photos" if ip else "",
                    "ipSmbUrl":"smb://"+ip+"/Photos" if ip else "",
                    "lastImport":worker.get("message","") if active else ""}
