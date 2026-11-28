from __future__ import annotations

from array import array
from bisect import bisect_left
import ctypes
from ctypes import wintypes
import gc
import os
from pathlib import Path
import struct
import threading
import time
from typing import Callable

from ._native import native_dll
from .models import ArenaBuilder, FileIndex

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

GENERIC_READ = 0x80000000
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
FILE_SHARE_DELETE = 0x00000004
OPEN_EXISTING = 3
FILE_FLAG_BACKUP_SEMANTICS = 0x02000000
INVALID_HANDLE_VALUE = wintypes.HANDLE(-1).value

FSCTL_QUERY_USN_JOURNAL = 0x000900F4
FSCTL_ENUM_USN_DATA = 0x000900B3
FSCTL_READ_USN_JOURNAL = 0x000900BB

FILE_ATTRIBUTE_DIRECTORY = 0x10
ERROR_HANDLE_EOF = 38

USN_REASON_FILE_CREATE = 0x00000100
USN_REASON_FILE_DELETE = 0x00000200
USN_REASON_RENAME_OLD_NAME = 0x00001000
USN_REASON_RENAME_NEW_NAME = 0x00002000
USN_REASON_CLOSE = 0x80000000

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
kernel32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_void_p]
kernel32.GetFileInformationByHandle.restype = wintypes.BOOL
kernel32.DeviceIoControl.argtypes = [
    wintypes.HANDLE,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.c_void_p,
    wintypes.DWORD,
    ctypes.POINTER(wintypes.DWORD),
    ctypes.c_void_p,
]
kernel32.DeviceIoControl.restype = wintypes.BOOL

class BY_HANDLE_FILE_INFORMATION(ctypes.Structure):
    _fields_ = [
        ("dwFileAttributes", wintypes.DWORD),
        ("ftCreationTime", wintypes.FILETIME),
        ("ftLastAccessTime", wintypes.FILETIME),
        ("ftLastWriteTime", wintypes.FILETIME),
        ("dwVolumeSerialNumber", wintypes.DWORD),
        ("nFileSizeHigh", wintypes.DWORD),
        ("nFileSizeLow", wintypes.DWORD),
        ("nNumberOfLinks", wintypes.DWORD),
        ("nFileIndexHigh", wintypes.DWORD),
        ("nFileIndexLow", wintypes.DWORD),
    ]

class _CompactFrnMap:

    def __init__(self, pairs: list[tuple[int, int]]) -> None:
        pairs.sort(key=lambda p: p[0])
        self._frns = array("Q", (p[0] for p in pairs))
        self._dids = array("I", (p[1] for p in pairs))
        self._overlay: dict[int, int] = {}

    def get(self, frn48: int) -> int | None:
        val = self._overlay.get(frn48)
        if val is not None:
            return val
        i = bisect_left(self._frns, frn48)
        if i < len(self._frns) and self._frns[i] == frn48:
            return self._dids[i]
        return None

    def put(self, frn48: int, did: int) -> None:
        self._overlay[frn48] = did

def _open_volume(drive_root: str) -> int:
    letter = drive_root.rstrip("\\").rstrip(":")
    vol_path = f"\\\\.\\{letter}:"
    return kernel32.CreateFileW(
        vol_path,
        GENERIC_READ,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        0,
        None,
    )

def _get_root_frn(drive_root: str) -> int:
    h = kernel32.CreateFileW(
        drive_root,
        0,
        FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE,
        None,
        OPEN_EXISTING,
        FILE_FLAG_BACKUP_SEMANTICS,
        None,
    )
    if h == INVALID_HANDLE_VALUE:
        return 0x0005000000000005
    try:
        info = BY_HANDLE_FILE_INFORMATION()
        if kernel32.GetFileInformationByHandle(h, ctypes.byref(info)):
            return ((info.nFileIndexHigh << 32) | info.nFileIndexLow) & 0x0000FFFFFFFFFFFF
    finally:
        kernel32.CloseHandle(h)
    return 0x0005000000000005

