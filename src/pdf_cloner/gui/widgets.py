"""Reusable PySide6 widgets for file pools, pairing queue, collapsible panels, and headers."""

from __future__ import annotations

import ctypes
import json
import struct
import sys
from pathlib import Path

from PySide6.QtCore import QMimeData, QPoint, QRect, QSize, Qt, Signal
from PySide6.QtGui import (
    QColor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QKeyEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
    QLayoutItem,
    QSizePolicy,
    QStyle,
    QTableWidget,
    QToolButton,
    QTreeWidget,
    QVBoxLayout,
    QWidget,
)

POOL_MIME_TYPE = "application/x-pdfcloner-filepool"


class FlowLayout(QLayout):
    """Responsive wrapping layout so button/control bars shrink smoothly without locking window width."""

    def __init__(
        self,
        parent: QWidget | None = None,
        margin: int = 0,
        h_spacing: int = 4,
        v_spacing: int = 4,
    ) -> None:
        super().__init__(parent)
        self._items: list[QLayoutItem] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(margin, margin, margin, margin)

    def __del__(self) -> None:
        while self._items:
            self.takeAt(0)

    def addItem(self, item: QLayoutItem) -> None:  # type: ignore[override]
        self._items.append(item)

    def horizontalSpacing(self) -> int:
        if self._h_space >= 0:
            return self._h_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutHorizontalSpacing)

    def verticalSpacing(self) -> int:
        if self._v_space >= 0:
            return self._v_space
        return self._smart_spacing(QStyle.PixelMetric.PM_LayoutVerticalSpacing)

    def count(self) -> int:  # type: ignore[override]
        return len(self._items)

    def itemAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int) -> QLayoutItem | None:  # type: ignore[override]
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientation:  # type: ignore[override]
        return Qt.Orientation(0)

    def hasHeightForWidth(self) -> bool:  # type: ignore[override]
        return True

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        return self._do_layout(QRect(0, 0, width, 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:  # type: ignore[override]
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:  # type: ignore[override]
        return self.minimumSize()

    def minimumSize(self) -> QSize:  # type: ignore[override]
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        effective = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = effective.x()
        y = effective.y()
        line_height = 0

        for item in self._items:
            wid = item.widget()
            if wid is not None and not wid.isVisibleTo(self.parentWidget()):
                continue
            space_x = self.horizontalSpacing()
            space_y = self.verticalSpacing()
            item_hint = item.sizeHint().expandedTo(item.minimumSize())
            item_w = min(item_hint.width(), max(effective.width(), item.minimumSize().width()))
            next_x = x + item_w + space_x
            if next_x - space_x > effective.right() + 1 and line_height > 0:
                x = effective.x()
                y = y + line_height + space_y
                next_x = x + item_w + space_x
                line_height = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(item_w, item_hint.height())))
            x = next_x
            line_height = max(line_height, item_hint.height())

        return y + line_height - rect.y() + m.bottom()

    def _smart_spacing(self, pm: QStyle.PixelMetric) -> int:
        parent = self.parent()
        if parent is None:
            return -1
        if isinstance(parent, QWidget):
            return parent.style().pixelMetric(pm, None, parent)
        if isinstance(parent, QLayout):
            return parent.spacing()
        return -1


class FlowBar(QWidget):
    """QWidget hosting a ``FlowLayout`` that always reports its exact wrapped height to parent layouts."""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        margin: int = 0,
        h_spacing: int = 4,
        v_spacing: int = 4,
    ) -> None:
        super().__init__(parent)
        self._flow = FlowLayout(self, margin=margin, h_spacing=h_spacing, v_spacing=v_spacing)
        sp = QSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        sp.setHeightForWidth(True)
        self.setSizePolicy(sp)

    def addWidget(self, widget: QWidget) -> None:
        self._flow.addWidget(widget)

    def hasHeightForWidth(self) -> bool:  # type: ignore[override]
        return True

    def heightForWidth(self, width: int) -> int:  # type: ignore[override]
        return self._flow.heightForWidth(max(1, width))

    def sizeHint(self) -> QSize:  # type: ignore[override]
        min_sz = self._flow.minimumSize()
        if self.width() > 0:
            return QSize(min_sz.width(), self._flow.heightForWidth(self.width()))
        return min_sz

    def minimumSizeHint(self) -> QSize:  # type: ignore[override]
        min_sz = self._flow.minimumSize()
        if self.width() > 0:
            return QSize(min_sz.width(), self._flow.heightForWidth(self.width()))
        return min_sz

    def resizeEvent(self, event) -> None:  # type: ignore[override]
        super().resizeEvent(event)
        self.updateGeometry()
