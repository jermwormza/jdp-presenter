from __future__ import annotations

import os
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtGui import QFont
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton

from app.models.song import Song, Verse
from app.stores.song_store import SongStore
from app.utils.song_utils import find_duplicate_song_groups, normalize_song_title, song_similarity
from app.widgets.song_deduplicator import SongDeduplicatorDialog


def _song(song_id: str, title: str, lyrics: str | None = None) -> Song:
    return Song(
        id=song_id,
        title=title,
        verses=[Verse("v1", title if lyrics is None else lyrics)],
    )


class NormalizeSongTitleTests(unittest.TestCase):
    def test_ignores_case_punctuation_accents_and_spacing(self) -> None:
        self.assertEqual(normalize_song_title("Agnus D\u00e9i!!"), "agnus dei")
        self.assertEqual(
            normalize_song_title("  How   Great\u2014Thou Art\u2019 "),
            "how great thou art",
        )
        self.assertEqual(normalize_song_title("Don't\u200b stop!"), "dont stop")
        self.assertEqual(
            normalize_song_title("\u0421\u043b\u0430\u0432\u0430"), "\u0441\u043b\u0430\u0432\u0430"
        )


class SongSimilarityTests(unittest.TestCase):
    def test_normalization_and_verse_labels_do_not_change_exact_match(self) -> None:
        left = _song("a", "Don't Stop!", "D\u00e9j\u00e0 vu\nagain!")
        right = _song("b", "DONT STOP", "deja vu    again")
        right.verses[0].label = "chorus"
        right.verse_order = ["chorus", "chorus"]
        self.assertEqual(song_similarity(left, right), 1.0)

    def test_title_and_lyrics_have_explicit_weights(self) -> None:
        left = _song("a", "aaaaaa", "xxxxxx")
        title_only = _song("b", "aaaaaa", "yyyyyy")
        lyrics_only = _song("c", "bbbbbb", "xxxxxx")
        self.assertEqual(song_similarity(left, title_only), 0.25)
        self.assertEqual(song_similarity(left, lyrics_only), 0.75)
        self.assertEqual(song_similarity(title_only, lyrics_only), 0.0)
        self.assertEqual(song_similarity(left, title_only), song_similarity(title_only, left))

    def test_missing_lyrics_do_not_inflate_similarity(self) -> None:
        empty = _song("a", "A Title", "")
        other_empty = _song("b", "A TITLE!", "")
        with_lyrics = _song("c", "A Title", "Some words")
        self.assertEqual(song_similarity(empty, other_empty), 1.0)
        self.assertEqual(song_similarity(empty, with_lyrics), 0.25)
        self.assertEqual(song_similarity(_song("x", "", ""), _song("y", "", "")), 0.0)


class FindDuplicateSongGroupsTests(unittest.TestCase):
    def test_groups_titles_differing_in_case_punctuation_and_characters(self) -> None:
        songs = [
            _song("1", "Amazing Grace"),
            _song("2", "amazing grace!"),
            _song("3", "AMAZING  GRACE"),
            _song("4", "In Christ Alone"),
        ]
        groups = find_duplicate_song_groups(songs)
        self.assertEqual(len(groups), 1)
        self.assertEqual({song.id for song in groups[0]}, {"1", "2", "3"})

    def test_groups_near_identical_spellings(self) -> None:
        songs = [_song("1", "Amazing Grace"), _song("2", "Amzing Grace")]
        groups = find_duplicate_song_groups(songs)
        self.assertEqual(len(groups), 1)
        self.assertEqual({song.id for song in groups[0]}, {"1", "2"})

    def test_distinct_titles_are_not_grouped(self) -> None:
        songs = [_song("1", "Amazing Grace"), _song("2", "In Christ Alone")]
        self.assertEqual(find_duplicate_song_groups(songs), [])

    def test_quarter_step_thresholds_include_only_qualifying_pairs(self) -> None:
        left = _song("a", "aaaaaa", "xxxxxx")
        title_only = _song("b", "aaaaaa", "yyyyyy")
        lyrics_only = _song("c", "bbbbbb", "xxxxxx")
        for threshold in (0.25, 0.50, 0.75, 1.0):
            with self.subTest(threshold=threshold):
                self.assertEqual(
                    bool(find_duplicate_song_groups([left, title_only], similarity=threshold)),
                    threshold <= 0.25,
                )
                self.assertEqual(
                    bool(find_duplicate_song_groups([left, lyrics_only], similarity=threshold)),
                    threshold <= 0.75,
                )
                self.assertTrue(
                    find_duplicate_song_groups(
                        [left, _song("d", left.title, left.verses[0].text)],
                        similarity=threshold,
                    )
                )

    def test_groups_do_not_chain_unrelated_songs_through_a_shared_match(self) -> None:
        left = _song("a", "aaaaaa", "xxxxxx")
        bridge = _song("b", "aaaaaa", "yyyyyy")
        right = _song("c", "bbbbbb", "yyyyyy")
        groups = find_duplicate_song_groups([right, bridge, left], similarity=0.25)
        self.assertEqual(len(groups), 1)
        self.assertEqual({song.id for song in groups[0]}, {"a", "b"})
        self.assertEqual(groups, find_duplicate_song_groups([left, bridge, right], similarity=0.25))


class SongDeduplicatorDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def _store(self) -> SongStore:
        store = SongStore()
        store._songs = [
            _song("keep", "Amazing Grace"),
            _song("dup", "amazing grace!"),
            _song("other", "In Christ Alone"),
        ]
        return store

    def _wait_for_scan(self, dialog: SongDeduplicatorDialog) -> None:
        deadline = time.monotonic() + 5
        while dialog._scan_task is not None and time.monotonic() < deadline:
            QTest.qWait(10)
        self.assertIsNone(dialog._scan_task, "Duplicate song scan did not finish")

    def _dialog(self, store: SongStore) -> SongDeduplicatorDialog:
        dialog = SongDeduplicatorDialog(store)
        self._wait_for_scan(dialog)
        return dialog

    def test_dialog_is_visible_and_responsive_during_analysis(self) -> None:
        started = threading.Event()
        release = threading.Event()
        original = find_duplicate_song_groups

        def delayed_scan(songs: list[Song], *, similarity: float) -> list[list[Song]]:
            started.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release scan")
            return original(songs, similarity=similarity)

        with patch("app.widgets.song_deduplicator.find_duplicate_song_groups", delayed_scan):
            dialog = SongDeduplicatorDialog(self._store())
            try:
                dialog.show()
                QTest.qWait(50)
                self.assertTrue(started.is_set())
                self.assertTrue(dialog.isVisible())
                self.assertTrue(dialog._progress.isVisible())
                self.assertIn("Comparing", dialog._summary.text())
                self.assertFalse(dialog._threshold.isEnabled())
                self.assertFalse(dialog._remove_button.isEnabled())
                release.set()
                self._wait_for_scan(dialog)
                self.assertFalse(dialog._progress.isVisible())
                self.assertEqual(len(dialog._groups), 1)
            finally:
                release.set()
                self._wait_for_scan(dialog)
                dialog.close()

    def test_new_library_invalidates_a_scan_in_progress(self) -> None:
        started = threading.Event()
        release = threading.Event()
        original = find_duplicate_song_groups

        def delayed_scan(songs: list[Song], *, similarity: float) -> list[list[Song]]:
            if not started.is_set():
                started.set()
                if not release.wait(5):
                    raise TimeoutError("Test did not release scan")
            return original(songs, similarity=similarity)

        store = self._store()
        with patch("app.widgets.song_deduplicator.find_duplicate_song_groups", delayed_scan):
            dialog = SongDeduplicatorDialog(store)
            try:
                QTest.qWait(50)
                self.assertTrue(started.is_set())
                store._songs = [_song("new", "Unique")]
                store.songs_changed.emit(store.songs)
                release.set()
                self._wait_for_scan(dialog)
                self.assertEqual(dialog._groups, [])
                self.assertIn("No duplicate", dialog._summary.text())
            finally:
                release.set()
                self._wait_for_scan(dialog)
                dialog.close()

    def test_analysis_failure_is_shown(self) -> None:
        with patch(
            "app.widgets.song_deduplicator.find_duplicate_song_groups",
            side_effect=ValueError("analysis failed"),
        ):
            dialog = self._dialog(self._store())
        self.assertIn("analysis failed", dialog._summary.text())
        self.assertFalse(dialog._remove_button.isEnabled())
        self.assertTrue(dialog._threshold.isEnabled())
        dialog.close()

    def test_closing_during_analysis_does_not_apply_results(self) -> None:
        started = threading.Event()
        release = threading.Event()

        def delayed_scan(songs: list[Song], *, similarity: float) -> list[list[Song]]:
            started.set()
            if not release.wait(5):
                raise TimeoutError("Test did not release scan")
            return [songs[:2]]

        store = self._store()
        with patch("app.widgets.song_deduplicator.find_duplicate_song_groups", delayed_scan):
            dialog = SongDeduplicatorDialog(store)
            try:
                dialog.show()
                QTest.qWait(50)
                self.assertTrue(started.is_set())
                dialog.close()
                store.songs_changed.emit(store.songs)
                release.set()
                self._wait_for_scan(dialog)
                self.assertEqual(dialog._groups, [])
                self.assertTrue(dialog._closed)
            finally:
                release.set()
                self._wait_for_scan(dialog)
                dialog.close()

    def test_keep_all_is_the_default_and_removes_nothing(self) -> None:
        dialog = self._dialog(self._store())
        self.assertEqual(len(dialog._choices), 1)
        self.assertEqual(dialog._ids_to_remove(), [])

    def test_choosing_a_keeper_removes_the_other_copies(self) -> None:
        store = self._store()
        dialog = self._dialog(store)
        keeper_index = next(
            index for index, song in enumerate(dialog._groups[0]) if song.id == "keep"
        )
        keeper_button = dialog._choices[0].button(keeper_index + 1)
        assert keeper_button is not None
        keeper_button.setChecked(True)
        self.assertEqual(dialog._ids_to_remove(), ["dup"])

        with (
            patch("app.stores.song_store.song_repo.delete_song") as delete_song,
            patch.object(store, "load_songs_async") as reload_songs,
            patch(
                "app.widgets.song_deduplicator.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
        ):
            dialog._remove_duplicates()
        delete_song.assert_called_once_with("dup")
        reload_songs.assert_called_once_with(force=True)

    def test_no_duplicates_disables_removal(self) -> None:
        store = SongStore()
        store._songs = [_song("1", "Amazing Grace")]
        dialog = self._dialog(store)
        self.assertFalse(dialog._remove_button.isEnabled())
        self.assertIn("No duplicate songs", dialog._summary.text())

    def test_threshold_change_rescans_and_resets_removal_choices(self) -> None:
        store = SongStore()
        store._songs = [
            _song("a", "aaaaaa", "xxxxxx"),
            _song("b", "aaaaaa", "yyyyyy"),
        ]
        dialog = self._dialog(store)
        self.assertEqual(dialog._groups, [])
        dialog._threshold.setCurrentText("25%")
        self._wait_for_scan(dialog)
        self.assertEqual(len(dialog._groups), 1)
        dialog._propose.click()
        self.assertEqual(len(dialog._ids_to_remove()), 1)
        dialog._threshold.setCurrentText("50%")
        self._wait_for_scan(dialog)
        self.assertEqual(dialog._groups, [])
        self.assertEqual(dialog._ids_to_remove(), [])
        self.assertFalse(dialog._remove_button.isEnabled())
        dialog._threshold.setCurrentText("25%")
        self._wait_for_scan(dialog)
        self.assertEqual(dialog._ids_to_remove(), [])

    def test_best_copy_is_only_a_proposal_and_keep_all_clears_it(self) -> None:
        store = self._store()
        store._songs[0].author = "Known author"
        dialog = self._dialog(store)
        with patch.object(store, "delete_songs") as delete:
            dialog._propose.click()
            self.assertEqual(dialog._ids_to_remove(), ["dup"])
            self.assertTrue(dialog._remove_button.isEnabled())
            dialog._keep_all.click()
            self.assertEqual(dialog._ids_to_remove(), [])
            self.assertFalse(dialog._remove_button.isEnabled())
            delete.assert_not_called()

    def test_preview_preserves_all_verses_line_breaks_and_literal_text(self) -> None:
        store = self._store()
        first = store._songs[0]
        first.verses = [
            Verse(
                "v1", "<literal text>\nSecond line\n" + "\n".join(f"Line {i}" for i in range(10))
            ),
            Verse("c", "Last section\nLast line"),
        ]
        first.verse_order = ["c", "v1", "c"]
        store._songs[1].verses = [Verse("other", verse.text) for verse in first.verses]
        dialog = self._dialog(store)
        preview = next(
            button
            for button in dialog._scroll.findChildren(QPushButton)
            if button.accessibleName() == f"Preview {first.title} ({first.id})"
        )
        preview.click()
        text = dialog._preview.toPlainText()
        self.assertIn("<literal text>\nSecond line\nLine 0", text)
        self.assertIn("Line 9", text)
        self.assertIn("c\nLast section\nLast line", text)
        self.assertIn("Verse order: c v1 c", text)
        self.assertIn("Match to", text)
        title_cursor = dialog._preview.document().find(first.title)
        self.assertEqual(title_cursor.charFormat().fontWeight(), QFont.Weight.Bold)
        self.assertEqual(dialog._ids_to_remove(), [])

    def test_cancelling_confirmation_never_removes_songs(self) -> None:
        store = self._store()
        dialog = self._dialog(store)
        dialog._propose.click()
        with (
            patch.object(store, "delete_songs") as delete,
            patch(
                "app.widgets.song_deduplicator.QMessageBox.question",
                return_value=QMessageBox.StandardButton.No,
            ),
        ):
            dialog._remove_duplicates()
        delete.assert_not_called()

    def test_removal_failure_is_reported_and_library_reloaded(self) -> None:
        store = self._store()
        dialog = self._dialog(store)
        dialog._propose.click()
        with (
            patch.object(store, "delete_songs", side_effect=sqlite3.OperationalError("locked")),
            patch.object(store, "load_songs_async") as reload_songs,
            patch(
                "app.widgets.song_deduplicator.QMessageBox.question",
                return_value=QMessageBox.StandardButton.Yes,
            ),
            patch("app.widgets.song_deduplicator.QMessageBox.warning") as warning,
        ):
            dialog._remove_duplicates()
        self.assertIn("locked", warning.call_args.args[2])
        reload_songs.assert_called_once_with(force=True)


if __name__ == "__main__":
    unittest.main()
