"""Dialog for finding duplicate songs and choosing which copy to keep."""

from __future__ import annotations

import logging
import sqlite3

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, Signal, Slot
from PySide6.QtGui import QFont, QTextBlockFormat, QTextCharFormat, QTextCursor
from PySide6.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSplitter,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from app.models.song import Song
from app.stores.song_store import SongStore
from app.utils.song_utils import find_duplicate_song_groups, song_similarity

_logger = logging.getLogger(__name__)

# QButtonGroup treats id -1 as "auto-assign", so use 0 for "keep all" and index + 1
# for each song in the group.
_KEEP_ALL_ID = 0


class _ScanSignals(QObject):
    finished = Signal(int, list, str)


class _ScanTask(QRunnable):
    def __init__(self, revision: int, songs: list[Song], minimum: float) -> None:
        super().__init__()
        self.revision = revision
        self.songs = songs
        self.minimum = minimum
        self.signals = _ScanSignals()

    def run(self) -> None:
        try:
            groups = find_duplicate_song_groups(self.songs, similarity=self.minimum)
        except Exception as exc:
            _logger.exception("Duplicate song analysis failed")
            self.signals.finished.emit(self.revision, [], f"{type(exc).__name__}: {exc}")
        else:
            self.signals.finished.emit(self.revision, groups, "")


def _song_summary(song: Song) -> str:
    details = [song.author or "Unknown author"]
    verse_count = len(song.verses)
    details.append(f"{verse_count} verse{'s' if verse_count != 1 else ''}")
    stamp = (song.updated_at or song.created_at)[:10]
    if stamp:
        details.append(f"updated {stamp}")
    joined = " \u00b7 ".join(details)
    return f"Keep \u201c{song.title}\u201d \u2014 {joined}"


