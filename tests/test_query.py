from __future__ import annotations

import subprocess
import time
from pathlib import Path

from ahswar import __version__
from ahswar.core.db import load_index, save_index
from ahswar.core.models import ArenaBuilder, FileIndex
from ahswar.core.query import SearchOptions, execute_search
from ahswar.core.scanner import scan_drives_fast
from ahswar.core.settings import AppSettings
from ahswar.core.win32 import startup_command

def _sample_index() -> FileIndex:
    idx = FileIndex()
    now = time.time()
    old = now - 5 * 86400
    arena = ArenaBuilder()
    d0 = arena.get_or_add_dir(r"C:\Projects")
    d1 = arena.get_or_add_dir(r"C:\Projects\node_modules")
    d2 = arena.get_or_add_dir(r"C:\Users\Alex\Desktop")

    entries = [
        (d0, "main.py", False, 1200, now),
        (d2, "Report 2026.pdf", False, 15_000_000, old),
        (d2, "photo.png", False, 420_000, now),
        (d2, "archive.zip", False, 5_000_000, old),
        (d1, "react.js", False, 300, old),
        (d0, "notes.txt", False, 0, now),
        (d2, "Docs", True, -1, now),
    ]
    for did, name, is_d, sz, mt in entries:
        arena.append_item(did, name, is_d, sz, mt)

    idx.replace_from_arena(arena, engine_mode="Test", drives=("C:\\",), scan_seconds=0.01)
    return idx

def test_basic_and_or_not_queries() -> None:
    idx = _sample_index()

    res = execute_search(idx, SearchOptions(query="report 2026"))
    assert [idx.get_name(i) for i in res] == ["Report 2026.pdf"]

    res_or = execute_search(idx, SearchOptions(query="py|png"))
    assert {idx.get_name(i) for i in res_or} == {"main.py", "photo.png"}

    res_not = execute_search(idx, SearchOptions(query="ext:py;js !path:node_modules"))
    assert [idx.get_name(i) for i in res_not] == ["main.py"]

def test_modifiers_size_dm_filters_wildcards() -> None:
    idx = _sample_index()

    big = execute_search(idx, SearchOptions(query="size:>10mb"))
    assert [idx.get_name(i) for i in big] == ["Report 2026.pdf"]

    empty = execute_search(idx, SearchOptions(query="size:empty"))
    assert [idx.get_name(i) for i in empty] == ["notes.txt"]

    today = execute_search(idx, SearchOptions(query="dm:today file:"))
    assert {idx.get_name(i) for i in today} == {"main.py", "photo.png", "notes.txt"}

    folders = execute_search(idx, SearchOptions(filter_name="Folder"))
    assert [idx.get_name(i) for i in folders] == ["Docs"]

    pics = execute_search(idx, SearchOptions(filter_name="Picture"))
    assert [idx.get_name(i) for i in pics] == ["photo.png"]

    wild = execute_search(idx, SearchOptions(query="*.zip"))
    assert [idx.get_name(i) for i in wild] == ["archive.zip"]

def test_case_whole_word_and_regex() -> None:
    idx = _sample_index()

    case_miss = execute_search(idx, SearchOptions(query="report", match_case=True))
    assert list(case_miss) == []

    case_hit = execute_search(idx, SearchOptions(query="Report", match_case=True))
    assert [idx.get_name(i) for i in case_hit] == ["Report 2026.pdf"]

    word_hit = execute_search(idx, SearchOptions(query="Docs", match_whole_word=True))
    assert [idx.get_name(i) for i in word_hit] == ["Docs"]

    rx_hit = execute_search(idx, SearchOptions(query=r"^photo\.(jpg|png)$", use_regex=True))
    assert [idx.get_name(i) for i in rx_hit] == ["photo.png"]

    inline_rx = execute_search(idx, SearchOptions(query=r"regex:^main\.(py|js)$"))
    assert [idx.get_name(i) for i in inline_rx] == ["main.py"]

def test_live_upsert_remove_and_db_roundtrip(tmp_path: Path) -> None:
    idx = _sample_index()
    assert idx.upsert_path(r"C:\Projects\added.py", is_dir=False, size=777, mtime=1700000000.0)
    assert len(execute_search(idx, SearchOptions(query="added.py"))) == 1

    assert idx.remove_path(r"C:\Projects\added.py")
    assert list(execute_search(idx, SearchOptions(query="added.py"))) == []

    db_file = tmp_path / "test_ahswar.db"
    save_index(idx, db_file)

    loaded = FileIndex()
    assert load_index(loaded, db_file)
    assert loaded.total_files == idx.total_files
    assert loaded.total_folders == idx.total_folders
    assert [loaded.get_name(i) for i in execute_search(loaded, SearchOptions(query="archive.zip"))] == ["archive.zip"]

