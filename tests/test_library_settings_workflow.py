from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import ClassVar
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

from app.models.service import ImageItem, Service
from app.models.theme import default_theme
from app.widgets.settings_dialog import SettingsDialog


class _Settings:
    def __init__(self, values: dict[str, object]) -> None:
        self.values = values
        self.writes = 0

    def get(self, key: str, default: object = None) -> object:
        return self.values.get(key, default)

    def set(self, key: str, value: object) -> None:
        self.writes += 1
        self.values[key] = value


class _Prompt:
    ButtonRole = QMessageBox.ButtonRole
    StandardButton = QMessageBox.StandardButton
    choice = 0
    choices: ClassVar[list[int]] = []
    errors: ClassVar[list[str]] = []

    def __init__(self, parent: object) -> None:
        self.buttons: list[object] = []

    def setWindowTitle(self, text: str) -> None:
        pass

    def setText(self, text: str) -> None:
        pass

    def setInformativeText(self, text: str) -> None:
        pass

    def addButton(self, *args: object) -> object:
        button = object()
        self.buttons.append(button)
        return button

    def exec(self) -> None:
        pass

    def clickedButton(self) -> object:
        choice = self.choices.pop(0) if self.choices else self.choice
        return self.buttons[choice]

    @staticmethod
    def information(*args: object) -> None:
        pass

    @staticmethod
    def critical(parent: object, title: str, message: str) -> None:
        _Prompt.errors.append(message)


class LibrarySettingsWorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        root = Path(self.temporary.name)
        self.old = root / "old-services"
        self.new = root / "new-services"
        self.media = root / "media"
        for folder in (self.old, self.new, self.media):
            folder.mkdir()
        self.external = root / "outside.png"
        self.external.write_bytes(b"media")
        service = Service(
            id="1", version="1", name="Service", date="", theme=default_theme(),
            items=[ImageItem(id="image", path=str(self.external))],
        )
        self.source = self.old / "service.json"
        self.source.write_text(json.dumps(service.to_json_dict()), encoding="utf-8")
        self.settings = _Settings({
            "servicesDirectory": str(self.old),
            "mediaDirectory": str(self.media),
            "songsDirectory": str(root / "songs"),
            "biblesDirectory": str(root / "bibles"),
        })
        self.dialog = SettingsDialog(self.settings)  # type: ignore[arg-type]
        self.dialog._directory_edits["servicesDirectory"].setText(str(self.new))
        _Prompt.errors = []
        _Prompt.choices = []

    def tearDown(self) -> None:
        self.dialog.close()
        self.temporary.cleanup()

    def test_selected_services_are_copied_with_their_external_media(self) -> None:
        _Prompt.choice = 0
        with patch("app.widgets.settings_dialog.QMessageBox", _Prompt), patch(
            "app.widgets.settings_dialog.LibrarySyncDialog.exec",
            return_value=QDialog.DialogCode.Accepted,
        ):
            self.dialog._save_and_accept()
        self.assertEqual(_Prompt.errors, [])
        self.assertEqual(self.settings.values["servicesDirectory"], str(self.new))
        data = json.loads((self.new / "service.json").read_text(encoding="utf-8"))
        self.assertTrue(data["items"][0]["path"].startswith("jdp-media:"))
        self.assertTrue(self.source.exists())

    def test_using_new_folder_does_not_copy_old_items(self) -> None:
        _Prompt.choice = 1
        with patch("app.widgets.settings_dialog.QMessageBox", _Prompt):
            self.dialog._save_and_accept()
        self.assertEqual(self.settings.values["servicesDirectory"], str(self.new))
        self.assertFalse((self.new / "service.json").exists())

    def test_cancelling_does_not_copy_or_save_settings(self) -> None:
        _Prompt.choice = 2
        with patch("app.widgets.settings_dialog.QMessageBox", _Prompt):
            self.dialog._save_and_accept()
        self.assertEqual(self.settings.writes, 0)
        self.assertFalse((self.new / "service.json").exists())

    def test_missing_service_media_aborts_the_location_change(self) -> None:
        self.external.unlink()
        _Prompt.choice = 0
        with patch("app.widgets.settings_dialog.QMessageBox", _Prompt), patch(
            "app.widgets.settings_dialog.LibrarySyncDialog.exec",
            return_value=QDialog.DialogCode.Accepted,
        ):
            self.dialog._save_and_accept()
        self.assertEqual(self.settings.writes, 0)
        self.assertFalse((self.new / "service.json").exists())
        self.assertTrue(_Prompt.errors)
        self.assertIn("Service media not found", _Prompt.errors[0])

    def test_cancelling_a_later_library_change_does_not_apply_earlier_choices(self) -> None:
        root = self.old.parent
        old_songs, new_songs = root / "songs", root / "new-songs"
        old_songs.mkdir()
        new_songs.mkdir()
        (old_songs / "song.json").write_text(
            json.dumps({"id": "song", "title": "Old song", "verses": []}),
            encoding="utf-8",
        )
        self.dialog._directory_edits["songsDirectory"].setText(str(new_songs))
        _Prompt.choices = [0, 2]
        with patch("app.widgets.settings_dialog.QMessageBox", _Prompt), patch(
            "app.widgets.settings_dialog.LibrarySyncDialog.exec",
            return_value=QDialog.DialogCode.Accepted,
        ):
            self.dialog._save_and_accept()
        self.assertEqual(self.settings.writes, 0)
        self.assertFalse((new_songs / "library.sqlite3").exists())
        self.assertFalse((self.new / "service.json").exists())


if __name__ == "__main__":
    unittest.main()
