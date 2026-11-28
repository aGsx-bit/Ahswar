from __future__ import annotations

from array import array
import gc
import os
from pathlib import Path
import struct
import tempfile
import threading
import zlib

from .models import ArenaBuilder, FileIndex

MAGIC = b"AHDB"
VERSION = 3
_NUM_SECTIONS = 13
_SAVE_LOCK = threading.Lock()
_LAST_SAVED_STATE: dict[Path, tuple[int, int]] = {}

def default_db_path() -> Path:
    local_app = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    folder = Path(local_app) / "Ahswar"
    folder.mkdir(parents=True, exist_ok=True)
    return folder / "ahswar.db"

def _copy_section(
    index: FileIndex,
    start_arena_ver: int,
    start_struct_ver: int,
    sec_idx: int,
) -> bytes | None:
    with index.lock:
        if index.arena_version != start_arena_ver or index.struct_version != start_struct_ver:
            return None
        if sec_idx == 0:
            return ";".join(index.drives).encode("utf-8")
        if sec_idx == 1:
            return index.engine_mode.encode("utf-8")
        if sec_idx == 2:
            return "\n".join(index.dirs).encode("utf-8", errors="replace")
        if sec_idx == 3:
            return "\n".join(index.ext_table).encode("utf-8", errors="replace")
        if sec_idx == 4:
            return bytes(index.name_blob)
        if sec_idx == 5:
            return bytes(index.name_offs)
        if sec_idx == 6:
            return bytes(index.name_lower_blob)
        if sec_idx == 7:
            return bytes(index.name_lower_offs)
        if sec_idx == 8:
            return bytes(index.dir_ids)
        if sec_idx == 9:
            return bytes(index.ext_ids)
        if sec_idx == 10:
            return bytes(index.flags)
        if sec_idx == 11:
            return bytes(index.sizes)
        if sec_idx == 12:
            return bytes(index.mtimes)
    return None

def save_index(index: FileIndex, path: Path | None = None) -> bool:
    target = (path or default_db_path()).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)

    with _SAVE_LOCK:
        for _attempt in range(3):
            with index.lock:
                start_arena_ver = index.arena_version
                start_struct_ver = index.struct_version
                start_gen = index.generation
                n = index.count

            prev_saved = _LAST_SAVED_STATE.get(target)
            if prev_saved is not None and start_arena_ver < prev_saved[0]:
                return False

            fd, tmp_name = tempfile.mkstemp(dir=target.parent, suffix=".tmp")
            tmp = Path(tmp_name)
            aborted = False
            try:
                with os.fdopen(fd, "wb") as fp:
                    fp.write(struct.pack("<4sII", MAGIC, VERSION, n))
                    for sec_idx in range(_NUM_SECTIONS):
                        sec = _copy_section(index, start_arena_ver, start_struct_ver, sec_idx)
                        if sec is None:
                            aborted = True
                            break
                        comp = zlib.compress(sec, level=1)
                        del sec
                        fp.write(struct.pack("<Q", len(comp)))
                        fp.write(comp)
                        del comp

                if aborted:
                    continue

                with index.lock:
                    if index.arena_version != start_arena_ver or index.struct_version != start_struct_ver:
                        continue

                os.replace(tmp, target)
                _LAST_SAVED_STATE[target] = (start_arena_ver, start_gen)
                return True
            finally:
                tmp.unlink(missing_ok=True)
        return False

