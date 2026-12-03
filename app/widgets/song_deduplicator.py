"""Dialog for finding duplicate songs and choosing which copy to keep."""
from __future__ import annotations

from PySide6.QtWidgets import (
    QButtonGroup,
    QDialog,
    QDialogButtonBox,
    QGroupBox,
    QLabel,
    QMessageBox,
    QRadioButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.models.song import Song
from app.stores.song_store import SongStore
from app.utils.song_utils import find_duplicate_song_groups

# QButtonGroup treats id -1 as "auto-assign", so use 0 for "keep all" and index + 1
# for each song in the group.
_KEEP_ALL_ID = 0


def _song_summary(song: Song) -> str:
    details = [song.author or "Unknown author"]
    verse_count = len(song.verses)
    details.append(f"{verse_count} verse{'s' if verse_count != 1 else ''}")
    stamp = (song.updated_at or song.created_at)[:10]
    if stamp:
        details.append(f"updated {stamp}")
    joined = " \u00b7 ".join(details)
    return f"Keep \u201c{song.title}\u201d \u2014 {joined}"


def _lyrics_preview(song: Song, max_lines: int = 8) -> str:
    lines: list[str] = []
    for verse in song.verses:
        lines.extend(verse.text.splitlines())
        if len(lines) >= max_lines:
            break
    preview = "\n".join(lines[:max_lines])
    return preview or "(no lyrics)"


class SongDeduplicatorDialog(QDialog):
    """Lists likely duplicate songs (ignoring case, punctuation, accents, and small
    spelling differences) and lets the user pick which copy to keep per group."""

    def __init__(self, song_store: SongStore, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("SongDeduplicatorDialog")
        self.setWindowTitle("Find Duplicate Songs")
        self.resize(680, 520)
        self._song_store = song_store
        self._groups: list[list[Song]] = []
        self._choices: list[QButtonGroup] = []

        layout = QVBoxLayout(self)
        self._summary = QLabel()
        self._summary.setWordWrap(True)
        layout.addWidget(self._summary)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        layout.addWidget(self._scroll, 1)

        buttons = QDialogButtonBox()
        self._remove_button = buttons.addButton(
            "Remove Duplicates", QDialogButtonBox.ButtonRole.ActionRole
        )
        self._remove_button.clicked.connect(self._remove_duplicates)
        close_button = buttons.addButton(QDialogButtonBox.StandardButton.Close)
        close_button.clicked.connect(self.reject)
        layout.addWidget(buttons)

        song_store.songs_changed.connect(self._rebuild)
        if not song_store.songs and not song_store.is_loading:
            song_store.load_songs_async()
        self._rebuild(song_store.songs)

    def _rebuild(self, songs: list[Song]) -> None:
        self._groups = find_duplicate_song_groups(songs)
        self._choices = []

        container = QWidget()
        container_layout = QVBoxLayout(container)
        for group in self._groups:
            box = QGroupBox(f"\u201c{group[0].title}\u201d ({len(group)} copies)")
            box_layout = QVBoxLayout(box)
            choice = QButtonGroup(box)
            choice.setExclusive(True)
            keep_all = QRadioButton("Keep all (don't remove any)")
            keep_all.setChecked(True)
            choice.addButton(keep_all, _KEEP_ALL_ID)
            box_layout.addWidget(keep_all)
            for index, song in enumerate(group):
                radio = QRadioButton(_song_summary(song))
                radio.setToolTip(_lyrics_preview(song))
                choice.addButton(radio, index + 1)
                box_layout.addWidget(radio)
            self._choices.append(choice)
            container_layout.addWidget(box)
        container_layout.addStretch(1)
        self._scroll.setWidget(container)

        if self._groups:
            duplicate_count = sum(len(group) - 1 for group in self._groups)
            self._summary.setText(
                f"Found {len(self._groups)} group(s) of likely duplicates "
                f"({duplicate_count} removable song(s)). In each group, choose the copy "
                "to keep \u2014 the others will be removed \u2014 or keep all."
            )
        elif self._song_store.is_loading:
            self._summary.setText("Loading songs\u2026")
        else:
            self._summary.setText("No duplicate songs found in the library.")
        self._remove_button.setEnabled(bool(self._groups))

    def _ids_to_remove(self) -> list[str]:
        ids: list[str] = []
        for group, choice in zip(self._groups, self._choices):
            keep_id = choice.checkedId()
            if keep_id == _KEEP_ALL_ID:
                continue
            keep_index = keep_id - 1
            ids.extend(
                song.id for index, song in enumerate(group) if index != keep_index
            )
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
            f"Remove {len(ids)} duplicate song(s) from the library?\n"
            "This cannot be undone.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        self._song_store.delete_songs(ids)
