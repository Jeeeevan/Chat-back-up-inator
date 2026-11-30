from __future__ import annotations

import errno
import tempfile
import traceback
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDragLeaveEvent, QDropEvent, QFont
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from .epub_export import render_archive_epub
from .html_export import ExportCancelledError, render_archive_html_zip
from .media import safe_extract_zip, validate_zip_members
from .parser import parse_export, parse_zip_export
from .renderer import render_chat_pdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WALLPAPER = PROJECT_ROOT / "Assets" / "background.png"

_FORMATS = (
    ("html", "HTML", "Interactive chat archive", "</>"),
    ("pdf", "PDF", "Printable document", "PDF"),
    ("epub", "EPUB", "E-book format", "EP"),
)

_FORMAT_SUMMARIES = {
    "html": (
        "Unzip the archive and open index.html in a browser. "
        "Photos, video, and audio play in place."
    ),
    "pdf": (
        "A paginated document. Photos and video appear as stills; "
        "original files are attached for opening in a PDF reader."
    ),
    "epub": (
        "Opens in Apple Books on iPhone, iPad, and Mac. "
        "Photos, video, and audio play in the book."
    ),
}

_APP_STYLESHEET = """
QMainWindow, QWidget#central {
    background-color: #171717;
    color: #f2f2f2;
    font-family: "Segoe UI", sans-serif;
    font-size: 13px;
}
QLabel { color: #f2f2f2; background: transparent; }
QLabel#sectionTitle {
    color: #f2f2f2;
    font-size: 13px;
    font-weight: 700;
    letter-spacing: 1.4px;
}
QLabel#groupTitle {
    color: #a0a0a0;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1.1px;
}
QLabel#fieldLabel {
    color: #c8c8c8;
    font-size: 12px;
}
QLabel#muted { color: #a0a0a0; font-size: 12px; }
QLabel#fileName { color: #f2f2f2; font-size: 13px; font-weight: 600; }
QLabel#glyph {
    color: #25d366;
    font-size: 11px;
    font-weight: 700;
}
QFrame#rail {
    background-color: #1b1b1b;
    border: none;
    border-right: 1px solid #303030;
}
QFrame#formatChoice {
    background-color: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
}
QFrame#formatChoice:hover {
    background-color: #202020;
}
QFrame#formatChoice[selected="true"] {
    background-color: #1c2a22;
    border: 1px solid #1f6b4a;
}
QLabel#formatTitle { font-size: 13px; font-weight: 600; color: #f2f2f2; }
QLabel#formatSub { font-size: 11px; color: #a0a0a0; }
QFrame#iconBox {
    background-color: #111111;
    border: 1px solid #303030;
    border-radius: 8px;
}
QFrame#formatChoice[selected="true"] QFrame#iconBox {
    background-color: #143528;
    border: 1px solid #25d366;
}
QFrame#divider { background-color: #303030; max-height: 1px; min-height: 1px; }
QLineEdit, QComboBox {
    background-color: #111111;
    color: #f2f2f2;
    border: 1px solid #303030;
    border-radius: 6px;
    padding-left: 10px;
    padding-right: 10px;
    min-width: 0px;
    min-height: 32px;
    max-height: 32px;
    selection-background-color: #128c7e;
}
QLineEdit:focus, QComboBox:focus { border: 1px solid #25d366; }
QLineEdit:disabled, QComboBox:disabled {
    color: #6b6b6b;
    background-color: #141414;
}
QComboBox::drop-down { border: none; width: 22px; }
QComboBox QAbstractItemView {
    background-color: #111111;
    color: #f2f2f2;
    border: 1px solid #303030;
    selection-background-color: #128c7e;
    outline: none;
}
QPushButton {
    background-color: #2a2a2a;
    color: #f2f2f2;
    border: 1px solid #3a3a3a;
    border-radius: 8px;
    padding-left: 14px;
    padding-right: 14px;
    font-weight: 600;
    min-height: 32px;
    max-height: 32px;
}
QPushButton:hover { background-color: #333333; }
QPushButton:pressed { background-color: #242424; }
QPushButton:disabled { color: #6b6b6b; background-color: #222222; border-color: #2e2e2e; }
QPushButton#ghost {
    background-color: #111111;
    border: 1px solid #303030;
}
QPushButton#cancel {
    background-color: #2a2a2a;
    border: 1px solid #3a3a3a;
    min-width: 88px;
}
QPushButton#primary {
    background-color: #25d366;
    color: #0b1a12;
    border: none;
    min-width: 96px;
}
QPushButton#primary:hover { background-color: #2ee072; }
QPushButton#primary:pressed { background-color: #1fb85a; }
QPushButton#primary:disabled { background-color: #1a4d32; color: #6b7c74; }
QPushButton#pov {
    background-color: #111111;
    border: 1px solid #303030;
    text-align: left;
    padding-left: 12px;
    padding-right: 12px;
    min-height: 52px;
    max-height: 52px;
    font-weight: 600;
}
QPushButton#pov:hover { background-color: #1a1a1a; }
QPushButton#pov[selected="true"] {
    background-color: #1c2a22;
    border: 1px solid #25d366;
    color: #f2f2f2;
}
QProgressBar {
    background-color: #111111;
    border: 1px solid #303030;
    border-radius: 3px;
    max-height: 6px;
    min-height: 6px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk { background-color: #25d366; border-radius: 3px; }
QWidget#central[dragActive="true"] { background-color: #14241c; }
"""