SHELL_IDLIST_MIME = 'application/x-qt-windows-mime;value="Shell IDList Array"'
FILENAME_W_MIME = 'application/x-qt-windows-mime;value="FileNameW"'


def parse_windows_shell_idlist(raw: bytes) -> list[Path]:
    """Decode a Windows ``CIDA`` (``Shell IDList Array``) buffer into full Unicode file paths.

    Windows Explorer omits or fails ``CF_HDROP`` (``mime.urls()``) whenever any dragged
    file path exceeds ``MAX_PATH`` (260 characters), but still provides ``Shell IDList Array``
    with complete PIDLs that resolve up to 32,767 characters via ``SHGetPathFromIDListEx``.
    """
    if sys.platform != "win32" or len(raw) < 12:
        return []
    try:
        cidl = struct.unpack_from("<I", raw, 0)[0]
        header_size = 4 + (cidl + 1) * 4
        if cidl == 0 or header_size > len(raw):
            return []
        offsets = struct.unpack_from(f"<{cidl + 1}I", raw, 4)
        if any(off >= len(raw) for off in offsets):
            return []

        from ctypes import wintypes

        shell32 = ctypes.windll.shell32
        ole32 = ctypes.windll.ole32
        shell32.ILCombine.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        shell32.ILCombine.restype = ctypes.c_void_p
        shell32.SHGetPathFromIDListEx.argtypes = [
            ctypes.c_void_p,
            wintypes.LPWSTR,
            wintypes.DWORD,
            wintypes.DWORD,
        ]
        shell32.SHGetPathFromIDListEx.restype = wintypes.BOOL
        ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]

        buf = ctypes.create_string_buffer(raw)
        base_addr = ctypes.addressof(buf)
        parent_ptr = base_addr + offsets[0]
        path_buf = ctypes.create_unicode_buffer(32768)

        paths: list[Path] = []
        for off in offsets[1:]:
            full_pidl = shell32.ILCombine(parent_ptr, base_addr + off)
            if not full_pidl:
                continue
            try:
                if shell32.SHGetPathFromIDListEx(full_pidl, path_buf, 32768, 0):
                    text = path_buf.value.strip()
                    if text:
                        paths.append(Path(text))
            finally:
                ole32.CoTaskMemFree(full_pidl)
        return paths
    except Exception:  # noqa: BLE001
        return []


def parse_windows_filename_w(raw: bytes) -> list[Path]:
    """Decode a Windows ``FileNameW`` UTF-16LE null-terminated path buffer."""
    if not raw:
        return []
    try:
        text = raw.decode("utf-16-le", errors="ignore").split("\x00", 1)[0].strip()
        return [Path(text)] if text else []
    except Exception:  # noqa: BLE001
        return []


def _find_windows_mime_format(mime: QMimeData, exact: str, value_lower: str) -> str | None:
    if mime.hasFormat(exact):
        return exact
    for fmt in mime.formats():
        low = fmt.lower()
        if "x-qt-windows-mime" in low and value_lower in low:
            return fmt
    return None


def has_external_paths_in_mime(mime: QMimeData) -> bool:
    """Return True if ``mime`` carries external files/folders (including >260-char Windows paths)."""
    if mime.hasUrls() and any(bool(u.toLocalFile()) for u in mime.urls()):
        return True
    if sys.platform == "win32":
        if _find_windows_mime_format(mime, SHELL_IDLIST_MIME, "shell idlist array"):
            return True
        if _find_windows_mime_format(mime, FILENAME_W_MIME, "filenamew"):
            return True
    return False


