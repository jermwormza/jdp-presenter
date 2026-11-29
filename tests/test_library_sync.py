from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from app.models.bible import BibleBook, BibleChapter, BibleTranslation, BibleVerse
from app.models.song import Song, Verse
from app.persistence import bible_repo, song_repo
from app.persistence.library_sync import apply_selection, compare_libraries


class LibrarySyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)
        self.old = self.root / "old"
        self.new = self.root / "new"
        self.old.mkdir()
        self.new.mkdir()

    def tearDown(self) -> None:
        self.temporary.cleanup()

    def _songs(self, directory: Path, songs: list[Song]) -> None:
        path = directory / "library.sqlite3"
        song_repo._ensure_database(path, migrate_legacy=False)
        with closing(sqlite3.connect(path)) as connection, connection:
            for song in songs:
                song_repo._write_song(connection, song)

    def _bibles(self, directory: Path, bibles: list[BibleTranslation]) -> None:
        path = directory / "library.sqlite3"
        bible_repo._ensure_database(path, migrate_legacy=False)
        with closing(sqlite3.connect(path)) as connection, connection:
            connection.execute("PRAGMA foreign_keys = ON")
            for bible in bibles:
                bible_repo._write_translation(connection, bible, f"{bible.id}.json")

    def test_select_individual_songs_without_losing_destination_items(self) -> None:
        old = [Song("shared", "Old", verses=[Verse("1", "old")]), Song("old", "Old only")]
        new = [Song("shared", "New", verses=[Verse("1", "new")]), Song("new", "New only")]
        self._songs(self.old, old)
        self._songs(self.new, new)
        comparison = compare_libraries("songs", self.old, self.new)
        self.assertEqual({d.key: d.kind for d in comparison.differences},
                         {"old": "old_only", "new": "new_only", "shared": "conflict"})
        apply_selection(comparison, {"old"})
        after = compare_libraries("songs", self.old, self.new)
        self.assertEqual({d.key: d.kind for d in after.differences},
                         {"new": "new_only", "shared": "conflict"})
        apply_selection(after, {"shared"})
        self.assertEqual([d.key for d in compare_libraries("songs", self.old, self.new).differences],
                         ["new"])

    def test_bibles_merge_at_translation_level(self) -> None:
        def bible(identifier: str, text: str) -> BibleTranslation:
            return BibleTranslation(identifier, identifier, identifier, "en", [
                BibleBook(1, "Genesis", [BibleChapter(1, [BibleVerse(1, text)])])
            ])
        self._bibles(self.old, [bible("shared", "old"), bible("old", "old")])
        self._bibles(self.new, [bible("shared", "new"), bible("new", "new")])
        comparison = compare_libraries("bibles", self.old, self.new)
        apply_selection(comparison, {"shared", "old"})
        self.assertEqual([d.key for d in compare_libraries("bibles", self.old, self.new).differences],
                         ["new"])

    def test_changed_destination_song_is_not_overwritten(self) -> None:
        self._songs(self.old, [Song("shared", "Old")])
        self._songs(self.new, [Song("shared", "New")])
        comparison = compare_libraries("songs", self.old, self.new)
        with closing(sqlite3.connect(self.new / "library.sqlite3")) as connection, connection:
            song_repo._write_song(connection, Song("shared", "Changed"))
        with self.assertRaisesRegex(ValueError, "changed since comparison"):
            apply_selection(comparison, {"shared"})
        with closing(sqlite3.connect(self.new / "library.sqlite3")) as connection:
            self.assertEqual(connection.execute("SELECT title FROM songs").fetchone()[0], "Changed")

    def test_legacy_destination_is_preserved_when_database_is_created(self) -> None:
        self._songs(self.old, [Song("old", "Old")])
        (self.new / "legacy.json").write_text(
            json.dumps(Song("legacy", "Legacy").to_json_dict()), encoding="utf-8"
        )
        comparison = compare_libraries("songs", self.old, self.new)
        apply_selection(comparison, {"old"})
        self.assertEqual([d.key for d in compare_libraries("songs", self.old, self.new).differences],
                         ["legacy"])
        self.assertTrue((self.new / "legacy.json").exists())

    def test_empty_database_still_imports_destination_legacy_songs(self) -> None:
        self._songs(self.old, [Song("old", "Old")])
        self._songs(self.new, [])
        (self.new / "legacy.json").write_text(
            json.dumps(Song("legacy", "Legacy").to_json_dict()), encoding="utf-8"
        )
        comparison = compare_libraries("songs", self.old, self.new)
        apply_selection(comparison, {"old"})
        self.assertEqual(
            [d.key for d in compare_libraries("songs", self.old, self.new).differences], ["legacy"]
        )

    def test_legacy_bible_destination_is_preserved(self) -> None:
        bible = BibleTranslation("old", "Old", "OLD", "en")
        legacy = BibleTranslation("legacy", "Legacy", "LEG", "en")
        self._bibles(self.old, [bible])
        (self.new / "legacy.json").write_text(
            json.dumps(legacy.to_json_dict()), encoding="utf-8"
        )
        (self.new / "index.json").write_text(
            json.dumps([{
                "id": "legacy", "name": "Legacy", "abbreviation": "LEG",
                "language": "en", "fileName": "legacy.json",
            }]),
            encoding="utf-8",
        )
        comparison = compare_libraries("bibles", self.old, self.new)
        apply_selection(comparison, {"old"})
        self.assertEqual(
            [d.key for d in compare_libraries("bibles", self.old, self.new).differences], ["legacy"]
        )

    def test_files_conflicts_stale_changes_and_overlap(self) -> None:
        (self.old / "same.txt").write_text("old")
        (self.new / "same.txt").write_text("new")
        (self.new / "keep.txt").write_text("keep")
        comparison = compare_libraries("media", self.old, self.new)
        (self.new / "same.txt").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed since comparison"):
            apply_selection(comparison, {"same.txt"})
        self.assertEqual((self.new / "same.txt").read_text(), "changed")
        comparison = compare_libraries("media", self.old, self.new)
        apply_selection(comparison, {"same.txt"})
        self.assertEqual((self.new / "same.txt").read_text(), "old")
        self.assertEqual((self.new / "keep.txt").read_text(), "keep")
        self.assertEqual((self.old / "same.txt").read_text(), "old")
        with self.assertRaisesRegex(ValueError, "overlap"):
            compare_libraries("media", self.root, self.new)


if __name__ == "__main__":
    unittest.main()
