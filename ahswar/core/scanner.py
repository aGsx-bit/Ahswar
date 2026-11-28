from __future__ import annotations

from collections import deque
import ctypes
from ctypes import wintypes
import os
import stat
import struct
import threading
from typing import Callable

from .models import ArenaBuilder, FileIndex

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

class OVERLAPPED(ctypes.Structure):
    _fields_ = [
        ("Internal", ctypes.c_void_p),
        ("InternalHigh", ctypes.c_void_p),
        ("Offset", wintypes.DWORD),
        ("OffsetHigh", wintypes.DWORD),
        ("hEvent", wintypes.HANDLE),
    ]

kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR,
    wintypes.DWORD,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.DWORD,
    wintypes.HANDLE,
]
kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
kernel32.CloseHandle.restype = wintypes.BOOL
kernel32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
kernel32.CreateEventW.restype = wintypes.HANDLE
kernel32.SetEvent.argtypes = [wintypes.HANDLE]
kernel32.SetEvent.restype = wintypes.BOOL
kernel32.ResetEvent.argtypes = [wintypes.HANDLE]
kernel32.ResetEvent.restype = wintypes.BOOL
kernel32.WaitForMultipleObjects.argtypes = [
    wintypes.DWORD,
    ctypes.POINTER(wintypes.HANDLE),
    wintypes.BOOL,
    wintypes.DWORD,
]
kernel32.WaitForMultipleObjects.restype = wintypes.DWORD
kernel32.GetOverlappedResult.argtypes = [
    wintypes.HANDLE,
    ctypes.POINTER(OVERLAPPED),
    ctypes.POINTER(wintypes.DWORD),
    wintypes.BOOL,
]
kernel32.GetOverlappedResult.restype = wintypes.BOOL
kernel32.CancelIoEx.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.CancelIoEx.restype = wintypes.BOOL
kernel32.ReadDirectoryChangesW.argtypes = [
    wintypes.HANDLE,
    ctypes.c_void_p,
    wintypes.DWORD,
    wintypes.BOOL,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.POINTER(OVERLAPPED),
    ctypes.c_void_p,
]
kernel32.ReadDirectoryChangesW.restype = wintypes.BOOL

FILE_LIST_DIRECTORY = 0x0001
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
FILE_FLAG_OVERLAPPED = 0x40000000
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value
WAIT_OBJECT_0 = 0x00000000
INFINITE = 0xFFFFFFFF

FILE_NOTIFY_CHANGE_FILE_NAME = 0x00000001
FILE_NOTIFY_CHANGE_DIR_NAME = 0x00000002
FILE_NOTIFY_CHANGE_SIZE = 0x00000008
FILE_NOTIFY_CHANGE_LAST_WRITE = 0x00000010

FILE_ACTION_ADDED = 1
FILE_ACTION_REMOVED = 2
FILE_ACTION_MODIFIED = 3
FILE_ACTION_RENAMED_OLD_NAME = 4
FILE_ACTION_RENAMED_NEW_NAME = 5
_REPARSE_ATTR = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

