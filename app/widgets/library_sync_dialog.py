"""Choose which old library items to copy into the new library."""
from __future__ import annotations

from itertools import zip_longest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.models.bible import BibleTranslation
from app.models.song import Song
from app.persistence.library_sync import Comparison, Difference, LibraryValue


def _describe(value: LibraryValue | None) -> str:
    if value is None:
        return "(not present)"
    if isinstance(value, Song):
        verses = "\n\n".join(f"{verse.label}\n{verse.text}" for verse in value.verses)
        return f"{value.title}\nAuthor: {value.author or '-'}\nUpdated: {value.updated_at or '-'}\n\n{verses}"
    if isinstance(value, BibleTranslation):
        chapters = sum(len(book.chapters) for book in value.books)
        verse_count = sum(len(chapter.verses) for book in value.books for chapter in book.chapters)
        return (
            f"{value.name} ({value.abbreviation})\nLanguage: {value.language}\n"
            f"{len(value.books)} books, {chapters} chapters, {verse_count} verses"
        )
    return f"File SHA-256: {value}"


def _bible_changes(old: BibleTranslation, new: BibleTranslation) -> str:
    changes: list[str] = []
    for old_book, new_book in zip_longest(old.books, new.books):
        if old_book is None or new_book is None:
            changes.append("A book exists in only one version.")
            break
        if old_book.name != new_book.name or old_book.number != new_book.number:
            changes.append(f"Book: {old_book.name} / {new_book.name}")
        for old_chapter, new_chapter in zip_longest(old_book.chapters, new_book.chapters):
            if old_chapter is None or new_chapter is None:
                changes.append(f"{old_book.name}: a chapter exists in only one version.")
                break
            if old_chapter.number != new_chapter.number:
                changes.append(
                    f"{old_book.name}: chapter {old_chapter.number} / {new_chapter.number}"
                )
            for old_verse, new_verse in zip_longest(old_chapter.verses, new_chapter.verses):
                if old_verse != new_verse:
                    old_text = f"{old_verse.number}: {old_verse.text}" if old_verse else "(missing)"
                    new_text = f"{new_verse.number}: {new_verse.text}" if new_verse else "(missing)"
                    changes.append(
                        f"{old_book.name} {old_chapter.number}\nOLD {old_text}\nNEW {new_text}"
                    )
                if len(changes) >= 5:
                    break
            if len(changes) >= 5:
                break
        if len(changes) >= 5:
            break
    return "\n\n".join(changes)


class LibrarySyncDialog(QDialog):
    def __init__(self, comparison: Comparison, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"Compare {comparison.kind.title()} Libraries")
        self.resize(760, 500)
        layout = QVBoxLayout(self)
        note = QLabel(
            "Checked items are copied from the old folder. Conflicts are unchecked: "
            "check one only to replace the new version. Items only in the new folder are kept."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        if comparison.kind == "services":
            media_note = QLabel(
                "Copied services also copy their referenced local media into the selected "
                "media folder, including when that folder is not being synced."
            )
            media_note.setWordWrap(True)
            layout.addWidget(media_note)
        self._list = QListWidget()
        for difference in comparison.differences:
            labels = {
                "old_only": "Only in old",
                "new_only": "Only in new (keep)",
                "conflict": "Different in both",
            }
            item = QListWidgetItem(f"{labels[difference.kind]}: {difference.label}")
            item.setData(Qt.ItemDataRole.UserRole, difference.key)
            if difference.kind != "new_only":
                item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(
                    Qt.CheckState.Checked
                    if difference.kind == "old_only"
                    else Qt.CheckState.Unchecked
                )
            self._list.addItem(item)
        layout.addWidget(self._list)
        self._differences = {difference.key: difference for difference in comparison.differences}
        self._details = QPlainTextEdit()
        self._details.setReadOnly(True)
        self._details.setMaximumHeight(160)
        self._details.setPlaceholderText("Select an item to inspect both versions.")
        self._list.currentItemChanged.connect(self._show_details)
        layout.addWidget(self._details)
        if not comparison.differences:
            layout.addWidget(QLabel("The two libraries contain the same items."))
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Copy selected")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _show_details(self, item: QListWidgetItem | None, _previous: QListWidgetItem | None) -> None:
        if item is None:
            self._details.clear()
            return
        difference: Difference = self._differences[item.data(Qt.ItemDataRole.UserRole)]
        details = f"OLD\n{_describe(difference.old)}\n\nNEW\n{_describe(difference.new)}"
        if isinstance(difference.old, BibleTranslation) and isinstance(
            difference.new, BibleTranslation
        ):
            changes = _bible_changes(difference.old, difference.new)
            if changes:
                details += f"\n\nFirst differences:\n{changes}"
        self._details.setPlainText(details)

    def selected_keys(self) -> set[str]:
        return {
            self._list.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self._list.count())
            if self._list.item(index).flags() & Qt.ItemFlag.ItemIsUserCheckable
            and self._list.item(index).checkState() == Qt.CheckState.Checked
        }
