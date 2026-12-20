"""Optional same-boot persistence for a private read-only paper monitor."""
from contextlib import contextmanager
from hashlib import sha256
import json
import os
from pathlib import Path
import secrets
import stat
import time
from uuid import UUID

from agents.historical_ohlcv_quality_v244 import MAX_BARS
from agents.paper_room_observer import encode

_NAME = "monitor.json"
_LIMIT = 4096


def _boot():
    if not hasattr(time,"CLOCK_BOOTTIME"):
        raise ValueError("BOOT_CLOCK_REQUIRED")
    return str(UUID(Path("/proc/sys/kernel/random/boot_id").read_text().strip()))


def _roots(state):
    return {key:[n,digest if key=="votes" else digest.hex()] for key,(n,digest) in state.items()}


def _parse(values, keys):
    if not isinstance(values,dict) or not values.keys() <= keys:
        raise ValueError("INVALID_MONITOR_PREFIX")
    roots = {}
    for key,(count,digest) in values.items():
        limit = MAX_BARS if key in ("observations","votes") else 4*MAX_BARS
        if (type(count) is not int or not 1<=count<=limit or not isinstance(digest,str)
                or len(digest)!=64 or bytes.fromhex(digest).hex()!=digest):
            raise ValueError("INVALID_MONITOR_PREFIX")
        roots[key] = count,digest if key=="votes" else bytes.fromhex(digest)
    return roots


def _private(info):
    if info.st_uid!=os.geteuid() or info.st_mode & 0o077:
        raise ValueError("MONITOR_STATE_NOT_PRIVATE")


class MonitorState:
    """Publish a single bounded checkpoint before returning a successful response."""

    def __init__(self, folder, create, paths, session):
        self.folder = Path(folder).absolute()
        target = self.folder.resolve()
        sources = [Path(p).resolve() if p is not None else None for p in paths]
        if any(path is not None and path.is_relative_to(target) for path in sources):
            raise ValueError("MONITOR_STATE_OVERLAPS_INPUT")
        scope = [_boot(),session,[str(p) if p is not None else None for p in sources]]
        self.scope = sha256(encode(scope).encode()).hexdigest()
        if create:
            self.folder.mkdir(mode=0o700)
            parent = os.open(self.folder.parent,os.O_DIRECTORY|os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
        self.identity = None
        with self._locked() as fd:
            self.raw = self._read(fd)
            if create != (self.raw is None):
                raise ValueError("MISSING_OR_EXISTING_MONITOR_STATE")

    @contextmanager
    def _locked(self):
        import fcntl
        fd = os.open(self.folder,os.O_DIRECTORY|os.O_RDONLY|os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            _private(info)
            identity = info.st_dev,info.st_ino
            if self.identity is not None and self.identity!=identity:
                raise ValueError("MONITOR_DIRECTORY_CHANGED")
            self.identity = identity
            fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _read(fd):
        try:
            handle = os.open(_NAME,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=fd)
        except FileNotFoundError:
            return None
        with os.fdopen(handle,"rb") as source:
            info = os.fstat(handle)
            _private(info)
            if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_size>_LIMIT:
                raise ValueError("UNSAFE_MONITOR_STATE")
            return source.read(_LIMIT+1)

    def _encode(self, clock, main, peer, receipts):
        data = ["PAPER_MONITOR_1",self.scope,clock,_roots(main),_roots(peer),_roots(receipts)]
        payload = encode(data).encode()
        return payload+b"\n"+sha256(payload).hexdigest().encode()+b"\n"

    def restore(self, pins):
        try:
            payload,_,_ = self.raw.split(b"\n")
            _,_,clock,main,peer,receipts = json.loads(payload)
            wall,tick,estimate = clock
            if (any(type(n) is not int or n<0 for n in clock)
                    or not 0<wall*1_000_000<=estimate<10**22):
                raise ValueError
            keys = {"observations","polls","votes"}
            states = _parse(main,keys),_parse(peer,keys),_parse(receipts,{"supervision"})
            # Require the exact canonical record, including scope and checksum.
            if "observations" not in states[0] or self.raw!=self._encode(clock,*states):
                raise ValueError
            for expected,actual in zip(pins,states,strict=True):
                if expected and expected!=actual:
                    raise ValueError
            return clock,states
        except (ValueError,TypeError,RecursionError) as exc:
            raise ValueError("INVALID_MONITOR_STATE") from exc

    def save(self, sample, main, peer, receipts):
        raw = self._encode([sample.wall_ms,sample.tick_ns,sample.estimate_ns],main,peer,receipts)
        if len(raw)>_LIMIT:
            raise ValueError("OVERSIZED_MONITOR_STATE")
        with self._locked() as fd:
            # A second monitor may have advanced the file since this one
            # started its audit. Never overwrite a checkpoint we did not read.
            if self._read(fd)!=self.raw:
                raise ValueError("MONITOR_STATE_CHANGED")
            temp = ".pending-"+secrets.token_hex(16)
            handle = os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=fd)
            try:
                with os.fdopen(handle,"wb") as out:
                    out.write(raw)
                    out.flush()
                    os.fsync(handle)
                os.replace(temp,_NAME,src_dir_fd=fd,dst_dir_fd=fd)
                temp = None
                os.fsync(fd)
                self.raw = raw
            finally:
                if temp is not None:
                    os.unlink(temp,dir_fd=fd)
