#!/usr/bin/env python3
"""Root-owned installed supervisor; separate Samba identity, config and RAM inbox."""
from __future__ import annotations
import ipaddress
import json
import os
import pwd
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import time
from pathlib import Path

BASE=Path("/run/smart-thermostat-photo-share")
RAM=Path("/run/smart-thermostat-photo-inbox")
CONTROL=Path("/run/smart-thermostat-backend/photo-share-control.json")
USER="iha-photos"
CONFIG=RAM/"private"/"smb.conf"
INBOX=RAM/"Photos"
ARTBOX=RAM/"Artwork"
STOP=False
RANGES=tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16"))


def status(identifier,state,message):
    tmp=BASE/"service.tmp"
    tmp.write_text(json.dumps({"id":identifier,"state":state,"message":message,"updatedAt":time.time()}),encoding="utf-8")
    os.chmod(tmp,0o644)
    os.replace(tmp,BASE/"service.json")
    if state=="error":
        print("Photo share: "+message,file=sys.stderr,flush=True)


def read_control(uid):
    try:
        fd=os.open(CONTROL,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd,"rb") as f:
        st=os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid!=uid or st.st_mode&0o077 or st.st_size>1024:
            raise ValueError("Invalid share control file")
        raw=f.read(1025)
    req=json.loads(raw)
    if not isinstance(req,dict) or set(req)!={"id","alias","ip","pin"}:
        raise ValueError("Invalid share configuration")
    if not all(isinstance(v,str) for v in req.values()):
        raise ValueError("Invalid share configuration")
    if not re.fullmatch(r"[a-f0-9]{32}",req["id"]) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,47}-photos\.local",req["alias"]) or not re.fullmatch(r"[0-9]{4}",req["pin"]):
        raise ValueError("Invalid share name or Settings PIN")
    ip=ipaddress.ip_address(req["ip"])
    if ip.version!=4 or not any(ip in net for net in RANGES):
        raise ValueError("Only private LAN IPv4 addresses are allowed")
    return req


def samba_config(ip, alias):
    netbios=re.sub(r"[^A-Z0-9-]","-",alias.upper().split(".")[0])[:15]
    config = f"""[global]
server role = standalone server
workgroup = WORKGROUP
netbios name = {netbios}
server string = IHA Thermostat Photo Library
security = user
map to guest = Never
restrict anonymous = 2
server min protocol = SMB3_00
server smb encrypt = required
server signing = mandatory
ntlm auth = ntlmv2-only
smb ports = 445
interfaces = 127.0.0.1/8 {ip}/32
bind interfaces only = yes
hosts allow = 127.0.0.1 10.0.0.0/8 172.16.0.0/12 192.168.0.0/16
hosts deny = ALL
dns proxy = no
disable netbios = yes
load printers = no
printing = bsd
printcap name = /dev/null
disable spoolss = yes
usershare max shares = 0
server multi channel support = no
max smbd processes = 6
deadtime = 5
private dir = {RAM}/private
state directory = {RAM}/state
cache directory = {RAM}/cache
lock directory = {RAM}/lock
pid directory = {RAM}/pid
ncalrpc dir = {RAM}/ncalrpc
passdb backend = tdbsam:{RAM}/private/passdb.tdb
log file = {RAM}/private/samba.log
max log size = 64
[Photos]
vfs objects = fruit streams_xattr
fruit:metadata = stream
path = {INBOX}
valid users = {USER}
guest ok = no
read only = no
delete readonly = yes
browseable = yes
follow symlinks = no
wide links = no
create mask = 0660
force create mode = 0660
directory mask = 0770
force directory mode = 0770
force group = {USER}
max connections = 4
"""
    return config + "\n[Artwork]"+config.split("[Photos]",1)[1].replace(str(INBOX),str(ARTBOX))