def extract_paths_from_mime(mime: QMimeData) -> list[Path]:
    """Extract all local file/folder paths from ``mime``, with Windows long-path fallback."""
    if mime.hasUrls():
        urls = [Path(u.toLocalFile()) for u in mime.urls() if u.toLocalFile()]
        if urls:
            return urls
    if sys.platform == "win32":
        shell_fmt = _find_windows_mime_format(mime, SHELL_IDLIST_MIME, "shell idlist array")
        if shell_fmt:
            paths = parse_windows_shell_idlist(bytes(mime.data(shell_fmt)))
            if paths:
                return paths
        fnw_fmt = _find_windows_mime_format(mime, FILENAME_W_MIME, "filenamew")
        if fnw_fmt:
            paths = parse_windows_filename_w(bytes(mime.data(fnw_fmt)))
            if paths:
                return paths
    return []


def fit_header_section_to_content(
    view: QTableWidget | QTreeWidget,
    logical_index: int,
    *,
    min_width: int = 36,
    max_width: int = 640,
) -> int:
    """Resize a single table/tree column to fit both its header text and cell content."""
    header = view.horizontalHeader() if isinstance(view, QTableWidget) else view.header()
    if logical_index < 0 or logical_index >= header.count():
        return 0

    view.resizeColumnToContents(logical_index)
    content_width = header.sectionSize(logical_index)

    # Also ensure the column header label itself is never clipped
    header_hint = header.sectionSizeHint(logical_index) + 18
    final_width = max(min_width, min(max_width, max(content_width + 12, header_hint)))
    header.resizeSection(logical_index, final_width)
    return final_width


def configure_interactive_header(
    view: QTableWidget | QTreeWidget,
    initial_widths: list[int] | None = None,
    *,
    stretch_last: bool = False,
) -> QHeaderView:
    """Make all columns user-resizable and fit-to-content on header divider double-click."""
    header = view.horizontalHeader() if isinstance(view, QTableWidget) else view.header()
    header.setStretchLastSection(stretch_last)
    header.setSectionsMovable(False)
    header.setMinimumSectionSize(32)
    for col in range(header.count()):
        header.setSectionResizeMode(col, QHeaderView.ResizeMode.Interactive)
        if initial_widths and col < len(initial_widths) and initial_widths[col] > 0:
            header.resizeSection(col, initial_widths[col])

    # Explicitly bind divider double-click so both QTableWidget and QTreeWidget fit cleanly
    header.sectionHandleDoubleClicked.connect(
        lambda idx, v=view: fit_header_section_to_content(v, idx)
    )
    return header


def get_header_widths(view: QTableWidget | QTreeWidget) -> list[int]:
    """Return current section widths of a table or tree header."""
    header = view.horizontalHeader() if isinstance(view, QTableWidget) else view.header()
    return [header.sectionSize(i) for i in range(header.count())]


def apply_header_widths(view: QTableWidget | QTreeWidget, widths: list[int]) -> None:
    """Restore saved section widths if they match the current column count."""
    header = view.horizontalHeader() if isinstance(view, QTableWidget) else view.header()
    if len(widths) != header.count():
        return
    for i, w in enumerate(widths):
        if isinstance(w, int) and w >= 24:
            header.resizeSection(i, w)


class DropGroupBox(QGroupBox):
    """QGroupBox that accepts external file/folder drops anywhere within its bounds."""

    files_dropped = Signal(list)  # list[Path]

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(title, parent)
        self.setAcceptDrops(True)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if has_external_paths_in_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # type: ignore[override]
        if has_external_paths_in_mime(event.mimeData()):
            event.acceptProposedAction()
            return
        event.ignore()

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        paths = extract_paths_from_mime(event.mimeData())
        if paths:
            self.files_dropped.emit(paths)
            event.acceptProposedAction()
            return
        event.ignore()