def test_scanner_excludes_and_stats(tmp_path: Path) -> None:
    keep_dir = tmp_path / "src"
    skip_dir = tmp_path / "node_modules"
    keep_dir.mkdir()
    skip_dir.mkdir()
    (keep_dir / "hello.py").write_text("print('hi')", encoding="utf-8")
    (skip_dir / "ignored.js").write_text("console.log(1)", encoding="utf-8")

    arena = scan_drives_fast([str(tmp_path)], excludes=["node_modules"])
    idx = FileIndex()
    idx.replace_from_arena(arena, "Test", (str(tmp_path),), 0.0)
    all_names = [idx.get_name(i) for i in range(idx.count)]
    assert "hello.py" in all_names
    assert "ignored.js" not in all_names

def test_scanner_skips_windows_junction_loops(tmp_path: Path) -> None:
    target = tmp_path / "loop_target"
    target.mkdir()
    (target / "inside.txt").write_text("ok", encoding="utf-8")
    junction = target / "self_link"
    res = subprocess.run(
        ["cmd", "/c", "mklink", "/J", str(junction), str(target)],
        capture_output=True,
        text=True,
    )
    assert res.returncode == 0

    arena = scan_drives_fast([str(tmp_path)])
    idx = FileIndex()
    idx.replace_from_arena(arena, "Test", (str(tmp_path),), 0.0)
    all_names = [idx.get_name(i) for i in range(idx.count)]
    assert all_names.count("inside.txt") == 1
    assert "self_link" in all_names
    assert all("self_link" not in d for d in idx.dirs)

def test_empty_folders_only_narrowing_and_abort() -> None:
    idx = _sample_index()

    folders = execute_search(idx, SearchOptions(query="", empty_folders_only=True))
    assert folders is not None
    assert [idx.get_name(i) for i in folders] == ["Docs"]

    all_items = execute_search(idx, SearchOptions(query="", empty_folders_only=False))
    assert all_items is not None
    assert len(all_items) == 7

    subset = execute_search(idx, SearchOptions(query="rep"))
    assert subset is not None
    narrowed = execute_search(idx, SearchOptions(query="report"), candidate_subset=subset)
    assert narrowed is not None
    assert [idx.get_name(i) for i in narrowed] == ["Report 2026.pdf"]

    aborted = execute_search(idx, SearchOptions(query="py"), should_abort=lambda: True)
    assert aborted is None

def test_version_and_startup_defaults() -> None:
    assert __version__ == "1.0.2"
    cfg = AppSettings()
    assert cfg.start_with_windows is False
    assert cfg.start_in_background is True
    assert "--background" in startup_command(start_minimized=True)
    assert "--background" not in startup_command(start_minimized=False)

def test_jump_scrollbar_shift_click() -> None:
    from PyQt6.QtCore import QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtWidgets import QApplication
    from ahswar.ui.window import JumpScrollBar

    app = QApplication.instance() or QApplication([])
    sb = JumpScrollBar(Qt.Orientation.Vertical)
    sb.resize(16, 400)
    sb.setRange(0, 10000)
    sb.setPageStep(50)
    sb.show()
    app.processEvents()

    mid = QPointF(8.0, 200.0)
    ev = QMouseEvent(
        QMouseEvent.Type.MouseButtonPress,
        mid,
        mid,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.ShiftModifier,
    )
    sb.mousePressEvent(ev)
    assert 4000 <= sb.value() <= 6000
    rel = QMouseEvent(
        QMouseEvent.Type.MouseButtonRelease,
        mid,
        mid,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    sb.mouseReleaseEvent(rel)
    sb.close()

def test_columns_all_interactive_and_resizable() -> None:
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QHeaderView
    from ahswar.core.settings import AppSettings
    from ahswar.ui.window import AhswarWindow

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    hdr = win._table.horizontalHeader()
    for c in range(4):
        assert hdr.sectionResizeMode(c) == QHeaderView.ResizeMode.Fixed
    assert hdr.stretchLastSection() is False
    win.resize(1100, 600)
    win.show()
    app.processEvents()

    hv = hdr.viewport()
    y = hv.height() // 2
    before = [win._table.columnWidth(c) for c in range(4)]
    div2 = hdr.sectionViewportPosition(2) + hdr.sectionSize(2)
    QTest.mousePress(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div2, y))
    QTest.mouseMove(hv, QPoint(div2 - 40, y))
    QTest.mouseRelease(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div2 - 40, y))
    app.processEvents()

    after = [win._table.columnWidth(c) for c in range(4)]
    assert after[0] == before[0]
    assert after[1] == before[1]
    assert after[2] == before[2] - 40
    assert after[3] == before[3] + 40
    assert sum(after) == win._table.viewport().width()

    win._stop_background_workers()
    win.close()

