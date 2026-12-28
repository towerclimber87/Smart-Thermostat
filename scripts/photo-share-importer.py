#!/usr/bin/env python3
"""Low-priority unprivileged importer; only processes SMB close/rename events."""
from __future__ import annotations
import ctypes
import os
import select
import stat
import struct
import sys
import time
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from photo_frame import PhotoStore, MAX_IMPORT, MAX_PHOTOS, safe_name
from photo_share import atomic_runtime

IN_CLOSE_WRITE=0x00000008
IN_MOVED_TO=0x00000080
IN_ISDIR=0x40000000
IN_Q_OVERFLOW=0x00004000
EXTENSIONS={".jpg",".jpeg",".png",".webp"}


def import_file(store, inbox, name):
    if Path(name).name != name or name.startswith(".") or Path(name).suffix.lower() not in EXTENSIONS:
        return "Unsupported file; use JPEG, PNG or WebP: " + safe_name(name), False
    path=inbox/name
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,"rb") as f:
            before=os.fstat(f.fileno())
            if not stat.S_ISREG(before.st_mode) or not 0<before.st_size<=MAX_IMPORT:
                return "Photo exceeds 16 MiB or is not a regular file: "+safe_name(name),False
            raw=f.read(MAX_IMPORT+1)
            after=os.fstat(f.fileno())
        if (before.st_size,before.st_mtime_ns,before.st_ino)!=(after.st_size,after.st_mtime_ns,after.st_ino):
            return "File is still changing: "+safe_name(name),False
        current=path.lstat()
        if (current.st_ino,current.st_mtime_ns,current.st_size)!=(before.st_ino,before.st_mtime_ns,before.st_size):
            return "File changed before import: "+safe_name(name),False
        store.add(name,raw,original_file=True)
        # Only remove the uploaded original after the atomic library commit and
        # only if it is still the same file. Never remove unsupported originals.
        current=path.lstat()
        if (current.st_ino,current.st_mtime_ns,current.st_size)==(before.st_ino,before.st_mtime_ns,before.st_size):
            path.unlink()
        return "Imported "+safe_name(name),True
    except (ValueError,OSError) as exc:
        return safe_name(name)+": "+str(exc)[:150],False


def run(store,inbox,status):
    libc=ctypes.CDLL(None,use_errno=True)
    fd=libc.inotify_init1(os.O_NONBLOCK|os.O_CLOEXEC)
    if fd<0:
        raise OSError(ctypes.get_errno(),"Could not monitor uploads")
    wd=libc.inotify_add_watch(fd,os.fsencode(inbox),IN_CLOSE_WRITE|IN_MOVED_TO)
    if wd<0:
        os.close(fd)
        raise OSError(ctypes.get_errno(),"Could not monitor uploads")
    pending={}
    atomic_runtime(status,{"message":"Ready to import photos"},0o644)
    try:
        while True:
            ready,_,_=select.select([fd],[],[],1 if pending else 60)
            if ready:
                raw=os.read(fd,65536); pos=0
                while pos+16<=len(raw):
                    _,mask,_,length=struct.unpack_from("iIII",raw,pos);pos+=16
                    name=os.fsdecode(raw[pos:pos+length].split(b"\0",1)[0]);pos+=length
                    if mask&IN_Q_OVERFLOW:
                        pending.clear()
                        atomic_runtime(status,{"message":"Upload queue overflow. Recopy remaining files."},0o644)
                    if name and not mask&IN_ISDIR and mask&(IN_CLOSE_WRITE|IN_MOVED_TO):
                        # The file has been closed or renamed into the inbox.
                        # Wait briefly for clients that set timestamps/rename.
                        pending[name]=time.monotonic()+2
            for name,due in list(pending.items()):
                if due>time.monotonic():
                    continue
                del pending[name]
                if not (inbox/name).exists():
                    continue
                message,_=import_file(store,inbox,name)
                atomic_runtime(status,{"message":message},0o644)
                # Drain the next file in a later loop so the Pi is not
                # continuously decoding images during a large batch.
                break
    finally:
        os.close(fd)


if __name__=="__main__":
    os.nice(15)
    run(PhotoStore(sys.argv[1]),Path(sys.argv[2]),Path(sys.argv[3]))