class CollapsibleSection(QWidget):
    """Compact collapsible container with a clickable header bar and live summary."""

    toggled = Signal(bool)

    def __init__(self, title: str, *, collapsed: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._title = title
        self._summary = ""

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(2)

        header_bar = QFrame()
        header_bar.setFrameShape(QFrame.Shape.StyledPanel)
        header_layout = QHBoxLayout(header_bar)
        header_layout.setContentsMargins(6, 3, 6, 3)
        header_layout.setSpacing(6)

        self.toggle_btn = QToolButton()
        self.toggle_btn.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle_btn.setCheckable(True)
        self.toggle_btn.setAutoRaise(True)
        self.toggle_btn.clicked.connect(self._on_toggle_clicked)
        header_layout.addWidget(self.toggle_btn)

        self.summary_label = QLabel()
        self.summary_label.setStyleSheet("color: palette(placeholderText);")
        self.summary_label.setMinimumWidth(0)
        self.summary_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred
        )
        header_layout.addWidget(self.summary_label, 1)

        outer.addWidget(header_bar)

        self.content_frame = QFrame()
        self.content_frame.setFrameShape(QFrame.Shape.StyledPanel)
        self._content_layout = QVBoxLayout(self.content_frame)
        self._content_layout.setContentsMargins(6, 6, 6, 6)
        outer.addWidget(self.content_frame)

        self.set_collapsed(collapsed)

    def set_content_widget(self, widget: QWidget) -> None:
        self._content_layout.addWidget(widget)

    def set_summary(self, text: str) -> None:
        self._summary = text
        self.summary_label.setText(text)

    def is_collapsed(self) -> bool:
        return not self.toggle_btn.isChecked()

    def set_collapsed(self, collapsed: bool) -> None:
        expanded = not collapsed
        self.toggle_btn.blockSignals(True)
        self.toggle_btn.setChecked(expanded)
        self.toggle_btn.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.toggle_btn.setText(self._title)
        self.toggle_btn.blockSignals(False)
        self.content_frame.setVisible(expanded)

    def _on_toggle_clicked(self, checked: bool) -> None:
        self.set_collapsed(not checked)
        self.toggled.emit(not checked)


SLOT_INDEX_ROLE = Qt.ItemDataRole.UserRole + 1


