from __future__ import annotations

import os
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox

from app.models.song import Song, Verse
from app.stores.song_store import SongStore
from app.utils.song_utils import find_duplicate_song_groups, normalize_song_title
from app.widgets.song_deduplicator import SongDeduplicatorDialog


def _song(song_id: str, title: str) -> Song:
    return Song(id=song_id, title=title, verses=[Verse("v1", "Lyrics")])


class NormalizeSongTitleTests(unittest.TestCase):
    def test_ignores_case_punctuation_accents_and_spacing(self) -> None:
        self.assertEqual(normalize_song_title("Agnus D\u00e9i!!"), "agnus dei")
        self.assertEqual(
            normalize_song_title("  How   Great\u2014Thou Art\u2019 "),
            "how great thou art",
        )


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

    def test_keep_all_is_the_default_and_removes_nothing(self) -> None:
        dialog = SongDeduplicatorDialog(self._store())
        self.assertEqual(len(dialog._choices), 1)
        self.assertEqual(dialog._ids_to_remove(), [])

    def test_choosing_a_keeper_removes_the_other_copies(self) -> None:
        store = self._store()
        dialog = SongDeduplicatorDialog(store)
        keeper_button = dialog._choices[0].button(1)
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
        dialog = SongDeduplicatorDialog(store)
        self.assertFalse(dialog._remove_button.isEnabled())
        self.assertIn("No duplicate songs", dialog._summary.text())


if __name__ == "__main__":
    unittest.main()
