from __future__ import annotations

import csv
import gc
import os
import threading
import time

from PyQt6.QtCore import QEvent, QItemSelection, QItemSelectionModel, QRect, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QKeySequence, QShortcut
from PyQt6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollBar,
    QStatusBar,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionSlider,
    QStyleOptionViewItem,
    QSystemTrayIcon,
    QTableView,
    QVBoxLayout,
    QWidget,
)

from .. import __app_name__, __tagline__, __version__
from ..core.db import load_index, save_index
from ..core.models import FileIndex
from ..core.ntfs import UsnJournalWatcher, scan_ntfs_drives
from ..core.query import FILTERS, SearchOptions, execute_search
from ..core.scanner import DirectoryChangesWatcher, scan_drives_fast
from ..core.settings import AppSettings
from ..core.win32 import (
    apply_dark_titlebar,
    is_admin,
    open_in_explorer,
    open_item,
    open_terminal_here,
    relaunch_as_admin,
    send_to_recycle_bin,
    show_properties,
    trim_process_memory,
)
from .icons import create_app_icon
from .model import ResultsTableModel
from .settings import SettingsDialog
from .theme import build_stylesheet

class JumpScrollBar(QScrollBar):

    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self._jump_dragging = False

    def _jump_to_pos(self, pos) -> None:
        opt = QStyleOptionSlider()
        self.initStyleOption(opt)
        groove = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar, opt, QStyle.SubControl.SC_ScrollBarGroove, self
        )
        slider = self.style().subControlRect(
            QStyle.ComplexControl.CC_ScrollBar, opt, QStyle.SubControl.SC_ScrollBarSlider, self
        )
        if self.orientation() == Qt.Orientation.Vertical:
            slider_len = slider.height()
            usable = max(1, groove.height() - slider_len)
            click_pos = int(pos.y()) - groove.y() - (slider_len // 2)
        else:
            slider_len = slider.width()
            usable = max(1, groove.width() - slider_len)
            click_pos = int(pos.x()) - groove.x() - (slider_len // 2)
        val = QStyle.sliderValueFromPosition(self.minimum(), self.maximum(), click_pos, usable, opt.upsideDown)
        self.setSliderPosition(val)
        self.setValue(val)

    def mousePressEvent(self, event) -> None:
        is_shift_left = (
            event.button() == Qt.MouseButton.LeftButton
            and bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
        )
        is_middle = event.button() == Qt.MouseButton.MiddleButton
        if is_shift_left or is_middle:
            self._jump_dragging = True
            self.setSliderDown(True)
            self._jump_to_pos(event.position())
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._jump_dragging:
            self._jump_to_pos(event.position())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._jump_dragging:
            self._jump_dragging = False
            self.setSliderDown(False)
            event.accept()
            return
        super().mouseReleaseEvent(event)

class AhswarHeader(QHeaderView):
    columnsAdjusted = pyqtSignal()

    def __init__(self, orientation: Qt.Orientation, parent=None) -> None:
        super().__init__(orientation, parent)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self._drag: tuple[int, int, float, int, int] | None = None
        self._min_widths = (80, 140, 65, 110)

    def _divider_at(self, x: float) -> int | None:
        cnt = self.count()
        for vis in range(cnt - 1):
            col = self.logicalIndex(vis)
            if col < 0:
                continue
            edge = self.sectionViewportPosition(col) + self.sectionSize(col)
            if abs(x - edge) <= 6.0:
                return vis
        return None

    def _sync_cursor(self, x: float) -> None:
        if self._drag is not None or self._divider_at(x) is not None:
            self.setCursor(Qt.CursorShape.SplitHCursor)
            self.viewport().setCursor(Qt.CursorShape.SplitHCursor)
        else:
            self.unsetCursor()
            self.viewport().unsetCursor()

    def viewportEvent(self, event) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.HoverEnter, QEvent.Type.HoverMove, QEvent.Type.Enter):
            if hasattr(event, "position"):
                self._sync_cursor(event.position().x())
        elif etype in (QEvent.Type.HoverLeave, QEvent.Type.Leave) and self._drag is None:
            self.unsetCursor()
            self.viewport().unsetCursor()
        return super().viewportEvent(event)

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._drag is not None:
            if not (event.buttons() & Qt.MouseButton.LeftButton):
                self._drag = None
                self._sync_cursor(x)
                event.accept()
                return
            left_col, right_col, start_x, start_lw, start_rw = self._drag
            pair = start_lw + start_rw
            min_l = self._min_widths[left_col] if 0 <= left_col < len(self._min_widths) else 55
            min_r = self._min_widths[right_col] if 0 <= right_col < len(self._min_widths) else 55
            if pair < min_l + min_r:
                min_l = max(40, pair // 2)
                min_r = pair - min_l
            dx = round(x - start_x)
            new_l = max(min_l, min(pair - min_r, start_lw + dx))
            new_r = pair - new_l
            if self.sectionSize(left_col) != new_l or self.sectionSize(right_col) != new_r:
                self.resizeSection(left_col, new_l)
                self.resizeSection(right_col, new_r)
                self.columnsAdjusted.emit()
            event.accept()
            return
        self._sync_cursor(x)
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            x = event.position().x()
            vis = self._divider_at(x)
            if vis is not None:
                left_col = self.logicalIndex(vis)
                right_col = self.logicalIndex(vis + 1)
                if left_col >= 0 and right_col >= 0:
                    self._drag = (
                        left_col,
                        right_col,
                        x,
                        self.sectionSize(left_col),
                        self.sectionSize(right_col),
                    )
                    self.setCursor(Qt.CursorShape.SplitHCursor)
                    self.viewport().setCursor(Qt.CursorShape.SplitHCursor)
                    event.accept()
                    return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is not None and event.button() == Qt.MouseButton.LeftButton:
            self._drag = None
            self._sync_cursor(event.position().x())
            self.columnsAdjusted.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if self._divider_at(event.position().x()) is not None:
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

class EverythingItemDelegate(QStyledItemDelegate):

    def __init__(self, accent_hex: str = "#662D91", parent=None) -> None:
        super().__init__(parent)
        self.all_selected: bool = False
        self._accent = QColor(accent_hex) if QColor(accent_hex).isValid() else QColor("#662D91")
        self._bg_even = QColor("#09090D")
        self._bg_odd = QColor("#0D0C14")
        self._white = QColor("#FFFFFF")

    def set_accent(self, accent_hex: str) -> None:
        if QColor(accent_hex).isValid():
            self._accent = QColor(accent_hex)

    def paint(self, painter, option: QStyleOptionViewItem, index) -> None:
        is_sel = self.all_selected or bool(option.state & QStyle.StateFlag.State_Selected)
        if not is_sel:
            if option.state & QStyle.StateFlag.State_HasFocus:
                opt = QStyleOptionViewItem(option)
                opt.state &= ~QStyle.StateFlag.State_HasFocus
                super().paint(painter, opt, index)
            else:
                super().paint(painter, option, index)
            return

        if index.column() != 0:
            opt = QStyleOptionViewItem(option)
            opt.state &= ~(QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_HasFocus)
            super().paint(painter, opt, index)
            return

        rect = option.rect
        bg = self._bg_odd if (index.row() & 1) else self._bg_even
        painter.save()
        painter.fillRect(rect, bg)

        icon = index.data(Qt.ItemDataRole.DecorationRole)
        x = rect.x() + 6
        if isinstance(icon, QIcon) and not icon.isNull():
            sz = 16
            iy = rect.y() + (rect.height() - sz) // 2
            icon.paint(painter, x, iy, sz, sz)
            x += sz + 6

        text = index.data(Qt.ItemDataRole.DisplayRole) or ""
        avail_w = max(10, rect.right() - x - 4)
        elided = option.fontMetrics.elidedText(text, Qt.TextElideMode.ElideRight, avail_w)
        tw = min(avail_w, option.fontMetrics.horizontalAdvance(elided) + 8)
        pill = QRect(x - 2, rect.y() + 1, max(12, tw), max(12, rect.height() - 2))
        painter.fillRect(pill, self._accent)
        painter.setPen(self._white)
        painter.setFont(option.font)
        painter.drawText(QRect(x + 2, rect.y(), avail_w, rect.height()), int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter), elided)
        painter.restore()

class AhswarWindow(QMainWindow):
    _scan_progress_sig = pyqtSignal(int, str)
    _scan_finished_sig = pyqtSignal(object, float, str)
    _scan_failed_sig = pyqtSignal(str)
    _cache_loaded_sig = pyqtSignal(bool)
    _search_results_sig = pyqtSignal(int, int, object, object, float)
    _live_changed_sig = pyqtSignal()
    _rescan_sig = pyqtSignal(int, bool)
    _save_error_sig = pyqtSignal(str)

    def __init__(self, settings: AppSettings, force_scan: bool = False) -> None:
        super().__init__()
        self._settings = settings
        self._force_scan = force_scan
        self._ipc_server = None
        self._ipc_pipe_name = ""
        self._index = FileIndex()
        self._model = ResultsTableModel(self._index)
        self._watcher: DirectoryChangesWatcher | UsnJournalWatcher | None = None
        self._scan_cancel = threading.Event()
        self._is_scanning = False
        self._last_search_ms = 0.0
        self._allow_real_quit = False
        self._last_table_width: int = 0
        self._col_targets: list[int] = [280, 510, 110, 160]
        self._col_fit_timer = QTimer(self)
        self._col_fit_timer.setSingleShot(True)
        self._col_fit_timer.timeout.connect(self._fit_columns_to_viewport)
        self._last_saved_state: tuple[int, int] | None = None
        self._sort_restore_state: tuple[bool, set[int], int] | None = None
        self._last_rendered_opts: SearchOptions | None = None
        self._last_folder_version: int = -1
        self._last_struct_version: int = -1
        self._all_selected: bool = False

        self._search_cond = threading.Condition()
        self._search_gen = 0
        self._pending_search: tuple[int, SearchOptions] | None = None
        self._search_stop = False

        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.timeout.connect(self._dispatch_async_search)

        self._live_refresh_timer = QTimer(self)
        self._live_refresh_timer.setSingleShot(True)
        self._live_refresh_timer.timeout.connect(self._on_live_refresh_timeout)

        self._scan_progress_sig.connect(self._on_scan_progress)
        self._scan_finished_sig.connect(self._on_scan_finished)
        self._scan_failed_sig.connect(self._on_scan_failed)
        self._cache_loaded_sig.connect(self._on_cache_loaded)
        self._search_results_sig.connect(self._on_search_results)
        self._live_changed_sig.connect(self._schedule_live_refresh)
        self._rescan_sig.connect(self._rescan_current_arena)
        self._save_error_sig.connect(self._on_save_error)
        self._model._sort_applying_sig.connect(self._on_before_sort_apply)
        self._model._sort_applied_sig.connect(self._on_after_sort_apply)

        self._search_thread = threading.Thread(target=self._search_worker_loop, daemon=True, name="AhswarSearch")
        self._search_thread.start()

        self.setWindowTitle(__app_name__)
        self.resize(1060, 680)
        self._apply_theme()
        self._build_menu()
        self._build_ui()
        self._build_tray()
        self._setup_shortcuts()

        QTimer.singleShot(20, self._bootstrap_index)

    def _apply_theme(self) -> None:
        app = QApplication.instance()
        icon = create_app_icon(self._settings.accent_color)
        self.setWindowIcon(icon)
        apply_dark_titlebar(int(self.winId()), self._settings.accent_color)
        if app is not None:
            app.setWindowIcon(icon)
            app.setStyleSheet(build_stylesheet(self._settings.accent_color))
        if hasattr(self, "_item_delegate"):
            self._item_delegate.set_accent(self._settings.accent_color)
            self._table.viewport().update()
        if hasattr(self, "_tray"):
            self._tray.setIcon(icon)

    def _build_menu(self) -> None:
        mb = self.menuBar()

        file_menu = mb.addMenu("&File")
        rescan_act = QAction("Rebuild Index", self)
        rescan_act.setShortcut(QKeySequence("F5"))
        rescan_act.triggered.connect(self.start_full_scan)
        file_menu.addAction(rescan_act)

        export_act = QAction("Export Results (CSV / EFU)...", self)
        export_act.setShortcut(QKeySequence("Ctrl+E"))
        export_act.triggered.connect(self._export_results)
        file_menu.addAction(export_act)

        file_menu.addSeparator()
        exit_act = QAction("E&xit", self)
        exit_act.setShortcut(QKeySequence("Ctrl+Q"))
        exit_act.triggered.connect(self._quit_app)
        file_menu.addAction(exit_act)

        edit_menu = mb.addMenu("&Edit")
        copy_path_act = QAction("Copy Full Path", self)
        copy_path_act.setShortcut(QKeySequence("Ctrl+Shift+C"))
        copy_path_act.triggered.connect(self._copy_selected_paths)
        edit_menu.addAction(copy_path_act)

        copy_name_act = QAction("Copy Name", self)
        copy_name_act.triggered.connect(self._copy_selected_names)
        edit_menu.addAction(copy_name_act)

        edit_menu.addSeparator()
        select_all_act = QAction("Select All\tCtrl+A", self)
        select_all_act.triggered.connect(self._select_all_table)
        edit_menu.addAction(select_all_act)

        view_menu = mb.addMenu("&View")
        self._filter_bar_act = QAction("Filter & Search Flags Bar", self, checkable=True)
        self._filter_bar_act.setChecked(self._settings.show_filter_bar)
        self._filter_bar_act.toggled.connect(self._toggle_filter_bar)
        view_menu.addAction(self._filter_bar_act)

        self._status_bar_act = QAction("Status Bar", self, checkable=True)
        self._status_bar_act.setChecked(self._settings.show_status_bar)
        self._status_bar_act.toggled.connect(self._toggle_status_bar)
        view_menu.addAction(self._status_bar_act)

        search_menu = mb.addMenu("&Search")
        self._case_act = QAction("Match Case", self, checkable=True)
        self._case_act.setShortcut(QKeySequence("Ctrl+I"))
        self._case_act.setChecked(self._settings.match_case)
        self._case_act.toggled.connect(lambda v: self._sync_flag("match_case", v))
        search_menu.addAction(self._case_act)

        self._word_act = QAction("Match Whole Word", self, checkable=True)
        self._word_act.setShortcut(QKeySequence("Ctrl+B"))
        self._word_act.setChecked(self._settings.match_whole_word)
        self._word_act.toggled.connect(lambda v: self._sync_flag("match_whole_word", v))
        search_menu.addAction(self._word_act)

        self._path_act = QAction("Match Path", self, checkable=True)
        self._path_act.setShortcut(QKeySequence("Ctrl+U"))
        self._path_act.setChecked(self._settings.match_path)
        self._path_act.toggled.connect(lambda v: self._sync_flag("match_path", v))
        search_menu.addAction(self._path_act)

        self._regex_act = QAction("Enable Regex", self, checkable=True)
        self._regex_act.setShortcut(QKeySequence("Ctrl+R"))
        self._regex_act.setChecked(self._settings.use_regex)
        self._regex_act.toggled.connect(lambda v: self._sync_flag("use_regex", v))
        search_menu.addAction(self._regex_act)

        self._bookmarks_menu = mb.addMenu("&Bookmarks")
        self._rebuild_bookmarks_menu()

        tools_menu = mb.addMenu("&Tools")
        options_act = QAction("Options...", self)
        options_act.setShortcut(QKeySequence("Ctrl+P"))
        options_act.triggered.connect(self._open_settings)
        tools_menu.addAction(options_act)

        if not is_admin():
            tools_menu.addSeparator()
            admin_act = QAction("Relaunch as Admin (NTFS MFT Turbo)", self)
            admin_act.triggered.connect(self._elevate_mode)
            tools_menu.addAction(admin_act)

        help_menu = mb.addMenu("&Help")
        syntax_act = QAction("Search Syntax", self)
        syntax_act.triggered.connect(self._show_syntax)
        help_menu.addAction(syntax_act)

        about_act = QAction("About Ahswar", self)
        about_act.triggered.connect(self._show_about)
        help_menu.addAction(about_act)

    def _build_ui(self) -> None:
        central = QWidget(self)
        self.setCentralWidget(central)
        layout = QVBoxLayout(central)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        bar = QWidget(self)
        bar.setObjectName("SearchBarWrap")
        bar_lay = QHBoxLayout(bar)
        bar_lay.setContentsMargins(8, 6, 8, 6)
        bar_lay.setSpacing(5)

        self._search_input = QLineEdit(self)
        self._search_input.setObjectName("SearchInput")
        self._search_input.setPlaceholderText("Search files and folders...  (e.g. *.py | ext:pdf;docx | size:>10mb | !node_modules)")
        self._search_input.setClearButtonEnabled(True)
        self._search_input.textChanged.connect(self._on_query_edited)
        self._search_input.installEventFilter(self)
        bar_lay.addWidget(self._search_input, stretch=1)

        self._flags_wrap = QWidget(self)
        flags_lay = QHBoxLayout(self._flags_wrap)
        flags_lay.setContentsMargins(0, 0, 0, 0)
        flags_lay.setSpacing(5)

        self._case_btn = self._make_flag_btn("Case", self._settings.match_case, "Match Case (Ctrl+I)", self._case_act)
        self._word_btn = self._make_flag_btn("Word", self._settings.match_whole_word, "Whole Word (Ctrl+B)", self._word_act)
        self._path_btn = self._make_flag_btn("Path", self._settings.match_path, "Match Full Path (Ctrl+U)", self._path_act)
        self._regex_btn = self._make_flag_btn("Regex", self._settings.use_regex, "Regular Expression (Ctrl+R)", self._regex_act)

        for b in (self._case_btn, self._word_btn, self._path_btn, self._regex_btn):
            flags_lay.addWidget(b)

        self._filter_combo = QComboBox(self)
        self._filter_combo.addItems(list(FILTERS.keys()))
        idx = self._filter_combo.findText(self._settings.last_filter)
        if idx >= 0:
            self._filter_combo.setCurrentIndex(idx)
        self._filter_combo.currentTextChanged.connect(self._on_filter_changed)
        flags_lay.addWidget(self._filter_combo)

        self._flags_wrap.setVisible(self._settings.show_filter_bar)
        bar_lay.addWidget(self._flags_wrap)
        layout.addWidget(bar)

        self._table = QTableView(self)
        self._table.setHorizontalHeader(AhswarHeader(Qt.Orientation.Horizontal, self._table))
        self._table.setVerticalScrollBar(JumpScrollBar(Qt.Orientation.Vertical, self._table))
        self._table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._table.setObjectName("ResultsTable")
        self._table.setModel(self._model)
        self._table.setAlternatingRowColors(True)
        self._table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self._table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._table.setShowGrid(False)
        self._table.setSortingEnabled(True)
        self._table.verticalScrollBar().valueChanged.connect(self._model.defer_file_icons)
        self._table.setWordWrap(False)
        self._table.setMouseTracking(False)
        self._table.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, False)
        self._table.verticalHeader().setVisible(False)
        self._table.verticalHeader().setDefaultSectionSize(20)
        self._item_delegate = EverythingItemDelegate(self._settings.accent_color, self._table)
        self._table.setItemDelegate(self._item_delegate)
        if (sel_model := self._table.selectionModel()) is not None:
            sel_model.selectionChanged.connect(self._on_table_selection_changed)
        hdr = self._table.horizontalHeader()
        hdr.setMinimumSectionSize(40)
        hdr.setStretchLastSection(False)
        hdr.setSectionsMovable(True)
        hdr.setSortIndicator(0, Qt.SortOrder.AscendingOrder)
        for col in range(4):
            hdr.setSectionResizeMode(col, QHeaderView.ResizeMode.Fixed)
        self._table.setColumnWidth(0, 280)
        self._table.setColumnWidth(1, 510)
        self._table.setColumnWidth(2, 110)
        self._table.setColumnWidth(3, 160)
        hdr.columnsAdjusted.connect(self._on_columns_adjusted)
        hdr.sectionMoved.connect(lambda *_: self._col_fit_timer.start(0))
        self._table.horizontalScrollBar().valueChanged.connect(self._keep_hscroll_zero)

        self._table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._table.customContextMenuRequested.connect(self._show_context_menu)
        self._table.doubleClicked.connect(self._on_row_activated)
        self._table.installEventFilter(self)
        self._table.viewport().installEventFilter(self)

        layout.addWidget(self._table, stretch=1)

        sb = QStatusBar(self)
        self.setStatusBar(sb)
        self._count_label = QLabel("Loading index...")
        sb.addWidget(self._count_label, stretch=1)

        self._mode_btn = QPushButton("Fast Scan + Live Watch")
        self._mode_btn.setObjectName("ModeBtn")
        self._mode_btn.clicked.connect(self._on_mode_btn_clicked)
        sb.addPermanentWidget(self._mode_btn)
        sb.setVisible(self._settings.show_status_bar)
        self._update_mode_badge()

        self._search_input.setFocus()

    def _make_flag_btn(self, text: str, checked: bool, tooltip: str, paired_action: QAction) -> QPushButton:
        btn = QPushButton(text, self)
        btn.setProperty("class", "FlagBtn")
        btn.setCheckable(True)
        btn.setChecked(checked)
        btn.setToolTip(tooltip)
        btn.toggled.connect(paired_action.setChecked)
        paired_action.toggled.connect(btn.setChecked)
        return btn

    def _build_tray(self) -> None:
        self._tray = QSystemTrayIcon(create_app_icon(self._settings.accent_color), self)
        self._tray.setToolTip(f"{__app_name__} — {__tagline__}")
        menu = QMenu(self)
        show_act = QAction("Open Ahswar", self)
        show_act.triggered.connect(self._restore_from_tray)
        rescan_act = QAction("Rebuild Index", self)
        rescan_act.triggered.connect(self.start_full_scan)
        quit_act = QAction("Exit", self)
        quit_act.triggered.connect(self._quit_app)
        menu.addAction(show_act)
        menu.addAction(rescan_act)
        menu.addSeparator()
        menu.addAction(quit_act)
        self._tray.setContextMenu(menu)
        self._tray.activated.connect(self._on_tray_activated)
        if QSystemTrayIcon.isSystemTrayAvailable():
            self._tray.show()

    def _setup_shortcuts(self) -> None:
        for seq in ("Ctrl+F", "Ctrl+L"):
            sc = QShortcut(QKeySequence(seq), self)
            sc.activated.connect(self._focus_search)

    def _focus_search(self) -> None:
        self._search_input.setFocus()
        self._search_input.selectAll()

    def eventFilter(self, obj, event) -> bool:
        etype = event.type()
        if etype in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if event.key() == Qt.Key.Key_A and (event.modifiers() & Qt.KeyboardModifier.ControlModifier):
                if obj is self._search_input:
                    txt = self._search_input.text()
                    if txt and self._search_input.selectedText() != txt:
                        return False
                if etype == QEvent.Type.ShortcutOverride:
                    event.accept()
                    return True
                self._select_all_table()
                return True
        if etype == QEvent.Type.KeyPress:
            key = event.key()
            mods = event.modifiers()
            if obj is self._search_input:
                if key == Qt.Key.Key_Down and self._model.rowCount() > 0:
                    self._table.setFocus()
                    self._table.selectRow(0)
                    return True
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self._model.rowCount() > 0:
                    if mods & Qt.KeyboardModifier.ControlModifier:
                        self._open_row_in_explorer(0)
                    else:
                        self._open_row_item(0)
                    return True
                if key == Qt.Key.Key_Escape:
                    if self._search_input.text():
                        self._search_input.clear()
                    elif self._settings.minimize_to_tray and self._tray.isVisible():
                        self.hide()
                    return True
            elif obj is self._table:
                if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                    row = 0 if self._all_selected else (rows[0] if (rows := self._selected_rows()) else None)
                    if row is not None:
                        if mods & Qt.KeyboardModifier.ControlModifier:
                            self._open_row_in_explorer(row)
                        elif mods & Qt.KeyboardModifier.AltModifier:
                            self._show_row_properties(row)
                        else:
                            self._open_row_item(row)
                    return True
                if key == Qt.Key.Key_Delete:
                    self._delete_selected()
                    return True
                if key == Qt.Key.Key_Escape:
                    if self._all_selected:
                        self._set_all_selected(False)
                        self._update_status_counts()
                    self._focus_search()
                    return True
                if self._all_selected and key in (
                    Qt.Key.Key_Up,
                    Qt.Key.Key_Down,
                    Qt.Key.Key_PageUp,
                    Qt.Key.Key_PageDown,
                    Qt.Key.Key_Home,
                    Qt.Key.Key_End,
                ):
                    self._set_all_selected(False)
                    self._update_status_counts()
        elif etype == QEvent.Type.MouseButtonPress and self._all_selected and obj is self._table.viewport():
            if event.button() == Qt.MouseButton.LeftButton:
                self._set_all_selected(False)
                self._update_status_counts()
        elif etype == QEvent.Type.Resize and hasattr(self, "_table") and obj is self._table.viewport():
            self._col_fit_timer.start(0)
        return super().eventFilter(obj, event)

    def set_ipc_server(self, server, pipe_name: str) -> None:
        self._ipc_server = server
        self._ipc_pipe_name = pipe_name

    def _bootstrap_index(self) -> None:
        if self._index.count or self._is_scanning or self._scan_cancel.is_set():
            return
        self._update_mode_badge()
        self._count_label.setText("Loading saved index...")

        def loader() -> None:
            loaded = load_index(self._index)
            if loaded:
                self._index.get_folder_ids()
                gc.collect()
            try:
                self._cache_loaded_sig.emit(loaded)
            except RuntimeError:
                pass

        threading.Thread(target=loader, daemon=True, name="AhswarCacheLoader").start()

    def _on_cache_loaded(self, loaded: bool) -> None:
        if loaded:
            with self._index.lock:
                self._last_saved_state = (self._index.arena_version, self._index.generation)
            self._dispatch_async_search()
            self._update_mode_badge()
            needs_ntfs_upgrade = is_admin() and self._settings.prefer_ntfs_mft and "NTFS" not in self._index.engine_mode
            if self._force_scan or needs_ntfs_upgrade:
                self.start_full_scan()
            else:
                self._start_live_watcher_only()
            QTimer.singleShot(450, lambda: None if self._is_scanning else trim_process_memory())
            return
        self.start_full_scan()

    def _start_live_watcher_only(self) -> None:
        self._stop_watcher()
        self._watcher = DirectoryChangesWatcher(
            self._index,
            list(self._settings.drives),
            excludes=list(self._settings.excludes),
            on_changed=lambda: self._live_changed_sig.emit(),
        )
        self._watcher.start()

    def start_full_scan(self, *, allow_ntfs: bool = True) -> None:
        if self._is_scanning:
            return
        self._is_scanning = True
        self._scan_cancel.clear()
        self._stop_watcher()
        self._mode_btn.setEnabled(False)
        self._mode_btn.setText("Indexing...")
        self._count_label.setText("Scanning drives...")

        drives = list(self._settings.drives)
        excludes = list(self._settings.excludes)
        use_ntfs = allow_ntfs and self._settings.prefer_ntfs_mft and is_admin()

        def safe_progress(cnt: int, cur: str) -> None:
            if self._scan_cancel.is_set():
                return
            try:
                self._scan_progress_sig.emit(cnt, cur)
            except RuntimeError:
                pass

        def worker() -> None:
            t0 = time.perf_counter()
            try:
                if use_ntfs:
                    try:
                        ntfs_res = scan_ntfs_drives(
                            drives,
                            excludes=excludes,
                            progress_cb=safe_progress,
                            cancel_event=self._scan_cancel,
                        )
                    except Exception:
                        ntfs_res = None
                    if ntfs_res is not None and not self._scan_cancel.is_set():
                        arena, jstate = ntfs_res
                        elapsed = time.perf_counter() - t0
                        self._index.replace_from_arena(
                            arena=arena,
                            engine_mode="NTFS MFT Turbo",
                            drives=tuple(drives),
                            scan_seconds=elapsed,
                        )
                        del arena
                        self._index.get_folder_ids()
                        gc.collect()
                        try:
                            self._scan_finished_sig.emit(("ntfs", jstate), elapsed, "NTFS MFT Turbo")
                        except RuntimeError:
                            pass
                        self._save_index()
                        return

                arena = scan_drives_fast(
                    drives,
                    excludes=excludes,
                    progress_cb=safe_progress,
                    cancel_event=self._scan_cancel,
                )
                if self._scan_cancel.is_set():
                    return
                elapsed = time.perf_counter() - t0
                self._index.replace_from_arena(
                    arena=arena,
                    engine_mode="Fast Scan + Live Watch",
                    drives=tuple(drives),
                    scan_seconds=elapsed,
                )
                del arena
                self._index.get_folder_ids()
                gc.collect()
                try:
                    self._scan_finished_sig.emit(("watch", drives, excludes), elapsed, "Fast Scan + Live Watch")
                except RuntimeError:
                    pass

                self._save_index()
            except Exception as exc:
                try:
                    self._scan_failed_sig.emit(str(exc))
                except RuntimeError:
                    pass

        threading.Thread(target=worker, daemon=True, name="AhswarIndexer").start()

    def _on_scan_failed(self, msg: str) -> None:
        self._is_scanning = False
        self._update_mode_badge()
        self._count_label.setText(f"Indexing failed: {msg}")

    def _save_index(self) -> None:
        with self._index.lock:
            snap = (self._index.arena_version, self._index.generation)
        try:
            if save_index(self._index):
                self._last_saved_state = snap
        except OSError as exc:
            try:
                self._save_error_sig.emit(str(exc))
            except RuntimeError:
                pass

    def _on_save_error(self, msg: str) -> None:
        self._count_label.setText(f"Cache save failed: {msg}")

    def _on_scan_progress(self, count: int, current: str) -> None:
        short = current if len(current) <= 46 else "..." + current[-43:]
        self._count_label.setText(f"Indexing ({count:,} objects) — {short}")

    def _on_scan_finished(self, watch_info, elapsed: float, mode_name: str) -> None:
        self._is_scanning = False
        self._dispatch_async_search()
        self._update_mode_badge()
        kind = watch_info[0]
        if kind == "ntfs" and len(watch_info[1]) == len(self._settings.drives):
            version = self._index.arena_version
            self._watcher = UsnJournalWatcher(
                self._index,
                watch_info[1],
                on_changed=lambda: self._live_changed_sig.emit(),
                on_rescan=lambda use_ntfs: self._rescan_sig.emit(version, use_ntfs),
                excludes=list(self._settings.excludes),
            )
            self._watcher.start()
        else:
            self._watcher = DirectoryChangesWatcher(
                self._index,
                list(self._settings.drives),
                excludes=list(self._settings.excludes),
                on_changed=lambda: self._live_changed_sig.emit(),
            )
            self._watcher.start()
        QTimer.singleShot(500, trim_process_memory)

    def _rescan_current_arena(self, version: int, use_ntfs: bool) -> None:
        if not self._scan_cancel.is_set() and version == self._index.arena_version:
            self.start_full_scan(allow_ntfs=use_ntfs)

    def _stop_watcher(self) -> None:
        if self._watcher is not None:
            self._watcher.stop()
            self._watcher = None

    def _schedule_live_refresh(self) -> None:
        self._live_refresh_timer.start(260)

    def _on_live_refresh_timeout(self) -> None:
        opts = self._current_search_options()
        q_low = opts.query.strip().lower()
        if not q_low and opts.filter_name == "Everything":
            if self._index.folder_version == self._last_folder_version:
                if self._index.struct_version != self._last_struct_version:
                    self._last_struct_version = self._index.struct_version
                    self._model.refresh_metadata_cells()
                if self._selected_count() == 0:
                    self._update_status_counts()
                return
        elif "size:" not in q_low and "dm:" not in q_low:
            if self._index.struct_version == self._last_struct_version:
                return
        self._dispatch_async_search()

    def _on_query_edited(self) -> None:
        self._search_gen += 1
        txt = self._search_input.text().strip()
        if not txt:
            self._search_timer.stop()
            self._dispatch_async_search()
            return
        self._search_timer.start(75 if len(txt) == 1 else 25)

    def _on_filter_changed(self, name: str) -> None:
        self._settings.last_filter = name
        self._settings.save()
        self._dispatch_async_search()

    def _sync_flag(self, attr: str, value: bool) -> None:
        setattr(self._settings, attr, value)
        self._settings.save()
        self._dispatch_async_search()

    def _current_search_options(self) -> SearchOptions:
        return SearchOptions(
            query=self._search_input.text(),
            filter_name=self._filter_combo.currentText(),
            match_case=self._settings.match_case,
            match_whole_word=self._settings.match_whole_word,
            match_path=self._settings.match_path,
            use_regex=self._settings.use_regex,
            empty_folders_only=True,
        )

    def _dispatch_async_search(self) -> None:
        opts = self._current_search_options()
        with self._search_cond:
            self._search_gen += 1
            self._pending_search = (self._search_gen, opts)
            self._search_cond.notify()

    def _run_search(self) -> None:
        opts = self._current_search_options()
        t0 = time.perf_counter()
        matches = execute_search(self._index, opts)
        self._last_search_ms = (time.perf_counter() - t0) * 1000.0
        if matches is not None:
            self._last_rendered_opts = opts
            self._last_folder_version = self._index.folder_version
            self._last_struct_version = self._index.struct_version
            self._model.set_results(matches)
            self._update_status_counts()

    def _search_worker_loop(self) -> None:
        prev_key: tuple | None = None
        prev_query: str = ""
        prev_results = None
        prev_idx_gen: int = -1

        while True:
            with self._search_cond:
                while self._pending_search is None and not self._search_stop:
                    self._search_cond.wait()
                if self._search_stop:
                    return
                gen, opts = self._pending_search
                self._pending_search = None

            arena_ver = self._index.arena_version
            idx_gen = self._index.generation
            raw_q = opts.query.strip()
            plain = (
                raw_q
                and not opts.use_regex
                and not opts.match_whole_word
                and not opts.match_case
                and not opts.match_path
                and opts.filter_name == "Everything"
                and " " not in raw_q
                and not any(c in raw_q for c in ('"', "!", "|", "*", "?", ":"))
            )
            key = (
                opts.filter_name,
                opts.match_case,
                opts.match_whole_word,
                opts.match_path,
                opts.use_regex,
            )
            subset = None
            q_low = raw_q.lower()
            if (
                plain
                and prev_results is not None
                and prev_idx_gen == idx_gen
                and prev_key == key
                and prev_query
                and q_low.startswith(prev_query)
                and len(prev_results) <= 150000
            ):
                subset = prev_results

            t0 = time.perf_counter()
            matches = execute_search(
                self._index,
                opts,
                should_abort=lambda g=gen: self._search_gen != g or self._search_stop,
                candidate_subset=subset,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            if matches is None:
                continue

            if plain:
                prev_key = key
                prev_query = q_low
                prev_results = matches
                prev_idx_gen = idx_gen
            elif not raw_q:
                prev_results = None

            if self._search_gen == gen and not self._search_stop:
                try:
                    self._search_results_sig.emit(gen, arena_ver, opts, matches, elapsed_ms)
                except RuntimeError:
                    return

    def _select_saved_ids(self, matches, saved_ids: set[int]) -> None:
        sel_model = self._table.selectionModel()
        if not saved_ids or sel_model is None:
            return
        new_sel = QItemSelection()
        last_col = self._model.columnCount() - 1
        rem = len(saved_ids)
        for row_idx, iid in enumerate(matches):
            if iid in saved_ids:
                new_sel.select(self._model.index(row_idx, 0), self._model.index(row_idx, last_col))
                rem -= 1
                if rem == 0:
                    break
        sel_model.select(new_sel, QItemSelectionModel.SelectionFlag.ClearAndSelect)

    def _on_before_sort_apply(self) -> None:
        sel_cnt = self._selected_count()
        was_all = self._all_selected
        saved_ids: set[int] = set()
        if not was_all and 0 < sel_cnt <= 2000:
            saved_ids = {
                iid
                for r in self._selected_rows()
                if (iid := self._model.row_item_id(r)) is not None
            }
        vpos = self._table.verticalScrollBar().value()
        self._sort_restore_state = (was_all, saved_ids, vpos)

    def _on_after_sort_apply(self, rows) -> None:
        state = self._sort_restore_state
        self._sort_restore_state = None
        if state is None:
            return
        was_all, saved_ids, vpos = state
        if was_all:
            self._set_all_selected(self._model.rowCount() > 0)
        elif saved_ids:
            self._select_saved_ids(rows, saved_ids)
        self._table.verticalScrollBar().setValue(vpos)
        self._update_status_counts()

    def _on_search_results(self, gen: int, arena_ver: int, opts: SearchOptions, matches, elapsed_ms: float) -> None:
        if gen != self._search_gen or arena_ver != self._index.arena_version:
            return
        self._last_search_ms = elapsed_ms
        same_opts = self._last_rendered_opts == opts and self._model.arena_version == arena_ver
        struct_changed = self._index.struct_version != self._last_struct_version
        self._last_folder_version = self._index.folder_version
        self._last_struct_version = self._index.struct_version

        if same_opts and matches == self._model._rows:
            if struct_changed:
                self._model.refresh_metadata_cells()
            if self._selected_count() == 0:
                self._update_status_counts()
            return

        sel_cnt = self._selected_count()
        old_count = self._model.result_count()
        was_all = same_opts and (self._all_selected or (sel_cnt > 1 and sel_cnt == old_count))
        saved_ids: set[int] = set()
        if same_opts and 0 < sel_cnt <= 2000 and not was_all:
            saved_ids = {
                iid
                for r in self._selected_rows()
                if (iid := self._model.row_item_id(r)) is not None
            }
        vpos = self._table.verticalScrollBar().value() if same_opts else 0

        self._last_rendered_opts = opts
        if not same_opts and self._all_selected:
            self._set_all_selected(False)
        self._model.set_results(matches, arena_ver)

        if same_opts:
            if was_all:
                self._set_all_selected(self._model.rowCount() > 0)
            elif saved_ids:
                self._select_saved_ids(matches, saved_ids)
            self._table.verticalScrollBar().setValue(vpos)

        self._update_status_counts()

    def _selected_count(self) -> int:
        if self._all_selected:
            return self._model.result_count()
        sel = self._table.selectionModel()
        if sel is None or not sel.hasSelection():
            return 0
        return sum(r.height() for r in sel.selection())

    def _update_status_counts(self) -> None:
        st = self._index.stats()
        shown = self._model.result_count()
        sel_cnt = self._selected_count()
        if sel_cnt > 0:
            if sel_cnt == 1:
                rows = self._selected_rows()
                sz_str = self._model.row_size_text(rows[0]) if rows else ""
                extra = f" ({sz_str})" if sz_str else ""
                msg = f"1 object selected{extra}"
            else:
                msg = f"{sel_cnt:,} objects selected"
            self._count_label.setText(msg)
            return

        q = self._search_input.text().strip()
        f_name = self._filter_combo.currentText()
        if not q and f_name == "Everything":
            msg = f"{shown:,} folders  •  {st.total_items:,} objects indexed  (type to search all files)"
        elif shown == st.total_items:
            msg = f"{st.total_items:,} objects  ({st.total_files:,} files, {st.total_folders:,} folders)"
        else:
            msg = f"{shown:,} of {st.total_items:,} objects  •  {self._last_search_ms:.1f} ms"
        if st.scan_seconds > 0 and not self._is_scanning:
            msg += f"  •  Indexed in {st.scan_seconds:.1f}s"
        self._count_label.setText(msg)

    def _update_mode_badge(self) -> None:
        self._mode_btn.setEnabled(not self._is_scanning)
        if self._is_scanning:
            self._mode_btn.setText("Indexing...")
            return
        if is_admin() and self._settings.prefer_ntfs_mft:
            if "NTFS" in self._index.engine_mode:
                self._mode_btn.setText("NTFS MFT Turbo (Admin)")
                self._mode_btn.setToolTip("Running with direct NTFS MFT + USN Journal monitoring.")
            else:
                self._mode_btn.setText("Fast Scan (Admin Fallback)")
                self._mode_btn.setToolTip("NTFS MFT was unavailable or not scanned yet; click to run NTFS MFT Turbo.")
        else:
            self._mode_btn.setText("Fast Scan  •  Enable NTFS Turbo")
            self._mode_btn.setToolTip("Click to relaunch as Administrator for direct NTFS MFT + USN Journal speed.")

    def _on_mode_btn_clicked(self) -> None:
        if is_admin():
            self.start_full_scan()
        else:
            self._elevate_mode()

    def _elevate_mode(self) -> None:
        if relaunch_as_admin(["--elevated"]):
            self._allow_real_quit = True
            if self._ipc_server is not None:
                try:
                    self._ipc_server.close()
                except Exception:
                    pass
            if self._ipc_pipe_name:
                from PyQt6.QtNetwork import QLocalServer
                QLocalServer.removeServer(self._ipc_pipe_name)
            self._stop_background_workers()
            if hasattr(self, "_tray"):
                self._tray.hide()
            self.hide()
            QApplication.quit()
        else:
            self._show_info_dialog(
                "NTFS Turbo Cancelled",
                "Administrator Access Required",
                "Windows elevation was cancelled or blocked. Ahswar will continue in standard Fast Scan mode.",
            )

    def _selected_rows(self) -> list[int]:
        if self._all_selected:
            return list(range(self._model.result_count()))
        sel = self._table.selectionModel()
        if sel is None or not sel.hasSelection():
            return []
        rows: list[int] = []
        for rng in sel.selection():
            rows.extend(range(rng.top(), rng.bottom() + 1))
        return rows

    def _on_row_activated(self, model_index) -> None:
        if model_index.isValid():
            self._open_row_item(model_index.row())

    def _open_row_item(self, row: int) -> None:
        path = self._model.path_at_row(row)
        if path:
            try:
                open_item(path)
            except OSError as exc:
                QMessageBox.warning(self, __app_name__, f"Unable to open item:\n{exc}")

    def _open_row_in_explorer(self, row: int) -> None:
        path = self._model.path_at_row(row)
        if path:
            open_in_explorer(path)

    def _show_row_properties(self, row: int) -> None:
        path = self._model.path_at_row(row)
        if path:
            show_properties(path)

    def _extract_selected_strings(self, mode: str) -> list[str]:
        rows = self._selected_rows()
        if not rows:
            return []
        out: list[str] = []
        show_wait = len(rows) > 5000
        if show_wait:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            model_ver = self._model.arena_version
            model_rows = self._model._rows
            row_count = len(model_rows)
            for base in range(0, len(rows), 16384):
                chunk = rows[base : base + 16384]
                with self._index.lock:
                    if self._index.arena_version != model_ver:
                        break
                    for r in chunk:
                        if not (0 <= r < row_count):
                            continue
                        iid = model_rows[r]
                        if iid >= self._index.count or not self._index.is_active(iid):
                            continue
                        if mode == "path":
                            out.append(self._index.full_path(iid))
                        elif mode == "name":
                            out.append(self._index.get_name(iid))
                        else:
                            out.append(self._index.get_dir(iid))
        finally:
            if show_wait:
                QApplication.restoreOverrideCursor()
        return out

    def _copy_selected_paths(self) -> None:
        paths = self._extract_selected_strings("path")
        if paths:
            QApplication.clipboard().setText("\n".join(paths))

    def _copy_selected_names(self) -> None:
        names = self._extract_selected_strings("name")
        if names:
            QApplication.clipboard().setText("\n".join(names))

    def _copy_selected_folders(self) -> None:
        folders = self._extract_selected_strings("dir")
        if folders:
            QApplication.clipboard().setText("\n".join(folders))

    def _set_all_selected(self, selected: bool) -> None:
        if self._all_selected == selected and self._item_delegate.all_selected == selected:
            return
        self._all_selected = selected
        self._item_delegate.all_selected = selected
        self._table.viewport().update()

    def _on_table_selection_changed(self, selected, _deselected) -> None:
        if self._all_selected and not selected.isEmpty():
            self._set_all_selected(False)
        self._update_status_counts()

    def _select_all_table(self) -> None:
        if self._model.rowCount() <= 0:
            return
        self._table.setFocus()
        self._all_selected = True
        self._item_delegate.all_selected = True
        sel = self._table.selectionModel()
        if sel is not None and sel.hasSelection():
            was = sel.blockSignals(True)
            sel.clearSelection()
            sel.blockSignals(was)
        self._table.viewport().update()
        self._update_status_counts()

    def _select_all_results(self) -> None:
        txt = self._search_input.text()
        if self._search_input.hasFocus() and txt and self._search_input.selectedText() != txt:
            self._search_input.selectAll()
        else:
            self._select_all_table()

    def _rebuild_bookmarks_menu(self) -> None:
        self._bookmarks_menu.clear()
        add_act = QAction("Add to Bookmarks...", self)
        add_act.setShortcut(QKeySequence("Ctrl+D"))
        add_act.triggered.connect(self._add_bookmark)
        self._bookmarks_menu.addAction(add_act)

        if self._settings.bookmarks:
            self._bookmarks_menu.addSeparator()
            for bm in self._settings.bookmarks:
                act = QAction(bm.get("name") or bm.get("query") or "Bookmark", self)
                act.triggered.connect(lambda _=False, b=bm: self._apply_bookmark(b))
                self._bookmarks_menu.addAction(act)
            self._bookmarks_menu.addSeparator()
            clear_act = QAction("Clear Bookmarks", self)
            clear_act.triggered.connect(self._clear_bookmarks)
            self._bookmarks_menu.addAction(clear_act)

    def _add_bookmark(self) -> None:
        q = self._search_input.text().strip()
        flt = self._filter_combo.currentText()
        default_name = q or f"Filter: {flt}"
        name, ok = QInputDialog.getText(self, "Add Bookmark", "Bookmark name:", text=default_name)
        if not ok or not name.strip():
            return
        self._settings.bookmarks.append({"name": name.strip(), "query": q, "filter": flt})
        self._settings.save()
        self._rebuild_bookmarks_menu()

    def _apply_bookmark(self, bm: dict[str, str]) -> None:
        flt = bm.get("filter", "Everything")
        idx = self._filter_combo.findText(flt)
        if idx >= 0:
            self._filter_combo.setCurrentIndex(idx)
        self._search_input.setText(bm.get("query", ""))
        self._dispatch_async_search()

    def _clear_bookmarks(self) -> None:
        self._settings.bookmarks.clear()
        self._settings.save()
        self._rebuild_bookmarks_menu()

    def _delete_selected(self) -> None:
        paths = [p for r in self._selected_rows() if (p := self._model.path_at_row(r))]
        if not paths:
            return
        label = paths[0] if len(paths) == 1 else f"{len(paths)} selected items"
        reply = QMessageBox.question(
            self,
            "Move to Recycle Bin",
            f"Move {label} to the Recycle Bin?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes and send_to_recycle_bin(paths):
            for p in paths:
                self._index.remove_path(p)
            self._dispatch_async_search()

    def _show_context_menu(self, pos) -> None:
        idx = self._table.indexAt(pos)
        if not idx.isValid():
            return
        if self._all_selected:
            first_row = idx.row()
        else:
            rows = self._selected_rows()
            if idx.row() not in rows:
                self._table.selectRow(idx.row())
                rows = [idx.row()]
            first_row = rows[0]

        menu = QMenu(self)
        open_act = menu.addAction("Open\tEnter")
        explorer_act = menu.addAction("Open Path in Explorer\tCtrl+Enter")
        term_act = menu.addAction("Open Terminal Here")
        menu.addSeparator()
        copy_path_act = menu.addAction("Copy Full Path\tCtrl+Shift+C")
        copy_name_act = menu.addAction("Copy Name")
        copy_dir_act = menu.addAction("Copy Folder Path")
        menu.addSeparator()
        del_act = menu.addAction("Move to Recycle Bin\tDel")
        prop_act = menu.addAction("Properties\tAlt+Enter")

        chosen = menu.exec(self._table.viewport().mapToGlobal(pos))
        if chosen == open_act:
            self._open_row_item(first_row)
        elif chosen == explorer_act:
            self._open_row_in_explorer(first_row)
        elif chosen == term_act:
            if p := self._model.path_at_row(first_row):
                open_terminal_here(p)
        elif chosen == copy_path_act:
            self._copy_selected_paths()
        elif chosen == copy_name_act:
            self._copy_selected_names()
        elif chosen == copy_dir_act:
            self._copy_selected_folders()
        elif chosen == del_act:
            self._delete_selected()
        elif chosen == prop_act:
            self._show_row_properties(first_row)

    def _export_results(self) -> None:
        out_path, _ = QFileDialog.getSaveFileName(
            self,
            "Export Search Results",
            os.path.join(os.path.expanduser("~"), "Desktop", "ahswar_export.csv"),
            "CSV Files (*.csv);;Everything File List (*.efu)",
        )
        if not out_path:
            return
        is_efu = out_path.lower().endswith(".efu")
        total_rows = self._model.result_count()
        model_ver = self._model.arena_version
        model_rows = self._model._rows
        show_wait = total_rows > 5000
        if show_wait:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            with open(out_path, "w", newline="", encoding="utf-8") as fp:
                writer = csv.writer(fp)
                if is_efu:
                    writer.writerow(["Filename", "Size", "Date Modified", "Date Created", "Attributes"])
                else:
                    writer.writerow(["Name", "Path", "Size", "Date Modified"])

                for base in range(0, total_rows, 4096):
                    end = min(total_rows, base + 4096)
                    batch_out: list[list] = []
                    with self._index.lock:
                        if self._index.arena_version != model_ver:
                            break
                        for row in range(base, end):
                            iid = model_rows[row]
                            if iid >= self._index.count or not self._index.is_active(iid):
                                continue
                            is_d = self._index.is_dir(iid)
                            sz = max(0, self._index.sizes[iid])
                            mt = int(self._index.mtimes[iid])
                            if is_efu:
                                attrs = 16 if is_d else 0
                                batch_out.append([self._index.full_path(iid), "" if is_d else sz, mt, mt, attrs])
                            else:
                                batch_out.append([self._index.get_name(iid), self._index.get_dir(iid), sz, mt])
                    if batch_out:
                        writer.writerows(batch_out)
        finally:
            if show_wait:
                QApplication.restoreOverrideCursor()

    def _toggle_filter_bar(self, checked: bool) -> None:
        self._settings.show_filter_bar = checked
        self._settings.save()
        self._flags_wrap.setVisible(checked)

    def _toggle_status_bar(self, checked: bool) -> None:
        self._settings.show_status_bar = checked
        self._settings.save()
        self.statusBar().setVisible(checked)

    def _open_settings(self) -> None:
        old_drives = list(self._settings.drives)
        old_excludes = list(self._settings.excludes)
        dlg = SettingsDialog(self._settings, self)
        if dlg.exec():
            self._apply_theme()
            if self._settings.drives != old_drives or self._settings.excludes != old_excludes:
                self.start_full_scan()

    def _show_info_dialog(self, title: str, headline: str, body: str) -> None:
        dlg = QDialog(self)
        dlg.setWindowTitle(title)
        dlg.setMinimumWidth(420)
        dlg.setWindowIcon(create_app_icon(self._settings.accent_color))
        apply_dark_titlebar(int(dlg.winId()), self._settings.accent_color)

        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(18, 16, 18, 16)
        lay.setSpacing(12)

        top = QHBoxLayout()
        top.setSpacing(12)
        badge = QLabel(dlg)
        badge.setPixmap(create_app_icon(self._settings.accent_color).pixmap(44, 44))
        badge.setAlignment(Qt.AlignmentFlag.AlignTop)
        top.addWidget(badge)

        text_col = QVBoxLayout()
        text_col.setSpacing(6)
        head = QLabel(headline, dlg)
        head.setStyleSheet("font-size: 15px; font-weight: 700; color: #F4F1FA;")
        text_col.addWidget(head)

        msg = QLabel(body, dlg)
        msg.setWordWrap(True)
        msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        msg.setStyleSheet("font-size: 13px; color: #C9C3DA; line-height: 1.4;")
        text_col.addWidget(msg)
        top.addLayout(text_col, stretch=1)
        lay.addLayout(top)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        ok_btn = QPushButton("OK", dlg)
        ok_btn.setProperty("class", "PrimaryBtn")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(dlg.accept)
        btn_row.addWidget(ok_btn)
        lay.addLayout(btn_row)

        dlg.exec()

    def _show_syntax(self) -> None:
        self._show_info_dialog(
            "Ahswar Search Syntax",
            "Search Operators & Modifiers",
            "Space: AND (e.g. report 2026)\n"
            "Pipe (|): OR (e.g. jpg|png|webp)\n"
            "Exclamation (!): NOT (e.g. !node_modules !.git)\n"
            "Quotes (\"...\"): Exact phrase\n"
            "Wildcards: * and ? (e.g. *.py, setup_*.exe)\n\n"
            "Modifiers:\n"
            "  ext:py;js;ts    Match extensions\n"
            "  file: / folder: Match files or folders only\n"
            "  size:>10mb      Filter by file size (<, >, <=, >=, empty)\n"
            "  dm:today        Date modified (today, yesterday, thisweek, >YYYY-MM-DD)\n"
            "  path:desktop    Match inside full folder path\n"
            "  regex:^foo.*    Regular expression",
        )

    def _show_about(self) -> None:
        self._show_info_dialog(
            f"About {__app_name__}",
            f"{__app_name__} v{__version__}",
            f"{__tagline__}.\n\n"
            "Dual-mode local indexer using Win32 Fast Scan and optional NTFS MFT + USN Journal "
            "tracking, backed by a native C sorting and MFT helper library (ntfs_fast.dll).\n\n"
            "Author: Mahamad (aGsx-bit)\n"
            "GitHub: https://github.com/aGsx-bit/Ahswar\n"
            "License: MIT",
        )

    def _on_tray_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.ActivationReason.Trigger, QSystemTrayIcon.ActivationReason.DoubleClick):
            self._restore_from_tray()

    def _restore_from_tray(self) -> None:
        self.showNormal()
        self.activateWindow()
        self._focus_search()

    def _keep_hscroll_zero(self, val: int) -> None:
        if val != 0:
            self._table.horizontalScrollBar().setValue(0)

    def _on_columns_adjusted(self) -> None:
        vw = self._table.viewport().width()
        w = [self._table.columnWidth(c) for c in range(4)]
        if vw > 200 and sum(w) == vw:
            self._col_targets = w
        self._keep_hscroll_zero(self._table.horizontalScrollBar().value())

    def _fit_columns_to_viewport(self) -> None:
        vw = self._table.viewport().width()
        if vw <= 200:
            return

        min_w = (80, 140, 65, 110)
        w = list(self._col_targets)
        other = w[0] + w[2] + w[3]
        if vw - other >= min_w[1]:
            w[1] = vw - other
        else:
            excess = min_w[1] - (vw - other)
            for c in (0, 3, 2):
                if excess <= 0:
                    break
                spare = max(0, w[c] - min_w[c])
                take = min(spare, excess)
                w[c] -= take
                excess -= take
            if vw >= sum(min_w):
                w[1] = vw - (w[0] + w[2] + w[3])
            else:
                base = sum(min_w)
                w = [max(40, (vw * m) // base) for m in min_w]
                w[1] += vw - sum(w)

        hdr = self._table.horizontalHeader()
        was_blocked = hdr.blockSignals(True)
        try:
            for c in range(4):
                if self._table.columnWidth(c) != w[c]:
                    self._table.setColumnWidth(c, w[c])
            self._last_table_width = vw
            self._keep_hscroll_zero(self._table.horizontalScrollBar().value())
        finally:
            hdr.blockSignals(was_blocked)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        vw = self._table.viewport().width()
        if vw > 0 and vw != self._last_table_width:
            self._col_fit_timer.start(0)

    def _save_if_dirty_on_exit(self) -> None:
        if self._index.total_files + self._index.total_folders <= 0:
            return
        with self._index.lock:
            cur = (self._index.arena_version, self._index.generation)
        if self._last_saved_state == cur:
            return
        self._save_index()

    def closeEvent(self, event) -> None:
        if not self._allow_real_quit and self._settings.minimize_to_tray and self._tray.isVisible():
            self.hide()
            event.ignore()
            return
        self._stop_background_workers()
        self._save_if_dirty_on_exit()
        super().closeEvent(event)

    def _stop_background_workers(self) -> None:
        self._col_fit_timer.stop()
        self._scan_cancel.set()
        self._stop_watcher()
        self._model.stop_workers()
        with self._search_cond:
            self._search_stop = True
            self._search_cond.notify_all()

    def _quit_app(self) -> None:
        self._allow_real_quit = True
        self._stop_background_workers()
        self._save_if_dirty_on_exit()
        if hasattr(self, "_tray"):
            self._tray.hide()
        QApplication.quit()
