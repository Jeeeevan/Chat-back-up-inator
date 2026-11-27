from __future__ import annotations

import errno
import tempfile
import traceback
import zipfile
from pathlib import Path

from PySide6.QtCore import Qt, QThread, QUrl, Signal
from PySide6.QtGui import QDesktopServices, QDragEnterEvent, QDragLeaveEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QTextEdit,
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

_APP_STYLESHEET = """
QMainWindow, QWidget#central {
    background-color: #0b141a;
    color: #e9edef;
    font-family: "Segoe UI", -apple-system, sans-serif;
    font-size: 13px;
}
QWidget#central[dragActive="true"] {
    background-color: #10242c;
}
QLabel {
    color: #e9edef;
}
QLabel#title {
    font-size: 22px;
    font-weight: 700;
    color: #f2f5f7;
}
QLabel#subtitle {
    color: #8696a0;
    font-size: 13px;
}
QFrame#card {
    background-color: #111b21;
    border: 1px solid #222e35;
    border-radius: 12px;
}
QFrame#card[dragActive="true"] {
    border: 1px dashed #25d366;
}
QLineEdit, QComboBox {
    background-color: #202c33;
    color: #e9edef;
    border: 1px solid #2a3942;
    border-radius: 8px;
    padding: 7px 10px;
    selection-background-color: #005c4b;
}
QLineEdit:focus, QComboBox:focus {
    border: 1px solid #25d366;
}
QLineEdit:disabled, QComboBox:disabled {
    color: #667781;
    background-color: #182229;
}
QComboBox::drop-down {
    border: none;
    width: 24px;
}
QComboBox QAbstractItemView {
    background-color: #202c33;
    color: #e9edef;
    border: 1px solid #2a3942;
    selection-background-color: #005c4b;
}
QPushButton {
    background-color: #202c33;
    color: #e9edef;
    border: 1px solid #2a3942;
    border-radius: 8px;
    padding: 7px 14px;
    font-weight: 500;
}
QPushButton:hover {
    background-color: #2a3942;
}
QPushButton:pressed {
    background-color: #182229;
}
QPushButton:disabled {
    color: #667781;
    background-color: #182229;
    border-color: #1f2c33;
}
QPushButton#primary {
    background-color: #25d366;
    color: #0b141a;
    border: none;
    font-weight: 700;
    padding: 8px 22px;
}
QPushButton#primary:hover {
    background-color: #2be06f;
}
QPushButton#primary:pressed {
    background-color: #1fb858;
}
QPushButton#primary:disabled {
    background-color: #1b4332;
    color: #667781;
}
QPushButton#danger {
    color: #f15c6d;
    border-color: #4a252a;
}
QPushButton#danger:hover {
    background-color: #3a1d22;
}
QProgressBar {
    background-color: #202c33;
    border: none;
    border-radius: 6px;
    height: 10px;
    text-align: center;
    color: transparent;
}
QProgressBar::chunk {
    background-color: #25d366;
    border-radius: 6px;
}
QTextEdit#status {
    background-color: #111b21;
    color: #aebac1;
    border: 1px solid #222e35;
    border-radius: 10px;
    padding: 8px 10px;
}
"""


class InspectWorker(QThread):
    completed = Signal(object, str)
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
                self.completed.emit(chat.participants, chat.title)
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


class MainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("WhatsApp Chat Exporter")
        self.setMinimumSize(700, 480)
        self.setAcceptDrops(True)
        self._worker: QThread | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        self._central = QWidget()
        self._central.setObjectName("central")
        layout = QVBoxLayout(self._central)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(14)

        title = QLabel("WhatsApp Chat Exporter")
        title.setObjectName("title")
        subtitle = QLabel(
            "Drop an Android or iOS WhatsApp export ZIP anywhere on this window, or browse below. "
            "HTML ZIP plays images, video, and audio in any browser; PDF creates a screenshot-style archive."
        )
        subtitle.setObjectName("subtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        self._card = QFrame()
        self._card.setObjectName("card")
        form = QFormLayout(self._card)
        form.setContentsMargins(18, 16, 18, 16)
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.archive_edit = QLineEdit()
        self.archive_edit.setPlaceholderText("Drop a WhatsApp .zip here or click Browse…")
        self.archive_button = QPushButton("Browse…")
        self.archive_button.clicked.connect(self._choose_archive)
        archive_row = QHBoxLayout()
        archive_row.setSpacing(8)
        archive_row.addWidget(self.archive_edit)
        archive_row.addWidget(self.archive_button)
        form.addRow("Export ZIP", archive_row)

        self.output_edit = QLineEdit()
        self.output_edit.setPlaceholderText("Output file path")
        self.output_button = QPushButton("Browse…")
        self.output_button.clicked.connect(self._choose_output)
        output_row = QHBoxLayout()
        output_row.setSpacing(8)
        output_row.addWidget(self.output_edit)
        output_row.addWidget(self.output_button)
        form.addRow("Output file", output_row)

        self.format_combo = QComboBox()
        self.format_combo.addItem("EPUB (Apple Books — one tap on iPhone)", "epub")
        self.format_combo.addItem("HTML ZIP (playable media in browser)", "html")
        self.format_combo.addItem("PDF (screenshot pages)", "pdf")
        self.format_combo.currentIndexChanged.connect(self._format_changed)
        form.addRow("Output format", self.format_combo)

        self.participant_combo = QComboBox()
        self.participant_combo.setEnabled(False)
        form.addRow("Messages sent by you", self.participant_combo)
        layout.addWidget(self._card)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.status = QTextEdit()
        self.status.setObjectName("status")
        self.status.setReadOnly(True)
        self.status.setMaximumHeight(110)
        self.status.setPlainText("Select or drop a WhatsApp export ZIP to begin.")
        layout.addWidget(self.status)

        action_row = QHBoxLayout()
        action_row.setSpacing(10)
        action_row.addStretch()
        self.cancel_button = QPushButton("Cancel")
        self.cancel_button.setObjectName("danger")
        self.cancel_button.setVisible(False)
        self.cancel_button.clicked.connect(self._cancel_export)
        action_row.addWidget(self.cancel_button)

        self.generate_button = QPushButton("Generate")
        self.generate_button.setObjectName("primary")
        self.generate_button.setEnabled(False)
        self.generate_button.clicked.connect(self._generate)
        action_row.addWidget(self.generate_button)
        layout.addLayout(action_row)
        self.setCentralWidget(self._central)

    def _set_drag_active(self, active: bool) -> None:
        for widget in (self._central, self._card):
            widget.setProperty("dragActive", active)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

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

    def _set_busy(self, busy: bool, *, cancellable: bool = False) -> None:
        self.archive_edit.setEnabled(not busy)
        self.archive_button.setEnabled(not busy)
        self.output_edit.setEnabled(not busy)
        self.output_button.setEnabled(not busy)
        self.format_combo.setEnabled(not busy)
        self.participant_combo.setEnabled(not busy and self.participant_combo.count() > 0)
        self.generate_button.setEnabled(not busy and self.participant_combo.count() > 0)
        self.cancel_button.setVisible(busy and cancellable)
        self.cancel_button.setEnabled(busy and cancellable)

    def _choose_archive(self) -> None:
        if self._worker is not None:
            return
        selected, _ = QFileDialog.getOpenFileName(self, "Choose WhatsApp export", "", "ZIP archives (*.zip)")
        if not selected:
            return
        self._load_archive(Path(selected))

    def _load_archive(self, archive: Path) -> None:
        if self._worker is not None:
            return
        self.archive_edit.setText(str(archive))
        self.output_edit.setText(str(self._default_output(archive)))
        self.participant_combo.clear()
        self._set_busy(True, cancellable=False)
        self.status.setPlainText("Reading export and detecting participants…")
        self.progress.setRange(0, 0)
        worker = InspectWorker(archive)
        worker.completed.connect(self._inspection_complete)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

    def _inspection_complete(self, participants: list[str], title: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.participant_combo.addItems(participants)
        self.status.setPlainText(
            f'Found chat “{title}” with {len(participants)} participant(s). '
            "Choose your name, then generate the export."
        )

    def _format_changed(self) -> None:
        current = Path(self.output_edit.text())
        if current.name:
            self.output_edit.setText(str(self._default_output(current)))

    def _output_format(self) -> str:
        return str(self.format_combo.currentData() or "epub")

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

    def _generate(self) -> None:
        if self._worker is not None:
            return
        archive = Path(self.archive_edit.text())
        output = Path(self.output_edit.text())
        participant = self.participant_combo.currentText()
        if not archive.is_file() or not output.name or not participant:
            QMessageBox.warning(self, "Missing information", "Choose a valid export, output, and participant.")
            return
        self._set_busy(True, cancellable=True)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        output_format = self._output_format()
        self.status.setPlainText("Starting export…")
        worker = RenderWorker(archive, output, participant, output_format)
        worker.progress.connect(self._update_progress)
        worker.stage.connect(self._update_stage)
        worker.completed.connect(self._render_complete)
        worker.cancelled.connect(self._render_cancelled)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

    def _cancel_export(self) -> None:
        if isinstance(self._worker, RenderWorker):
            self.cancel_button.setEnabled(False)
            self.status.setPlainText("Cancelling export…")
            self._worker.requestInterruption()

    def _update_stage(self, label: str) -> None:
        self.status.setPlainText(label)

    def _update_progress(self, done: int, total: int) -> None:
        self.progress.setValue(round(done * 100 / max(total, 1)))

    def _render_complete(self, output: str) -> None:
        self.progress.setValue(100)
        self.status.setPlainText(f"Export created:\n{output}")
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
        self.status.setPlainText("Export cancelled.")

    def _failed(self, message: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status.setPlainText(f"Could not complete the operation:\n{message}")
        QMessageBox.critical(self, "Export failed", message)

    def _worker_finished(self) -> None:
        self._worker = None
        self._set_busy(False)


def run() -> int:
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("WhatsApp Chat Exporter")
    application.setStyleSheet(_APP_STYLESHEET)
    window = MainWindow()
    window.show()
    return application.exec()