def test_ctrl_a_selects_all_even_from_empty_search() -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from ahswar.core.settings import AppSettings
    from ahswar.ui.window import AhswarWindow

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    arena = ArenaBuilder()
    d0 = arena.get_or_add_dir(r"C:\Test")
    for i in range(100):
        arena.append_item(d0, f"folder_{i}", True, -1, 1700000000)
    win._index.replace_from_arena(arena, "Test", ("C:\\",), 0.1)
    win._run_search()
    win.show()
    app.processEvents()

    win._search_input.setFocus()
    app.processEvents()
    QTest.keyClick(win._search_input, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
    app.processEvents()
    assert win._selected_count() == 100
    assert "100 objects selected" in win._count_label.text()

    win._index.upsert_path(r"C:\Test\bg_temp.log", is_dir=False, size=12, mtime=1700000100.0)
    win._on_live_refresh_timeout()
    app.processEvents()
    assert win._selected_count() == 100

    win._table.clearSelection()
    win._table.selectRow(5)
    app.processEvents()
    kept_id = win._model.row_item_id(5)
    win._index.upsert_path(r"C:\Test\folder_new", is_dir=True, size=-1, mtime=1700000200.0)
    win._on_live_refresh_timeout()
    for _ in range(25):
        app.processEvents()
        if win._model.result_count() == 101:
            break
        time.sleep(0.02)
    assert win._selected_count() == 1
    assert win._model.row_item_id(win._selected_rows()[0]) == kept_id

    win._stop_background_workers()
    win.close()

def test_ctrl_a_large_table_virtual_selection_and_scroll() -> None:
    from PyQt6.QtCore import QPoint, Qt
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    from ahswar.core.settings import AppSettings
    from ahswar.ui.window import AhswarWindow

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    arena = ArenaBuilder()
    d0 = arena.get_or_add_dir(r"C:\Bulk")
    for i in range(50000):
        arena.append_item(d0, f"folder_{i:05d}", True, -1, 1700000000)
    win._index.replace_from_arena(arena, "Bulk", ("C:\\",), 0.1)
    win._run_search()
    win.resize(900, 600)
    win.show()
    app.processEvents()

    t0 = time.perf_counter()
    win._select_all_table()
    app.processEvents()
    select_ms = (time.perf_counter() - t0) * 1000.0

    assert win._all_selected is True
    assert win._selected_count() == 50000
    assert win._table.selectionModel().hasSelection() is False
    assert "50,000 objects selected" in win._count_label.text()
    assert select_ms < 500.0

    sb = win._table.verticalScrollBar()
    t1 = time.perf_counter()
    for step in range(1, 11):
        sb.setValue(step * 500)
        app.processEvents()
    scroll_ms = (time.perf_counter() - t1) * 1000.0
    assert scroll_ms < 800.0
    assert sb.value() == 5000

    QTest.mouseClick(win._table.viewport(), Qt.MouseButton.LeftButton, pos=QPoint(40, 30))
    app.processEvents()
    assert win._all_selected is False
    assert win._selected_count() == 1

    win._stop_background_workers()
    win.close()

def test_ntfs_batch_append_and_nonblocking_hydrator(tmp_path: Path) -> None:
    from array import array
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    from ahswar.ui.model import ResultsTableModel

    f1 = tmp_path / "alpha.exe"
    f1.write_bytes(b"MZ" + b"\x00" * 510)
    f2 = tmp_path / "notes.TXT"
    f2.write_text("hello", encoding="utf-8")

    arena = ArenaBuilder()
    did = arena.get_or_add_dir(str(tmp_path))
    frn_map = {100: did}
    raw = bytearray()
    offs = array("I", [0])
    pfrns = array("Q")
    for name in ("alpha.exe", "notes.TXT"):
        b = name.encode("utf-16-le")
        raw.extend(b)
        offs.append(len(raw))
        pfrns.append(100)
    arena.append_ntfs_files(frn_map, pfrns, raw, offs)

    idx = FileIndex()
    idx.replace_from_arena(arena, "NTFS MFT Turbo", ("C:\\",), 0.1)
    assert idx.count == 2
    assert idx.get_name(0) == "alpha.exe"
    assert idx.get_ext(0) == "exe"
    assert idx.get_ext(1) == "txt"

    app = QApplication.instance() or QApplication([])
    model = ResultsTableModel(idx)
    model.set_results(array("I", [0, 1]))
    assert model.data(model.index(0, 2), Qt.ItemDataRole.DisplayRole) == ""
    assert model.data(model.index(1, 2), Qt.ItemDataRole.DisplayRole) == ""
    for _ in range(40):
        app.processEvents()
        if (
            model.data(model.index(0, 2), Qt.ItemDataRole.DisplayRole) != ""
            and model.data(model.index(1, 2), Qt.ItemDataRole.DisplayRole) != ""
        ):
            break
        time.sleep(0.01)
    assert model.data(model.index(0, 2), Qt.ItemDataRole.DisplayRole) == "512 B"
    assert model.data(model.index(1, 2), Qt.ItemDataRole.DisplayRole) == "5 B"
    model.stop_workers()

def test_search_releases_lock_between_chunks() -> None:
    import threading

    arena = ArenaBuilder()
    d0 = arena.get_or_add_dir(r"C:\BulkLock")
    for i in range(60000):
        arena.append_item(d0, f"alpha_{i:05d}.dat", False, 10, 1700000000)
    idx = FileIndex()
    idx.replace_from_arena(arena, "Test", ("C:\\",), 0.1)

    max_wait_ms = 0.0
    done = threading.Event()

    def probe_lock() -> None:
        nonlocal max_wait_ms
        while not done.is_set():
            t0 = time.perf_counter()
            with idx.lock:
                dt = (time.perf_counter() - t0) * 1000.0
                if dt > max_wait_ms:
                    max_wait_ms = dt
            time.sleep(0.001)

    pt = threading.Thread(target=probe_lock, daemon=True)
    pt.start()
    res = execute_search(idx, SearchOptions(query="a"))
    done.set()
    pt.join(timeout=1.0)
    assert res is not None and len(res) == 60000
    assert max_wait_ms < 250.0

def test_native_pack_files_and_c_sort_parity(tmp_path: Path) -> None:
    from array import array
    import ctypes
    from ahswar.core._native import native_dll

    assert native_dll is not None

    d_main = tmp_path / "Main"
    d_sub = tmp_path / "SubDir"
    names = ["Beta.EXE", "alpha.txt", ".gitignore", "file.", "Zebra_کوردی.pdf", "doc_A.txt"]

    a_py = ArenaBuilder()
    did_py_m = a_py.get_or_add_dir(str(d_main))
    did_py_s = a_py.get_or_add_dir(str(d_sub))

    a_c = ArenaBuilder()
    did_c_m = a_c.get_or_add_dir(str(d_main))
    did_c_s = a_c.get_or_add_dir(str(d_sub))
    a_py.append_item(did_py_m, "SubDir", True, -1, 0)
    a_c.append_item(did_c_m, "SubDir", True, -1, 0)

    raw = bytearray()
    offs = array("I", [0])
    pfrns = array("Q")
    for i, nm in enumerate(names):
        b = nm.encode("utf-16-le")
        raw.extend(b)
        offs.append(len(raw))
        pfrns.append(200 if i % 2 else 100)
    raw.extend("skipme.txt".encode("utf-16-le"))
    offs.append(len(raw))
    pfrns.append(999)

    a_py.append_ntfs_files({100: did_py_m, 200: did_py_s}, pfrns, raw, offs)

    frn_arr = array("Q", [100, 200])
    did_arr = array("I", [did_c_m, did_c_s])
    init_exts = ("\x00".join(a_c.ext_table) + "\x00").encode("utf-8")
    res_ptr = native_dll.ntfs_pack_raw_files(
        (ctypes.c_uint64 * len(pfrns)).from_buffer(pfrns),
        (ctypes.c_ubyte * len(raw)).from_buffer(raw),
        (ctypes.c_uint32 * len(offs)).from_buffer(offs),
        len(pfrns),
        (ctypes.c_uint64 * 2).from_buffer(frn_arr),
        (ctypes.c_uint32 * 2).from_buffer(did_arr),
        2,
        init_exts,
        len(a_c.ext_table),
        len(a_c.name_blob),
        len(a_c.name_lower_blob),
    )
    assert res_ptr
    try:
        a_c.append_ntfs_packed(res_ptr.contents)
    finally:
        native_dll.ntfs_pack_free(res_ptr)

    assert a_c.name_blob == a_py.name_blob
    assert a_c.name_offs == a_py.name_offs
    assert a_c.name_lower_blob == a_py.name_lower_blob
    assert a_c.name_lower_offs == a_py.name_lower_offs
    assert a_c.dir_ids == a_py.dir_ids
    assert a_c.flags == a_py.flags
    assert [a_c.ext_table[e] for e in a_c.ext_ids] == [a_py.ext_table[e] for e in a_py.ext_ids]

    idx = FileIndex()
    idx.replace_from_arena(a_c, "Test", ("C:\\",), 0.1)
    with idx.lock:
        for i in range(1, idx.count):
            idx.sizes[i] = (idx.count - i) * 100
            idx.mtimes[i] = 1700000000 + i * 50

    dirs_enc = [d.lower().encode("utf-8") for d in idx.dirs]
    b_dirs = b"".join(dirs_enc)
    doffs = array("I", [0])
    pos = 0
    for de in dirs_enc:
        pos += len(de)
        doffs.append(pos)

    for col in range(4):
        for rev in (False, True):
            rows_c = array("I", range(idx.count))
            cancel = ctypes.c_int32(0)
            rc = native_dll.ahswar_sort_rows(
                (ctypes.c_uint32 * len(rows_c)).from_buffer(rows_c),
                len(rows_c),
                col,
                1 if rev else 0,
                bytes(idx.flags),
                bytes(idx.name_lower_blob),
                bytes(idx.name_lower_offs),
                bytes(idx.dir_ids),
                b_dirs,
                bytes(doffs),
                bytes(idx.sizes),
                bytes(idx.mtimes),
                ctypes.byref(cancel),
            )
            assert rc == 0

            def py_key(i: int):
                if col == 0:
                    return (0 if idx.is_dir(i) else 1, idx.get_name_lower(i).encode("utf-8"))
                if col == 1:
                    return (idx.get_dir(i).lower().encode("utf-8"), idx.get_name_lower(i).encode("utf-8"))
                if col == 2:
                    return -1 if idx.is_dir(i) else idx.sizes[i]
                return idx.mtimes[i]

            rows_py = array("I", sorted(range(idx.count), key=lambda i: (py_key(i), i), reverse=rev))
            assert rows_c == rows_py

def test_metadata_search_lock_safety_and_negation(tmp_path: Path) -> None:
    import threading

    good = tmp_path / "real.bin"
    good.write_bytes(b"123456")

    arena = ArenaBuilder()
    did = arena.get_or_add_dir(str(tmp_path))
    arena.append_item(did, "real.bin", False, -1, 0.0)
    arena.append_item(did, "ghost_missing.bin", False, -1, 0.0)
    idx = FileIndex()
    idx.replace_from_arena(arena, "NTFS MFT Turbo", ("C:\\",), 0.1)

    stop = threading.Event()

    def writer() -> None:
        n = 0
        while not stop.is_set() and n < 50:
            idx.upsert_path(str(tmp_path / f"live_{n}.tmp"), is_dir=False, size=2, mtime=1700000100.0)
            n += 1
            time.sleep(0.001)

    wt = threading.Thread(target=writer, daemon=True)
    wt.start()
    res_pos = execute_search(idx, SearchOptions(query="size:>4b"))
    res_neg = execute_search(idx, SearchOptions(query="!size:>10b file:"))
    stop.set()
    wt.join(timeout=1.0)

    assert [idx.get_name(i) for i in res_pos] == ["real.bin"]
    neg_names = {idx.get_name(i) for i in res_neg}
    assert "real.bin" in neg_names
    assert "ghost_missing.bin" not in neg_names

def test_sort_preserves_selection_and_scroll_icon_queue(tmp_path: Path) -> None:
    from PyQt6.QtCore import Qt
    from PyQt6.QtWidgets import QApplication
    from ahswar.core.settings import AppSettings
    from ahswar.ui.window import AhswarWindow

    exe_file = tmp_path / "tool.exe"
    exe_file.write_bytes(b"MZ" + b"\x00" * 64)

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    arena = ArenaBuilder()
    did = arena.get_or_add_dir(str(tmp_path))
    arena.append_item(did, "z_last.txt", False, 10, 1700000000)
    arena.append_item(did, "a_first.txt", False, 999, 1700000100)
    arena.append_item(did, "tool.exe", False, 500, 1700000200)
    win._index.replace_from_arena(arena, "Test", ("C:\\",), 0.1)
    win._model.set_results([0, 1, 2])
    win.resize(900, 500)
    win.show()
    app.processEvents()

    win._model.data(win._model.index(2, 0), Qt.ItemDataRole.DecorationRole)
    assert len(win._model._icon_queue) == 1
    win._model.defer_file_icons(5)
    assert len(win._model._icon_queue) == 1

    win._table.selectRow(1)
    app.processEvents()
    assert win._selected_count() == 1
    win._model.sort(2, Qt.SortOrder.DescendingOrder)
    for _ in range(40):
        app.processEvents()
        if win._model.row_item_id(0) == 1:
            break
        time.sleep(0.01)

    assert win._model.row_item_id(0) == 1
    assert win._selected_count() == 1
    assert win._model.row_item_id(win._selected_rows()[0]) == 1

    from PyQt6.QtCore import QEvent, QPoint, QPointF
    from PyQt6.QtGui import QHoverEvent
    from PyQt6.QtTest import QTest

    win.resize(1300, 600)
    app.processEvents()
    hdr = win._table.horizontalHeader()
    hv = hdr.viewport()
    y = hv.height() // 2

    w0 = [win._table.columnWidth(c) for c in range(4)]
    div0 = hdr.sectionViewportPosition(0) + w0[0]
    QTest.mousePress(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div0, y))
    QTest.mouseMove(hv, QPoint(div0 + 180, y))
    QTest.mouseRelease(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div0 + 180, y))
    app.processEvents()
    w1 = [win._table.columnWidth(c) for c in range(4)]
    assert w1[0] == w0[0] + 180
    assert w1[1] == w0[1] - 180
    assert w1[2] == w0[2]
    assert w1[3] == w0[3]
    assert win._table.horizontalScrollBar().value() == 0

    div1 = hdr.sectionViewportPosition(1) + w1[1]
    QTest.mousePress(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div1, y))
    QTest.mouseMove(hv, QPoint(div1 - 120, y))
    QTest.mouseRelease(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(div1 - 120, y))
    app.processEvents()
    w2 = [win._table.columnWidth(c) for c in range(4)]
    assert w2[0] == w1[0]
    assert w2[1] == w1[1] - 120
    assert w2[2] == w1[2] + 120
    assert w2[3] == w1[3]

    win.resize(500, 400)
    app.processEvents()
    assert sum(win._table.columnWidth(c) for c in range(4)) == win._table.viewport().width()
    win.resize(1300, 600)
    app.processEvents()
    w3 = [win._table.columnWidth(c) for c in range(4)]
    assert w3 == w2

    inner_x = hdr.sectionViewportPosition(2) + hdr.sectionSize(2)
    outer_x = hdr.sectionViewportPosition(3) + hdr.sectionSize(3) - 1
    QTest.mouseMove(hv, QPoint(inner_x, y))
    app.processEvents()
    assert hdr.cursor().shape() == Qt.CursorShape.SplitHCursor
    for dx in range(-20, 8):
        QTest.mouseMove(hv, QPoint(outer_x + dx, y))
        app.processEvents()
        assert hdr.cursor().shape() != Qt.CursorShape.SplitHCursor
    he = QHoverEvent(QEvent.Type.HoverEnter, QPointF(float(outer_x), float(y)), QPointF(float(outer_x), float(y)), QPointF(float(outer_x + 12), float(y)))
    QApplication.sendEvent(hv, he)
    assert hdr.cursor().shape() != Qt.CursorShape.SplitHCursor
    QTest.mousePress(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(outer_x, y))
    QTest.mouseMove(hv, QPoint(outer_x - 100, y))
    QTest.mouseRelease(hv, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(outer_x - 100, y))
    app.processEvents()
    assert [win._table.columnWidth(c) for c in range(4)] == w3

    win._stop_background_workers()
    win.close()