def scan_drives_fast(
    drives: tuple[str, ...] | list[str],
    excludes: list[str] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> ArenaBuilder:
    norm_excludes = [e.strip("\\").lower() for e in (excludes or []) if e.strip()]

    queue: deque[str] = deque()
    for d in drives:
        root = d.rstrip("\\") + "\\"
        if os.path.isdir(root):
            queue.append(root)

    local_arenas: list[ArenaBuilder] = []
    chunk_lock = threading.Lock()
    queue_lock = threading.Lock()
    active_workers = 0
    total_batches = 0
    total_items = 0
    done_event = threading.Event()
    if not queue:
        done_event.set()

    def is_excluded(path_str: str) -> bool:
        low = path_str.lower()
        return any(ex in low for ex in norm_excludes)

    def worker() -> None:
        nonlocal active_workers, total_batches, total_items
        arena = ArenaBuilder()

        while not (cancel_event and cancel_event.is_set()):
            batch: list[str] = []
            with queue_lock:
                if not queue:
                    if active_workers == 0:
                        done_event.set()
                        break
                else:
                    for _ in range(min(12, len(queue))):
                        batch.append(queue.popleft())
                    active_workers += 1

            if not batch:
                if done_event.wait(0.01):
                    break
                continue

            subfolders_found: list[str] = []
            batch_count = 0
            try:
                for folder in batch:
                    if cancel_event and cancel_event.is_set():
                        break
                    dir_id = arena.get_or_add_dir(folder)
                    try:
                        with os.scandir(folder) as it:
                            for entry in it:
                                try:
                                    is_d = entry.is_dir(follow_symlinks=False)
                                    st = entry.stat(follow_symlinks=False)
                                    name = entry.name
                                    arena.append_item(
                                        dir_id=dir_id,
                                        name=name,
                                        is_dir=is_d,
                                        size=-1 if is_d else st.st_size,
                                        mtime=st.st_mtime,
                                    )
                                    batch_count += 1
                                    if is_d and not (getattr(st, "st_file_attributes", 0) & _REPARSE_ATTR):
                                        full_sub = folder + name if folder.endswith("\\") else f"{folder}\\{name}"
                                        if not is_excluded(full_sub):
                                            subfolders_found.append(full_sub)
                                except OSError:
                                    continue
                    except OSError:
                        continue
            finally:
                with queue_lock:
                    for sf in subfolders_found:
                        queue.append(sf)
                    active_workers -= 1
                    total_batches += len(batch)
                    total_items += batch_count
                    snap_items = total_items
                    snap_batches = total_batches
                    if not queue and active_workers == 0:
                        done_event.set()

            if progress_cb and (not cancel_event or not cancel_event.is_set()) and (snap_batches % 250 < len(batch)) and batch:
                progress_cb(snap_items, batch[-1])

        with chunk_lock:
            local_arenas.append(arena)

    workers = min(12, max(4, (os.cpu_count() or 4) * 2))
    threads = [threading.Thread(target=worker, daemon=True) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        while t.is_alive():
            if cancel_event and cancel_event.is_set():
                return ArenaBuilder()
            t.join(timeout=0.05)

    merged = ArenaBuilder()
    while local_arenas:
        part = local_arenas.pop()
        merged.append_chunk(part)
        del part

    if progress_cb and (not cancel_event or not cancel_event.is_set()):
        progress_cb(len(merged.flags), "Done")
    return merged

class DirectoryChangesWatcher:

    def __init__(
        self,
        index: FileIndex,
        drives: tuple[str, ...] | list[str],
        excludes: list[str] | None = None,
        on_changed: Callable[[], None] | None = None,
    ) -> None:
        self._index = index
        self._drives = [d.rstrip("\\") + "\\" for d in drives if os.path.isdir(d)]
        self._excludes = [e.strip("\\").lower() for e in (excludes or []) if e.strip()]
        self._on_changed = on_changed
        self._stop = threading.Event()
        self._stop_win_event = kernel32.CreateEventW(None, True, False, None)
        self._threads: list[threading.Thread] = []

    def start(self) -> None:
        for d in self._drives:
            t = threading.Thread(target=self._watch_drive, args=(d,), daemon=True, name=f"AhswarWatch-{d[0]}")
            self._threads.append(t)
            t.start()

    def stop(self) -> None:
        self._stop.set()
        if self._stop_win_event:
            kernel32.SetEvent(self._stop_win_event)
        for t in self._threads:
            t.join(timeout=1.0)
        if self._stop_win_event:
            kernel32.CloseHandle(self._stop_win_event)
            self._stop_win_event = None

    def _watch_drive(self, root: str) -> None:
        h = kernel32.CreateFileW(
            root,
            FILE_LIST_DIRECTORY,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
            None,
            OPEN_EXISTING,
            FILE_FLAG_BACKUP_SEMANTICS | FILE_FLAG_OVERLAPPED,
            None,
        )
        if h == INVALID_HANDLE_VALUE:
            return

        io_event = kernel32.CreateEventW(None, True, False, None)
        if not io_event:
            kernel32.CloseHandle(h)
            return

        buf = ctypes.create_string_buffer(64 * 1024)
        bytes_ret = wintypes.DWORD(0)
        flags = (
            FILE_NOTIFY_CHANGE_FILE_NAME
            | FILE_NOTIFY_CHANGE_DIR_NAME
            | FILE_NOTIFY_CHANGE_SIZE
            | FILE_NOTIFY_CHANGE_LAST_WRITE
        )
        wait_handles = (wintypes.HANDLE * 2)(self._stop_win_event, io_event)

        try:
            while not self._stop.is_set():
                kernel32.ResetEvent(io_event)
                ov = OVERLAPPED()
                ov.hEvent = io_event
                ok = kernel32.ReadDirectoryChangesW(
                    h,
                    buf,
                    ctypes.sizeof(buf),
                    True,
                    flags,
                    None,
                    ctypes.byref(ov),
                    None,
                )
                if not ok:
                    if self._stop.is_set():
                        break
                    self._stop.wait(0.25)
                    continue

                wait_res = kernel32.WaitForMultipleObjects(2, wait_handles, False, INFINITE)
                if wait_res == WAIT_OBJECT_0 or self._stop.is_set():
                    kernel32.CancelIoEx(h, ctypes.byref(ov))
                    break
                if wait_res != WAIT_OBJECT_0 + 1:
                    continue

                if not kernel32.GetOverlappedResult(h, ctypes.byref(ov), ctypes.byref(bytes_ret), False):
                    continue
                if bytes_ret.value == 0:
                    continue

                raw = buf.raw[: bytes_ret.value]
                offset = 0
                dirty = False
                while offset < len(raw):
                    next_off, action, fn_len = struct.unpack_from("<III", raw, offset)
                    rel = raw[offset + 12 : offset + 12 + fn_len].decode("utf-16-le", errors="replace")
                    full = root + rel
                    low = full.lower()
                    if not any(ex in low for ex in self._excludes):
                        if action in (FILE_ACTION_REMOVED, FILE_ACTION_RENAMED_OLD_NAME):
                            if self._index.remove_path(full):
                                dirty = True
                        elif action in (FILE_ACTION_ADDED, FILE_ACTION_MODIFIED, FILE_ACTION_RENAMED_NEW_NAME):
                            if self._index.upsert_path(full):
                                dirty = True
                    if next_off == 0:
                        break
                    offset += next_off

                if dirty and self._on_changed:
                    self._on_changed()
        finally:
            kernel32.CancelIoEx(h, None)
            kernel32.CloseHandle(io_event)
            kernel32.CloseHandle(h)
