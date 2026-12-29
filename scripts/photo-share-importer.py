#!/usr/bin/env python3
"""Low-priority importer and a bounded RAM view of the managed photo library."""
from __future__ import annotations
import ctypes
import os
import re
import select
import stat
import struct
import sys
import time
import uuid
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from photo_frame import PhotoStore, MAX_IMPORT, MAX_STORED, safe_name
from photo_share import atomic_runtime

IN_CLOSE_WRITE=0x00000008
IN_MOVED_FROM=0x00000040
IN_MOVED_TO=0x00000080
IN_DELETE=0x00000200
IN_ISDIR=0x40000000
IN_Q_OVERFLOW=0x00004000
EXTENSIONS={".jpg",".jpeg",".png",".webp"}


def import_file(store, inbox, name, *, status=None):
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
        if status is not None:
            signal_gallery_change(status)
        # Only remove the uploaded original after the atomic library commit and
        # only if it is still the same file. Never remove unsupported originals.
        current=path.lstat()
        if (current.st_ino,current.st_mtime_ns,current.st_size)==(before.st_ino,before.st_mtime_ns,before.st_size):
            path.unlink()
        return "Imported "+safe_name(name),True
    except (ValueError,OSError) as exc:
        return safe_name(name)+": "+str(exc)[:150],False


def projected_name(photo):
    stem=Path(safe_name(photo["name"])).stem
    stem=re.sub(r'[<>:"/\\|?*\x00-\x1f]',"_",stem).strip(" .") or "Photo"
    stem=stem.encode("utf-8")[:115].decode("utf-8","ignore").rstrip(" .") or "Photo"
    return f'{stem} [{photo["id"]}].jpg'


def file_identity(path):
    try:
        value=path.lstat()
        if stat.S_ISREG(value.st_mode):
            return (value.st_ino,value.st_size,value.st_mtime_ns)
    except OSError:
        pass
    return None


def read_regular(path,limit):
    fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    with os.fdopen(fd,"rb") as f:
        if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):
            raise ValueError("Not a regular file")
        return f.read(limit+1)


class PhotoMirror:
    """RAM-only image copies, mapped to persistent IDs. Only a positively
    observed removal can create a tombstone; a restart or missing RAM file
    never implies that the stored photo was deleted.
    """
    def __init__(self,store,inbox):
        self.store=store
        self.inbox=Path(inbox)
        self.entries={}  # name -> (ID, regular-file identity)
        self.removals={} # name -> (ID, expiration)
        self.moves={}    # inotify cookie -> (source name, ID, identity)
        self.suspect={}  # grace for events arriving just after select timeout

    def _forget(self,name):
        self.entries.pop(name,None)
        self.removals.pop(name,None)
        self.suspect.pop(name,None)

    def publish(self,photo):
        data=self.store.path_for(photo["id"]).read_bytes()
        if len(data)!=photo["bytes"] or not 0<len(data)<=MAX_STORED:
            raise ValueError("Stored photo size mismatch")
        preferred=projected_name(photo)
        for i in range(61):
            name=preferred if not i else preferred[:-4]+f" ({i+1}).jpg"
            path=self.inbox/name
            existing=file_identity(path)
            if name in self.entries:
                continue
            if existing is not None and existing[1]==len(data):
                try:
                    if read_regular(path,MAX_STORED)==data:
                        os.chmod(path,0o640,follow_symlinks=False)
                        self.entries[name]=(photo["id"],file_identity(path))
                        return name
                except (OSError,ValueError,NotImplementedError):
                    pass
            if path.exists() or path.is_symlink():
                continue
            temp=self.inbox/(".iha-copy-"+uuid.uuid4().hex)
            try:
                with temp.open("xb") as f:
                    f.write(data)
                    os.fchmod(f.fileno(),0o640)
                    st=os.fstat(f.fileno())
                    identity=(st.st_ino,st.st_size,st.st_mtime_ns)
                # No-clobber atomic publication. Never link to the SD original.
                os.link(temp,path,follow_symlinks=False)
                self.entries[name]=(photo["id"],identity)
                return name
            except FileExistsError:
                continue
            finally:
                temp.unlink(missing_ok=True)
        raise ValueError("Too many conflicting shared filenames")

    def observe_remove(self,name,now,cookie=0):
        old=self.entries.get(name)
        if old is None:
            return
        self.removals[name]=(old[0],now+2)
        if cookie:
            self.moves[cookie]=(name,old[0],old[1])

    def observe_move_to(self,name,cookie):
        move=self.moves.pop(cookie,None)
        if move is None:
            return False
        source,photo_id,identity=move
        current=file_identity(self.inbox/name)
        if current is not None and identity is not None and current[0]==identity[0]:
            # Same-folder rename is neither deletion nor a fresh photo.
            self._forget(source)
            self._forget(name)
            self.entries[name]=(photo_id,current)
            return True
        return False

    def observe_write(self,name):
        entry=self.entries.get(name)
        if entry is None:
            return True
        path=self.inbox/name
        identity=file_identity(path)
        if identity==entry[1]:
            return False
        if identity is not None and entry[1] is not None and identity[0]==entry[1][0]:
            try:
                if read_regular(path,MAX_STORED)==self.store.path_for(entry[0]).read_bytes():
                    self.entries[name]=(entry[0],identity)
                    self.suspect.pop(name,None)
                    return False
            except (OSError,ValueError):
                pass
        # Replacing a managed filename does not erase its stored original.
        self._forget(name)
        return True

    def overflow(self):
        self.removals.clear()
        self.moves.clear()
        self.suspect.clear()

    def apply_removals(self,now):
        messages=[]
        for name,(photo_id,due) in list(self.removals.items()):
            if due>now:
                continue
            self.removals.pop(name,None)
            for cookie,move in list(self.moves.items()):
                if move[0]==name:
                    self.moves.pop(cookie,None)
            if self.entries.get(name,(None,None))[0]!=photo_id:
                continue
            if (self.inbox/name).exists() or (self.inbox/name).is_symlink():
                continue  # overwrite or rename-back, not a confirmed deletion
            self._forget(name)
            try:
                self.store.remove(photo_id,from_share=True)
                messages.append("Deleted "+safe_name(name)+" from photo library")
            except ValueError as exc:
                messages.append(str(exc))
            except OSError:
                messages.append("Could not delete photo; retained in library")
        return messages

    def refresh(self,now=None):
        now=time.monotonic() if now is None else now
        value=self.store.snapshot()
        if not (value["settings"]["enabled"] and value["settings"]["networkShareEnabled"]):
            return False
        wanted={p["id"]:p for p in value["photos"]}
        for name,(photo_id,identity) in list(self.entries.items()):
            path=self.inbox/name
            current=file_identity(path)
            if photo_id not in wanted:
                # Forget before unlinking so our own events never delete photos.
                self._forget(name)
                if identity is not None and current is not None and current[0]==identity[0]:
                    path.unlink(missing_ok=True)
            elif name not in self.removals and current!=identity:
                if current is None:
                    # Give delayed inotify deletion events a chance to arrive.
                    if now>=self.suspect.setdefault(name,now+4):
                        self._forget(name)
                else:
                    self.observe_write(name)
            else:
                self.suspect.pop(name,None)
        have={photo_id for photo_id,_ in self.entries.values()}
        for photo_id,photo in wanted.items():
            if photo_id not in have:
                try:self.publish(photo)
                except FileNotFoundError:continue
        return True


