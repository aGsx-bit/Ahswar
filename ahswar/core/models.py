from __future__ import annotations

from array import array
from bisect import bisect_right
import ctypes
from dataclasses import dataclass
import os
import threading

from ._native import NtfsPackResult

FLAG_ACTIVE = 1
FLAG_DIR = 2
_MAX_U32 = 0xFFFFFFFF

@dataclass(frozen=True, slots=True)
class IndexStats:
    total_items: int
    total_files: int
    total_folders: int
    engine_mode: str
    drives: tuple[str, ...]
    scan_seconds: float

class ArenaBuilder:

    def __init__(self) -> None:
        self.dirs: list[str] = []
        self._dir_map: dict[str, int] = {}
        self.ext_table: list[str] = [""]
        self._ext_map: dict[str, int] = {"": 0}

        self.name_blob = bytearray(b"\n")
        self.name_offs = array("I", [1])
        self.name_lower_blob = bytearray(b"\n")
        self.name_lower_offs = array("I", [1])

        self.dir_ids = array("I")
        self.ext_ids = array("H")
        self.flags = bytearray()
        self.sizes = array("q")
        self.mtimes = array("I")

    def get_or_add_dir(self, path_str: str) -> int:
        norm = path_str.rstrip("\\")
        if len(norm) == 2 and norm[1] == ":":
            norm = norm + "\\"
        did = self._dir_map.get(norm)
        if did is not None:
            return did
        did = len(self.dirs)
        self._dir_map[norm] = did
        self.dirs.append(norm)
        return did

    def get_or_add_ext(self, ext: str) -> int:
        if not ext:
            return 0
        eid = self._ext_map.get(ext)
        if eid is not None:
            return eid
        if len(self.ext_table) >= 65534:
            return 0
        eid = len(self.ext_table)
        self._ext_map[ext] = eid
        self.ext_table.append(ext)
        return eid

    def append_item(self, dir_id: int, name: str, is_dir: bool, size: int, mtime: float) -> None:
        nb = name.encode("utf-8", errors="replace")
        nlb = name.lower().encode("utf-8", errors="replace")
        self.name_blob.extend(nb)
        self.name_blob.append(10)
        self.name_offs.append(len(self.name_blob))

        self.name_lower_blob.extend(nlb)
        self.name_lower_blob.append(10)
        self.name_lower_offs.append(len(self.name_lower_blob))

        self.dir_ids.append(dir_id)
        self.ext_ids.append(0 if is_dir else self.get_or_add_ext(_extract_ext(name)))
        self.flags.append(FLAG_ACTIVE | (FLAG_DIR if is_dir else 0))
        self.sizes.append(-1 if is_dir else size)
        mt = int(mtime)
        self.mtimes.append(0 if mt < 0 else (_MAX_U32 if mt > _MAX_U32 else mt))

    def append_ntfs_files(
        self,
        frn_to_dir_id: dict[int, int],
        file_pfrns: array,
        file_raw_names: bytearray,
        file_offs: array,
    ) -> None:
        frn_get = frn_to_dir_id.get
        ext_get = self._ext_map.get
        ext_map = self._ext_map
        ext_table = self.ext_table
        nb_ext = self.name_blob.extend
        nb_app = self.name_blob.append
        noffs_app = self.name_offs.append
        nlb_ext = self.name_lower_blob.extend
        nlb_app = self.name_lower_blob.append
        nloffs_app = self.name_lower_offs.append
        dir_app = self.dir_ids.append
        ext_app = self.ext_ids.append
        flags_app = self.flags.append
        sizes_app = self.sizes.append
        mtimes_app = self.mtimes.append
        nb_len = len(self.name_blob)
        nlb_len = len(self.name_lower_blob)
        raw_mv = memoryview(file_raw_names)
        active = FLAG_ACTIVE

        try:
            for idx, pfid in enumerate(file_pfrns):
                p_dir_id = frn_get(pfid)
                if p_dir_id is None:
                    continue
                s = file_offs[idx]
                e = file_offs[idx + 1]
                name = bytes(raw_mv[s:e]).decode("utf-16-le", errors="replace")
                nb = name.encode("utf-8", errors="replace")
                low = name.lower()
                nlb = low.encode("utf-8", errors="replace")

                nb_ext(nb)
                nb_app(10)
                nb_len += len(nb) + 1
                noffs_app(nb_len)

                nlb_ext(nlb)
                nlb_app(10)
                nlb_len += len(nlb) + 1
                nloffs_app(nlb_len)

                dot = low.rfind(".")
                if 0 < dot < len(low) - 1:
                    ext = low[dot + 1 :]
                    eid = ext_get(ext)
                    if eid is None:
                        if len(ext_table) >= 65534:
                            eid = 0
                        else:
                            eid = len(ext_table)
                            ext_map[ext] = eid
                            ext_table.append(ext)
                else:
                    eid = 0

                dir_app(p_dir_id)
                ext_app(eid)
                flags_app(active)
                sizes_app(-1)
                mtimes_app(0)
        finally:
            raw_mv.release()

    def append_ntfs_packed(self, res: NtfsPackResult) -> None:
        count = res.out_count
        if count == 0:
            return
        if res.name_blob_len:
            self.name_blob.extend(
                memoryview((ctypes.c_ubyte * res.name_blob_len).from_address(res.name_blob))
            )
        if res.name_lower_blob_len:
            self.name_lower_blob.extend(
                memoryview((ctypes.c_ubyte * res.name_lower_blob_len).from_address(res.name_lower_blob))
            )

        tmp_u32 = array("I")
        tmp_u32.frombytes(memoryview((ctypes.c_ubyte * (count * 4)).from_address(res.name_offs)))
        self.name_offs.extend(tmp_u32)

        tmp_low = array("I")
        tmp_low.frombytes(memoryview((ctypes.c_ubyte * (count * 4)).from_address(res.name_lower_offs)))
        self.name_lower_offs.extend(tmp_low)

        tmp_dids = array("I")
        tmp_dids.frombytes(memoryview((ctypes.c_ubyte * (count * 4)).from_address(res.dir_ids)))
        self.dir_ids.extend(tmp_dids)

        tmp_eids = array("H")
        tmp_eids.frombytes(memoryview((ctypes.c_ubyte * (count * 2)).from_address(res.ext_ids)))
        self.ext_ids.extend(tmp_eids)

        self.flags.extend(bytes((FLAG_ACTIVE,)) * count)
        self.sizes.extend(array("q", [-1]) * count)
        self.mtimes.extend(array("I", [0]) * count)

        if res.new_ext_count and res.new_exts_bytes:
            raw_exts = ctypes.string_at(res.new_exts_nul, res.new_exts_bytes)
            for ext in raw_exts.rstrip(b"\x00").split(b"\x00"):
                s = ext.decode("utf-8", errors="replace")
                eid = len(self.ext_table)
                self._ext_map[s] = eid
                self.ext_table.append(s)

    def append_chunk(self, other: "ArenaBuilder") -> None:
        if not other.flags:
            return
        dir_remap = [self.get_or_add_dir(d) for d in other.dirs]
        ext_remap = [self.get_or_add_ext(e) for e in other.ext_table]

        base_name = len(self.name_blob) - 1
        self.name_blob.extend(other.name_blob[1:])
        other_noffs = other.name_offs
        self.name_offs.extend(other_noffs[i] + base_name for i in range(1, len(other_noffs)))

        base_lower = len(self.name_lower_blob) - 1
        self.name_lower_blob.extend(other.name_lower_blob[1:])
        other_loffs = other.name_lower_offs
        self.name_lower_offs.extend(other_loffs[i] + base_lower for i in range(1, len(other_loffs)))

        self.dir_ids.extend(dir_remap[did] for did in other.dir_ids)
        self.ext_ids.extend(ext_remap[eid] for eid in other.ext_ids)
        self.flags.extend(other.flags)
        self.sizes.extend(other.sizes)
        self.mtimes.extend(other.mtimes)

