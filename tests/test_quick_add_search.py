from __future__ import annotations

import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, Qt, QThreadPool, QUrl
from PySide6.QtGui import QColor, QFocusEvent, QImage, QKeySequence, QShortcut
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

from app.models.bible import BibleBook, BibleChapter, BibleIndexEntry, BibleTranslation, BibleVerse
from app.models.service import Service, TextItem
from app.models.song import Song, Verse
from app.models.theme import default_theme
from app.stores.bible_store import BibleStore
from app.stores.output_store import OutputStore
from app.stores.service_store import ServiceStore
from app.stores.song_store import SongStore
from app.widgets.quick_add_search import QuickAddSearch
from app.widgets.service_list import ServiceList


class QuickAddSearchTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.service_store = ServiceStore()
        self.service_store.set_service(
            Service("service", "1.0", "Sunday", "2026-09-06", default_theme())
        )
        self.song_store = SongStore()
        self.song_store._songs = [
            Song(
                id="song-1",
                title="Crown Him with Many Crowns",
                author="Matthew Bridges",
                verses=[Verse("v1", "Crown Him with many crowns")],
                verse_order=["v1"],
            )
        ]
        self.bible_store = BibleStore()
        self.bible_store._index = [
            BibleIndexEntry("csb", "Christian Standard Bible", "CSB", "en", "csb.sqlite3")
        ]
        self.translation = BibleTranslation(
            id="csb",
            name="Christian Standard Bible",
            abbreviation="CSB",
            language="en",
            books=[
                BibleBook(
                    43,
                    "John",
                    [
                        BibleChapter(
                            1,
                            [BibleVerse(number, f"Verse {number}") for number in range(1, 52)],
                        )
                    ],
                )
            ],
        )

    def test_search_finds_song_and_media_without_false_scripture_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            media_path = Path(temporary_directory) / "Crown Him background.jpg"
            media_path.write_bytes(b"")
            media_directories = (("image", media_path.parent, {".jpg"}),)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", media_directories):
                widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
                widget._search.setText("Crown Him")
                widget._refresh_results()

        self.assertEqual([result.kind for result in widget._results], ["song", "image"])
        widget._list.setCurrentRow(0)
        widget._insert_current()
        assert self.service_store.service is not None
        self.assertEqual(self.service_store.service.items[-1].title, "Crown Him with Many Crowns")

    def test_search_matches_song_titles_ignoring_punctuation_like_song_browser(self) -> None:
        self.song_store._songs.append(
            Song(
                id="song-2",
                title="Here I Am, Lord (Don\u2019t Be Afraid)",
                author=None,
                verses=[Verse("v1", "Here I am, Lord")],
                verse_order=["v1"],
            )
        )
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)

        for query in ("here i am lord", "dont be afraid", "don't be"):
            with self.subTest(query=query):
                widget._search.setText(query)
                widget._refresh_results()
                self.assertEqual([result.value for result in widget._results], ["song-2"])

        widget._search.setText("none")
        widget._refresh_results()
        self.assertEqual(widget._results, [])

    def test_enter_inserts_only_result_without_waiting_for_debounce(self) -> None:
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget._search.setText("Crown Him with Many Crowns")

        QTest.keyClick(widget._search, Qt.Key.Key_Return)

        assert self.service_store.service is not None
        self.assertEqual(len(self.service_store.service.items), 1)
        self.assertEqual(self.service_store.service.items[0].title, "Crown Him with Many Crowns")
        self.assertEqual(
            self.service_store.selected_item_id,
            self.service_store.service.items[0].id,
        )

    def test_input_focus_changes_gate_window_shortcuts(self) -> None:
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        focus_states: list[bool] = []
        widget.input_focus_changed.connect(focus_states.append)

        QApplication.sendEvent(
            widget._search,
            QFocusEvent(QEvent.Type.FocusIn),
        )
        QApplication.sendEvent(
            widget._search,
            QFocusEvent(QEvent.Type.FocusOut),
        )

        self.assertEqual(focus_states, [True, False])

    def test_quick_add_highlights_new_item_after_existing_selection(self) -> None:
        assert self.service_store.service is not None
        self.service_store.add_item(TextItem(id="existing", title="Existing"))
        self.service_store.select_item("existing")
        output_store = OutputStore(self.service_store)
        service_list = ServiceList(self.service_store, output_store, self.song_store)
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget._search.setText("Crown Him")

        QTest.keyClick(widget._search, Qt.Key.Key_Return)

        added_item = self.service_store.service.items[1]
        self.assertEqual(self.service_store.selected_item_id, added_item.id)
        self.assertEqual(
            service_list.currentItem().data(Qt.ItemDataRole.UserRole),
            added_item.id,
        )

    def test_results_popup_does_not_change_quick_add_height(self) -> None:
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        initial_height = widget.sizeHint().height()

        widget._search.setText("Crown Him")
        widget._refresh_results()

        self.assertEqual(widget.sizeHint().height(), initial_height)
        self.assertFalse(widget._popup.isHidden())

    def test_horizontal_scrollbar_does_not_clip_result_rows(self) -> None:
        self.song_store._songs = [
            Song(f"song-{i}", f"Crown Him {'very long title ' * 15} {i}")
            for i in range(3)
        ]
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget.show()
        try:
            widget._search.setText("Crown Him")
            widget._refresh_results()
            QTest.qWait(100)
            self.assertTrue(widget._list.horizontalScrollBar().isVisible())
            last_row = widget._list.visualItemRect(widget._list.item(2))
            self.assertLess(last_row.bottom(), widget._list.viewport().height())
            long_height = widget._list.height()
            self.song_store._songs = [
                Song(f"song-{i}", f"Crown Him {i}") for i in range(3)
            ]
            widget._refresh_results()
            QTest.qWait(100)
            self.assertFalse(widget._list.horizontalScrollBar().isVisible())
            self.assertLess(widget._list.height(), long_height)
        finally:
            widget.close()

    def test_enter_inserts_first_result_when_multiple_are_listed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            media_path = Path(temporary_directory) / "Crown Him background.jpg"
            media_path.write_bytes(b"")
            media_directories = (("image", media_path.parent, {".jpg"}),)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", media_directories):
                widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
                widget._search.setText("Crown Him")
                widget._insert_first_result()

        assert self.service_store.service is not None
        self.assertEqual(len(self.service_store.service.items), 1)
        self.assertEqual(self.service_store.service.items[0].title, "Crown Him with Many Crowns")

    def test_arrow_selection_previews_and_inserts_the_selected_song(self) -> None:
        self.song_store._songs.append(
            Song(
                id="song-2",
                title="Crown Him with Many Crowns",
                author="Matthew Bridges",
                verses=[Verse("v1", "Alternate lyrics")],
            )
        )
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget._search.setText("Crown Him")
        widget._refresh_results()
        self.assertIn("Crown Him with many crowns", widget._preview._text.toPlainText())

        QTest.keyClick(widget._search, Qt.Key.Key_Down)

        self.assertIn("Alternate lyrics", widget._preview._text.toPlainText())
        self.song_store._songs[1].author = "Updated author"
        widget._refresh_results()
        self.assertIn("Alternate lyrics", widget._preview._text.toPlainText())
        assert self.service_store.service is not None
        self.assertEqual(len(self.service_store.service.items), 0)
        QTest.keyClick(widget._search, Qt.Key.Key_Return)
        inserted = self.service_store.service.items[0]
        self.assertEqual(inserted.song_id, "song-2")
        self.assertEqual(inserted.slides[0].content, "Alternate lyrics")

    def test_arrow_navigation_uses_the_latest_debounced_search(self) -> None:
        self.song_store._songs.append(
            Song("song-2", "Crown Him alternate", verses=[Verse("v1", "Alternate lyrics")])
        )
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget._search.setText("Crown Him")
        QTest.keyClick(widget._search, Qt.Key.Key_Down)
        self.assertIn("Alternate lyrics", widget._preview._text.toPlainText())
        QTest.keyClick(widget._search, Qt.Key.Key_Return)
        assert self.service_store.service is not None
        self.assertEqual(self.service_store.service.items[0].song_id, "song-2")

    def test_window_shortcuts_do_not_steal_quick_add_navigation_or_enter(self) -> None:
        self.song_store._songs.append(
            Song("song-2", "Crown Him alternate", verses=[Verse("v1", "Alternate lyrics")])
        )
        parent = QWidget()
        layout = QVBoxLayout(parent)
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        other = QLineEdit()
        layout.addWidget(widget)
        layout.addWidget(other)
        activated: list[str] = []
        shortcuts = []
        for key in ("Down", "Up", "Return", "Enter", "Escape"):
            shortcut = QShortcut(QKeySequence(key), parent)
            shortcut.activated.connect(lambda key=key: activated.append(key))
            shortcuts.append(shortcut)
        try:
            parent.show()
            parent.activateWindow()
            widget._search.setFocus()
            QTest.qWait(50)
            window = parent.windowHandle()
            assert window is not None
            for enter_key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                widget._search.setText("Crown Him")
                QTest.qWait(180)
                self.assertIs(QApplication.focusWidget(), widget._search)
                QTest.keyClick(window, Qt.Key.Key_Down)
                self.assertEqual(widget._list.currentRow(), 1)
                QTest.keyClick(window, Qt.Key.Key_Up)
                self.assertEqual(widget._list.currentRow(), 0)
                QTest.keyClick(window, Qt.Key.Key_Down)
                QTest.keyClick(window, enter_key)
            assert self.service_store.service is not None
            self.assertEqual(
                [item.song_id for item in self.service_store.service.items],
                ["song-2", "song-2"],
            )
            widget._search.setText("Crown Him")
            QTest.keyClick(window, Qt.Key.Key_Escape)
            self.assertEqual(widget._search.text(), "")
            self.assertEqual(activated, [])
            other.setFocus()
            QTest.qWait(20)
            QTest.keyClick(window, Qt.Key.Key_Down)
            self.assertEqual(activated, ["Down"])
        finally:
            parent.close()

    def test_visible_popup_keeps_focus_and_mouse_selection_updates_preview(self) -> None:
        self.song_store._songs.append(
            Song("song-2", "Crown Him alternate", verses=[Verse("v1", "Alternate lyrics")])
        )
        parent = QWidget()
        layout = QVBoxLayout(parent)
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        other = QLineEdit()
        layout.addWidget(widget)
        layout.addWidget(other)
        parent.show()
        QTest.qWait(50)
        widget._search.setFocus()
        QTest.qWait(50)
        widget._search.setText("Crown Him")
        widget._refresh_results()
        QTest.qWait(100)
        self.assertTrue(widget._popup.isVisible())
        self.assertIs(QApplication.focusWidget(), widget._search)
        item = widget._list.item(1)
        QTest.mouseClick(
            widget._list.viewport(), Qt.MouseButton.LeftButton,
            pos=widget._list.visualItemRect(item).center(),
        )
        self.assertIn("Alternate lyrics", widget._preview._text.toPlainText())
        other.setFocus()
        QTest.qWait(50)
        self.assertFalse(widget._popup.isVisible())
        parent.close()

    def test_double_click_adds_clicked_result_once(self) -> None:
        self.song_store._songs.append(
            Song("song-2", "Crown Him alternate", verses=[Verse("v1", "Alternate lyrics")])
        )
        parent = QWidget()
        layout = QVBoxLayout(parent)
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        layout.addWidget(widget)
        parent.show()
        widget._search.setFocus()
        widget._search.setText("Crown Him")
        QTest.qWait(250)
        item = widget._list.item(1)
        position = widget._list.visualItemRect(item).center()
        QTest.mouseClick(widget._list.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.mouseDClick(widget._list.viewport(), Qt.MouseButton.LeftButton, pos=position)
        QTest.qWait(50)
        assert self.service_store.service is not None
        self.assertEqual(len(self.service_store.service.items), 1)
        self.assertEqual(self.service_store.service.items[0].song_id, "song-2")
        parent.close()

    def test_scripture_preview_does_not_change_active_translation(self) -> None:
        other = BibleTranslation("other", "Other", "OTH", "en")
        self.bible_store._active = other
        self.bible_store._preferred_translation_id = "other"
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        with patch("app.widgets.quick_add_preview.bible_repo.load_bible", return_value=self.translation):
            widget._search.setText("John 1:2-3 (CSB)")
            widget._refresh_results()
            self._wait_for(lambda: "Verse 3" in widget._preview._text.toPlainText())
            QThreadPool.globalInstance().waitForDone()

        text = widget._preview._text.toPlainText()
        self.assertIn("John 1:2-3 (CSB)", text)
        self.assertIn("1:2  Verse 2", text)
        self.assertIn("1:3  Verse 3", text)
        self.assertNotIn("Verse 4", text)
        self.assertIs(self.bible_store.active_translation, other)
        self.assertEqual(self.bible_store.preferred_translation_id, "other")
        assert self.service_store.service is not None
        self.assertEqual(self.service_store.service.items, [])

    def test_missing_scripture_reference_is_explained(self) -> None:
        self.bible_store._active = self.translation
        widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
        widget._search.setText("John 99:1 (CSB)")
        widget._refresh_results()
        self._wait_for(lambda: "Preview unavailable" in widget._preview._text.toPlainText())
        QThreadPool.globalInstance().waitForDone()
        self.assertIn("No verses found", widget._preview._text.toPlainText())
        assert self.service_store.service is not None
        self.assertEqual(self.service_store.service.items, [])

    def test_image_preview_and_stale_scripture_result(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "Crown picture.png"
            image = QImage(32, 24, QImage.Format.Format_RGB32)
            image.fill(QColor("red"))
            self.assertTrue(image.save(str(path)))
            directories = (("image", path.parent, {".png"}),)
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", directories):
                widget._search.setText("Crown")
                widget._refresh_results()
                widget._list.setCurrentRow(1)
                self._wait_for(lambda: not widget._preview._image.pixmap().isNull())
                self.assertEqual(widget._preview._stack.currentWidget(), widget._preview._image)
                QThreadPool.globalInstance().waitForDone()

        started = threading.Event()
        release = threading.Event()

        def delayed_scripture(*_args: object) -> str:
            started.set()
            if not release.wait(5):
                raise TimeoutError("Preview test worker did not resume")
            return "Stale scripture"

        with patch("app.widgets.quick_add_preview._scripture_text", side_effect=delayed_scripture):
            try:
                widget._search.setText("John 1:1 (CSB)")
                widget._refresh_results()
                self._wait_for(started.is_set)
                widget._search.setText("Crown")
                widget._refresh_results()
                self.assertIn("Crown Him with many crowns", widget._preview._text.toPlainText())
            finally:
                release.set()
                QThreadPool.globalInstance().waitForDone()
                QApplication.processEvents()
        self.assertNotIn("Stale scripture", widget._preview._text.toPlainText())

    def test_unreadable_image_preview_shows_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "Crown invalid.png"
            path.write_bytes(b"not an image")
            directories = (("image", path.parent, {".png"}),)
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", directories):
                widget._search.setText("Crown")
                widget._refresh_results()
                widget._list.setCurrentRow(1)
                self._wait_for(lambda: "Preview unavailable" in widget._preview._text.toPlainText())
                QThreadPool.globalInstance().waitForDone()
                self.assertIn("Could not load image", widget._preview._text.toPlainText())

    def test_audio_preview_requires_play_and_stops_when_selection_changes(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "Crown audio.wav"
            path.touch()
            directories = (("audio", path.parent, {".wav"}),)
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", directories):
                widget._search.setText("Crown")
                widget._refresh_results()
                with patch.object(widget._preview._player, "setSource") as source, patch.object(
                    widget._preview._player, "play"
                ) as play, patch.object(
                    widget._preview._player, "stop", wraps=widget._preview._player.stop
                ) as stop:
                    widget._list.setCurrentRow(1)
                    self.assertFalse(widget._preview._controls.isHidden())
                    source.assert_called_with(QUrl.fromLocalFile(str(path.resolve())))
                    play.assert_not_called()
                    QTest.mouseClick(widget._preview._play, Qt.MouseButton.LeftButton)
                    play.assert_called_once()
                    stop.reset_mock()
                    widget._list.setCurrentRow(0)
                    stop.assert_called()
                    source.assert_called_with(QUrl())
                    self.assertTrue(widget._preview._controls.isHidden())
                    widget._list.setCurrentRow(1)
                    stop.reset_mock()
                    widget._popup.hide()
                    stop.assert_called()
                    source.assert_called_with(QUrl())

    def test_video_preview_displays_player_without_autoplay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            path = Path(temporary_directory) / "Crown video.mp4"
            path.write_bytes(b"video")
            directories = (("video", path.parent, {".mp4"}),)
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            with patch("app.widgets.quick_add_search._MEDIA_DIRECTORIES", directories):
                widget._search.setText("Crown")
                widget._refresh_results()
                with patch.object(widget._preview._player, "setSource"), patch.object(
                    widget._preview._player, "play"
                ) as play:
                    widget._list.setCurrentRow(1)
                    self.assertIs(widget._preview._stack.currentWidget(), widget._preview._video)
                    self.assertFalse(widget._preview._controls.isHidden())
                    play.assert_not_called()

    def _wait_for(self, condition) -> None:
        for _ in range(100):
            if condition():
                return
            QTest.qWait(20)
        self.fail("Timed out waiting for preview")

    def test_explicit_translation_scripture_search_inserts_requested_verses(self) -> None:
        def activate_translation(_bible_id: str) -> None:
            self.bible_store._active = self.translation

        with patch.object(self.bible_store, "set_active_translation", activate_translation):
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            widget._search.setText("John 1:1-14 (CSB)")
            widget._refresh_results()
            widget._list.setCurrentRow(0)
            widget._insert_current()

        assert self.service_store.service is not None
        scripture = self.service_store.service.items[-1]
        self.assertEqual(scripture.type, "scripture")
        self.assertEqual(scripture.bible, "csb")
        self.assertEqual(len(scripture.verses), 14)

    def test_abbreviated_whole_chapter_uses_preferred_translation(self) -> None:
        self.bible_store._preferred_translation_id = "csb"

        def activate_translation(_bible_id: str) -> None:
            self.bible_store._active = self.translation

        with patch.object(self.bible_store, "set_active_translation", activate_translation):
            widget = QuickAddSearch(self.service_store, self.song_store, self.bible_store)
            widget._search.setText("Joh 1")
            widget._refresh_results()
            self.assertEqual(widget._results[0].detail, "Scripture · CSB")
            widget._list.setCurrentRow(0)
            widget._insert_current()

        assert self.service_store.service is not None
        scripture = self.service_store.service.items[-1]
        self.assertEqual(scripture.reference, "John 1")
        self.assertEqual(len(scripture.verses), 51)


if __name__ == "__main__":
    unittest.main()