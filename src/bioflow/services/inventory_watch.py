"""Optional short-lived Linux directory watches for repeated read-only scans."""

from __future__ import annotations

import ctypes
import os
import stat
import struct
import sys
import time
from threading import Lock

from ..core.paths import is_protected

TTL = 30
MAX_DIRS = 8192
MAX_EVENTS = 4096
_EVENT = struct.Struct("iIII")
# inotify: modify, attrib, close_write, move, create, delete, delete_self, move_self.
_FILES = 0x000003CE
_INVALID = 0x4000FC00  # directory event, self change, unmount, overflow or ignored
_ONLYDIR_NOFOLLOW = 0x03000000
_lock = Lock()
_current = None


def _open():
    try:
        return ctypes.CDLL(None).inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
    except (AttributeError, OSError):
        return -1


class _Watch:
    def __init__(self, key):
        self.key = key
        self.started = time.monotonic()
        self.fd = _open()
        self.dirs = {}
        self.boundaries = []
        self.result = None
        self.inventory = None

    def close(self):
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1

    def add(self, directory, prefix, protected):
        if self.fd < 0:
            return
        if len(self.dirs) >= MAX_DIRS:
            self.close()
            return
        try:
            wd = ctypes.CDLL(None).inotify_add_watch(
                self.fd, os.fsencode(directory), _FILES | 0xC00 | _ONLYDIR_NOFOLLOW
            )
        except (OSError, AttributeError):
            wd = -1
        if wd < 0 or wd in self.dirs:
            self.close()
        else:
            self.dirs[wd] = (directory, prefix, protected)

    def pending(self, *, expire=True):
        if self.fd < 0 or (expire and time.monotonic() - self.started >= TTL):
            return None
        # Excluded nested projects have no watches inside them.
        if any(not any(map(os.path.lexists, pair)) for pair in self.boundaries):
            return None
        dirty = {}
        count = 0
        while True:
            try:
                data = os.read(self.fd, 65536)
            except BlockingIOError:
                return dirty
            except OSError:
                return None
            if not data:
                return None
            pos = 0
            while pos < len(data):
                wd, mask, _, length = _EVENT.unpack_from(data, pos)
                pos += _EVENT.size
                count += 1
                if count > MAX_EVENTS or mask & _INVALID or wd not in self.dirs or not length:
                    return None
                name = os.fsdecode(data[pos : pos + length].rstrip(b"\0"))
                pos += length
                directory, prefix, protected = self.dirs[wd]
                dirty[prefix + name] = (directory, name, protected)

    def patch(self, dirty, valid_name, limit):
        files, excluded, _ = self.inventory
        for path, (directory, name, protected) in dirty.items():
            # Nested project markers, symlinks and hard links need full exclusion checks.
            if path in excluded or not valid_name(name) or name == "bioflow.yaml":
                return False
            if is_protected(path, protected):
                return False
            try:
                meta = (directory / name).lstat()
            except FileNotFoundError:
                files.pop(path, None)
                continue
            except OSError:
                return False
            if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1:
                return False
            files[path] = meta
        return len(files) + len(excluded) + len(self.dirs) <= limit


class DirectorySignals(_Watch):
    """Single-server local notifications. This object never caches a directory listing."""

    def __init__(self):
        super().__init__(None)
        if sys.platform != "linux" or os.getenv("BIOFLOW_WATCH") == "0":
            self.close()

    def changed(self, proofs_changed=lambda: False):
        if self.fd < 0:
            # Check only registered evidence on fallback, never walk the idle project.
            if time.monotonic() - self.started < TTL:
                return False
            self.started = time.monotonic()
            return proofs_changed()
        dirty = self.pending(expire=False)
        return dirty is None or bool(dirty)


def scan(key, load, compare, valid_name, limit):
    """Cache only one scope. Never reuse after a failed scan or an uncertain event."""
    global _current
    enabled = key is not None and sys.platform == "linux" and os.getenv("BIOFLOW_WATCH") == "1"
    if not enabled:
        if _current is not None:
            with _lock:
                if _current is not None:
                    _current.close()
                    _current = None
        return compare(load(None))
    key = (os.getpid(), key)
    with _lock:
        watch, _current = _current, None
        try:
            if watch and watch.key == key:
                dirty = watch.pending()
                if dirty is not None and (not dirty or watch.patch(dirty, valid_name, limit)):
                    if dirty:
                        watch.result = compare(watch.inventory, dirty, watch.result)
                    _current = watch
                    return watch.result
            if watch:
                watch.close()
            watch = _Watch(key)
            watch.inventory = load(watch)
            watch.result = compare(watch.inventory)
            if watch.fd >= 0:
                _current = watch
            return watch.result
        finally:
            if watch and _current is None:
                watch.close()
