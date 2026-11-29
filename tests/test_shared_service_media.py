from __future__ import annotations

import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from app.models.bible import BibleBook, BibleChapter, BibleTranslation, BibleVerse
from app.models.service import DisplaySettings, ImageItem, Service, SongItem
from app.models.theme import BackgroundTheme, default_theme
from app.persistence.library_sync import Comparison, Difference, apply_selection, compare_libraries
from app.persistence.service_repo import load_service_from_path, save_service_to_path
from app.utils.media_paths import resolve_media_path
from app.widgets.background_operation import run_in_background
from app.widgets.library_sync_dialog import LibrarySyncDialog


class SharedServiceMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def test_external_media_is_copied_and_resolves_on_another_computer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "outside.png"
            source.write_bytes(b"image data")
            library = root / "first" / "media"
            theme = default_theme()
            theme.background.image_path = str(source)
            service = Service(
                id="1",
                version="1",
                name="Service",
                date="",
                theme=theme,
                items=[
                    ImageItem(
                        id="image",
                        path=str(source),
                        display_settings=DisplaySettings(
                            background=BackgroundTheme(image_path=str(source))
                        ),
                    ),
                    SongItem(id="song", linked_video=str(source)),
                ],
            )
            target = root / "service.json"
            with patch("app.persistence.service_repo.MEDIA_DIR", library):
                save_service_to_path(service, str(target))
            stored = json.loads(target.read_text(encoding="utf-8"))
            paths = [
                stored["items"][0]["path"],
                stored["theme"]["background"]["imagePath"],
                stored["items"][0]["displaySettings"]["background"]["imagePath"],
                stored["items"][1]["linkedVideo"],
            ]
            self.assertTrue(all(path.startswith("jdp-media:") for path in paths))
            second = root / "second" / "media"
            for reference in paths:
                relative = reference.removeprefix("jdp-media:")
                copied = second / relative
                copied.parent.mkdir(parents=True, exist_ok=True)
                copied.write_bytes((library / relative).read_bytes())
            source.unlink()
            loaded = load_service_from_path(target)
            with patch("app.utils.media_paths.MEDIA_DIR", second):
                for reference in paths:
                    self.assertEqual(Path(resolve_media_path(reference)).read_bytes(), b"image data")
                self.assertEqual(
                    Path(resolve_media_path(loaded.items[0].path)).read_bytes(), b"image data"
                )

    def test_service_sync_makes_existing_external_paths_portable(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            old_services, new_services = root / "old-services", root / "new-services"
            old_media, new_media = root / "old-media", root / "new-media"
            for folder in (old_services, new_services, old_media, new_media):
                folder.mkdir()
            image = root / "external.png"
            image.write_bytes(b"external")
            service = Service(
                id="1", version="1", name="Service", date="", theme=default_theme(),
                items=[ImageItem(id="image", path=str(image))],
            )
            source = old_services / "service.json"
            original = json.dumps(service.to_json_dict())
            source.write_text(original, encoding="utf-8")
            comparison = compare_libraries("services", old_services, new_services)
            apply_selection(comparison, {"service.json"}, old_media=old_media, new_media=new_media)
            self.assertEqual(source.read_text(encoding="utf-8"), original)
            stored = json.loads((new_services / "service.json").read_text(encoding="utf-8"))
            reference = stored["items"][0]["path"]
            self.assertTrue(reference.startswith("jdp-media:"))
            self.assertEqual(
                Path(resolve_media_path(reference, new_media)).read_bytes(), b"external"
            )

    def test_missing_media_does_not_replace_existing_service(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "service.json"
            target.write_text("original", encoding="utf-8")
            service = Service(
                id="1", version="1", name="Service", date="", theme=default_theme(),
                items=[ImageItem(id="image", path=str(root / "missing.png"))],
            )
            with patch("app.persistence.service_repo.MEDIA_DIR", root / "media"), self.assertRaises(
                FileNotFoundError
            ):
                save_service_to_path(service, str(target))
            self.assertEqual(target.read_text(encoding="utf-8"), "original")

    def test_legacy_windows_path_resolves_nested_media_and_reference_cannot_escape(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            path = root / "videos" / "nested" / "film.mp4"
            path.parent.mkdir(parents=True)
            path.write_bytes(b"video")
            self.assertEqual(
                Path(resolve_media_path(r"C:\old\data\media\videos\nested\film.mp4", root)),
                path,
            )
            for bad in ("jdp-media:../outside", "jdp-media:C:/outside",
                        "jdp-media:videos\\..\\outside"):
                with self.assertRaises(ValueError):
                    resolve_media_path(bad, root)

    def test_sync_dialog_defaults_to_copy_only_old_items(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            old, new = Path(temporary) / "old", Path(temporary) / "new"
            old.mkdir()
            new.mkdir()
            (old / "old.txt").write_text("old")
            (old / "conflict.txt").write_text("old")
            (new / "conflict.txt").write_text("new")
            (new / "new.txt").write_text("new")
            dialog = LibrarySyncDialog(compare_libraries("media", old, new))
            self.assertEqual(dialog.selected_keys(), {"old.txt"})
            for index in range(dialog._list.count()):
                item = dialog._list.item(index)
                if item.data(Qt.ItemDataRole.UserRole) == "conflict.txt":
                    item.setCheckState(Qt.CheckState.Checked)
            self.assertEqual(dialog.selected_keys(), {"old.txt", "conflict.txt"})

    def test_background_operation_keeps_qt_event_loop_running(self) -> None:
        fired: list[bool] = []
        QTimer.singleShot(0, lambda: fired.append(True))
        result = run_in_background(QWidget(), "Testing", lambda: (time.sleep(0.05), 7)[1])
        self.assertEqual(result, 7)
        self.assertEqual(fired, [True])

    def test_bible_conflict_preview_includes_changed_verses(self) -> None:
        old = BibleTranslation("1", "Bible", "B", "en", [
            BibleBook(1, "Genesis", [BibleChapter(1, [BibleVerse(1, "Old text")])])
        ])
        new = BibleTranslation("1", "Bible", "B", "en", [
            BibleBook(1, "Genesis", [BibleChapter(1, [BibleVerse(1, "New text")])])
        ])
        difference = Difference("1", "Bible", "conflict", old, new)
        dialog = LibrarySyncDialog(Comparison("bibles", Path("."), Path("."), (difference,)))
        dialog._list.setCurrentRow(0)
        details = dialog._details.toPlainText()
        self.assertIn("Old text", details)
        self.assertIn("New text", details)


if __name__ == "__main__":
    unittest.main()