class FilePoolTable(QTableWidget):
    """Multi-select, drag-and-drop file slot table for Source or Target files.

    Supports:
      - Dropping external files and/or folders from Explorer to add files
      - Dragging 1 or more rows up/down within the box to reorder and change 1-to-1 pairings
      - Dragging a row onto the opposite box to line those two files up on the same row
      - Extended multi-selection, Delete key removal, Alt+Up/Down nudging, and context menus
      - Resizable 2-column headers (File, Match) with double-click divider fit-to-content
    """

    files_dropped = Signal(list, int)  # (list[Path], drop_slot_index or -1)
    rows_reordered = Signal(list, int)  # (list[int] slot indices, insert_before_slot_index)
    cross_box_dropped = Signal(int, int)  # (other_slot_index, own_slot_index)
    delete_requested = Signal()
    move_up_requested = Signal()
    move_down_requested = Signal()

    def __init__(
        self,
        role: str,
        placeholder_text: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(0, 2, parent)
        self.role = role  # "source" or "target"
        self._placeholder_text = placeholder_text
        self._drag_active = False
        self._drop_indicator_y: int | None = None
        self._cross_hover_row: int = -1
        self._reorder_enabled = True

        self.setHorizontalHeaderLabels(["File", "Match"])
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(True)
        self.verticalHeader().setDefaultSectionSize(22)
        self.verticalHeader().setMinimumWidth(26)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        self.setAcceptDrops(True)
        self.viewport().setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)

        configure_interactive_header(self, [185, 78], stretch_last=False)

    def set_reorder_enabled(self, enabled: bool) -> None:
        self._reorder_enabled = enabled

    def path_for_row(self, row: int) -> Path | None:
        item = self.item(row, 0)
        if item is None:
            return None
        raw = item.data(Qt.ItemDataRole.UserRole)
        return Path(raw) if raw else None

    def slot_index_for_row(self, row: int) -> int:
        item = self.item(row, 0)
        if item is None:
            return row
        val = item.data(SLOT_INDEX_ROLE)
        return int(val) if val is not None else row

    def selected_row_indices(self) -> list[int]:
        return sorted({idx.row() for idx in self.selectionModel().selectedRows()})

    def selected_slot_indices(self) -> list[int]:
        return [self.slot_index_for_row(r) for r in self.selected_row_indices()]

    def selected_paths(self) -> list[Path]:
        out: list[Path] = []
        for r in self.selected_row_indices():
            p = self.path_for_row(r)
            if p is not None:
                out.append(p)
        return out

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.selected_slot_indices():
                self.delete_requested.emit()
                event.accept()
                return
        if event.modifiers() & Qt.KeyboardModifier.AltModifier:
            if event.key() == Qt.Key.Key_Up:
                self.move_up_requested.emit()
                event.accept()
                return
            if event.key() == Qt.Key.Key_Down:
                self.move_down_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def startDrag(self, supportedActions: Qt.DropAction) -> None:  # type: ignore[override]
        if not self._reorder_enabled:
            return
        selected_slots = self.selected_slot_indices()
        if not selected_slots:
            return
        mime = QMimeData()
        payload = json.dumps({"role": self.role, "slots": selected_slots}).encode("utf-8")
        mime.setData(POOL_MIME_TYPE, payload)
        drag = QDrag(self)
        drag.setMimeData(mime)
        drag.exec(Qt.DropAction.MoveAction | Qt.DropAction.LinkAction)

    def _parse_pool_mime(self, mime: QMimeData) -> tuple[str, list[int]] | None:
        if not mime.hasFormat(POOL_MIME_TYPE):
            return None
        try:
            data = json.loads(bytes(mime.data(POOL_MIME_TYPE)).decode("utf-8"))
            role = str(data.get("role", ""))
            slots = [int(x) for x in data.get("slots", [])]
            if role in ("source", "target") and slots:
                return role, slots
        except Exception:  # noqa: BLE001
            return None
        return None

    def _can_accept_mime(self, mime: QMimeData) -> bool:
        if has_external_paths_in_mime(mime):
            return True
        parsed = self._parse_pool_mime(mime)
        if parsed is not None:
            other_role, slots = parsed
            if other_role == self.role:
                return self._reorder_enabled and len(slots) >= 1
            return self._reorder_enabled and len(slots) == 1
        return False

    def _compute_insert_row_and_y(self, y: int) -> tuple[int, int]:
        """Return (insert_before_table_row, indicator_y_px) for internal reorder."""
        count = self.rowCount()
        if count == 0:
            return 0, 2
        row = self.rowAt(y)
        if row < 0:
            last_rect = self.visualRect(self.model().index(count - 1, 0))
            return count, min(self.viewport().height() - 2, last_rect.bottom() + 1)
        rect = self.visualRect(self.model().index(row, 0))
        if y < rect.center().y():
            return row, max(1, rect.top())
        return row + 1, min(self.viewport().height() - 2, rect.bottom() + 1)

    def _clear_drag_visuals(self) -> None:
        changed = (
            self._drag_active
            or self._drop_indicator_y is not None
            or self._cross_hover_row != -1
        )
        self._drag_active = False
        self._drop_indicator_y = None
        self._cross_hover_row = -1
        if changed:
            self.viewport().update()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:  # type: ignore[override]
        if self._can_accept_mime(event.mimeData()):
            self._drag_active = True
            self.viewport().update()
            event.acceptProposedAction()
            return
        event.ignore()

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:  # type: ignore[override]
        mime = event.mimeData()
        if not self._can_accept_mime(mime):
            event.ignore()
            return

        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        parsed = self._parse_pool_mime(mime)
        if parsed is not None:
            other_role, _slots = parsed
            if other_role == self.role:
                _ins, line_y = self._compute_insert_row_and_y(pos.y())
                self._drop_indicator_y = line_y
                self._cross_hover_row = -1
            else:
                self._drop_indicator_y = None
                self._cross_hover_row = self.rowAt(pos.y())
            self.viewport().update()
        else:
            self._drop_indicator_y = None
            self._cross_hover_row = -1
        event.acceptProposedAction()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:  # type: ignore[override]
        self._clear_drag_visuals()
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:  # type: ignore[override]
        pos = event.position().toPoint() if hasattr(event, "position") else event.pos()
        self._clear_drag_visuals()
        mime = event.mimeData()

        parsed = self._parse_pool_mime(mime)
        if parsed is not None:
            other_role, slots = parsed
            if other_role == self.role:
                if not self._reorder_enabled:
                    event.ignore()
                    return
                ins_row, _ = self._compute_insert_row_and_y(pos.y())
                if ins_row < self.rowCount():
                    insert_slot = self.slot_index_for_row(ins_row)
                elif self.rowCount() > 0:
                    insert_slot = self.slot_index_for_row(self.rowCount() - 1) + 1
                else:
                    insert_slot = 0
                self.rows_reordered.emit(slots, insert_slot)
                event.acceptProposedAction()
                return

            # Cross-box drag: line dragged file up with the row dropped onto
            target_row = self.rowAt(pos.y())
            if target_row < 0:
                event.ignore()
                return
            own_slot = self.slot_index_for_row(target_row)
            self.cross_box_dropped.emit(slots[0], own_slot)
            event.acceptProposedAction()
            return

        paths = extract_paths_from_mime(mime)
        if paths:
            drop_row = self.rowAt(pos.y())
            drop_slot = self.slot_index_for_row(drop_row) if drop_row >= 0 else -1
            self.files_dropped.emit(paths, drop_slot)
            event.acceptProposedAction()
            return

        event.ignore()

    def paintEvent(self, event: QPaintEvent) -> None:  # type: ignore[override]
        super().paintEvent(event)
        painter = QPainter(self.viewport())
        if self.rowCount() == 0:
            painter.setPen(QColor(125, 125, 125))
            painter.drawText(
                self.viewport().rect().adjusted(10, 10, -10, -10),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                self._placeholder_text,
            )
        if self._drag_active:
            pen = painter.pen()
            pen.setColor(QColor(25, 118, 210))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(self.viewport().rect().adjusted(2, 2, -2, -2))
        if self._drop_indicator_y is not None:
            pen = painter.pen()
            pen.setColor(QColor(25, 118, 210))
            pen.setWidth(3)
            painter.setPen(pen)
            painter.drawLine(3, self._drop_indicator_y, self.viewport().width() - 3, self._drop_indicator_y)
        if 0 <= self._cross_hover_row < self.rowCount():
            rect = self.visualRect(self.model().index(self._cross_hover_row, 0))
            full_rect = rect.adjusted(0, 0, self.viewport().width() - rect.right(), 0)
            pen = painter.pen()
            pen.setColor(QColor(25, 118, 210))
            pen.setWidth(2)
            painter.setPen(pen)
            painter.drawRect(full_rect.adjusted(1, 1, -2, -1))
        painter.end()