class FileIndex:

    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.dirs: list[str] = []
        self._dir_map_lower: dict[str, int] | None = None
        self.ext_table: list[str] = [""]
        self._ext_map: dict[str, int] = {"": 0}

        self.name_blob = bytearray(b"\n")
        self.name_offs = array("I", [1])
        self.name_lower_blob = bytearray(b"\n")
        self.name_lower_offs = array("I", [1])

        self.dir_ids = array("I")
        self.ext_ids = array("H")
        self.flags = bytearray()
        self.sizes = array("q")
        self.mtimes = array("I")

        self.total_files: int = 0
        self.total_folders: int = 0
        self.tombstones: int = 0
        self.generation: int = 0
        self.arena_version: int = 0
        self.struct_version: int = 0
        self.folder_version: int = 0
        self._folder_cache: array | None = None
        self.engine_mode: str = "Ready"
        self.drives: tuple[str, ...] = ()
        self.scan_seconds: float = 0.0

    def get_folder_ids(self) -> array:
        with self.lock:
            if self._folder_cache is not None:
                return self._folder_cache
            mask = FLAG_ACTIVE | FLAG_DIR
            flags = self.flags
            cached = array("I", (i for i in range(len(flags)) if (flags[i] & mask) == mask))
            self._folder_cache = cached
            return cached

    @property
    def count(self) -> int:
        return len(self.flags)

    def is_active(self, idx: int) -> bool:
        return bool(self.flags[idx] & FLAG_ACTIVE)

    def is_dir(self, idx: int) -> bool:
        return bool(self.flags[idx] & FLAG_DIR)

    def get_name(self, idx: int) -> str:
        s = self.name_offs[idx]
        e = self.name_offs[idx + 1] - 1
        return bytes(self.name_blob[s:e]).decode("utf-8", errors="replace")

    def get_name_lower(self, idx: int) -> str:
        s = self.name_lower_offs[idx]
        e = self.name_lower_offs[idx + 1] - 1
        return bytes(self.name_lower_blob[s:e]).decode("utf-8", errors="replace")

    def get_dir(self, idx: int) -> str:
        return self.dirs[self.dir_ids[idx]]

    def get_ext(self, idx: int) -> str:
        return self.ext_table[self.ext_ids[idx]]

    def full_path(self, idx: int) -> str:
        parent = self.dirs[self.dir_ids[idx]]
        name = self.get_name(idx)
        return parent + name if parent.endswith("\\") else f"{parent}\\{name}"

    def full_path_lower(self, idx: int) -> str:
        parent = self.dirs[self.dir_ids[idx]].lower()
        name = self.get_name_lower(idx)
        return parent + name if parent.endswith("\\") else f"{parent}\\{name}"

    def get_or_add_dir(self, dir_path: str) -> int:
        norm = dir_path.rstrip("\\")
        if len(norm) == 2 and norm[1] == ":":
            norm = norm + "\\"
        dmap = self._ensure_dir_lower_map()
        low = norm.lower()
        idx = dmap.get(low)
        if idx is not None:
            return idx
        idx = len(self.dirs)
        dmap[low] = idx
        self.dirs.append(norm)
        return idx

    def _get_or_add_ext(self, ext: str) -> int:
        if not ext:
            return 0
        eid = self._ext_map.get(ext)
        if eid is not None:
            return eid
        if len(self.ext_table) >= 65534:
            return 0
        eid = len(self.ext_table)
        self._ext_map[ext] = eid
        self.ext_table.append(ext)
        return eid

    def _ensure_dir_lower_map(self) -> dict[str, int]:
        if self._dir_map_lower is None:
            self._dir_map_lower = {d.lower(): i for i, d in enumerate(self.dirs)}
        return self._dir_map_lower

    def replace_from_arena(
        self,
        arena: ArenaBuilder,
        engine_mode: str,
        drives: tuple[str, ...],
        scan_seconds: float,
    ) -> None:
        total_folders = arena.flags.count(FLAG_ACTIVE | FLAG_DIR)
        total_files = arena.flags.count(FLAG_ACTIVE)
        tombstones = len(arena.flags) - total_folders - total_files
        ext_map = {e: i for i, e in enumerate(arena.ext_table)}

        with self.lock:
            self.dirs = arena.dirs
            self._dir_map_lower = None
            self.ext_table = arena.ext_table
            self._ext_map = ext_map
            self.name_blob = arena.name_blob
            self.name_offs = arena.name_offs
            self.name_lower_blob = arena.name_lower_blob
            self.name_lower_offs = arena.name_lower_offs
            self.dir_ids = arena.dir_ids
            self.ext_ids = arena.ext_ids
            self.flags = arena.flags
            self.sizes = arena.sizes
            self.mtimes = arena.mtimes
            self.total_files = total_files
            self.total_folders = total_folders
            self.tombstones = tombstones
            self.generation += 1
            self.arena_version += 1
            self.struct_version += 1
            self.folder_version += 1
            self._folder_cache = None
            self.engine_mode = engine_mode
            self.drives = drives
            self.scan_seconds = scan_seconds

    def _find_idx(self, dir_id: int, name_lower: str) -> int | None:
        pattern = b"\n" + name_lower.encode("utf-8", errors="replace") + b"\n"
        blob = self.name_lower_blob
        offs = self.name_lower_offs
        dir_ids = self.dir_ids
        flags = self.flags
        pos = 0
        while True:
            hit = blob.find(pattern, pos)
            if hit == -1:
                return None
            idx = bisect_right(offs, hit + 1) - 1
            if (flags[idx] & FLAG_ACTIVE) and dir_ids[idx] == dir_id:
                return idx
            pos = hit + len(pattern) - 1

    def upsert_path(
        self,
        full_path: str,
        is_dir: bool | None = None,
        size: int | None = None,
        mtime: float | None = None,
    ) -> bool:
        norm = os.path.normpath(full_path)
        parent, name = os.path.split(norm)
        if not name:
            return False

        if is_dir is None or size is None or mtime is None:
            try:
                st = os.stat(norm, follow_symlinks=False)
                is_dir_val = os.path.stat.S_ISDIR(st.st_mode)
                size_val = -1 if is_dir_val else st.st_size
                mtime_val = st.st_mtime
            except OSError:
                return False
        else:
            is_dir_val = is_dir
            size_val = -1 if is_dir_val else size
            mtime_val = mtime

        mt_u32 = int(mtime_val)
        mt_u32 = 0 if mt_u32 < 0 else (_MAX_U32 if mt_u32 > _MAX_U32 else mt_u32)
        parent_norm = parent.rstrip("\\")
        if len(parent_norm) == 2 and parent_norm[1] == ":":
            parent_norm += "\\"

        with self.lock:
            dmap_low = self._ensure_dir_lower_map()
            existing_did = dmap_low.get(parent_norm.lower())
            if existing_did is not None:
                found = self._find_idx(existing_did, name.lower())
                if found is not None:
                    changed = (self.sizes[found] != size_val) or (self.mtimes[found] != mt_u32)
                    self.sizes[found] = size_val
                    self.mtimes[found] = mt_u32
                    if changed:
                        self.struct_version += 1
                        self.generation += 1
                    return True
                dir_id = existing_did
            else:
                dir_id = self.get_or_add_dir(parent_norm)

            nb = name.encode("utf-8", errors="replace")
            nlb = name.lower().encode("utf-8", errors="replace")
            self.name_blob.extend(nb)
            self.name_blob.append(10)
            self.name_offs.append(len(self.name_blob))

            self.name_lower_blob.extend(nlb)
            self.name_lower_blob.append(10)
            self.name_lower_offs.append(len(self.name_lower_blob))

            self.dir_ids.append(dir_id)
            self.ext_ids.append(0 if is_dir_val else self._get_or_add_ext(_extract_ext(name)))
            self.flags.append(FLAG_ACTIVE | (FLAG_DIR if is_dir_val else 0))
            self.sizes.append(size_val)
            self.mtimes.append(mt_u32)
            if is_dir_val:
                self.total_folders += 1
                self.folder_version += 1
                self._folder_cache = None
            else:
                self.total_files += 1
            self.struct_version += 1
            self.generation += 1
            return True

    def remove_path(self, full_path: str) -> bool:
        norm = os.path.normpath(full_path)
        parent, name = os.path.split(norm)
        if not name:
            return False
        parent_norm = parent.rstrip("\\")
        if len(parent_norm) == 2 and parent_norm[1] == ":":
            parent_norm += "\\"

        removed = False
        with self.lock:
            dmap_low = self._ensure_dir_lower_map()
            dir_id = dmap_low.get(parent_norm.lower())
            if dir_id is None:
                return False
            idx = self._find_idx(dir_id, name.lower())
            if idx is not None:
                was_dir = bool(self.flags[idx] & FLAG_DIR)
                self.flags[idx] &= ~FLAG_ACTIVE
                self.tombstones += 1
                if was_dir:
                    self.total_folders = max(0, self.total_folders - 1)
                    self.folder_version += 1
                else:
                    self.total_files = max(0, self.total_files - 1)
                removed = True

                if was_dir:
                    norm_low = norm.lower()
                    prefix = norm_low + "\\"
                    bad_dids = {
                        did
                        for d_low, did in dmap_low.items()
                        if d_low == norm_low or d_low.startswith(prefix)
                    }
                    if bad_dids:
                        flags = self.flags
                        dir_ids = self.dir_ids
                        for cidx in range(len(flags)):
                            if (flags[cidx] & FLAG_ACTIVE) and dir_ids[cidx] in bad_dids:
                                c_dir = bool(flags[cidx] & FLAG_DIR)
                                flags[cidx] &= ~FLAG_ACTIVE
                                self.tombstones += 1
                                if c_dir:
                                    self.total_folders = max(0, self.total_folders - 1)
                                else:
                                    self.total_files = max(0, self.total_files - 1)
                self.struct_version += 1
                self.generation += 1
                self._folder_cache = None
        return removed

    def dir_has_children(self, dir_path: str) -> bool:
        norm = os.path.normpath(dir_path).rstrip("\\")
        if len(norm) == 2 and norm[1] == ":":
            norm += "\\"
        norm_low = norm.lower()
        with self.lock:
            dmap_low = self._ensure_dir_lower_map()
            did = dmap_low.get(norm_low)
            if did is None:
                return False
            prefix = norm_low if norm_low.endswith("\\") else norm_low + "\\"
            for d_low in dmap_low:
                if d_low.startswith(prefix):
                    return True
            flags = self.flags
            dir_ids = self.dir_ids
            for idx in range(len(flags)):
                if (flags[idx] & FLAG_ACTIVE) and dir_ids[idx] == did:
                    return True
            return False

    def stats(self) -> IndexStats:
        with self.lock:
            return IndexStats(
                total_items=self.total_files + self.total_folders,
                total_files=self.total_files,
                total_folders=self.total_folders,
                engine_mode=self.engine_mode,
                drives=self.drives,
                scan_seconds=self.scan_seconds,
            )

def _extract_ext(name: str) -> str:
    dot = name.rfind(".")
    if dot <= 0 or dot == len(name) - 1:
        return ""
    return name[dot + 1 :].lower()