def load_index(index: FileIndex, path: Path | None = None) -> bool:
    target = path or default_db_path()
    if not target.is_file():
        return False

    try:
        with open(target, "rb") as fp:
            hdr = fp.read(12)
            if len(hdr) < 8:
                return False
            magic, version = struct.unpack_from("<4sI", hdr, 0)
            if magic != MAGIC or version not in (2, VERSION):
                return False

            if version == 2:
                fp.seek(8)
                data = memoryview(zlib.decompress(fp.read()))
                hdr_fmt = "<I" + "Q" * 13
                hdr_size = struct.calcsize(hdr_fmt)
                if len(data) < hdr_size:
                    return False
                unpacked = struct.unpack_from(hdr_fmt, data, 0)
                n = unpacked[0]
                lens = unpacked[1:]
                pos = hdr_size

                def take_v2(length: int) -> memoryview:
                    nonlocal pos
                    sl = data[pos : pos + length]
                    pos += length
                    return sl

                drives_str = bytes(take_v2(lens[0])).decode("utf-8")
                mode_str = bytes(take_v2(lens[1])).decode("utf-8")
                dirs_raw = bytes(take_v2(lens[2])).decode("utf-8", errors="replace")
                exts_raw = bytes(take_v2(lens[3])).decode("utf-8", errors="replace")
                arena = ArenaBuilder()
                arena.dirs = dirs_raw.split("\n") if dirs_raw else []
                arena.ext_table = exts_raw.split("\n") if exts_raw else [""]
                arena.name_blob = bytearray(take_v2(lens[4]))
                arena.name_offs = array("I"); arena.name_offs.frombytes(take_v2(lens[5]))
                arena.name_lower_blob = bytearray(take_v2(lens[6]))
                arena.name_lower_offs = array("I"); arena.name_lower_offs.frombytes(take_v2(lens[7]))
                arena.dir_ids = array("I"); arena.dir_ids.frombytes(take_v2(lens[8]))
                arena.ext_ids = array("H"); arena.ext_ids.frombytes(take_v2(lens[9]))
                arena.flags = bytearray(take_v2(lens[10]))
                arena.sizes = array("q"); arena.sizes.frombytes(take_v2(lens[11]))
                arena.mtimes = array("I"); arena.mtimes.frombytes(take_v2(lens[12]))
            else:
                if len(hdr) < 12:
                    return False
                n = struct.unpack_from("<I", hdr, 8)[0]

                def read_sec() -> bytes:
                    sz_buf = fp.read(8)
                    if len(sz_buf) < 8:
                        raise EOFError
                    (comp_len,) = struct.unpack("<Q", sz_buf)
                    comp = fp.read(comp_len)
                    if len(comp) < comp_len:
                        raise EOFError
                    return zlib.decompress(comp)

                drives_str = read_sec().decode("utf-8")
                mode_str = read_sec().decode("utf-8")
                dirs_raw = read_sec().decode("utf-8", errors="replace")
                exts_raw = read_sec().decode("utf-8", errors="replace")

                arena = ArenaBuilder()
                arena.dirs = dirs_raw.split("\n") if dirs_raw else []
                del dirs_raw
                arena.ext_table = exts_raw.split("\n") if exts_raw else [""]
                del exts_raw

                arena.name_blob = bytearray(read_sec())
                arena.name_offs = array("I")
                arena.name_offs.frombytes(read_sec())

                arena.name_lower_blob = bytearray(read_sec())
                arena.name_lower_offs = array("I")
                arena.name_lower_offs.frombytes(read_sec())

                arena.dir_ids = array("I")
                arena.dir_ids.frombytes(read_sec())

                arena.ext_ids = array("H")
                arena.ext_ids.frombytes(read_sec())

                arena.flags = bytearray(read_sec())

                arena.sizes = array("q")
                arena.sizes.frombytes(read_sec())

                arena.mtimes = array("I")
                arena.mtimes.frombytes(read_sec())
    except Exception:
        return False

    actual_n = len(arena.flags)
    if (
        actual_n != len(arena.dir_ids)
        or actual_n != len(arena.ext_ids)
        or actual_n != len(arena.sizes)
        or actual_n != len(arena.mtimes)
        or actual_n != len(arena.name_offs) - 1
        or actual_n != len(arena.name_lower_offs) - 1
    ):
        return False
    if actual_n != n and abs(actual_n - n) > 64:
        return False

    drives = tuple(d for d in drives_str.split(";") if d)
    index.replace_from_arena(
        arena=arena,
        engine_mode=f"{mode_str} (cached)" if "cached" not in mode_str else mode_str,
        drives=drives,
        scan_seconds=0.0,
    )
    gc.collect()
    return True