class QueueTableWidget(QTableWidget):
    """Multi-select Paired Transfer Queue table with keyboard shortcuts and resizable columns."""

    delete_requested = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(0, 7, parent)
        self.setHorizontalHeaderLabels(
            ["Run", "Source", "Target", "Match", "Mapping", "Output", "Status"]
        )
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setAlternatingRowColors(True)
        self.verticalHeader().setVisible(False)
        self.verticalHeader().setDefaultSectionSize(22)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)

        configure_interactive_header(
            self,
            [42, 155, 155, 82, 72, 140, 82],
            stretch_last=False,
        )

    def selected_row_indices(self) -> list[int]:
        return sorted({idx.row() for idx in self.selectionModel().selectedRows()})

    def keyPressEvent(self, event: QKeyEvent) -> None:  # type: ignore[override]
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.selected_row_indices():
                self.delete_requested.emit()
                event.accept()
                return
        super().keyPressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # type: ignore[override]
        super().paintEvent(event)
        if self.rowCount() == 0:
            painter = QPainter(self.viewport())
            painter.setPen(QColor(125, 125, 125))
            painter.drawText(
                self.viewport().rect().adjusted(12, 12, -12, -12),
                Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap,
                "Paired jobs appear here automatically.\n"
                "Drop Source and Target files above, or click Link Selected to pair manually.",
            )
            painter.end()