def command(args, input_data=None):
    try:
        subprocess.run(args,input=input_data,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,check=True,timeout=12)
    except (OSError,subprocess.SubprocessError) as exc:
        raise RuntimeError(f"{Path(args[0]).name} failed ({type(exc).__name__}); check sharing dependencies") from None


def configure(req, old_pin):
    CONFIG.write_text(samba_config(req["ip"],req["alias"]),encoding="utf-8")
    os.chmod(CONFIG,0o600)
    command(["/usr/bin/testparm","-s",str(CONFIG)])
    if old_pin!=req["pin"]:
        # stdin only: never put a Settings PIN in process arguments or logs.
        pin=(req["pin"]+"\n")*2
        # Private policy database; do not change system Samba users/policies.
        command(["/usr/bin/pdbedit","-s",str(CONFIG),"-P","min password length","-C","4"])
        command(["/usr/bin/smbpasswd","-s","-a","-c",str(CONFIG),USER],pin.encode())
        for policy,value in (("bad lockout attempt","5"),("lockout duration","5"),("reset count minutes","5")):
            command(["/usr/bin/pdbedit","-s",str(CONFIG),"-P",policy,"-C",value])



def port_ready(ip):
    try:
        with socket.create_connection((ip,445),timeout=.5):
            return True
    except OSError:
        return False

def stop_child(child):
    if child is None:return
    try:os.killpg(child.pid,signal.SIGTERM)
    except ProcessLookupError:pass
    try:child.wait(timeout=4)
    except subprocess.TimeoutExpired:
        try:os.killpg(child.pid,signal.SIGKILL)
        except ProcessLookupError:pass
        child.wait()
    # The main daemon may exit before its session worker processes.
    try:os.killpg(child.pid,signal.SIGKILL)
    except ProcessLookupError:pass


def signal_stop(*args):
    global STOP
    STOP=True