def _query_usn_journal(handle: int) -> tuple[int, int] | None:
    out_buf = ctypes.create_string_buffer(128)
    bytes_ret = wintypes.DWORD(0)
    ok = kernel32.DeviceIoControl(
        handle,
        FSCTL_QUERY_USN_JOURNAL,
        None,
        0,
        out_buf,
        ctypes.sizeof(out_buf),
        ctypes.byref(bytes_ret),
        None,
    )
    if not ok or bytes_ret.value < 24:
        return None
    journal_id, _first_usn, next_usn = struct.unpack_from("<QQq", out_buf.raw, 0)
    return journal_id, next_usn

def _resolve_and_append_folders(
    arena: ArenaBuilder,
    drive_root: str,
    root_frn48: int,
    folder_nodes: dict[int, tuple[int, str]],
    norm_excludes: list[str],
) -> dict[int, int]:
    resolved: dict[int, str] = {root_frn48: drive_root}
    visiting: set[int] = set()

    def resolve_folder(fid: int) -> str | None:
        cached = resolved.get(fid)
        if cached is not None:
            return None if cached == "" else cached
        if fid in visiting:
            return None
        node = folder_nodes.get(fid)
        if node is None:
            resolved[fid] = ""
            return None
        visiting.add(fid)
        pfid, fname = node
        parent_path = resolve_folder(pfid)
        visiting.remove(fid)
        if parent_path is None:
            resolved[fid] = ""
            return None
        full = parent_path + fname if parent_path.endswith("\\") else f"{parent_path}\\{fname}"
        resolved[fid] = full
        return full

    for fid in folder_nodes:
        resolve_folder(fid)

    frn_to_dir_id: dict[int, int] = {root_frn48: arena.get_or_add_dir(drive_root)}
    for fid, (pfid, fname) in folder_nodes.items():
        if fid == root_frn48:
            continue
        parent_path = resolved.get(pfid)
        full_path = resolved.get(fid)
        if not parent_path or not full_path:
            continue
        low_full = full_path.lower()
        if any(ex in low_full for ex in norm_excludes):
            continue
        frn_to_dir_id[fid] = arena.get_or_add_dir(full_path)
        p_dir_id = arena.get_or_add_dir(parent_path)
        arena.append_item(dir_id=p_dir_id, name=fname, is_dir=True, size=-1, mtime=0.0)

    resolved.clear()
    return frn_to_dir_id

def _consume_native_ctx(
    ctx: int,
    arena: ArenaBuilder,
    drive_root: str,
    root_frn48: int,
    norm_excludes: list[str],
    file_count: int,
) -> dict[int, int] | None:
    assert native_dll is not None
    frns_ptr = ctypes.c_void_p()
    pfrns_ptr = ctypes.c_void_p()
    utf8_ptr = ctypes.c_void_p()
    utf8_len = ctypes.c_uint32(0)
    dir_count = native_dll.ntfs_scan_export_dirs(
        ctx,
        ctypes.byref(frns_ptr),
        ctypes.byref(pfrns_ptr),
        ctypes.byref(utf8_ptr),
        ctypes.byref(utf8_len),
    )

    folder_nodes: dict[int, tuple[int, str]] = {}
    if dir_count > 0 and utf8_ptr.value:
        try:
            frns_arr = array("Q")
            frns_arr.frombytes(memoryview((ctypes.c_ubyte * (dir_count * 8)).from_address(frns_ptr.value)))
            pfrns_arr = array("Q")
            pfrns_arr.frombytes(memoryview((ctypes.c_ubyte * (dir_count * 8)).from_address(pfrns_ptr.value)))
            raw_dirs = ctypes.string_at(utf8_ptr.value, utf8_len.value)
            trimmed = raw_dirs[:-1] if raw_dirs.endswith(b"\x00") else raw_dirs
            names = trimmed.decode("utf-8", errors="replace").split("\x00") if trimmed else []
            folder_nodes = dict(zip(frns_arr, zip(pfrns_arr, names)))
            del frns_arr, pfrns_arr, raw_dirs, trimmed, names
        finally:
            native_dll.ntfs_free_mem(utf8_ptr)

    frn_to_dir_id = _resolve_and_append_folders(arena, drive_root, root_frn48, folder_nodes, norm_excludes)
    folder_nodes.clear()

    if file_count > 0 and frn_to_dir_id:
        v_frns = array("Q", frn_to_dir_id.keys())
        v_dids = array("I", frn_to_dir_id.values())
        init_exts = ("\x00".join(arena.ext_table) + "\x00").encode("utf-8", errors="replace")
        res_ptr = native_dll.ntfs_pack_files(
            ctx,
            (ctypes.c_uint64 * len(v_frns)).from_buffer(v_frns),
            (ctypes.c_uint32 * len(v_dids)).from_buffer(v_dids),
            len(v_frns),
            init_exts,
            len(arena.ext_table),
            len(arena.name_blob),
            len(arena.name_lower_blob),
        )
        if not res_ptr:
            return None
        try:
            arena.append_ntfs_packed(res_ptr.contents)
        finally:
            native_dll.ntfs_pack_free(res_ptr)
    return frn_to_dir_id