def test_live_struct_bump_dir_children_and_copy(tmp_path: Path) -> None:
    from PyQt6.QtWidgets import QApplication
    from ahswar.core.settings import AppSettings
    from ahswar.ui.window import AhswarWindow

    idx = _sample_index()
    assert idx.dir_has_children(r"C:\Projects") is True
    assert idx.dir_has_children(r"C:\Users\Alex\Desktop\Docs") is False

    sv_before = idx.struct_version
    assert idx.upsert_path(r"C:\Projects\main.py", is_dir=False, size=2048, mtime=1800000000.0)
    assert idx.struct_version == sv_before + 1

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    arena = ArenaBuilder()
    did = arena.get_or_add_dir(str(tmp_path))
    arena.append_item(did, "alpha.txt", False, 123, 1700000000)
    win._index.replace_from_arena(arena, "Test", ("C:\\",), 0.1)
    win._model.set_results([0])
    assert win._model.row_size_text(0) == "123 B"

    win._table.selectRow(0)
    app.processEvents()
    assert win._extract_selected_strings("name") == ["alpha.txt"]
    assert win._extract_selected_strings("dir") == [str(tmp_path)]

    win._stop_background_workers()
    win.close()

def test_consume_native_ctx_full_ntfs_dir_and_file_pipeline() -> None:
    from array import array
    import ctypes
    from ahswar.core._native import native_dll
    from ahswar.core.ntfs import _consume_native_ctx

    assert native_dll is not None
    root_frn = 5
    dir_specs = [
        (10, root_frn, "Projects"),
        (11, 10, "App_Folder_α"),
        (12, 10, "node_modules"),
    ]
    d_frns = array("Q", [x[0] for x in dir_specs])
    d_pfrns = array("Q", [x[1] for x in dir_specs])
    d_wbuf = bytearray()
    d_offs = array("I", [0])
    wpos = 0
    for _, _, nm in dir_specs:
        enc = nm.encode("utf-16-le")
        d_wbuf.extend(enc)
        wpos += len(enc) // 2
        d_offs.append(wpos)

    file_specs = [
        (10, "readme.md"),
        (11, "run_ümlaut.EXE"),
        (12, "ignored_dep.js"),
    ]
    f_pfrns = array("Q", [x[0] for x in file_specs])
    f_raw = bytearray()
    f_offs = array("I", [0])
    for _, nm in file_specs:
        f_raw.extend(nm.encode("utf-16-le"))
        f_offs.append(len(f_raw))

    ctx = native_dll.ntfs_scan_open_mem(
        (ctypes.c_uint64 * len(d_frns)).from_buffer(d_frns),
        (ctypes.c_uint64 * len(d_pfrns)).from_buffer(d_pfrns),
        (ctypes.c_ubyte * len(d_wbuf)).from_buffer(d_wbuf),
        (ctypes.c_uint32 * len(d_offs)).from_buffer(d_offs),
        len(d_frns),
        (ctypes.c_uint64 * len(f_pfrns)).from_buffer(f_pfrns),
        (ctypes.c_ubyte * len(f_raw)).from_buffer(f_raw),
        (ctypes.c_uint32 * len(f_offs)).from_buffer(f_offs),
        len(f_pfrns),
    )
    assert ctx
    arena = ArenaBuilder()
    try:
        frn_map = _consume_native_ctx(ctx, arena, "C:\\", root_frn, ["node_modules"], len(f_pfrns))
    finally:
        native_dll.ntfs_scan_close(ctx)

    assert frn_map is not None
    assert 12 not in frn_map
    idx = FileIndex()
    idx.replace_from_arena(arena, "NTFS MFT Turbo", ("C:\\",), 0.1)
    names = {idx.get_name(i) for i in range(idx.count)}
    assert names == {"Projects", "App_Folder_α", "readme.md", "run_ümlaut.EXE"}
    assert "ignored_dep.js" not in names

