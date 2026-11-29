"""Run a blocking filesystem operation without blocking the Qt event loop."""
from __future__ import annotations

import logging
from collections.abc import Callable
from typing import TypeVar, cast

from PySide6.QtCore import Qt, QThread
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import QDialog, QLabel, QProgressBar, QVBoxLayout, QWidget

T = TypeVar("T")
_logger = logging.getLogger(__name__)


class _Worker(QThread):
    def __init__(self, operation: Callable[[], object]) -> None:
        super().__init__()
        self.operation = operation
        self.result: object = None
        self.error: Exception | None = None

    def run(self) -> None:
        try:
            self.result = self.operation()
        except Exception as exc:
            _logger.exception("Background operation failed")
            self.error = exc


class _WaitingDialog(QDialog):
    def __init__(self, parent: QWidget, message: str) -> None:
        super().__init__(parent)
        self.setWindowTitle("Please wait")
        self.setWindowModality(Qt.WindowModality.ApplicationModal)
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(message))
        progress = QProgressBar()
        progress.setRange(0, 0)
        layout.addWidget(progress)
        self.setMinimumWidth(420)

    def reject(self) -> None:
        pass

    def closeEvent(self, event: QCloseEvent) -> None:
        event.ignore()


def run_in_background(parent: QWidget, message: str, operation: Callable[[], T]) -> T:
    """Wait for a worker while continuing to process Qt events."""
    worker = _Worker(operation)
    dialog = _WaitingDialog(parent, message)
    worker.finished.connect(dialog.accept)
    worker.start()
    dialog.exec()
    worker.wait()
    if worker.error is not None:
        raise worker.error
    return cast(T, worker.result)