def _scan_drive_native(
    arena: ArenaBuilder,
    drive_root: str,
    root_frn48: int,
    next_usn: int,
    norm_excludes: list[str],
    progress_cb: Callable[[int, str], None] | None,
    cancel_event: threading.Event | None,
) -> dict[int, int] | None:
    assert native_dll is not None
    letter = drive_root.rstrip("\\").rstrip(":")
    vol_path = f"\\\\.\\{letter}:"
    ctx = native_dll.ntfs_scan_open(vol_path, next_usn)
    if not ctx:
        return None

    cancel_flag = ctypes.c_int32(0)
    base_count = len(arena.flags)
    files_cnt = ctypes.c_uint32(0)
    dirs_cnt = ctypes.c_uint32(0)

    try:
        while True:
            if cancel_event and cancel_event.is_set():
                cancel_flag.value = 1
                return None
            step_res = native_dll.ntfs_scan_step(ctx, 100000, ctypes.byref(cancel_flag))
            if step_res < 0:
                return None
            total_seen = native_dll.ntfs_scan_counts(ctx, ctypes.byref(files_cnt), ctypes.byref(dirs_cnt))
            if progress_cb and not (cancel_event and cancel_event.is_set()):
                progress_cb(base_count + total_seen, drive_root)
            if step_res == 1:
                break

        return _consume_native_ctx(ctx, arena, drive_root, root_frn48, norm_excludes, files_cnt.value)
    finally:
        native_dll.ntfs_scan_close(ctx)