def test_db_save_concurrent_struct_change_and_recovery(tmp_path: Path, monkeypatch) -> None:
    import struct
    from ahswar.core import db as db_mod

    idx = _sample_index()
    db_file = tmp_path / "test_ahswar.db"
    orig_copy = db_mod._copy_section
    injected = {"done": False}

    def mutating_copy(index, start_arena_ver, start_struct_ver, sec_idx):
        res = orig_copy(index, start_arena_ver, start_struct_ver, sec_idx)
        if not injected["done"] and sec_idx == 2:
            injected["done"] = True
            index.upsert_path(r"C:\Projects\concurrent.txt", is_dir=False, size=99, mtime=1800000100.0)
        return res

    monkeypatch.setattr(db_mod, "_copy_section", mutating_copy)
    assert db_mod.save_index(idx, db_file) is True
    assert injected["done"] is True

    loaded = FileIndex()
    assert db_mod.load_index(loaded, db_file) is True
    assert loaded.count == idx.count

    raw = bytearray(db_file.read_bytes())
    struct.pack_into("<I", raw, 8, loaded.count - 1)
    db_file.write_bytes(raw)
    healed = FileIndex()
    assert db_mod.load_index(healed, db_file) is True
    assert healed.count == idx.count

def test_relative_dm_parent_depth_len_and_validation() -> None:
    import datetime as dt
    from ahswar.core.query import validate_search_query

    idx = FileIndex()
    now_dt = dt.datetime.now()
    now_ts = now_dt.timestamp()
    three_days_ago = now_ts - 3 * 86400
    first_of_month = now_dt.replace(day=1, hour=12, minute=0, second=0, microsecond=0)
    last_month_dt = (first_of_month - dt.timedelta(days=1)).replace(day=15)
    old_ts = (first_of_month - dt.timedelta(days=400)).timestamp()
    arena = ArenaBuilder()
    d_root = arena.get_or_add_dir(r"C:\\")
    d_proj = arena.get_or_add_dir(r"C:\Projects")
    d_deep = arena.get_or_add_dir(r"C:\Projects\sub\nested")

    arena.append_item(d_root, "boot.ini", False, 10, three_days_ago)
    arena.append_item(d_proj, "alpha.py", False, 100, now_ts - 3600)
    arena.append_item(d_deep, "very_long_filename_report.pdf", False, 2048, last_month_dt.timestamp())
    arena.append_item(d_root, "archive.bak", False, 50, old_ts)
    idx.replace_from_arena(arena, "Test", ("C:\\",), 0.01)

    assert [idx.get_name(i) for i in execute_search(idx, SearchOptions(query="dm:last24h"))] == ["alpha.py"]
    assert {idx.get_name(i) for i in execute_search(idx, SearchOptions(query="dm:last7d"))} == {
        "boot.ini",
        "alpha.py",
    }
    last_m_names = {idx.get_name(i) for i in execute_search(idx, SearchOptions(query="dm:lastmonth"))}
    assert "very_long_filename_report.pdf" in last_m_names
    assert "alpha.py" not in last_m_names
    assert "archive.bak" not in last_m_names
    ym = last_month_dt.strftime("%Y-%m")
    assert "very_long_filename_report.pdf" in {
        idx.get_name(i) for i in execute_search(idx, SearchOptions(query=f"dm:{ym}"))
    }

    assert [idx.get_name(i) for i in execute_search(idx, SearchOptions(query="parent:nested"))] == [
        "very_long_filename_report.pdf"
    ]
    assert [idx.get_name(i) for i in execute_search(idx, SearchOptions(query="parent:proj*"))] == ["alpha.py"]
    assert {idx.get_name(i) for i in execute_search(idx, SearchOptions(query="depth:0"))} == {
        "boot.ini",
        "archive.bak",
    }
    assert [idx.get_name(i) for i in execute_search(idx, SearchOptions(query="depth:>=2"))] == [
        "very_long_filename_report.pdf"
    ]
    assert {idx.get_name(i) for i in execute_search(idx, SearchOptions(query="!depth:>1"))} == {
        "boot.ini",
        "alpha.py",
        "archive.bak",
    }
    assert [idx.get_name(i) for i in execute_search(idx, SearchOptions(query="len:>20"))] == [
        "very_long_filename_report.pdf"
    ]

    assert validate_search_query(SearchOptions(query="[unclosed", use_regex=True)) is not None
    assert validate_search_query(SearchOptions(query="regex:[bad")) is not None
    assert validate_search_query(SearchOptions(query="^alpha\\.py$", use_regex=True)) is None

