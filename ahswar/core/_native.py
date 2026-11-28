from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys

class NtfsPackResult(ctypes.Structure):
    _fields_ = [
        ("name_blob", ctypes.c_void_p),
        ("name_blob_len", ctypes.c_uint32),
        ("name_offs", ctypes.c_void_p),
        ("name_lower_blob", ctypes.c_void_p),
        ("name_lower_blob_len", ctypes.c_uint32),
        ("name_lower_offs", ctypes.c_void_p),
        ("dir_ids", ctypes.c_void_p),
        ("ext_ids", ctypes.c_void_p),
        ("out_count", ctypes.c_uint32),
        ("new_exts_nul", ctypes.c_void_p),
        ("new_exts_bytes", ctypes.c_uint32),
        ("new_ext_count", ctypes.c_uint32),
    ]

def _load_native_dll() -> ctypes.CDLL | None:
    candidates = [os.path.join(os.path.dirname(__file__), "ntfs_fast.dll")]
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.insert(0, os.path.join(meipass, "ahswar", "core", "ntfs_fast.dll"))

    for path in candidates:
        if os.path.isfile(path):
            try:
                lib = ctypes.CDLL(path)
                _configure_signatures(lib)
                return lib
            except OSError:
                continue
    return None

def _configure_signatures(lib: ctypes.CDLL) -> None:
    c_void_p = ctypes.c_void_p
    c_u32 = ctypes.c_uint32
    c_i64 = ctypes.c_int64
    c_int = ctypes.c_int

    lib.ntfs_scan_open.argtypes = [wintypes.LPCWSTR, c_i64]
    lib.ntfs_scan_open.restype = c_void_p

    lib.ntfs_scan_close.argtypes = [c_void_p]
    lib.ntfs_scan_close.restype = None

    lib.ntfs_scan_step.argtypes = [c_void_p, c_u32, ctypes.POINTER(ctypes.c_int32)]
    lib.ntfs_scan_step.restype = c_int

    lib.ntfs_scan_counts.argtypes = [c_void_p, ctypes.POINTER(c_u32), ctypes.POINTER(c_u32)]
    lib.ntfs_scan_counts.restype = c_u32

    lib.ntfs_scan_export_dirs.argtypes = [
        c_void_p,
        ctypes.POINTER(c_void_p),
        ctypes.POINTER(c_void_p),
        ctypes.POINTER(c_void_p),
        ctypes.POINTER(c_u32),
    ]
    lib.ntfs_scan_export_dirs.restype = c_u32

    lib.ntfs_free_mem.argtypes = [c_void_p]
    lib.ntfs_free_mem.restype = None

    lib.ntfs_pack_raw_files.argtypes = [
        c_void_p, c_void_p, c_void_p, c_u32,
        c_void_p, c_void_p, c_u32,
        c_void_p, c_u32,
        c_u32, c_u32,
    ]
    lib.ntfs_pack_raw_files.restype = ctypes.POINTER(NtfsPackResult)

    lib.ntfs_pack_files.argtypes = [
        c_void_p,
        c_void_p, c_void_p, c_u32,
        c_void_p, c_u32,
        c_u32, c_u32,
    ]
    lib.ntfs_pack_files.restype = ctypes.POINTER(NtfsPackResult)

    lib.ntfs_pack_free.argtypes = [ctypes.POINTER(NtfsPackResult)]
    lib.ntfs_pack_free.restype = None

    lib.ahswar_sort_rows.argtypes = [
        c_void_p, c_u32, c_int, c_int,
        c_void_p, c_void_p, c_void_p,
        c_void_p, c_void_p, c_void_p,
        c_void_p, c_void_p,
        ctypes.POINTER(ctypes.c_int32),
    ]
    lib.ahswar_sort_rows.restype = c_int

    lib.ahswar_fill_range.argtypes = [c_void_p, c_u32, c_u32, c_u32]
    lib.ahswar_fill_range.restype = None

    lib.ntfs_scan_open_mem.argtypes = [
        c_void_p, c_void_p, c_void_p, c_void_p, c_u32,
        c_void_p, c_void_p, c_void_p, c_u32,
    ]
    lib.ntfs_scan_open_mem.restype = c_void_p

native_dll = _load_native_dll()