def scan_ntfs_drives(
    drives: tuple[str, ...] | list[str],
    excludes: list[str] | None = None,
    progress_cb: Callable[[int, str], None] | None = None,
    cancel_event: threading.Event | None = None,
) -> tuple[ArenaBuilder, dict[str, tuple[int, int, _CompactFrnMap]]] | None:
    norm_excludes = [e.strip("\\").lower() for e in (excludes or []) if e.strip()]
    arena = ArenaBuilder()
    journal_state: dict[str, tuple[int, int, _CompactFrnMap]] = {}
    gc_was_enabled = gc.isenabled()
    gc.disable()

    try:
        for drive in drives:
            if cancel_event and cancel_event.is_set():
                return None
            drive_root = drive.rstrip("\\") + "\\"
            handle = _open_volume(drive_root)
            if handle == INVALID_HANDLE_VALUE:
                return None

            try:
                q_res = _query_usn_journal(handle)
                has_journal = q_res is not None
                journal_id, next_usn = q_res if q_res is not None else (0, 0x7FFFFFFFFFFFFFFF)
                root_frn48 = _get_root_frn(drive_root)
            finally:
                kernel32.CloseHandle(handle)

            frn_to_dir_id: dict[int, int] | None = None
            if native_dll is not None:
                frn_to_dir_id = _scan_drive_native(
                    arena, drive_root, root_frn48, next_usn, norm_excludes, progress_cb, cancel_event
                )
                if cancel_event and cancel_event.is_set():
                    return None

            if frn_to_dir_id is None:
                handle = _open_volume(drive_root)
                if handle == INVALID_HANDLE_VALUE:
                    return None
                try:
                    folder_nodes: dict[int, tuple[int, str]] = {}
                    file_pfrns = array("Q")
                    file_raw_names = bytearray()
                    file_offs = array("I", [0])

                    out_size = 2 * 1024 * 1024
                    out_buf = ctypes.create_string_buffer(out_size)
                    raw_view = memoryview(out_buf)
                    bytes_ret = wintypes.DWORD(0)
                    start_frn = 0
                    next_report = 50000
                    unpack_from = struct.unpack_from
                    dir_flag = FILE_ATTRIBUTE_DIRECTORY
                    pfrns_app = file_pfrns.append
                    raw_ext = file_raw_names.extend
                    offs_app = file_offs.append
                    raw_pos = 0

                    try:
                        while True:
                            if cancel_event and cancel_event.is_set():
                                return None
                            in_buf = struct.pack("<QQq", start_frn, 0, next_usn)
                            ok = kernel32.DeviceIoControl(
                                handle,
                                FSCTL_ENUM_USN_DATA,
                                in_buf,
                                len(in_buf),
                                out_buf,
                                out_size,
                                ctypes.byref(bytes_ret),
                                None,
                            )
                            if not ok:
                                err = ctypes.get_last_error()
                                if err == ERROR_HANDLE_EOF:
                                    break
                                return None

                            ret_len = bytes_ret.value
                            if ret_len <= 8:
                                break

                            start_frn = unpack_from("<Q", raw_view, 0)[0]
                            offset = 8
                            while offset + 60 <= ret_len:
                                rec_len, major_ver, _minor_ver = unpack_from("<IHH", raw_view, offset)
                                if rec_len == 0 or offset + rec_len > ret_len:
                                    break
                                if major_ver == 2:
                                    frn, pfrn = unpack_from("<QQ", raw_view, offset + 8)
                                    attrs, fn_len, fn_off = unpack_from("<IHH", raw_view, offset + 52)
                                    frn48 = frn & 0x0000FFFFFFFFFFFF
                                    pfrn48 = pfrn & 0x0000FFFFFFFFFFFF
                                    name_start = offset + fn_off
                                    name_slice = raw_view[name_start : name_start + fn_len]
                                    if attrs & dir_flag:
                                        folder_nodes[frn48] = (pfrn48, bytes(name_slice).decode("utf-16-le", errors="replace"))
                                    else:
                                        pfrns_app(pfrn48)
                                        raw_ext(name_slice)
                                        raw_pos += fn_len
                                        offs_app(raw_pos)
                                offset += rec_len

                            total_seen = len(file_pfrns) + len(folder_nodes)
                            if progress_cb and total_seen >= next_report:
                                next_report = total_seen + 50000
                                progress_cb(total_seen, drive_root)
                    finally:
                        raw_view.release()
                finally:
                    kernel32.CloseHandle(handle)

                frn_to_dir_id = _resolve_and_append_folders(arena, drive_root, root_frn48, folder_nodes, norm_excludes)
                folder_nodes.clear()
                arena.append_ntfs_files(frn_to_dir_id, file_pfrns, file_raw_names, file_offs)
                del file_pfrns, file_raw_names, file_offs

            if has_journal:
                frn_pairs = sorted(frn_to_dir_id.items(), key=lambda p: p[0])
                frn_to_dir_id.clear()
                compact_map = _CompactFrnMap(frn_pairs)
                del frn_pairs
                journal_state[drive_root] = (journal_id, next_usn, compact_map)
            else:
                frn_to_dir_id.clear()
    finally:
        if gc_was_enabled:
            gc.enable()

    gc.collect()
    if progress_cb and not (cancel_event and cancel_event.is_set()):
        progress_cb(len(arena.flags), "Done")
    return arena, journal_state