def test_export_csv_efu_and_json_and_ui_status(tmp_path: Path) -> None:
    import csv
    import json
    from PyQt6.QtWidgets import QApplication
    from ahswar.core.export import export_search_results
    from ahswar.ui.window import AhswarWindow

    idx = _sample_index()
    rows = list(execute_search(idx, SearchOptions(query="main.py|Docs")) or [])

    csv_file = tmp_path / "out.csv"
    efu_file = tmp_path / "out.efu"
    json_file = tmp_path / "out.json"
    empty_json = tmp_path / "empty.json"

    assert export_search_results(idx, rows, csv_file) == 2
    assert export_search_results(idx, rows, efu_file) == 2
    assert export_search_results(idx, rows, json_file) == 2
    assert export_search_results(idx, [], empty_json) == 0

    with csv_file.open("r", encoding="utf-8", newline="") as fp:
        csv_rows = list(csv.reader(fp))
    assert csv_rows[0] == ["Name", "Path", "Size", "Date Modified"]
    assert len(csv_rows) == 3

    with efu_file.open("r", encoding="utf-8", newline="") as fp:
        efu_rows = list(csv.reader(fp))
    assert efu_rows[0] == ["Filename", "Size", "Date Modified", "Date Created", "Attributes"]
    assert efu_rows[2][1] == "" and efu_rows[2][4] == "16"

    parsed = json.loads(json_file.read_text(encoding="utf-8"))
    assert len(parsed) == 2
    assert parsed[0]["name"] == "main.py" and parsed[0]["is_dir"] is False
    assert parsed[1]["name"] == "Docs" and parsed[1]["size"] is None
    assert json.loads(empty_json.read_text(encoding="utf-8")) == []

    app = QApplication.instance() or QApplication([])
    win = AhswarWindow(AppSettings(drives=[]))
    win._index.replace_from_arena(ArenaBuilder(), "Test", ("C:\\",), 0.1)
    win._settings.use_regex = True
    win._search_input.setText("[broken")
    win._run_search()
    assert win._count_label.text().startswith("Invalid regex:")
    win._stop_background_workers()
    win.close()