class SongDeduplicatorDialog(QDialog):
    """Review percentage-based matches and choose keepers before confirming removal."""

    def __init__(self, song_store: SongStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SongDeduplicatorDialog")
        self.setWindowTitle("Find Duplicate Songs")
        self.resize(1080, 650)
        self._song_store = song_store
        self._groups: list[list[Song]] = []
        self._choices: list[QButtonGroup] = []
        self._scanning = False
        self._scan_task: _ScanTask | None = None
        self._revision = 0
        self._closed = False
        self._load_failed = False

        layout = QVBoxLayout(self)
        controls = QHBoxLayout()
        controls.addWidget(QLabel("Minimum sameness:"))
        self._threshold = QComboBox()
        self._threshold.addItems(["25%", "50%", "75%", "100%"])
        self._threshold.setCurrentText("75%")
        controls.addWidget(self._threshold)
        self._keep_all = QPushButton("Keep All")
        self._keep_all.clicked.connect(self._keep_all_groups)
        controls.addWidget(self._keep_all)
        self._propose = QPushButton("Propose Best Copy")
        self._propose.setToolTip(
            "Select the copy with the most lyric content, then the most metadata. "
            "Ties keep the first listed copy. Review before removing anything."
        )
        self._propose.clicked.connect(self._propose_keepers)
        controls.addWidget(self._propose)
        controls.addStretch(1)
        layout.addLayout(controls)
        explanation = QLabel(
            "Sameness = 25% title + 75% lyrics, ignoring case, accents, punctuation, "
            "line wrapping, and verse labels. If both copies have no lyrics, titles alone "
            "are compared. Changing the minimum resets every group to Keep all."
        )
        explanation.setWordWrap(True)
        layout.addWidget(explanation)
        self._summary = QLabel()
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)
        self._progress = QProgressBar()
        self._progress.setRange(0, 0)
        self._progress.hide()
        layout.addWidget(self._progress)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._preview = QTextBrowser()
        self._preview.setAccessibleName("Duplicate song preview")
        self._preview.setMinimumWidth(280)
        self._preview.setPlaceholderText("Select Preview next to a song to inspect all its verses.")
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._scroll)
        splitter.addWidget(self._preview)
        splitter.setSizes([600, 450])
        layout.addWidget(splitter, 1)

        buttons = QDialogButtonBox()
        self._remove_button = buttons.addButton(
            "Remove Duplicates", QDialogButtonBox.ButtonRole.ActionRole
        )
        self._remove_button.clicked.connect(self._remove_duplicates)
        close_button = buttons.addButton(QDialogButtonBox.StandardButton.Close)
        close_button.clicked.connect(self.reject)
        layout.addWidget(buttons)

        self._threshold.currentIndexChanged.connect(
            lambda _index: self._rebuild(self._song_store.songs)
        )
        song_store.songs_changed.connect(self._rebuild)
        song_store.loading_changed.connect(self._on_loading_changed)
        song_store.load_failed.connect(self._on_load_failed)
        self.finished.connect(self._on_finished)
        if not song_store.songs and not song_store.is_loading:
            song_store.load_songs_async()
        self._rebuild(song_store.songs)

    def _rebuild(self, songs: list[Song]) -> None:
        if self._closed:
            return
        self._revision += 1
        self._groups = []
        self._choices = []
        self._preview.clear()
        self._set_controls_enabled(False)
        self._progress.show()
        if self._song_store.is_loading:
            self._summary.setText("Loading songs...")
            return
        self._load_failed = False
        self._summary.setText("Comparing song titles and lyrics...")
        if self._scan_task is not None:
            return
        self._start_scan(songs)

    def _start_scan(self, songs: list[Song]) -> None:
        minimum = int(self._threshold.currentText().rstrip("%")) / 100
        self._scanning = True
        task = _ScanTask(self._revision, list(songs), minimum)
        task.signals.finished.connect(self._scan_finished)
        self._scan_task = task
        QThreadPool.globalInstance().start(task)

    @Slot(int, list, str)
    def _scan_finished(self, revision: int, groups: list[list[Song]], error: str) -> None:
        self._scan_task = None
        self._scanning = False
        if self._closed:
            return
        if revision != self._revision:
            if not self._song_store.is_loading and not self._load_failed:
                self._start_scan(self._song_store.songs)
            return
        self._progress.hide()
        if error:
            self._summary.setText(f"Could not analyze duplicate songs: {error}")
            self._threshold.setEnabled(True)
            return
        self._groups = groups
        self._set_controls_enabled(True)
        self._populate_groups()

    def _populate_groups(self) -> None:
        container = QWidget()
        container_layout = QVBoxLayout(container)
        for group in self._groups:
            box = QGroupBox(
                f"\u201c{group[0].title}\u201d ({len(group)} copies, "
                f"at least {self._threshold.currentText()} match)"
            )
            box_layout = QVBoxLayout(box)
            choice = QButtonGroup(box)
            choice.setExclusive(True)
            keep_all = QRadioButton("Keep all (don't remove any)")
            keep_all.setChecked(True)
            choice.addButton(keep_all, _KEEP_ALL_ID)
            box_layout.addWidget(keep_all)
            for index, song in enumerate(group):
                radio = QRadioButton(_song_summary(song))
                choice.addButton(radio, index + 1)
                preview = QPushButton("Preview")
                preview.setAccessibleName(f"Preview {song.title} ({song.id})")
                preview.clicked.connect(
                    lambda _checked=False, song=song, reference=group[0]: self._show_preview(
                        song, reference
                    )
                )
                radio.clicked.connect(
                    lambda _checked=False, song=song, reference=group[0]: self._show_preview(
                        song, reference
                    )
                )
                row = QHBoxLayout()
                row.addWidget(radio, 1)
                row.addWidget(preview)
                box_layout.addLayout(row)
            self._choices.append(choice)
            choice.idToggled.connect(lambda _id, _checked: self._update_summary())
            container_layout.addWidget(box)
        container_layout.addStretch(1)
        self._scroll.setWidget(container)
        self._update_summary()
        if self._groups:
            self._show_preview(self._groups[0][0], self._groups[0][0])

    def _update_summary(self) -> None:
        if self._groups:
            self._summary.setText(
                f"Found {len(self._groups)} group(s) at {self._threshold.currentText()} "
                f"or above. {len(self._ids_to_remove())} song(s) marked for removal. "
                "Preview any copy without changing what is kept."
            )
        else:
            self._summary.setText(
                f"No duplicate songs found at {self._threshold.currentText()} or above."
            )
        self._remove_button.setEnabled(
            bool(self._ids_to_remove()) and not self._song_store.is_loading and not self._scanning
        )

    def _set_controls_enabled(self, enabled: bool) -> None:
        for control in (self._threshold, self._keep_all, self._propose, self._scroll):
            control.setEnabled(enabled)
        self._remove_button.setEnabled(enabled and bool(self._ids_to_remove()))

    def _on_loading_changed(self, loading: bool) -> None:
        if self._closed:
            return
        if loading:
            self._revision += 1
            self._load_failed = False
        self._set_controls_enabled(not loading and not self._scanning)
        if loading:
            self._summary.setText("Loading songs...")
            self._progress.show()

    def _on_load_failed(self, message: str) -> None:
        if self._closed:
            return
        self._load_failed = True
        self._summary.setText(f"Could not load the song library: {message}")
        self._progress.hide()
        self._set_controls_enabled(False)

    @Slot(int)
    def _on_finished(self, _result: int) -> None:
        self._closed = True
        self._song_store.songs_changed.disconnect(self._rebuild)
        self._song_store.loading_changed.disconnect(self._on_loading_changed)
        self._song_store.load_failed.disconnect(self._on_load_failed)

    def _keep_all_groups(self) -> None:
        for choice in self._choices:
            button = choice.button(_KEEP_ALL_ID)
            if button is not None:
                button.setChecked(True)
        self._update_summary()

    def _propose_keepers(self) -> None:
        for group, choice in zip(self._groups, self._choices):
            keep_index = max(
                range(len(group)),
                key=lambda index: (
                    sum(
                        character.isalnum()
                        for verse in group[index].verses
                        for character in verse.text
                    ),
                    sum(
                        bool(value)
                        for value in (
                            group[index].author,
                            group[index].copyright,
                            group[index].ccli,
                            group[index].key,
                            group[index].tempo,
                            group[index].capo,
                        )
                    ),
                ),
            )
            button = choice.button(keep_index + 1)
            if button is not None:
                button.setChecked(True)
        self._update_summary()

    def _show_preview(self, song: Song, reference: Song) -> None:
        self._preview.clear()
        cursor = self._preview.textCursor()
        heading = QTextCharFormat()
        heading.setFontWeight(QFont.Weight.Bold)
        heading.setFontPointSize(16)
        cursor.insertText(song.title, heading)
        body = QTextCharFormat()
        body.setFontPointSize(11)
        paragraph = QTextBlockFormat()
        paragraph.setTopMargin(0)
        paragraph.setBottomMargin(0)
        cursor.insertBlock(paragraph, body)
        cursor.insertText(
            f"Author: {song.author or 'Unknown'}\n"
            f"CCLI: {song.ccli or '-'}    Key: {song.key or '-'}\n"
            f"Verse order: {' '.join(song.verse_order or [verse.label for verse in song.verses])}\n"
            f"Song ID: {song.id}\n"
            f'Match to "{reference.title}": {int(song_similarity(song, reference) * 100)}%'
        )
        section = QTextBlockFormat()
        section.setTopMargin(14)
        section.setBottomMargin(4)
        verse_heading = QTextCharFormat(body)
        verse_heading.setFontWeight(QFont.Weight.Bold)
        for verse in song.verses:
            cursor.insertBlock(section, verse_heading)
            cursor.insertText(verse.label)
            cursor.insertBlock(paragraph, body)
            cursor.insertText(verse.text)
        if not song.verses:
            cursor.insertBlock(section, body)
            cursor.insertText("(no lyrics)")
        self._preview.moveCursor(QTextCursor.MoveOperation.Start)

    def _ids_to_remove(self) -> list[str]:
        ids: list[str] = []
        for group, choice in zip(self._groups, self._choices):
            keep_id = choice.checkedId()
            if keep_id <= _KEEP_ALL_ID:
                continue
            keep_index = keep_id - 1
            ids.extend(song.id for index, song in enumerate(group) if index != keep_index)
        return ids

    def _remove_duplicates(self) -> None:
        ids = self._ids_to_remove()
        if not ids:
            QMessageBox.information(
                self,
                "Find Duplicate Songs",
                "Choose which song to keep in at least one group first.",
            )
            return
        confirm = QMessageBox.question(
            self,
            "Remove Duplicate Songs",
            f"Remove {len(ids)} duplicate song(s) from the library?\nThis cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            self._song_store.delete_songs(ids)
        except (OSError, sqlite3.Error) as exc:
            QMessageBox.warning(
                self,
                "Remove Duplicate Songs",
                f"Could not finish removing duplicates: {exc}\n"
                "Some songs may already have been removed. The library will be reloaded.",
            )
            self._song_store.load_songs_async(force=True)
