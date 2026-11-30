# SPDX-License-Identifier: GPL-3.0-or-later
"""Persistent standalone camera windows, resize hit zones, and quality defaults."""
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from PySide6.QtCore import QEvent, QPoint, QPointF, QSize, Qt
from PySide6.QtGui import QImage, QMouseEvent, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu
from app.ui.camera_canvas import MAX_ZOOM
from app.ui.device_dialog import DeviceDetailDialog
from app.ui.main_window import MainWindow
from tests.camera_preview_test import Jobs


class CameraWindowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.jobs = Jobs()
        self.device = SimpleNamespace(did='test-camera', name='门口', room_name='玄关',
                                      model='chuangmi.camera.029a02', online=True)
        self.service = SimpleNamespace(power_state=Mock(return_value=False))
        self.window = DeviceDetailDialog(self.service, self.jobs, self.device)
        self.window.show()
        self.app.processEvents()

    def tearDown(self):
        self.window.hide()
        self.window.deleteLater()
        self.app.processEvents()

    def test_leaving_or_deactivating_camera_does_not_close_it(self):
        self.assertIsNone(self.window._overlay)
        self.assertEqual(self.window.windowModality(), Qt.NonModal)
        QApplication.sendEvent(self.window, QEvent(QEvent.Leave))
        QApplication.sendEvent(self.window, QEvent(QEvent.WindowDeactivate))
        QTest.qWait(350)
        self.assertTrue(self.window.isVisible())

    def test_window_resizes_content_and_has_camera_title_and_icon(self):
        self.assertEqual(self.window.windowTitle(), '门口 - 玄关')
        self.assertFalse(self.window.windowIcon().isNull())
        self.assertIn('border: 1px solid', self.window._panel.styleSheet())
        margins = self.window._camera.parentWidget().layout().contentsMargins()
        self.assertEqual((margins.left(), margins.right()), (20, 20))
        image = self.window.windowIcon().pixmap(32, 32).toImage()
        self.assertFalse(image.isNull())
        solid = [image.pixelColor(x, y) for x in range(image.width()) for y in range(image.height())
                 if image.pixelColor(x, y).alpha() > 200]
        self.assertTrue(solid)
        self.assertTrue(any(color.name() == '#ffffff' for color in solid))
        self.assertTrue(any(color.name() == '#303238' for color in solid))
        for width, height in [(650, 430), (980, 650)]:
            self.window.resize(width, height)
            self.app.processEvents()
            self.assertEqual(self.window._panel.size(), self.window.size())
            self.assertTrue(self.window._camera.rect().contains(self.window._camera._canvas.geometry()))
            canvas = self.window._camera._canvas
            self.assertAlmostEqual(canvas.width()/canvas.height(), 16/9, delta=.02)

    def test_caption_controls_and_left_aligned_power(self):
        from app.ui.window_caption import WindowCaption
        caption = self.window._title_bar
        self.assertIsInstance(caption, WindowCaption)
        camera = self.window._camera
        self.assertLess(camera._power.x() + camera._power.width(), camera._title.x())
        self.assertEqual(caption.close_button.size().width(), 46)
        original_geometry = self.window.geometry()
        QTest.mouseClick(caption.maximize_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.window.isMaximized())
        self.assertEqual(self.window.geometry(), self.window.screen().availableGeometry())
        QTest.mouseClick(caption.maximize_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertFalse(self.window.isMaximized())
        self.assertEqual(self.window.geometry(), original_geometry)
        QTest.mouseClick(caption.minimize_button, Qt.LeftButton)
        self.assertTrue(self.window.isMinimized())
        self.window.showNormal()
        QTest.mouseClick(caption.close_button, Qt.LeftButton)
        QTest.qWait(140)
        self.assertFalse(self.window.isVisible())

    def test_native_resize_edges_and_title_drag_exclude_power_button(self):
        self.assertEqual(self.window._camera_hit_test(1, 1), 13)
        self.assertEqual(self.window._camera_hit_test(self.window.width()-1, self.window.height()-1), 17)
        self.assertEqual(self.window._camera_hit_test(60, 30), 2)
        button = self.window._camera._power
        position = button.mapTo(self.window, button.rect().center())
        self.assertEqual(self.window._camera_hit_test(position.x(), position.y()), 1)

    def test_minimize_restore_and_resize_keep_the_same_stream(self):
        camera = self.window._camera
        session = SimpleNamespace(command=Mock(return_value=True), stop=Mock())
        camera._session = session
        camera._playing = camera._attempted = camera._loaded = True
        camera._power_state = True
        camera._player = Mock()
        generation = camera._generation
        for _ in range(2):
            self.window.showMinimized()
            self.app.processEvents()
            self.assertIs(camera._session, session)
            self.window.showNormal()
            self.window.resize(850, 580)
            self.app.processEvents()
            self.assertIs(camera._session, session)
            self.assertEqual(camera._generation, generation)
            self.assertTrue(camera._attempted)
        session.stop.assert_not_called()
        camera._player.stop.assert_not_called()
        camera._player.setSource.assert_not_called()
        self.assertFalse(any(getattr(job[0], '__name__', '') == 'prepare'
                             for job in self.jobs.pending))

    def test_closing_minimized_window_releases_stream(self):
        camera = self.window._camera
        session = SimpleNamespace(stop=Mock())
        camera._session = session
        camera._player = Mock()
        self.window.showMinimized()
        self.app.processEvents()
        self.window.setWindowOpacity(0)
        self.window.close()
        self.app.processEvents()
        session.stop.assert_called_once()
        self.assertIsNone(camera._session)
        self.assertFalse(camera._poll.isActive())

    def test_minimize_during_connection_keeps_pending_authorization(self):
        from unittest.mock import patch
        camera = self.window._camera
        session = SimpleNamespace(cancelled=False, stop=Mock())
        self.service.prepare_camera_source = Mock(return_value='test-source')
        with patch('app.ui.camera_preview.CameraSession', return_value=session):
            camera.start()
        prepare, _, _ = self.jobs.pending[-1]
        generation = camera._generation
        self.window.showMinimized()
        self.app.processEvents()
        self.assertEqual(prepare(), 'test-source')
        self.assertEqual(camera._generation, generation)
        session.stop.assert_not_called()
        self.window.showNormal()
        self.app.processEvents()
        self.assertIs(camera._session, session)

    def test_pin_toggle_keeps_the_stream_and_updates_the_button(self):
        camera = self.window._camera
        session = SimpleNamespace(command=Mock(return_value=True), stop=Mock())
        camera._session = session
        camera._attempted = camera._loaded = True
        camera._power_state = True
        camera._player = Mock()
        self.assertFalse(self.window._on_top)
        self.assertIn('窗口置顶', self.window._pin_button.toolTip())
        QTest.mouseClick(self.window._pin_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(self.window._on_top)
        self.assertIn('取消置顶', self.window._pin_button.toolTip())
        self.assertIs(camera._session, session)
        session.stop.assert_not_called()
        QTest.mouseClick(self.window._pin_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertFalse(self.window._on_top)
        self.assertIn('窗口置顶', self.window._pin_button.toolTip())
        self.assertIs(camera._session, session)

    def test_pip_mode_keeps_only_the_video_and_restores_on_toggle(self):
        window = self.window
        window.resize(880, 560)
        self.app.processEvents()
        normal = window.geometry()
        QTest.mouseClick(window._float_button, Qt.LeftButton)
        self.app.processEvents()
        self.assertTrue(window._pip)
        self.assertTrue(window._on_top)
        self.assertTrue(window._title_bar.isHidden())
        self.assertTrue(window._camera._compact)
        self.assertTrue(window._camera._title.isHidden())
        self.assertTrue(window._camera._room.isHidden())
        self.assertTrue(window._camera._diagnostic_button.isHidden())
        self.assertEqual(window._body_layout.contentsMargins().left(), 0)
        self.assertEqual(window.minimumSize(), QSize(220, 132))
        self.assertLess(window.width(), normal.width())
        self.assertAlmostEqual(window.width() / window.height(), 16 / 9, delta=.03)
        self.assertIn('还原窗口', window._float_button.toolTip())
        QTest.mouseClick(window._pip_restore, Qt.LeftButton)
        self.app.processEvents()
        self.assertFalse(window._pip)
        self.assertFalse(window._camera._compact)
        self.assertFalse(window._title_bar.isHidden())
        self.assertEqual(window._body_layout.contentsMargins().left(), 20)
        self.assertEqual(window.geometry(), normal)

    def test_pip_mode_keeps_the_stream_alive(self):
        camera = self.window._camera
        session = SimpleNamespace(command=Mock(return_value=True), stop=Mock())
        camera._session = session
        camera._attempted = True
        camera._player = Mock()
        self.window.set_pip(True)
        self.app.processEvents()
        self.assertIs(camera._session, session)
        self.window.set_pip(False)
        self.app.processEvents()
        self.assertIs(camera._session, session)
        session.stop.assert_not_called()

    def test_pip_window_stays_resizable_and_keeps_its_floor(self):
        window = self.window
        window.set_pip(True)
        self.app.processEvents()
        window.resize(320, 190)
        self.app.processEvents()
        self.assertEqual(window.size(), QSize(320, 190))
        canvas = window._camera._canvas
        self.assertGreater(canvas.width(), 0)
        self.assertTrue(canvas.rect().contains(canvas._controls.geometry()))
        self.assertEqual(window._camera_hit_test(1, 1), 13)
        self.assertEqual(window._camera_hit_test(window.width() - 1, window.height() - 1), 17)
        self.assertEqual(window._camera_hit_test(150, 20), 2)   # 顶部工具条可拖动
        self.assertEqual(window._camera_hit_test(150, 100), 1)
        for button in (window._pip_pin, window._pip_restore, window._pip_close):
            centre = button.mapTo(window, button.rect().center())
            self.assertEqual(window._camera_hit_test(centre.x(), centre.y()), 1)
        window.resize(220, 132)
        self.app.processEvents()
        self.assertEqual(window.size(), QSize(220, 132))
        self.assertTrue(canvas.rect().contains(canvas._controls.geometry()))
        window.resize(120, 80)
        self.app.processEvents()
        self.assertEqual(window.size(), QSize(220, 132))

    def test_pip_toolbar_shows_only_near_the_top(self):
        window = self.window
        window.set_pip(True)
        self.app.processEvents()
        self.assertTrue(window._pip_bar.isVisible())
        window._pip_hover_grace_until = 0.0
        with patch('app.ui.device_dialog.QCursor') as cursor:
            cursor.pos.return_value = window.mapToGlobal(QPoint(40, window.height() // 2))
            window._track_pip_hover()
            self.assertFalse(window._pip_bar.isVisible())
            cursor.pos.return_value = window.mapToGlobal(QPoint(40, 8))
            window._track_pip_hover()
            self.assertTrue(window._pip_bar.isVisible())
            cursor.pos.return_value = window.mapToGlobal(QPoint(-40, -40))
            window._track_pip_hover()
            self.assertFalse(window._pip_bar.isVisible())

    def test_escape_leaves_pip_before_closing_the_window(self):
        window = self.window
        window.set_pip(True)
        self.app.processEvents()
        QTest.keyClick(window, Qt.Key_Escape)
        self.app.processEvents()
        self.assertFalse(window._pip)
        self.assertTrue(window.isVisible())

    def test_reopening_a_floating_camera_restores_the_standard_window(self):
        main = SimpleNamespace(_service=self.service, _jobs=self.jobs, _refresh_closed_detail=Mock())
        MainWindow._open_camera_window(main, self.device)
        first = main._camera_windows[self.device.did]
        first.set_pip(True)
        self.app.processEvents()
        MainWindow._open_camera_window(main, self.device)
        self.assertIs(main._camera_windows[self.device.did], first)
        self.assertFalse(first._pip)
        self.assertFalse(first._title_bar.isHidden())

    def test_pip_from_a_maximized_window_restores_a_normal_window(self):
        window = self.window
        window.showMaximized()
        self.app.processEvents()
        self.assertTrue(window.isMaximized())
        window.set_pip(True)
        self.app.processEvents()
        self.assertTrue(window._pip)
        self.assertFalse(window.isMaximized())
        self.assertLess(window.width(), 900)
        window.set_pip(False)
        self.app.processEvents()
        self.assertFalse(window._pip)
        self.assertFalse(window.isMaximized())
        self.assertGreaterEqual(window.height(), 360)

    def _wheel(self, target, delta, global_point=None, modifiers=Qt.NoModifier):
        before = self.window.geometry()
        point = global_point if global_point is not None else QPointF(before.center())
        event = QWheelEvent(QPointF(target.rect().center()), point, QPoint(0, 0), QPoint(0, delta),
                            Qt.NoButton, modifiers, Qt.NoScrollPhase, False)
        QApplication.sendEvent(target, event)
        self.app.processEvents()

    def _frame(self, width=1280, height=720):
        image = QImage(width, height, QImage.Format_RGB32)
        image.fill(0xFF334455)
        return image

    def _send_mouse(self, target, kind, point, button=Qt.NoButton, buttons=Qt.NoButton):
        local = QPointF(point)
        glob = QPointF(target.mapToGlobal(QPoint(round(point.x()), round(point.y()))))
        QApplication.sendEvent(target, QMouseEvent(kind, local, glob, button, buttons, Qt.NoModifier))
        self.app.processEvents()

    def test_window_gets_the_native_sizing_border(self):
        # 无边框窗口必须补上 WS_THICKFRAME，否则边缘命中码不会真的进入缩放
        self.assertTrue(self.window._resize_enabled)

    def test_wheel_zooms_the_picture_without_resizing_the_window(self):
        window = self.window
        window.resize(560, 360)
        self.app.processEvents()
        canvas = window._camera._canvas
        canvas.set_frame(self._frame())
        self.app.processEvents()
        window_size = window.size()
        rect_before = canvas._image_rect()
        anchor = QPointF(canvas.width() * .3, canvas.height() * .7)
        u = (anchor.x() - rect_before.left()) / rect_before.width()
        v = (anchor.y() - rect_before.top()) / rect_before.height()
        self._wheel(canvas, 120, QPointF(canvas.mapToGlobal(anchor.toPoint())))
        self.assertEqual(window.size(), window_size)          # 窗口尺寸不变
        self.assertGreater(canvas.zoom, 1.05)
        rect_after = canvas._image_rect()
        self.assertGreater(rect_after.width(), rect_before.width())
        # 指针下的那个画面点没有跑
        self.assertAlmostEqual((anchor.x() - rect_after.left()) / rect_after.width(), u, delta=.01)
        self.assertAlmostEqual((anchor.y() - rect_after.top()) / rect_after.height(), v, delta=.01)
        self.assertTrue(canvas._zoom_badge.isVisible())

    def test_picture_zoom_stops_at_fit_and_max(self):
        canvas = self.window._camera._canvas
        canvas.set_frame(self._frame())
        for _ in range(40):
            self._wheel(canvas, -120)
        self.assertAlmostEqual(canvas.zoom, 1.0, delta=.001)
        self.assertFalse(canvas._zoom_badge.isVisible())
        for _ in range(200):
            self._wheel(canvas, 120)
        self.assertAlmostEqual(canvas.zoom, MAX_ZOOM, delta=.5)

    def test_zoomed_picture_pans_and_double_click_restores_fit(self):
        canvas = self.window._camera._canvas
        canvas.set_frame(self._frame())
        self._wheel(canvas, 240, QPointF(canvas.mapToGlobal(canvas.rect().center())))
        self.assertGreater(canvas.zoom, 1.0)
        centre = QPointF(canvas.rect().center())
        self._send_mouse(canvas, QEvent.MouseButtonPress, centre, Qt.LeftButton, Qt.LeftButton)
        self._send_mouse(canvas, QEvent.MouseMove, centre - QPointF(70, 45), Qt.NoButton, Qt.LeftButton)
        self._send_mouse(canvas, QEvent.MouseButtonRelease, centre - QPointF(70, 45), Qt.LeftButton, Qt.NoButton)
        self.assertNotEqual(canvas._pan, QPointF(0, 0))
        self._send_mouse(canvas, QEvent.MouseButtonDblClick, centre, Qt.LeftButton, Qt.LeftButton)
        self.assertAlmostEqual(canvas.zoom, 1.0, delta=.001)
        self.assertEqual(canvas._pan, QPointF(0, 0))

    def test_ctrl_wheel_still_scales_the_window(self):
        window = self.window
        window.resize(560, 360)
        self.app.processEvents()
        canvas = window._camera._canvas
        canvas.set_frame(self._frame())
        before = window.size()
        self._wheel(canvas, 120, QPointF(canvas.mapToGlobal(canvas.rect().center())),
                    modifiers=Qt.ControlModifier)
        self.assertGreater(window.width(), before.width())
        self.assertAlmostEqual(canvas.zoom, 1.0, delta=.001)

    def test_bottom_controls_hide_after_the_mouse_leaves(self):
        canvas = self.window._camera._canvas
        canvas._controls_timer.setInterval(60)
        self.assertTrue(canvas._controls.isVisible())
        QApplication.sendEvent(canvas, QEvent(QEvent.Leave))
        self.assertTrue(canvas._controls.isVisible())     # 不是立刻消失
        QTest.qWait(300)
        self.assertFalse(canvas._controls.isVisible())
        QApplication.sendEvent(canvas, QEvent(QEvent.Enter))
        self.assertTrue(canvas._controls.isVisible())

    def test_window_activation_change_drives_the_controls(self):
        window = self.window
        canvas = window._camera._canvas
        canvas._controls_timer.setInterval(60)
        with patch.object(window, 'isActiveWindow', return_value=False):
            QApplication.sendEvent(window, QEvent(QEvent.ActivationChange))
        QTest.qWait(300)
        self.assertFalse(canvas._controls.isVisible())
        with patch.object(window, 'isActiveWindow', return_value=True):
            QApplication.sendEvent(window, QEvent(QEvent.ActivationChange))
        self.assertTrue(canvas._controls.isVisible())

    def test_controls_stay_visible_while_the_user_is_interacting(self):
        canvas = self.window._camera._canvas
        canvas._controls_timer.setInterval(30)
        canvas._panning = True
        QApplication.sendEvent(canvas, QEvent(QEvent.Leave))
        QTest.qWait(200)
        self.assertTrue(canvas._controls.isVisible())
        canvas._panning = False

    def test_zoom_badge_hides_with_the_controls(self):
        canvas = self.window._camera._canvas
        canvas.set_frame(self._frame())
        canvas._controls_timer.setInterval(60)
        self._wheel(canvas, 240, QPointF(canvas.mapToGlobal(canvas.rect().center())))
        self.assertGreater(canvas.zoom, 1.0)
        self.assertTrue(canvas._zoom_badge.isVisible())
        QApplication.sendEvent(canvas, QEvent(QEvent.Leave))
        QTest.qWait(300)
        self.assertFalse(canvas._controls.isVisible())
        self.assertFalse(canvas._zoom_badge.isVisible())
        QApplication.sendEvent(canvas, QEvent(QEvent.Enter))
        self.assertTrue(canvas._controls.isVisible())
        self.assertTrue(canvas._zoom_badge.isVisible())
        # 还原后角标不再出现
        canvas.reset_zoom()
        self.assertFalse(canvas._zoom_badge.isVisible())

    def test_quality_menu_matches_home_menu_and_new_page_does_not_remember(self):
        camera = self.window._camera
        self.assertEqual(camera._quality, 1)
        menu = camera._build_quality_menu()
        home = QMenu()
        MainWindow._style_popup_menu(SimpleNamespace(), home)
        self.assertEqual(menu.styleSheet(), home.styleSheet())
        self.assertEqual(menu.font().pointSizeF(), home.font().pointSizeF())
        self.assertTrue(menu.testAttribute(Qt.WA_TranslucentBackground))
        self.assertEqual([a.data() for a in menu.actions()], [0, 1, 2])
        self.assertFalse(menu.actions()[1].icon().isNull())
        camera._session = SimpleNamespace(command=Mock(return_value=True), stop=Mock())
        camera._select_quality(2)
        self.assertEqual(camera._quality, 2)
        other = DeviceDetailDialog(self.service, self.jobs, self.device)
        self.assertEqual(other._camera._quality, 1)
        other.deleteLater()
        menu.deleteLater()
        home.deleteLater()

    def test_opening_same_camera_reuses_nonmodal_window_and_explicit_close_releases_it(self):
        main = SimpleNamespace(_service=self.service, _jobs=self.jobs, _refresh_closed_detail=Mock())
        MainWindow._open_camera_window(main, self.device)
        first = main._camera_windows[self.device.did]
        MainWindow._open_camera_window(main, self.device)
        self.assertIs(main._camera_windows[self.device.did], first)
        self.assertEqual(first.windowModality(), Qt.NonModal)
        first.setWindowOpacity(0)
        first.reject()
        self.app.processEvents()
        self.assertNotIn(self.device.did, main._camera_windows)
        main._refresh_closed_detail.assert_called_once_with(self.device.did)


if __name__ == '__main__':
    unittest.main()
