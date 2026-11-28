from __future__ import annotations

from array import array
from collections import deque
import ctypes
import datetime as _dt
import heapq
import os
import threading
from typing import Any, Sequence

from PyQt6.QtCore import QAbstractTableModel, QFileInfo, QModelIndex, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QIcon
from PyQt6.QtWidgets import QFileIconProvider

from ..core._native import native_dll
from ..core.models import FLAG_DIR, FileIndex

COLUMNS = ("Name", "Path", "Size", "Date Modified")
_EXT_ICON_DIRECT = frozenset({"exe", "lnk", "ico", "url"})
_COL_PATH = QColor("#9891AB")
_COL_META = QColor("#B4AEC7")
_ALIGN_RIGHT = int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
_ALIGN_LEFT = int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)

def format_size(size: int, is_dir: bool) -> str:
    if is_dir or size < 0:
        return ""
    if size < 1024:
        return f"{size:,} B"
    if size < 1024 * 1024:
        return f"{size / 1024:,.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):,.1f} MB"
    return f"{size / (1024 * 1024 * 1024):,.2f} GB"

def format_mtime(ts: int) -> str:
    if ts <= 0:
        return ""
    try:
        return _dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
    except (OSError, OverflowError, ValueError):
        return ""

class ResultsTableModel(QAbstractTableModel):

    _sort_done_sig = pyqtSignal(int, int, int, object)
    _sort_applying_sig = pyqtSignal()
    _sort_applied_sig = pyqtSignal(object)
    _stat_done_sig = pyqtSignal(int, object)

    def __init__(self, index: FileIndex) -> None:
        super().__init__()
        self._index = index
        self._rows: Sequence[int] = ()
        self._row_gen: int = 0
        self.arena_version = index.arena_version
        self._sort_job_id = 0
        self._sort_job = None
        self._sort_cond = threading.Condition()
        self._sort_stop = False
        self._sort_cancel_flag = ctypes.c_int32(0)
        self._sort_done_sig.connect(self._apply_sorted_rows)
        self._sort_thread = threading.Thread(target=self._sort_worker, daemon=True, name="AhswarSorter")
        self._sort_thread.start()
        self._icon_provider = QFileIconProvider()
        self._folder_icon: QIcon = self._icon_provider.icon(QFileIconProvider.IconType.Folder)
        self._file_icon: QIcon = self._icon_provider.icon(QFileIconProvider.IconType.File)
        self._ext_icons: dict[str, QIcon] = {}
        self._path_icons: dict[str, QIcon] = {}
        self._sort_requested = False
        self._sort_col: int = 0
        self._sort_order: Qt.SortOrder = Qt.SortOrder.AscendingOrder

        self._icon_queue: deque[tuple[int, int, int, str]] = deque()
        self._icon_pending: set[int] = set()
        self._icon_timer = QTimer(self)
        self._icon_timer.setSingleShot(True)
        self._icon_timer.timeout.connect(self._drain_icon_queue)

        self._stat_lock = threading.Lock()
        self._stat_cond = threading.Condition(self._stat_lock)
        self._stat_queue: deque[tuple[int, int, int, int, str]] = deque()
        self._stat_pending: set[int] = set()
        self._stat_stop = False
        self._stat_done_sig.connect(self._on_stat_hydrated)
        self._stat_thread = threading.Thread(target=self._stat_worker_loop, daemon=True, name="AhswarStatHydrator")
        self._stat_thread.start()

    def stop_workers(self) -> None:
        with self._sort_cond:
            self._sort_stop = True
            self._sort_cancel_flag.value = 1
            self._sort_job = None
            self._sort_cond.notify()
        self._icon_timer.stop()
        with self._stat_cond:
            self._stat_stop = True
            self._stat_queue.clear()
            self._stat_cond.notify_all()

    def set_results(self, row_ids: Sequence[int], arena_version: int | None = None, *, schedule_sort: bool = True) -> None:
        self.beginResetModel()
        self._row_gen += 1
        self._icon_timer.stop()
        self._icon_queue.clear()
        self._icon_pending.clear()
        with self._stat_lock:
            self._stat_queue.clear()
            self._stat_pending.clear()
        self._rows = row_ids
        self.arena_version = self._index.arena_version if arena_version is None else arena_version
        self.endResetModel()
        if schedule_sort:
            self._queue_sort()

    def result_count(self) -> int:
        return len(self._rows)

    def row_item_id(self, row: int) -> int | None:
        if self.arena_version == self._index.arena_version and 0 <= row < len(self._rows):
            return self._rows[row]
        return None

    def path_at_row(self, row: int) -> str | None:
        idx = self.row_item_id(row)
        if idx is None:
            return None
        with self._index.lock:
            if self.arena_version == self._index.arena_version and self._index.is_active(idx):
                return self._index.full_path(idx)
        return None

    def row_size_text(self, row: int) -> str:
        idx = self.row_item_id(row)
        if idx is None:
            return ""
        with self._index.lock:
            if (
                self.arena_version != self._index.arena_version
                or idx >= self._index.count
                or self._index.is_dir(idx)
            ):
                return ""
            sz = self._index.sizes[idx]
        return format_size(sz, False) if sz >= 0 else ""

    def refresh_metadata_cells(self) -> None:
        if self._rows:
            self.dataChanged.emit(
                self.index(0, 2),
                self.index(len(self._rows) - 1, 3),
                [Qt.ItemDataRole.DisplayRole],
            )
        if self._sort_requested and self._sort_col in (2, 3):
            self._queue_sort()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(self._rows)

    def columnCount(self, parent: QModelIndex = QModelIndex()) -> int:
        if parent.isValid():
            return 0
        return len(COLUMNS)

    def headerData(self, section: int, orientation: Qt.Orientation, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if orientation == Qt.Orientation.Horizontal and role == Qt.ItemDataRole.DisplayRole:
            if 0 <= section < len(COLUMNS):
                return COLUMNS[section]
        return None

    def _icon_for(self, row: int, idx: int, full_path: str, is_dir: bool, ext: str) -> QIcon:
        if is_dir:
            return self._folder_icon
        if ext in _EXT_ICON_DIRECT:
            cached = self._path_icons.get(full_path)
            if cached is not None:
                return cached
            if idx not in self._icon_pending:
                if len(self._icon_queue) >= 48:
                    _, _, old_idx, _ = self._icon_queue.popleft()
                    self._icon_pending.discard(old_idx)
                self._icon_pending.add(idx)
                self._icon_queue.append((self._row_gen, row, idx, full_path))
                if not self._icon_timer.isActive():
                    self._icon_timer.start(45)
            ext_cached = self._ext_icons.get(ext)
            if ext_cached is None:
                ext_cached = self._icon_provider.icon(QFileInfo(f"dummy.{ext}"))
                if ext_cached.isNull():
                    ext_cached = self._file_icon
                self._ext_icons[ext] = ext_cached
            return ext_cached
        if ext:
            cached = self._ext_icons.get(ext)
            if cached is not None:
                return cached
            icon = self._icon_provider.icon(QFileInfo(f"dummy.{ext}"))
            if icon.isNull():
                icon = self._file_icon
            self._ext_icons[ext] = icon
            return icon
        return self._file_icon

    def defer_file_icons(self, _value: int) -> None:
        if self._icon_queue or self._icon_timer.isActive():
            self._icon_timer.start(140)

    def _drain_icon_queue(self) -> None:
        processed = 0
        while self._icon_queue and processed < 3:
            rgen, row, idx, full_path = self._icon_queue.popleft()
            self._icon_pending.discard(idx)
            if rgen != self._row_gen or row >= len(self._rows) or self._rows[row] != idx:
                continue
            icon = self._icon_provider.icon(QFileInfo(full_path))
            if icon.isNull():
                icon = self._file_icon
            if len(self._path_icons) > 512:
                self._path_icons.clear()
            self._path_icons[full_path] = icon
            mi = self.index(row, 0)
            self.dataChanged.emit(mi, mi, [Qt.ItemDataRole.DecorationRole])
            processed += 1
        if self._icon_queue:
            self._icon_timer.start(20)

    def _enqueue_stat(self, row: int, idx: int, arena_ver: int, full_path: str) -> None:
        with self._stat_cond:
            if self._stat_stop or idx in self._stat_pending or len(self._stat_queue) >= 64:
                return
            self._stat_pending.add(idx)
            self._stat_queue.append((self._row_gen, row, idx, arena_ver, full_path))
            self._stat_cond.notify()

    def _stat_worker_loop(self) -> None:
        while True:
            batch: list[tuple[int, int, int, int, str]] = []
            with self._stat_cond:
                while not self._stat_queue and not self._stat_stop:
                    self._stat_cond.wait()
                if self._stat_stop:
                    return
                while self._stat_queue and len(batch) < 16:
                    batch.append(self._stat_queue.popleft())

            by_gen: dict[int, list[int]] = {}
            for rgen, row, idx, arena_ver, full_path in batch:
                try:
                    st = os.stat(full_path, follow_symlinks=False)
                    sz = st.st_size
                    mt_i = int(st.st_mtime)
                    mt = 0 if mt_i < 0 else min(0xFFFFFFFF, mt_i)
                except OSError:
                    sz = -2
                    mt = 1
                with self._index.lock:
                    if self._index.arena_version == arena_ver and idx < self._index.count:
                        is_d = self._index.is_dir(idx)
                        self._index.sizes[idx] = -1 if is_d else sz
                        self._index.mtimes[idx] = mt
                with self._stat_lock:
                    self._stat_pending.discard(idx)
                by_gen.setdefault(rgen, []).append(row)

            for rgen, rows in by_gen.items():
                if rows and not self._stat_stop:
                    try:
                        self._stat_done_sig.emit(rgen, rows)
                    except RuntimeError:
                        return

    def _on_stat_hydrated(self, rgen: int, rows: list[int]) -> None:
        if rgen != self._row_gen or not rows:
            return
        max_r = len(self._rows) - 1
        valid = [r for r in rows if 0 <= r <= max_r]
        if valid:
            self.dataChanged.emit(
                self.index(min(valid), 2),
                self.index(max(valid), 3),
                [Qt.ItemDataRole.DisplayRole],
            )

    def data(self, model_index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not model_index.isValid():
            return None
        row = model_index.row()
        col = model_index.column()
        if row < 0 or row >= len(self._rows):
            return None

        if role == Qt.ItemDataRole.TextAlignmentRole:
            return _ALIGN_RIGHT if col == 2 else _ALIGN_LEFT

        if role == Qt.ItemDataRole.ForegroundRole:
            if col == 1:
                return _COL_PATH
            if col in (2, 3):
                return _COL_META
            return None

        if role not in (Qt.ItemDataRole.DisplayRole, Qt.ItemDataRole.DecorationRole, Qt.ItemDataRole.ToolTipRole):
            return None

        idx = self._rows[row]
        need_hydrate = False

        with self._index.lock:
            if self.arena_version != self._index.arena_version or not self._index.is_active(idx):
                return None
            name = self._index.get_name(idx)
            parent_dir = self._index.get_dir(idx)
            is_dir = self._index.is_dir(idx)
            ext = self._index.get_ext(idx)
            size = self._index.sizes[idx]
            mtime = self._index.mtimes[idx]
            arena_ver = self._index.arena_version
            if col in (2, 3) and ((not is_dir and size == -1) or mtime == 0):
                need_hydrate = True
            if role in (Qt.ItemDataRole.DecorationRole, Qt.ItemDataRole.ToolTipRole) or need_hydrate:
                full_path = parent_dir + name if parent_dir.endswith("\\") else f"{parent_dir}\\{name}"
            else:
                full_path = ""

        if need_hydrate:
            self._enqueue_stat(row, idx, arena_ver, full_path)

        if role == Qt.ItemDataRole.DecorationRole:
            return self._icon_for(row, idx, full_path, is_dir, ext) if col == 0 else None

        if role == Qt.ItemDataRole.ToolTipRole:
            return full_path

        if col == 0:
            return name
        if col == 1:
            return parent_dir
        if col == 2:
            return format_size(size, is_dir)
        if col == 3:
            return "" if (not is_dir and size == -2) else format_mtime(mtime)
        return None

    def sort(self, column: int, order: Qt.SortOrder = Qt.SortOrder.AscendingOrder) -> None:
        self._sort_requested = bool(self._rows) or self._sort_requested
        self._sort_col = column
        self._sort_order = order
        self._queue_sort()

    def _queue_sort(self) -> None:
        with self._sort_cond:
            self._sort_job_id += 1
            self._sort_cancel_flag.value = 1
            self._sort_job = None
            if self._rows and self._sort_requested and not self._sort_stop and 0 <= self._sort_col < len(COLUMNS):
                self._sort_job = (
                    self._sort_job_id,
                    self.arena_version,
                    self._row_gen,
                    self._rows,
                    self._sort_col,
                    self._sort_order == Qt.SortOrder.DescendingOrder,
                )
                self._sort_cond.notify()

    def _sort_worker(self) -> None:
        while True:
            with self._sort_cond:
                self._sort_cond.wait_for(lambda: self._sort_stop or self._sort_job is not None)
                if self._sort_stop:
                    return
                job_id, version, row_gen, rows, column, reverse = self._sort_job
                self._sort_job = None
                self._sort_cancel_flag.value = 0

            if len(rows) <= 1:
                continue

            b_flags = b_blob = b_offs = b_dir_ids = b_sizes = b_mtimes = b""
            dirs_snap: list[str] = []

            with self._index.lock:
                if version != self._index.arena_version or job_id != self._sort_job_id or self._sort_stop:
                    continue
                if column == 0:
                    b_flags = bytes(self._index.flags)
                    b_blob = bytes(self._index.name_lower_blob)
                    b_offs = bytes(self._index.name_lower_offs)
                elif column == 1:
                    dirs_snap = self._index.dirs[:]
                    b_dir_ids = bytes(self._index.dir_ids)
                    b_blob = bytes(self._index.name_lower_blob)
                    b_offs = bytes(self._index.name_lower_offs)
                elif column == 2:
                    b_flags = bytes(self._index.flags)
                    b_sizes = bytes(self._index.sizes)
                elif column == 3:
                    b_mtimes = bytes(self._index.mtimes)

            if job_id != self._sort_job_id or self._sort_stop:
                continue

            if isinstance(rows, range) and native_dll is not None and rows.start >= 0 and rows.step > 0:
                n_r = len(rows)
                rows_u32 = array("I", b"\x00" * (n_r * 4))
                c_r = (ctypes.c_uint32 * n_r).from_buffer(rows_u32)
                native_dll.ahswar_fill_range(c_r, n_r, rows.start, rows.step)
            elif isinstance(rows, array) and rows.typecode == "I":
                rows_u32 = array("I")
                rows_u32.frombytes(memoryview(rows).cast("B"))
            else:
                rows_u32 = array("I", rows)
            b_dirs_blob = b""
            b_dirs_offs = b""
            if column == 1 and dirs_snap:
                dirs_enc = [d.lower().encode("utf-8", errors="replace") for d in dirs_snap]
                b_dirs_blob = b"".join(dirs_enc)
                doffs = array("I", [0])
                dpos = 0
                for enc in dirs_enc:
                    dpos += len(enc)
                    doffs.append(dpos)
                b_dirs_offs = bytes(doffs)
                del dirs_snap, dirs_enc, doffs

            used_native = False
            if native_dll is not None:
                n_rows = len(rows_u32)
                c_rows = (ctypes.c_uint32 * n_rows).from_buffer(rows_u32)
                rc = native_dll.ahswar_sort_rows(
                    c_rows,
                    n_rows,
                    column,
                    1 if reverse else 0,
                    b_flags or None,
                    b_blob or None,
                    b_offs or None,
                    b_dir_ids or None,
                    b_dirs_blob or None,
                    b_dirs_offs or None,
                    b_sizes or None,
                    b_mtimes or None,
                    ctypes.byref(self._sort_cancel_flag),
                )
                if rc == -2:
                    continue
                if rc == 0:
                    used_native = True

            if not used_native:
                flags_arr = b_flags
                blob_mv = memoryview(b_blob) if b_blob else None
                offs_arr = array("I")
                if b_offs:
                    offs_arr.frombytes(b_offs)
                dids_arr = array("I")
                if b_dir_ids:
                    dids_arr.frombytes(b_dir_ids)
                sizes_arr = array("q")
                if b_sizes:
                    sizes_arr.frombytes(b_sizes)
                mtimes_arr = array("I")
                if b_mtimes:
                    mtimes_arr.frombytes(b_mtimes)
                db_mv = memoryview(b_dirs_blob) if b_dirs_blob else None
                doffs_arr = array("I")
                if b_dirs_offs:
                    doffs_arr.frombytes(b_dirs_offs)

                try:
                    def name(idx: int) -> bytes:
                        return bytes(blob_mv[offs_arr[idx] : offs_arr[idx + 1] - 1])

                    def path(idx: int) -> tuple[bytes, bytes]:
                        did = dids_arr[idx]
                        return bytes(db_mv[doffs_arr[did] : doffs_arr[did + 1]]), name(idx)

                    keys = (
                        lambda idx: (0 if (flags_arr[idx] & FLAG_DIR) else 1, name(idx)),
                        path,
                        lambda idx: -1 if (flags_arr[idx] & FLAG_DIR) else sizes_arr[idx],
                        mtimes_arr.__getitem__,
                    )
                    key_fn = keys[column]
                    runs = []
                    for base in range(0, len(rows_u32), 16384):
                        if job_id != self._sort_job_id or self._sort_stop or version != self._index.arena_version:
                            break
                        run = [(key_fn(idx), idx) for idx in rows_u32[base : base + 16384]]
                        run.sort(reverse=reverse)
                        runs.append(run)
                    else:
                        merged = array("I")
                        for _, idx in heapq.merge(*runs, reverse=reverse):
                            if len(merged) % 4096 == 0 and (self._sort_stop or job_id != self._sort_job_id):
                                break
                            merged.append(idx)
                        else:
                            rows_u32 = merged
                            used_native = True
                finally:
                    if blob_mv is not None:
                        blob_mv.release()
                    if db_mv is not None:
                        db_mv.release()

            if used_native and job_id == self._sort_job_id and not self._sort_stop:
                try:
                    self._sort_done_sig.emit(job_id, version, row_gen, rows_u32)
                except RuntimeError:
                    return

    def _apply_sorted_rows(self, job_id: int, version: int, row_gen: int, rows: array) -> None:
        if (
            self._sort_stop
            or job_id != self._sort_job_id
            or version != self._index.arena_version
            or row_gen != self._row_gen
        ):
            return

        self._sort_applying_sig.emit()
        self.layoutAboutToBeChanged.emit()
        pers = self.persistentIndexList()
        self._row_gen += 1
        self._icon_timer.stop()
        self._icon_queue.clear()
        self._icon_pending.clear()
        with self._stat_lock:
            self._stat_queue.clear()
            self._stat_pending.clear()

        if pers and len(pers) <= 2000:
            target_ids = {self._rows[mi.row()] for mi in pers if 0 <= mi.row() < len(self._rows)}
            id_to_new_row: dict[int, int] = {}
            if target_ids:
                rem = len(target_ids)
                for nr, iid in enumerate(rows):
                    if iid in target_ids:
                        id_to_new_row[iid] = nr
                        rem -= 1
                        if rem == 0:
                            break
            old_list = []
            new_list = []
            for mi in pers:
                r = mi.row()
                old_id = self._rows[r] if 0 <= r < len(self._rows) else None
                nr = id_to_new_row.get(old_id, -1) if old_id is not None else -1
                old_list.append(mi)
                new_list.append(self.index(nr, mi.column()) if nr >= 0 else QModelIndex())
            self._rows = rows
            self.changePersistentIndexList(old_list, new_list)
        else:
            self._rows = rows

        self.layoutChanged.emit()
        self._sort_applied_sig.emit(rows)