def signal_gallery_change(status):
    # Existing service runtime directory is RAM-backed. A separate marker
    # survives later status/error messages; no SD writes are added.
    try:
        atomic_runtime(status.with_suffix(".changed"), {"change": uuid.uuid4().hex})
    except OSError:
        pass  # regular synchronization still retries


def run(store,inbox,status):
    libc=ctypes.CDLL(None,use_errno=True)
    fd=libc.inotify_init1(os.O_NONBLOCK|os.O_CLOEXEC)
    if fd<0:
        raise OSError(ctypes.get_errno(),"Could not monitor uploads")
    wd=libc.inotify_add_watch(fd,os.fsencode(inbox),IN_CLOSE_WRITE|IN_MOVED_TO|IN_MOVED_FROM|IN_DELETE)
    if wd<0:
        os.close(fd)
        raise OSError(ctypes.get_errno(),"Could not monitor uploads")
    mirror=PhotoMirror(store,inbox)
    pending={}
    try:
        if not mirror.refresh():
            return
        atomic_runtime(status,{"message":"Photo library ready"},0o644)
        while True:
            ready,_,_=select.select([fd],[],[],1 if pending or mirror.removals else 2)
            if ready:
                raw=os.read(fd,65536);pos=0
                while pos+16<=len(raw):
                    _,mask,cookie,length=struct.unpack_from("iIII",raw,pos);pos+=16
                    name=os.fsdecode(raw[pos:pos+length].split(b"\0",1)[0]);pos+=length
                    if mask&IN_Q_OVERFLOW:
                        pending.clear();mirror.overflow()
                        atomic_runtime(status,{"message":"Queue overflow; recopy unimported files. Stored photos retained."},0o644)
                    if not name or name.startswith(".") or mask&IN_ISDIR:
                        continue
                    now=time.monotonic()
                    if mask&(IN_DELETE|IN_MOVED_FROM):
                        pending.pop(name,None)
                        mirror.observe_remove(name,now,cookie if mask&IN_MOVED_FROM else 0)
                    if mask&IN_MOVED_TO and mirror.observe_move_to(name,cookie):
                        pending.pop(name,None)
                        continue
                    if mask&(IN_CLOSE_WRITE|IN_MOVED_TO) and mirror.observe_write(name):
                        if len(pending)<1024 or name in pending:
                            pending[name]=now+2
            for message in mirror.apply_removals(time.monotonic()):
                atomic_runtime(status,{"message":message},0o644)
            for name,due in list(pending.items()):
                if due>time.monotonic():
                    continue
                del pending[name]
                if name in mirror.entries or not (inbox/name).exists():
                    continue
                message,_=import_file(store,inbox,name,status=status)
                atomic_runtime(status,{"message":message},0o644)
                break
            try:
                if not mirror.refresh():
                    return
            except (OSError,ValueError):
                atomic_runtime(status,{"message":"Projection waiting; free space in the share if full."},0o644)
    finally:
        os.close(fd)


if __name__=="__main__":
    os.nice(15)
    run(PhotoStore(sys.argv[1]).gallery(sys.argv[4] if len(sys.argv)>4 else "photos"),Path(sys.argv[2]),Path(sys.argv[3]))