class FormatChoice(QFrame):
    selected = Signal(str)

    def __init__(self, key: str, title: str, subtitle: str, glyph: str) -> None:
        super().__init__()
        self.key = key
        self.setObjectName("formatChoice")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setProperty("selected", False)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(10)
        icon = QFrame()
        icon.setObjectName("iconBox")
        icon.setFixedSize(36, 36)
        icon_layout = QVBoxLayout(icon)
        icon_layout.setContentsMargins(0, 0, 0, 0)
        glyph_label = QLabel(glyph)
        glyph_label.setObjectName("glyph")
        glyph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_layout.addWidget(glyph_label)
        text = QVBoxLayout()
        text.setSpacing(1)
        name = QLabel(title)
        name.setObjectName("formatTitle")
        sub = QLabel(subtitle)
        sub.setObjectName("formatSub")
        text.addWidget(name)
        text.addWidget(sub)
        layout.addWidget(icon)
        layout.addLayout(text, 1)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.selected.emit(self.key)
        super().mousePressEvent(event)

    def set_selected(self, on: bool) -> None:
        self.setProperty("selected", on)
        self.style().unpolish(self)
        self.style().polish(self)
        for child in self.findChildren(QWidget):
            child.style().unpolish(child)
            child.style().polish(child)


class InspectWorker(QThread):
    completed = Signal(object, str, int)
    failed = Signal(str)

    def __init__(self, archive: Path) -> None:
        super().__init__()
        self.archive = archive

    def run(self) -> None:
        try:
            with zipfile.ZipFile(self.archive) as archive:
                selected, _total_size = validate_zip_members(
                    archive,
                    include=lambda member: member.filename.casefold().endswith(".txt"),
                )
                chat = parse_zip_export(archive, [member for member, _posix in selected])
                count = sum(1 for message in chat.messages if message.has_content())
                self.completed.emit(chat.participants, chat.title, count)
        except Exception as exc:
            self.failed.emit(_format_error(exc))