class UsnJournalWatcher:

    def __init__(
        self,
        index: FileIndex,
        journal_state: dict[str, tuple[int, int, _CompactFrnMap]],
        on_changed: Callable[[], None] | None = None,
        on_rescan: Callable[[bool], None] | None = None,
        excludes: list[str] | None = None,
    ) -> None:
        self._index = index
        self._state = journal_state
        self._on_changed = on_changed
        self._on_rescan = on_rescan
        self._excludes = [e.strip("\\").lower() for e in (excludes or []) if e.strip()]
        self._arena_version = index.arena_version
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._loop, daemon=True, name="AhswarUSNWatcher")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        handles: dict[str, int] = {}
        next_usns: dict[str, tuple[int, int]] = {}
        frn_dirs: dict[str, _CompactFrnMap] = {}

        for drive, (jid, nusn, fmap) in self._state.items():
            h = _open_volume(drive)
            if h != INVALID_HANDLE_VALUE:
                handles[drive] = h
                next_usns[drive] = (jid, nusn)
                frn_dirs[drive] = fmap
            elif self._on_rescan and not self._stop.is_set():
                for opened in handles.values():
                    kernel32.CloseHandle(opened)
                self._on_rescan(False)
                return

        out_size = 64 * 1024
        out_buf = ctypes.create_string_buffer(out_size)
        bytes_ret = wintypes.DWORD(0)
        empty_dir_renames: set[int] = set()

        try:
            while not self._stop.is_set():
                any_change = False
                need_rescan = False
                for drive, h in list(handles.items()):
                    jid, cur_usn = next_usns[drive]
                    in_buf = struct.pack("<qIIQQQ", cur_usn, 0xFFFFFFFF, 0, 0, 0, jid)
                    ok = kernel32.DeviceIoControl(
                        h,
                        FSCTL_READ_USN_JOURNAL,
                        in_buf,
                        len(in_buf),
                        out_buf,
                        out_size,
                        ctypes.byref(bytes_ret),
                        None,
                    )
                    if not ok:
                        if self._on_rescan and not self._stop.is_set():
                            self._on_rescan(False)
                        return
                    if bytes_ret.value <= 8:
                        if bytes_ret.value == 8:
                            next_usns[drive] = (jid, struct.unpack_from("<q", out_buf)[0])
                        continue
                    ret_len = bytes_ret.value
                    raw = out_buf.raw[:ret_len]
                    new_usn = struct.unpack_from("<q", raw, 0)[0]
                    next_usns[drive] = (jid, new_usn)
                    fmap = frn_dirs[drive]

                    offset = 8
                    while offset + 60 <= ret_len:
                        rec_len, major_ver, _ = struct.unpack_from("<IHH", raw, offset)
                        if rec_len == 0 or offset + rec_len > ret_len:
                            break
                        if major_ver == 2:
                            frn, pfrn = struct.unpack_from("<QQ", raw, offset + 8)
                            reason, _src, _sec, attrs, fn_len, fn_off = struct.unpack_from("<IIIIHH", raw, offset + 40)
                            frn48 = frn & 0x0000FFFFFFFFFFFF
                            pfrn48 = pfrn & 0x0000FFFFFFFFFFFF
                            name = raw[offset + fn_off : offset + fn_off + fn_len].decode("utf-16-le", errors="replace")

                            if self._stop.is_set():
                                return
                            is_dir = bool(attrs & FILE_ATTRIBUTE_DIRECTORY)
                            parent_dir_id = fmap.get(pfrn48)
                            if parent_dir_id is not None:
                                with self._index.lock:
                                    if self._stop.is_set() or self._index.arena_version != self._arena_version:
                                        return
                                    parent_path = self._index.dirs[parent_dir_id]
                                    full_path = os.path.join(parent_path, name)
                                    if not any(ex in full_path.lower() for ex in self._excludes):
                                        if is_dir and (reason & USN_REASON_RENAME_OLD_NAME):
                                            if self._index.dir_has_children(full_path):
                                                need_rescan = True
                                                break
                                            empty_dir_renames.add(frn48)
                                            any_change |= self._index.remove_path(full_path)
                                        elif is_dir and (reason & USN_REASON_RENAME_NEW_NAME):
                                            if frn48 in empty_dir_renames:
                                                empty_dir_renames.discard(frn48)
                                                if self._index.upsert_path(full_path, is_dir=True):
                                                    fmap.put(frn48, self._index.get_or_add_dir(full_path))
                                                    any_change = True
                                            else:
                                                need_rescan = True
                                                break
                                        elif reason & (USN_REASON_FILE_DELETE | USN_REASON_RENAME_OLD_NAME):
                                            any_change |= self._index.remove_path(full_path)
                                        elif reason & (USN_REASON_FILE_CREATE | USN_REASON_RENAME_NEW_NAME | USN_REASON_CLOSE):
                                            if self._index.upsert_path(full_path, is_dir=is_dir):
                                                if is_dir:
                                                    fmap.put(frn48, self._index.get_or_add_dir(full_path))
                                                any_change = True
                        offset += rec_len
                    if need_rescan:
                        if self._on_rescan and not self._stop.is_set():
                            self._on_rescan(True)
                        return

                if any_change and self._on_changed:
                    self._on_changed()
                self._stop.wait(0.45)
        finally:
            for h in handles.values():
                kernel32.CloseHandle(h)
