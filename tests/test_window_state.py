from __future__ import annotations

import os
import unittest
from unittest.mock import Mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QApplication, QMainWindow, QSplitter, QToolButton, QWidget

from app.stores.display_store import DisplayStore
from app.stores.output_store import OutputStore
from app.stores.service_store import ServiceStore
from app.utils.window_state import (
    encode_geometry,
    encode_splitter_state,
    restore_geometry,
    restore_splitter_state,
)
from app.windows.control_window import ControlWindow


class WindowStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def test_window_geometry_round_trip_restores_position_and_size(self) -> None:
        window = QWidget()
        window.setGeometry(80, 90, 640, 480)
        encoded = encode_geometry(window)
        window.setGeometry(10, 20, 300, 200)

        restore_geometry(window, encoded)

        self.assertEqual(window.geometry().getRect(), (80, 90, 640, 480))

    def test_splitter_state_round_trip_restores_layout(self) -> None:
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(QWidget())
        splitter.addWidget(QWidget())
        splitter.resize(600, 200)
        splitter.setSizes([180, 420])
        expected_sizes = splitter.sizes()
        encoded = encode_splitter_state(splitter)
        splitter.setSizes([420, 180])

        restore_splitter_state(splitter, encoded)

        self.assertEqual(splitter.sizes(), expected_sizes)


class OutputToolbarTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.application = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self.window = ControlWindow.__new__(ControlWindow)
        QMainWindow.__init__(self.window)
        self.window._output_store = OutputStore(ServiceStore())
        self.window._display_store = DisplayStore()
        self.window._media_store = Mock()
        self.window._output_window = QWidget()
        self.window._output_normal_geometry = None
        self.window._show_hide_menu_action = QAction(self.window)
        self.toolbar = self.window._build_output_toolbar()
        self.window.addToolBar(self.toolbar)
        self.window._output_window.setGeometry(80, 90, 400, 300)
        self.window._output_window.show()
        self.application.processEvents()

    def tearDown(self) -> None:
        self.window._output_window.close()
        self.window.deleteLater()
        self.application.processEvents()

    def test_adjacent_icon_buttons_show_the_next_visibility_action(self) -> None:
        actions = self.toolbar.actions()
        show_hide = self.window._show_hide_action
        fullscreen = self.window._fullscreen_action
        self.assertEqual(actions.index(fullscreen), actions.index(show_hide) + 1)
        button = self.toolbar.widgetForAction(show_hide)
        self.assertIsInstance(button, QToolButton)
        assert isinstance(button, QToolButton)
        self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.assertEqual(show_hide.toolTip(), "Show Output")
        self.assertEqual(self.window._show_hide_menu_action.text(), "Show")
        show_icon = show_hide.icon().cacheKey()

        show_hide.trigger()
        self.assertFalse(self.window._output_store.is_black)
        self.assertEqual(show_hide.toolTip(), "Hide Output")
        self.assertEqual(self.window._show_hide_menu_action.text(), "Hide")
        self.assertNotEqual(show_hide.icon().cacheKey(), show_icon)
        self.window._output_store.set_black(True)
        self.assertEqual(show_hide.toolTip(), "Show Output")

    def test_fullscreen_toggle_tracks_external_changes_and_restores_geometry(self) -> None:
        action = self.window._fullscreen_action
        button = self.toolbar.widgetForAction(action)
        self.assertIsInstance(button, QToolButton)
        assert isinstance(button, QToolButton)
        self.assertEqual(button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.assertEqual(action.toolTip(), "Show Output Full Screen")
        enter_icon = action.icon().cacheKey()
        geometry = self.window._output_window.geometry()

        action.trigger()
        self.assertTrue(self.window._output_window.isFullScreen())
        self.assertEqual(action.toolTip(), "Exit Full Screen")
        self.assertNotEqual(action.icon().cacheKey(), enter_icon)
        action.trigger()
        self.assertFalse(self.window._output_window.isFullScreen())
        self.assertEqual(action.toolTip(), "Show Output Full Screen")
        self.assertEqual(self.window._output_window.geometry(), geometry)

        self.window._output_window.setGeometry(120, 110, 320, 240)
        moved_geometry = self.window._output_window.geometry()
        self.window._output_window.showFullScreen()
        self.assertEqual(action.toolTip(), "Exit Full Screen")
        action.trigger()
        self.assertEqual(self.window._output_window.geometry(), moved_geometry)
        self.assertEqual(action.toolTip(), "Show Output Full Screen")
        self.window._output_window.showFullScreen()
        self.window._output_window.showNormal()
        self.assertEqual(action.toolTip(), "Show Output Full Screen")


if __name__ == "__main__":
    unittest.main()