def run(app_user,app_dir):
    app=pwd.getpwnam(app_user)
    account=pwd.getpwnam(USER)
    if app.pw_uid==0 or account.pw_uid==0 or account.pw_shell not in ("/usr/sbin/nologin","/sbin/nologin"):
        raise ValueError("Photo sharing requires dedicated non-root users")
    if not os.path.ismount(RAM):
        raise ValueError("The bounded RAM inbox is not mounted")
    for name in ("private","state","cache","lock","pid","ncalrpc"):
        directory=RAM/name
        directory.mkdir(mode=0o700,exist_ok=True)
        # Samba browsing requires traversable runtime directories; passdb stays private.
        os.chmod(directory,0o700 if name=="private" else 0o755)
    for inbox in (INBOX, ARTBOX):
        inbox.mkdir(mode=0o770,exist_ok=True)
        os.chown(inbox,app.pw_uid,account.pw_gid)
        os.chmod(inbox,0o2770)
    # Allow the SMB account to traverse the RAM root, but never the root-only
    # Samba config and password databases.
    os.chmod(RAM,0o711)
    import_dir=BASE/"import"
    import_dir.mkdir(mode=0o755,exist_ok=True)
    os.chown(import_dir,app.pw_uid,app.pw_gid)
    os.chmod(import_dir,0o755)
    (import_dir/"status.json").unlink(missing_ok=True)
    smb=alias=None
    workers=[]
    previous=None
    failed_id=None
    retry_at=0.0
    heartbeat=0.0
    try:
        while not STOP:
            try:
                req=read_control(app.pw_uid)
                if req is None:break
                if previous!=req and (failed_id!=req["id"] or time.monotonic()>=retry_at):
                    status(req["id"],"starting","Starting network photo sharing")
                    stop_child(alias);alias=None
                    stop_child(smb);smb=None
                    configure(req,previous["pin"] if previous else None)
                    if not workers or any(w.poll() is not None for w in workers):
                        for w in workers:
                            stop_child(w)
                        workers=[]
                        for gallery,inbox,status_name in (("photos",INBOX,"status.json"),("artwork",ARTBOX,"artwork.json")):
                            worker_status=import_dir/status_name
                            worker_status.unlink(missing_ok=True)
                            worker=subprocess.Popen(["/usr/bin/python3",str(Path(app_dir)/"scripts/photo-share-importer.py"),
                                str(Path(app_dir)/"data/photo-frame"),str(inbox),str(worker_status),gallery],
                                user=app.pw_uid,group=app.pw_gid,extra_groups=[account.pw_gid],
                                stdout=subprocess.DEVNULL,stderr=None,start_new_session=True)
                            workers.append(worker)
                            for _ in range(300):
                                if worker_status.exists() or worker.poll() is not None:break
                                time.sleep(.1)
                            if worker.poll() is not None or not worker_status.exists():
                                raise RuntimeError(gallery+" importer could not start")
                    if port_ready(req["ip"]) or port_ready("127.0.0.1"):
                        raise RuntimeError("Port 445 already in use; existing SMB server was not changed")
                    smb=subprocess.Popen(["/usr/sbin/smbd","--foreground","--no-process-group","--configfile="+str(CONFIG)],
                        stdout=subprocess.DEVNULL,stderr=None,start_new_session=True)
                    # mDNS naming is optional: a missing publisher must not
                    # take down a healthy authenticated IP-based share.
                    try:
                        alias=subprocess.Popen(["/usr/bin/avahi-publish-address","-R",req["alias"],req["ip"]],
                            stdout=subprocess.DEVNULL,stderr=None,start_new_session=True)
                    except OSError:
                        alias=None
                    for _ in range(12):
                        if smb.poll() is not None:
                            raise RuntimeError("SMB startup failed; see service journal")
                        if port_ready(req["ip"]):
                            break
                        time.sleep(.25)
                    else:
                        raise RuntimeError("SMB startup failed; port 445 did not become ready")
                    previous=req
                    heartbeat=time.monotonic()
                    ready=alias is not None and alias.poll() is None
                    status(req["id"],"ready" if ready else "ip-only",
                           "Network share ready" if ready else "Name unavailable; connect using the IP address")
                elif previous==req:
                    if smb is None or smb.poll() is not None or not workers or any(w.poll() is not None for w in workers):
                        raise RuntimeError("Photo sharing stopped unexpectedly")
                    if time.monotonic()-heartbeat>=15:
                        ready=alias is not None and alias.poll() is None
                        status(req["id"],"ready" if ready else "ip-only",
                               "Network share ready" if ready else "Name unavailable; connect using the IP address")
                        heartbeat=time.monotonic()
                time.sleep(2)
            except (ValueError,OSError,subprocess.SubprocessError,RuntimeError) as exc:
                stop_child(alias);alias=None
                stop_child(smb);smb=None
                for w in workers: stop_child(w)
                workers=[]
                # Do not log subprocess arguments, PIN or sensitive config.
                identifier=req.get("id","") if isinstance(locals().get("req"),dict) else ""
                status(identifier,"error",str(exc) if isinstance(exc,(ValueError,RuntimeError)) else
                       "Photo sharing could not start. Check installer dependencies and port 445.")
                failed_id=identifier
                retry_at=time.monotonic()+45
                previous=None
                time.sleep(3)
    finally:
        stop_child(alias);stop_child(smb)
        for w in workers: stop_child(w)
        if previous:
            status(previous["id"],"stopped","Network sharing stopped")


if __name__=="__main__":
    signal.signal(signal.SIGTERM,signal_stop)
    signal.signal(signal.SIGINT,signal_stop)
    try:run(sys.argv[1],sys.argv[2])
    except Exception as exc:
        message=str(exc) if isinstance(exc,(ValueError,RuntimeError)) else "Photo share initialization failed ("+type(exc).__name__+")"
        try:status("","error",message)
        except OSError:print("Photo share: "+message,file=sys.stderr,flush=True)
        raise SystemExit(1)