class RenderWorker(QThread):
    progress = Signal(int, int)
    stage = Signal(str)
    completed = Signal(str)
    cancelled = Signal()
    failed = Signal(str)

    def __init__(self, archive: Path, output: Path, participant: str, output_format: str) -> None:
        super().__init__()
        self.archive = archive
        self.output = output
        self.participant = participant
        self.output_format = output_format
        self._last_percent = -1

    def run(self) -> None:
        try:
            if self.output_format == "html":
                render_archive_html_zip(
                    self.archive,
                    self.output,
                    self.participant,
                    WALLPAPER,
                    self._report_progress,
                    cancelled=self.isInterruptionRequested,
                    on_stage=self.stage.emit,
                )
            elif self.output_format == "epub":
                render_archive_epub(
                    self.archive,
                    self.output,
                    self.participant,
                    WALLPAPER,
                    self._report_progress,
                    cancelled=self.isInterruptionRequested,
                    on_stage=self.stage.emit,
                )
            else:
                staging = _staging_dir(self.output.parent)
                with tempfile.TemporaryDirectory(prefix="whatsapp-export-", dir=str(staging)) as temp:
                    root = Path(temp)
                    self.stage.emit("Unpacking archive…")
                    safe_extract_zip(self.archive, root)
                    if self.isInterruptionRequested():
                        raise ExportCancelledError("Export cancelled.")
                    self.stage.emit("Parsing messages…")
                    chat = parse_export(root)
                    chat.mark_outgoing(self.participant)
                    if self.isInterruptionRequested():
                        raise ExportCancelledError("Export cancelled.")
                    self.stage.emit("Rendering PDF…")
                    render_chat_pdf(chat, self.output, WALLPAPER, self._report_progress)
            self.completed.emit(str(self.output))
        except ExportCancelledError:
            self.cancelled.emit()
        except OSError as exc:
            self.failed.emit(_disk_error(exc, self.output))
        except Exception as exc:
            self.failed.emit(_format_error(exc))

    def _report_progress(self, done: int, total: int) -> None:
        percent = round(done * 100 / max(total, 1))
        if percent != self._last_percent:
            self._last_percent = percent
            self.progress.emit(done, total)


def _staging_dir(preferred: Path) -> Path:
    preferred.mkdir(parents=True, exist_ok=True)
    return preferred.resolve()


def _disk_error(exc: OSError, output: Path) -> str:
    if exc.errno != errno.ENOSPC:
        return _format_error(exc)
    drive = output.resolve().drive or output.anchor or "the output drive"
    return (
        f"No space left on {drive}. Unpacking the chat and writing the export both happen "
        f"next to the output file, so that drive needs roughly the unzipped chat size plus "
        f"the finished file. Windows temp on C: is no longer used for this step. "
        f"Original error: {exc}"
    )


