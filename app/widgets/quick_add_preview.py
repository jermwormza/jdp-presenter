"""Preview the highlighted Quick Add result without changing application state."""
from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QRunnable, QSize, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import QImage, QImageReader, QPixmap
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app.models.bible import BibleTranslation
from app.persistence import bible_repo
from app.stores.bible_store import BibleStore
from app.stores.song_store import SongStore
from app.utils.bible_utils import find_verses, format_reference, parse_reference
from app.utils.song_utils import resolve_verse_order

_logger = logging.getLogger(__name__)


class _PreviewSignals(QObject):
    succeeded = Signal(int, object)
    failed = Signal(int, str)
    finished = Signal(int)


class _PreviewTask(QRunnable):
    def __init__(self, request: int, operation: Callable[[], str | QImage]) -> None:
        super().__init__()
        self.request = request
        self.operation = operation
        self.signals = _PreviewSignals()

    def run(self) -> None:
        try:
            self.signals.succeeded.emit(self.request, self.operation())
        except (OSError, ValueError, sqlite3.Error) as exc:
            self.signals.failed.emit(self.request, str(exc))
        except Exception as exc:
            _logger.exception("Quick Add preview failed")
            self.signals.failed.emit(self.request, str(exc))
        finally:
            self.signals.finished.emit(self.request)


def _scripture_text(reference: str, file_name: str, active: BibleTranslation | None) -> str:
    translation = active if active is not None else bible_repo.load_bible(file_name)
    parsed = parse_reference(reference)
    verses = find_verses(translation, parsed)
    if not verses:
        raise ValueError(f"No verses found for {reference} in {translation.name}.")
    heading = f"{format_reference(parsed, verses[0].book)} ({translation.abbreviation})"
    return heading + "\n\n" + "\n\n".join(
        f"{verse.chapter}:{verse.verse}  {verse.text}" for verse in verses
    )


def _read_image(path: str) -> QImage:
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    size = reader.size()
    if size.isValid():
        size.scale(QSize(360, 180), Qt.AspectRatioMode.KeepAspectRatio)
        reader.setScaledSize(size)
    image = reader.read()
    if image.isNull():
        raise ValueError(f"Could not load image: {reader.errorString()}")
    return image


