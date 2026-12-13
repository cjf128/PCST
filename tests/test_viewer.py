import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QAction, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QToolBar

from pcst.app.configs import AppConfig, ConfigManager
from pcst.app.mode import LOADMode, VIEWMode
from pcst.core.geometry import CoordinateService, VolumeGeometry
from pcst.widgets.ImageViewer import ImageViewer
from pcst.widgets.MainWindow import MainWindow
from pcst.widgets.ShortcutDialog import ShortcutDialog
from pcst.widgets.WorkerThread import BuiltThread, ModelLoader


class ViewerStateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_normalized_pan_zoom_state_can_be_shared(self):
        first = ImageViewer(None, None)
        second = ImageViewer(None, None)
        first.resize(220, 180)
        second.resize(220, 180)
        pixmap = QPixmap(100, 80)
        first.load_image(pixmap, 1)
        second.load_image(pixmap, 1)
        first.fitInView(first.pixmap_item)
        second.fitInView(second.pixmap_item)
        first.remember_fit_transform()
        second.remember_fit_transform()
        first.scale(1.75, 1.75)
        state = first.view_state()
        self.assertIsNotNone(state)
        second.apply_view_state(state)
        self.assertAlmostEqual(second.view_state()["zoom"], 1.75, places=3)


class ViewerLayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        with patch.object(ModelLoader, "start"):
            self.window = MainWindow(AppConfig())
        self.addCleanup(self.window.deleteLater)
        self.addCleanup(self.window.hide)
        self.window.show()
        self.app.processEvents()

    def test_toolbar_modes_and_shortcuts(self):
        window = self.window
        self.assertCountEqual(
            window.findChildren(QToolBar), [window.toolBar_file, window.toolBar_tools]
        )
        self.assertEqual(window.toolBar_file.y(), window.toolBar_tools.y())
        self.assertEqual(len(window.toolBar_file.actions()), 4)
        self.assertEqual(
            window.toolBar_file.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonIconOnly
        )
        self.assertEqual(len(window.mode_actions), 6)
        for mode, action in window.mode_actions.items():
            self.assertIsInstance(action, QAction)
            self.assertIn(action, window.toolBar_tools.actions())
            button = window.toolBar_tools.widgetForAction(action)
            self.assertEqual(
                button.toolButtonStyle(), Qt.ToolButtonStyle.ToolButtonTextBesideIcon
            )
            action.trigger()
            self.assertIs(window.mode_action_group.checkedAction(), action)
            self.assertTrue(all(v.mode == mode for v in window.viewers.values()))
        QTest.keyClick(window, Qt.Key.Key_2)
        self.assertTrue(window.btn_move.isChecked())
        self.assertFalse(window.btn_box.isChecked())
        self.assertFalse(window.btn_box.isVisible())
        self.assertFalse(window.export_boxes_action.isVisible())
        self.assertFalse(window.validate_boxes_action.isVisible())
        self.assertFalse(hasattr(window, "box_annotation_panel"))
        self.assertTrue(ShortcutDialog(window).frame_11.isHidden())
        QTest.keyClick(window, Qt.Key.Key_7)
        self.assertTrue(window.btn_move.isChecked())

    def _load_volume(self):
        window = self.window
        geometry = VolumeGeometry(
            size_ijk=(80, 60, 40),
            spacing_mm=(1, 2, 3),
            origin_lps_mm=(10, -10, 20),
            direction_ijk_to_lps=(0, -1, 0, 1, 0, 0, 0, 0, 1),
        )
        window.image_geometry = geometry
        window.coordinate_service = CoordinateService(geometry)
        window.ct = np.ones((40, 60, 80), dtype=np.float32)
        window.pet = window.ct.copy()
        window.seg = np.zeros_like(window.ct, dtype=np.uint16)
        window.load_mode = LOADMode.RELOAD
        for viewer in window.viewers.values():
            viewer.spacing = geometry.spacing_mm
        window.setting()
        return geometry

    def test_pan_and_zoom_are_independent(self):
        self._load_volume()
        window = self.window
        source = window.viewer
        others = [v for v in window.viewers.values() if v is not source]
        before = [v.view_state() for v in others]
        viewport = source.viewport()
        start = viewport.rect().center()
        for button in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            QTest.mousePress(viewport, button, pos=start)
            QTest.mouseMove(viewport, start + QPoint(20, 30))
            QTest.mouseRelease(viewport, button, pos=start + QPoint(20, 30))
            self.assertEqual([v.view_state() for v in others], before)
        self.assertGreater(source.view_state()["zoom"], 1)
        self.assertLess(source.view_state()["center_uv"][0], 0.49)

    def test_old_link_setting_is_ignored_and_removed_on_save(self):
        with TemporaryDirectory() as folder:
            manager = ConfigManager()
            manager._config_path = Path(folder) / "config.yaml"
            manager._config_path.write_text(
                "window:\n  theme: light\n  link_views: true\n", encoding="utf8"
            )
            config = manager.load()
            self.assertEqual(config, AppConfig(theme="light"))
            manager.save(config)
            self.assertNotIn(
                "link_views", manager._config_path.read_text(encoding="utf8")
            )

    def test_locate_centers_only_other_planes(self):
        self._load_volume()
        window = self.window
        window.btnLocate.click()
        for mode, source in window.viewers.items():
            before = source.view_state()
            window.update_crosshair_from_slice_point(source, QPoint(2, 3))
            self.assertEqual(source.view_state(), before)
            for other in window.viewers.values():
                if other is not source:
                    delta = (
                        other._crosshair_viewport_point()
                        - other.viewport().rect().center()
                    )
                    self.assertLessEqual(delta.manhattanLength(), 4)

    def test_3d_axes_follow_physical_crosshair(self):
        from vtkmodules.vtkRenderingCore import vtkRenderer

        geometry = self._load_volume()
        window = self.window
        view = window.viewer_3d
        self.assertFalse(view.is_initialized)
        view.renderer = vtkRenderer()
        view._initialized = True
        window.view_3d_built()
        axes = list(view._axes)
        self.assertEqual(len(axes), 3)
        window.seg[17:24, 27:34, 37:44] = 1
        worker = BuiltThread(
            window.seg, geometry.spacing_mm, window._config.label, geometry=geometry
        )
        worker.actor_ready.connect(view.set_actor)
        worker.run()
        np.testing.assert_allclose(
            view._segmentation_actor.GetCenter(),
            geometry.ijk_to_lps(window.crosshair_ijk),
            atol=0.01,
        )
        window.update_crosshair_from_slice_point(window.viewer, QPoint(5, 8))
        self.assertEqual(view._axes, axes)
        center = geometry.ijk_to_lps(window.crosshair_ijk)
        for index, actor in enumerate(axes):
            self.assertTrue(view.renderer.HasViewProp(actor))
            self.assertGreater(actor.GetMapper().GetInput().GetNumberOfLines(), 1)
            expected = (
                np.array(actor.GetPosition())
                + geometry.direction_matrix[:, index]
                * geometry.spacing_mm[index]
                * window.crosshair_ijk[index]
            )
            np.testing.assert_allclose(expected, center)
        view.clear()
        self.assertEqual(view.renderer.GetActors().GetNumberOfItems(), 0)

    def test_left_dock_tabs_below_files(self):
        window = self.window
        files = window.dockWidget_2
        settings = window.dockWidget
        info = window.dockWidget_4
        self.assertEqual(window.tabifiedDockWidgets(settings), [info])
        self.assertLess(files.geometry().bottom(), settings.y())
        info.raise_()
        self.app.processEvents()
        self.assertLess(files.geometry().bottom(), info.y())
        self.assertTrue(files.isVisible())

    def test_expand_and_restore_each_plane(self):
        window = self.window
        for mode, letter in (
            (VIEWMode.AXIAL, "A"),
            (VIEWMode.SAGITTAL, "S"),
            (VIEWMode.CORONAL, "C"),
        ):
            with self.subTest(mode=mode):
                base = window.viewer_bases[mode]
                viewer = base.viewer
                viewer.load_image(QPixmap(200, 200), 1)
                viewer.fitInView(viewer.pixmap_item, Qt.AspectRatioMode.KeepAspectRatio)
                viewer.remember_fit_transform()
                viewer.scale(1.5, 1.5)
                scale = viewer.transform().m11()
                self.assertEqual(base.btnView.text(), letter)
                base.btnView.click()
                self.app.processEvents()
                self.assertGreater(viewer.transform().m11(), scale)
                self.assertFalse(window.frame_3d.isVisible())
                for plane, frame in window.view_frames.items():
                    self.assertEqual(frame.isVisible(), plane == mode)
                self.assertEqual(base.btnView.text(), "")
                for theme in ("dark", "light"):
                    window._update_icons(theme)
                    self.assertFalse(base.btnView.icon().pixmap(18, 18).isNull())
                base.btnView.click()
                self.app.processEvents()
                self.assertEqual(base.btnView.text(), letter)
                self.assertTrue(base.btnView.icon().isNull())
                self.assertTrue(window.frame_3d.isVisible())
                self.assertTrue(all(v.isVisible() for v in window.viewers.values()))
                self.assertAlmostEqual(viewer.transform().m11(), scale)


if __name__ == "__main__":
    unittest.main()