def _format_error(exc: Exception) -> str:
    details = "".join(traceback.format_exception_only(type(exc), exc)).strip()
    return details or str(exc)


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    if size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    return f"{size / (1024 * 1024 * 1024):.2f} GB"


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("WhatsApp Chat Exporter")
        self.setMinimumSize(880, 560)
        self.resize(980, 620)
        self.setAcceptDrops(True)
        self._worker: QThread | None = None
        self._format = "epub"
        self._outgoing = ""
        self._participants: list[str] = []
        self._chat_title = ""
        self._message_count = 0
        self._build_ui()
        self._select_format("epub")

    def _build_ui(self) -> None:
        self._central = QWidget()
        self._central.setObjectName("central")
        root = QHBoxLayout(self._central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        rail = QFrame()
        rail.setObjectName("rail")
        rail.setFixedWidth(248)
        rail_layout = QVBoxLayout(rail)
        rail_layout.setContentsMargins(14, 20, 14, 16)
        rail_layout.setSpacing(6)
        rail_layout.addWidget(self._section_label("OUTPUT FORMAT"))
        self._format_tiles: dict[str, FormatChoice] = {}
        for key, title, subtitle, glyph in _FORMATS:
            tile = FormatChoice(key, title, subtitle, glyph)
            tile.selected.connect(self._select_format)
            self._format_tiles[key] = tile
            rail_layout.addWidget(tile)
        rail_layout.addStretch(1)
        root.addWidget(rail)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(28, 22, 28, 18)
        right_layout.setSpacing(14)

        header = QHBoxLayout()
        header.addWidget(self._section_label("EXPORT SETTINGS"))
        header.addStretch(1)
        right_layout.addLayout(header)

        file_row = QHBoxLayout()
        file_row.setSpacing(10)
        file_copy = QVBoxLayout()
        file_copy.setSpacing(2)
        self._file_name = QLabel("No export ZIP selected")
        self._file_name.setObjectName("fileName")
        self._file_meta = QLabel("Drop a WhatsApp ZIP anywhere, or browse")
        self._file_meta.setObjectName("muted")
        file_copy.addWidget(self._file_name)
        file_copy.addWidget(self._file_meta)
        file_row.addLayout(file_copy, 1)
        self.archive_button = QPushButton("Browse")
        self.archive_button.setObjectName("ghost")
        self.archive_button.setFixedSize(88, 32)
        self.archive_button.clicked.connect(self._choose_archive)
        file_row.addWidget(self.archive_button, 0, Qt.AlignmentFlag.AlignVCenter)
        right_layout.addLayout(file_row)
        right_layout.addWidget(self._divider())

        right_layout.addWidget(self._group_label("CHAT PERSPECTIVE"))
        self._pov_host = QWidget()
        self._pov_layout = QHBoxLayout(self._pov_host)
        self._pov_layout.setContentsMargins(0, 0, 0, 0)
        self._pov_layout.setSpacing(8)
        self._pov_hint = QLabel("Load a ZIP to choose whose messages appear as Me.")
        self._pov_hint.setObjectName("muted")
        self._pov_hint.setWordWrap(True)
        self._pov_buttons: dict[str, QPushButton] = {}
        self._pov_layout.addWidget(self._pov_hint)
        right_layout.addWidget(self._pov_host)
        right_layout.addWidget(self._divider())

        right_layout.addWidget(self._group_label("OUTPUT"))
        self.format_hint = QLabel(_FORMAT_SUMMARIES["epub"])
        self.format_hint.setObjectName("muted")
        self.format_hint.setWordWrap(True)
        right_layout.addWidget(self.format_hint)
        save_row = QHBoxLayout()
        save_label = QLabel("Save as")
        save_label.setObjectName("fieldLabel")
        save_label.setFixedWidth(64)
        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("Output file")
        self.output_edit.setFixedHeight(32)
        self.output_edit.setMinimumWidth(0)
        self.output_button = QPushButton("Browse")
        self.output_button.setObjectName("ghost")
        self.output_button.setFixedSize(88, 32)
        self.output_button.clicked.connect(self._choose_output)
        save_row.addWidget(save_label)
        save_row.addWidget(self.output_edit, 1)
        save_row.addWidget(self.output_button)
        right_layout.addLayout(save_row)

        right_layout.addStretch(1)
        self.status = QLabel("Select a WhatsApp export ZIP to begin.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        right_layout.addWidget(self.status)
        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(False)
        right_layout.addWidget(self.progress)

        actions = QHBoxLayout()
        actions.addStretch(1)
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("cancel")
        self.cancel_button.clicked.connect(self._cancel_clicked)
        self.generate_button = QPushButton("Export")
        self.generate_button.setObjectName("primary")
        self.generate_button.setEnabled(False)
        self.generate_button.setDefault(True)
        self.generate_button.clicked.connect(self._generate)
        actions.addWidget(self.cancel_button)
        actions.addWidget(self.generate_button)
        right_layout.addLayout(actions)

        root.addWidget(right, 1)
        self.setCentralWidget(self._central)

    def _section_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("sectionTitle")
        return label

    def _group_label(self, text: str) -> QLabel:
        label = QLabel(text)
        label.setObjectName("groupTitle")
        return label

    def _divider(self) -> QFrame:
        line = QFrame()
        line.setObjectName("divider")
        line.setFrameShape(QFrame.Shape.NoFrame)
        return line

    def _select_format(self, key: str) -> None:
        self._format = key
        for tile_key, tile in self._format_tiles.items():
            tile.set_selected(tile_key == key)
        self.format_hint.setText(_FORMAT_SUMMARIES[key])
        current = Path(self.output_edit.text())
        if current.name:
            self.output_edit.setText(str(self._default_output(current)))

    def _possessive(self, name: str) -> str:
        return f"{name}'" if name.casefold().endswith("s") else f"{name}'s"

    def _rebuild_pov_buttons(self, participants: list[str]) -> None:
        while self._pov_layout.count():
            item = self._pov_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        self._pov_buttons = {}
        if not participants:
            self._pov_hint = QLabel("Load a ZIP to choose whose messages appear as Me.")
            self._pov_hint.setObjectName("muted")
            self._pov_hint.setWordWrap(True)
            self._pov_layout.addWidget(self._pov_hint)
            self._outgoing = ""
            return
        for name in participants:
            button = QPushButton(f"{self._possessive(name)} POV\n{name} appear as Me")
            button.setObjectName("pov")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setProperty("selected", False)
            button.clicked.connect(lambda checked=False, value=name: self._set_outgoing(value))
            self._pov_layout.addWidget(button)
            self._pov_buttons[name] = button
        self._set_outgoing(participants[0])

    def _set_outgoing(self, name: str) -> None:
        self._outgoing = name
        for key, button in self._pov_buttons.items():
            button.setProperty("selected", key == name)
            button.style().unpolish(button)
            button.style().polish(button)

    def _outgoing_participant(self) -> str:
        return self._outgoing

    def _set_drag_active(self, active: bool) -> None:
        self._central.setProperty("dragActive", active)
        self._central.style().unpolish(self._central)
        self._central.style().polish(self._central)

    def _dropped_zip(self, event: QDragEnterEvent | QDropEvent) -> Path | None:
        if self._worker is not None or not event.mimeData().hasUrls():
            return None
        for url in event.mimeData().urls():
            if url.isLocalFile():
                path = Path(url.toLocalFile())
                if path.is_file() and path.suffix.casefold() == ".zip":
                    return path
        return None

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self._dropped_zip(event) is not None:
            event.acceptProposedAction()
            self._set_drag_active(True)
        else:
            event.ignore()

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        self._set_drag_active(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        self._set_drag_active(False)
        archive = self._dropped_zip(event)
        if archive is not None:
            event.acceptProposedAction()
            self._load_archive(archive)
        else:
            event.ignore()

    def _set_busy(self, busy: bool, *, exporting: bool = False) -> None:
        enabled = not busy
        self.archive_button.setEnabled(enabled)
        self.output_edit.setEnabled(enabled)
        self.output_button.setEnabled(enabled)
        for button in self._pov_buttons.values():
            button.setEnabled(enabled)
        for tile in self._format_tiles.values():
            tile.setEnabled(enabled)
        self.generate_button.setEnabled(enabled and bool(self._outgoing))
        self.cancel_button.setEnabled(True)
        self.cancel_button.setText("Cancel")

    def _choose_archive(self) -> None:
        if self._worker is not None:
            return
        selected, _ = QFileDialog.getOpenFileName(self, "Choose WhatsApp export", "", "ZIP archives (*.zip)")
        if selected:
            self._load_archive(Path(selected))

    def _load_archive(self, archive: Path) -> None:
        if self._worker is not None:
            return
        self._pending_archive = archive
        self.output_edit.setText(str(self._default_output(archive)))
        self._rebuild_pov_buttons([])
        self._participants = []
        self._set_busy(True)
        self._file_name.setText(archive.name)
        self._file_meta.setText(f"{_format_size(archive.stat().st_size)} · Reading chat…")
        self.status.setText("Reading export and detecting participants…")
        self.progress.setRange(0, 0)
        worker = InspectWorker(archive)
        worker.completed.connect(self._inspection_complete)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

    def _inspection_complete(self, participants: list[str], title: str, message_count: int) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._participants = participants
        self._chat_title = title
        self._message_count = message_count
        self._rebuild_pov_buttons(participants)
        archive = Path(self.output_edit.text())
        zip_path = getattr(self, "_pending_archive", None)
        size = _format_size(zip_path.stat().st_size) if zip_path and zip_path.is_file() else ""
        meta = " · ".join(part for part in (size, f"{message_count:,} messages", title) if part)
        self._file_meta.setText(meta)
        self.status.setText(f'Loaded “{title}”. Choose perspective, then export.')

    def _output_format(self) -> str:
        return self._format

    def _default_output(self, source: Path) -> Path:
        stem = source.name
        for suffix in (".html.zip", ".epub", ".zip", ".pdf"):
            if stem.casefold().endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        else:
            stem = source.stem
        fmt = self._output_format()
        if fmt == "epub":
            return source.with_name(f"{stem}.epub")
        if fmt == "html":
            return source.with_name(f"{stem}.html.zip")
        return source.with_name(f"{stem}.pdf")

    def _choose_output(self) -> None:
        if self._worker is not None:
            return
        fmt = self._output_format()
        if fmt == "epub":
            selected, _ = QFileDialog.getSaveFileName(
                self, "Save EPUB book", self.output_edit.text(), "EPUB books (*.epub)"
            )
            if selected:
                self.output_edit.setText(
                    selected if selected.casefold().endswith(".epub") else f"{selected}.epub"
                )
            return
        if fmt == "html":
            selected, _ = QFileDialog.getSaveFileName(
                self, "Save HTML ZIP", self.output_edit.text(), "ZIP archives (*.zip)"
            )
            if selected:
                path = Path(selected)
                if not path.name.casefold().endswith(".zip"):
                    path = path.with_suffix(".html.zip")
                elif not path.name.casefold().endswith(".html.zip"):
                    path = path.with_name(path.stem + ".html.zip")
                self.output_edit.setText(str(path))
            return
        selected, _ = QFileDialog.getSaveFileName(self, "Save PDF", self.output_edit.text(), "PDF files (*.pdf)")
        if selected:
            self.output_edit.setText(selected if selected.casefold().endswith(".pdf") else f"{selected}.pdf")

    def _archive_path(self) -> Path | None:
        pending = getattr(self, "_pending_archive", None)
        if pending is not None and pending.is_file():
            return pending
        return None

    def _generate(self) -> None:
        if self._worker is not None:
            return
        archive = self._archive_path()
        output = Path(self.output_edit.text())
        participant = self._outgoing_participant()
        if archive is None or not output.name or not participant:
            QMessageBox.warning(self, "Missing information", "Choose a valid export ZIP, output path, and perspective.")
            return
        self._set_busy(True, exporting=True)
        self.generate_button.setEnabled(False)
        self.generate_button.setText("Exporting…")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status.setText("Starting export…")
        worker = RenderWorker(archive, output, participant, self._output_format())
        worker.progress.connect(self._update_progress)
        worker.stage.connect(self._update_stage)
        worker.completed.connect(self._render_complete)
        worker.cancelled.connect(self._render_cancelled)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

    def _cancel_clicked(self) -> None:
        if isinstance(self._worker, RenderWorker):
            self.cancel_button.setEnabled(False)
            self.status.setText("Cancelling export…")
            self._worker.requestInterruption()
            return
        if self._worker is None:
            self.close()

    def _update_stage(self, label: str) -> None:
        self.status.setText(label)

    def _update_progress(self, done: int, total: int) -> None:
        self.progress.setValue(round(done * 100 / max(total, 1)))

    def _render_complete(self, output: str) -> None:
        self.progress.setValue(100)
        self.status.setText(f"Export created: {output}")
        self.generate_button.setText("Export")
        open_button = QMessageBox.question(
            self,
            "Export created",
            "The export was created successfully. Open it now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if open_button == QMessageBox.StandardButton.Yes:
            QDesktopServices.openUrl(QUrl.fromLocalFile(output))

    def _render_cancelled(self) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status.setText("Export cancelled.")
        self.generate_button.setText("Export")

    def _failed(self, message: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status.setText(message)
        self.generate_button.setText("Export")
        QMessageBox.critical(self, "Export failed", message)

    def _worker_finished(self) -> None:
        self._worker = None
        self._set_busy(False)
        self.generate_button.setText("Export")


def run() -> int:
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("WhatsApp Chat Exporter")
    application.setStyle("Fusion")
    font = QFont("Segoe UI", 10)
    font.setHintingPreference(QFont.HintingPreference.PreferFullHinting)
    application.setFont(font)
    application.setStyleSheet(_APP_STYLESHEET)
    window = MainWindow()
    window.show()
    return application.exec()
