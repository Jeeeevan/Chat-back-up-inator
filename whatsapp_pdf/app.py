from __future__ import annotations

import errno
import tempfile
import traceback
from pathlib import Path

from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFileDialog,
    QFormLayout,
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

from .html_export import render_chat_html_zip
from .media import safe_extract_zip
from .parser import parse_export
from .renderer import render_chat_pdf

PROJECT_ROOT = Path(__file__).resolve().parent.parent
WALLPAPER = PROJECT_ROOT / "Assets" / (
    "68747470733a2f2f7765622e77686174736170702e636f6d2f696d672f"
    "62672d636861742d74696c652d6461726b5f613462653531326537313935"
    "62366237333364393131306234303866303735642e706e67.png"
)


class InspectWorker(QThread):
    completed = Signal(object, str)
    failed = Signal(str)

    def __init__(self, archive: Path) -> None:
        super().__init__()
        self.archive = archive

    def run(self) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="whatsapp-pdf-inspect-") as temp:
                root = Path(temp)
                safe_extract_zip(
                    self.archive,
                    root,
                    include=lambda member: member.filename.casefold().endswith(".txt"),
                )
                chat = parse_export(root)
                self.completed.emit(chat.participants, chat.title)
        except Exception as exc:
            self.failed.emit(_format_error(exc))


class RenderWorker(QThread):
    progress = Signal(int, int)
    completed = Signal(str)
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
            staging = _staging_dir(self.output.parent)
            with tempfile.TemporaryDirectory(prefix="whatsapp-export-", dir=str(staging)) as temp:
                root = Path(temp)
                safe_extract_zip(self.archive, root)
                chat = parse_export(root)
                chat.mark_outgoing(self.participant)
                if self.output_format == "html":
                    render_chat_html_zip(chat, self.output, WALLPAPER, self._report_progress)
                else:
                    render_chat_pdf(chat, self.output, WALLPAPER, self._report_progress)
            self.completed.emit(str(self.output))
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
        self.setMinimumSize(680, 440)
        self._worker: QThread | None = None
        self._build_ui()

    def _build_ui(self) -> None:
        central = QWidget()
        layout = QVBoxLayout(central)
        title = QLabel("WhatsApp Chat Exporter")
        title.setStyleSheet("font-size: 22px; font-weight: 600;")
        subtitle = QLabel(
            "Choose an Android or iOS WhatsApp export ZIP. PDF keeps a screenshot-style archive; "
            "HTML ZIP plays images, video, and audio in any browser, including iPhone Safari."
        )
        subtitle.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(subtitle)

        form = QFormLayout()
        self.archive_edit = QLineEdit()
        archive_button = QPushButton("Browse…")
        archive_button.clicked.connect(self._choose_archive)
        archive_row = QHBoxLayout()
        archive_row.addWidget(self.archive_edit)
        archive_row.addWidget(archive_button)
        form.addRow("Export ZIP", archive_row)

        self.output_edit = QLineEdit()
        output_button = QPushButton("Browse…")
        output_button.clicked.connect(self._choose_output)
        output_row = QHBoxLayout()
        output_row.addWidget(self.output_edit)
        output_row.addWidget(output_button)
        form.addRow("Output file", output_row)

        self.format_combo = QComboBox()
        self.format_combo.addItem("PDF (screenshot pages)", "pdf")
        self.format_combo.addItem("HTML ZIP (playable media)", "html")
        self.format_combo.currentIndexChanged.connect(self._format_changed)
        form.addRow("Output format", self.format_combo)

        self.participant_combo = QComboBox()
        self.participant_combo.setEnabled(False)
        form.addRow("Messages sent by you", self.participant_combo)
        layout.addLayout(form)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        layout.addWidget(self.progress)

        self.status = QTextEdit()
        self.status.setReadOnly(True)
        self.status.setMaximumHeight(120)
        self.status.setPlainText("Select a WhatsApp export ZIP to begin.")
        layout.addWidget(self.status)

        action_row = QHBoxLayout()
        action_row.addStretch()
        self.generate_button = QPushButton("Generate")
        self.generate_button.setEnabled(False)
        self.generate_button.clicked.connect(self._generate)
        action_row.addWidget(self.generate_button)
        layout.addLayout(action_row)
        self.setCentralWidget(central)

    def _choose_archive(self) -> None:
        selected, _ = QFileDialog.getOpenFileName(self, "Choose WhatsApp export", "", "ZIP archives (*.zip)")
        if not selected:
            return
        archive = Path(selected)
        self.archive_edit.setText(str(archive))
        self.output_edit.setText(str(self._default_output(archive)))
        self.participant_combo.clear()
        self.participant_combo.setEnabled(False)
        self.generate_button.setEnabled(False)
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
        self.participant_combo.setEnabled(bool(participants))
        self.generate_button.setEnabled(bool(participants))
        self.status.setPlainText(
            f'Found chat “{title}” with {len(participants)} participant(s). '
            "Choose your name, then generate the export."
        )

    def _format_changed(self) -> None:
        current = Path(self.output_edit.text())
        if current.name:
            self.output_edit.setText(str(self._default_output(current)))

    def _output_format(self) -> str:
        return str(self.format_combo.currentData() or "pdf")

    def _default_output(self, source: Path) -> Path:
        stem = source.name
        for suffix in (".html.zip", ".zip", ".pdf"):
            if stem.casefold().endswith(suffix):
                stem = stem[: -len(suffix)]
                break
        else:
            stem = source.stem
        if self._output_format() == "html":
            return source.with_name(f"{stem}.html.zip")
        return source.with_name(f"{stem}.pdf")

    def _choose_output(self) -> None:
        if self._output_format() == "html":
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
        archive = Path(self.archive_edit.text())
        output = Path(self.output_edit.text())
        participant = self.participant_combo.currentText()
        if not archive.is_file() or not output.name or not participant:
            QMessageBox.warning(self, "Missing information", "Choose a valid export, output, and participant.")
            return
        self.generate_button.setEnabled(False)
        self.progress.setRange(0, 100)
        output_format = self._output_format()
        self.status.setPlainText("Generating export…")
        worker = RenderWorker(archive, output, participant, output_format)
        worker.progress.connect(self._update_progress)
        worker.completed.connect(self._render_complete)
        worker.failed.connect(self._failed)
        worker.finished.connect(self._worker_finished)
        self._worker = worker
        worker.start()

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

    def _failed(self, message: str) -> None:
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.status.setPlainText(f"Could not complete the operation:\n{message}")
        QMessageBox.critical(self, "Export failed", message)

    def _worker_finished(self) -> None:
        self._worker = None
        self.generate_button.setEnabled(self.participant_combo.count() > 0)


def run() -> int:
    application = QApplication.instance() or QApplication([])
    application.setApplicationName("WhatsApp Chat Exporter")
    window = MainWindow()
    window.show()
    return application.exec()