class QuickAddPreview(QWidget):
    def __init__(
        self, song_store: SongStore, bible_store: BibleStore, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setObjectName("QuickAddPreview")
        self.setMinimumWidth(160)
        self.setMinimumHeight(220)
        self._song_store = song_store
        self._bible_store = bible_store
        self._request = 0
        self._media_active = False
        self._image_data: QImage | None = None
        self._tasks: dict[int, _PreviewTask] = {}
        self._pending: Callable[[], str | QImage] | None = None
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(100)
        self._timer.timeout.connect(self._run_pending)

        self._title = QLabel("Preview")
        self._title.setWordWrap(True)
        self._text = QPlainTextEdit()
        self._text.setReadOnly(True)
        self._text.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._image = QLabel()
        self._image.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._image.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self._image.installEventFilter(self)
        self._video = QVideoWidget()
        self._stack = QStackedWidget()
        self._stack.addWidget(self._text)
        self._stack.addWidget(self._image)
        self._stack.addWidget(self._video)

        self._player = QMediaPlayer(self)
        self._audio = QAudioOutput(self)
        self._player.setAudioOutput(self._audio)
        self._player.setVideoOutput(self._video)
        self._player.playingChanged.connect(self._playing_changed)
        self._player.errorOccurred.connect(self._media_error)
        self._play = QPushButton("Play")
        self._play.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._play.clicked.connect(self._toggle_playback)
        self._slider = QSlider(Qt.Orientation.Horizontal)
        self._slider.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._slider.setRange(0, 0)
        self._slider.sliderMoved.connect(self._player.setPosition)
        self._player.durationChanged.connect(self._slider.setMaximum)
        self._player.positionChanged.connect(self._position_changed)
        self._controls = QWidget()
        controls_layout = QHBoxLayout(self._controls)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.addWidget(self._play)
        controls_layout.addWidget(self._slider, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.addWidget(self._title)
        layout.addWidget(self._stack, 1)
        layout.addWidget(self._controls)
        self.clear()

    def clear(self) -> None:
        self._request += 1
        self._media_active = False
        self._timer.stop()
        self._pending = None
        self._player.stop()
        self._player.setSource(QUrl())
        self._slider.setRange(0, 0)
        self._controls.hide()
        self._image.clear()
        self._image_data = None
        self._text.clear()
        self._stack.setCurrentWidget(self._text)
        self._title.setText("Preview")

    def show_result(self, kind: str, label: str, value: str) -> None:
        self.clear()
        self._title.setText(label)
        if kind == "song":
            song = next((item for item in self._song_store.songs if item.id == value), None)
            if song is None:
                self._text.setPlainText("Song no longer exists in the library.")
                return
            order = song.verse_order or [verse.label for verse in song.verses]
            verses = resolve_verse_order(song.verses, order)
            metadata = [
                f"Author: {song.author or 'Unknown'}",
                f"CCLI: {song.ccli or '-'}",
                f"Key: {song.key or '-'}",
                f"Song ID: {song.id}",
            ]
            lyrics = "\n\n".join(f"{verse.label}\n{verse.text}" for verse in verses)
            self._text.setPlainText("\n".join(metadata) + "\n\n" + (lyrics or "No verses."))
        elif kind == "scripture":
            entry = next((item for item in self._bible_store.index if item.id == value), None)
            if entry is None:
                self._text.setPlainText("Bible translation no longer exists in the library.")
                return
            active = self._bible_store.active_translation
            active = active if active is not None and active.id == value else None
            self._text.setPlainText("Loading scripture preview...")
            self._start_task(lambda: _scripture_text(label, entry.file_name, active))
        elif kind == "image":
            self._text.setPlainText("Loading image preview...")
            self._start_task(lambda: _read_image(value))
        elif kind in ("video", "audio"):
            path = Path(value)
            if not path.is_file():
                self._text.setPlainText(f"Media file not found: {path}")
                return
            if kind == "video":
                self._stack.setCurrentWidget(self._video)
            else:
                self._text.setPlainText(f"Audio: {path.name}\n\nPress Play to preview.")
            self._title.setText(f"{label} - press Play to preview")
            self._controls.show()
            self._media_active = True
            self._player.setSource(QUrl.fromLocalFile(str(path.resolve())))
        else:
            self._text.setPlainText("Preview is not available for this item.")

    def _start_task(self, operation: Callable[[], str | QImage]) -> None:
        self._pending = operation
        self._timer.start()

    def _run_pending(self) -> None:
        if self._tasks:
            return
        operation = self._pending
        self._pending = None
        if operation is None:
            return
        request = self._request
        task = _PreviewTask(request, operation)
        task.signals.succeeded.connect(self._preview_ready)
        task.signals.failed.connect(self._preview_failed)
        task.signals.finished.connect(self._task_finished)
        self._tasks[request] = task
        QThreadPool.globalInstance().start(task)

    def _preview_ready(self, request: int, value: object) -> None:
        if request != self._request:
            return
        if isinstance(value, QImage):
            self._image_data = value
            self._stack.setCurrentWidget(self._image)
            self._render_image()
        elif isinstance(value, str):
            self._text.setPlainText(value)
            self._stack.setCurrentWidget(self._text)

    def _preview_failed(self, request: int, message: str) -> None:
        if request == self._request:
            self._text.setPlainText(f"Preview unavailable: {message}")
            self._stack.setCurrentWidget(self._text)

    def _task_finished(self, request: int) -> None:
        self._tasks.pop(request, None)
        if self._pending is not None and not self._timer.isActive():
            self._run_pending()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if watched is self._image and event.type() == QEvent.Type.Resize:
            self._render_image()
        return super().eventFilter(watched, event)

    def _render_image(self) -> None:
        if self._image_data is not None and not self._image.size().isEmpty():
            self._image.setPixmap(
                QPixmap.fromImage(self._image_data).scaled(
                    self._image.size(),
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )

    def _toggle_playback(self) -> None:
        if self._player.isPlaying():
            self._player.pause()
        else:
            self._player.play()

    def _playing_changed(self, playing: bool) -> None:
        self._play.setText("Pause" if playing else "Play")

    def _position_changed(self, position: int) -> None:
        if not self._slider.isSliderDown():
            self._slider.setValue(position)

    def _media_error(self, _error: QMediaPlayer.Error, message: str) -> None:
        if self._media_active:
            self._stack.setCurrentWidget(self._text)
            self._text.setPlainText(f"Media preview unavailable: {message or _error.name}")
