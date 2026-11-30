# SPDX-License-Identifier: GPL-3.0-or-later
# MiHome-Windows: 米家设备的 Windows 桌面控制端
# Copyright (C) 2026 MiHome-Windows contributors
"""Persistent, resizable camera preview windows; no generic device editor."""

import ctypes
import ctypes.wintypes as wintypes
import sys
import time
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QCursor, QGuiApplication, QIcon
from PySide6.QtWidgets import (QAbstractButton, QFrame, QHBoxLayout, QPushButton,
                               QVBoxLayout, QWidget)
import qtawesome as qta
from app import resource_path

from app.core.jobs import JobExecutor
from app.core.models import DeviceInfo
from app.core.service import MijiaService
from app.ui.overlay_dialog import OverlayDialog
from app.ui.window_caption import WindowCaption, RESIZE_MARGIN
from app.ui.camera_canvas import WHEEL_ZOOM_STEP
from app.ui.si_theme import SiColors

# 浮窗：顶部悬浮工具条高度，兼作拖动区；默认宽度与最小尺寸
PIP_BAR_HEIGHT = 30
PIP_DEFAULT_WIDTH = 400
PIP_MIN_SIZE = (220, 132)
NORMAL_MIN_SIZE = (480, 360)
# Ctrl+滚轮缩放的是整个窗口，位置仍以指针为中心
GWL_STYLE = -16
WS_THICKFRAME = 0x00040000
WM_NCCALCSIZE = 0x0083
# SWP_NOSIZE|SWP_NOMOVE|SWP_NOZORDER|SWP_NOACTIVATE|SWP_FRAMECHANGED
SWP_FRAME_CHANGE = 0x0037


class DeviceDetailDialog(OverlayDialog):
    def __init__(self, service: MijiaService, jobs: JobExecutor,
                 device: DeviceInfo, parent=None):
        from app.core.device_controls import is_camera
        if not is_camera(device):
            raise ValueError('Only cameras use this preview window')
        camera_window = True
        super().__init__(None if camera_window else parent, overlay=not camera_window,
                         modal=Qt.NonModal if camera_window else Qt.WindowModal)
        self.device = device
        self._camera_positioned = False
        self._camera_restore_geometry = None
        self._on_top = False
        self._pip = False
        self._pip_restore_geometry = None
        self._pip_restore_on_top = False
        self._switching_mode = False
        self._resize_enabled = False
        self._pip_bar = None
        self._pip_tracker = None
        self._pip_hover_grace_until = 0.0
        self._pin_button = None
        self._float_button = None
        self._body_layout = None
        if camera_window:
            self.setWindowFlags(Qt.Window | Qt.FramelessWindowHint |
                                Qt.WindowSystemMenuHint | Qt.WindowMinMaxButtonsHint |
                                Qt.WindowCloseButtonHint)
            self.setAttribute(Qt.WA_TranslucentBackground, False)
            self.setMinimumSize(*NORMAL_MIN_SIZE)
            self.setWindowTitle(f'{device.name} - {device.room_name}' if device.room_name else device.name)
            self.setWindowIcon(QIcon(str(resource_path('app/ui/icon.png'))))

        outer = QVBoxLayout(self._panel)
        outer.setContentsMargins(16, 16, 16, 16)
        outer.setSpacing(12)

        self._camera = None
        if camera_window:
            from app.ui.camera_preview import CameraPreviewPanel
            outer.setContentsMargins(1, 1, 1, 1)
            outer.setSpacing(0)
            self._title_bar = WindowCaption(self)
            outer.addWidget(self._title_bar)
            self._pin_button = self._title_bar.add_action(
                'mdi.pin-outline', '窗口置顶', self.toggle_on_top)
            self._float_button = self._title_bar.add_action(
                'mdi.picture-in-picture-top-right', '浮窗模式', self.toggle_pip)
            body = QWidget(self._panel)
            body_layout = QVBoxLayout(body)
            body_layout.setContentsMargins(20, 8, 20, 16)
            self._body_layout = body_layout
            self._camera = CameraPreviewPanel(service, jobs, device, body)
            body_layout.addWidget(self._camera)
            outer.addWidget(body, stretch=1)
            self._workbench = self._camera
            self._build_pip_bar()
            self._style_camera_frame()

    @property
    def panel(self):
        return self._workbench

    def load(self) -> None:
        if self._camera is not None:
            self._camera.load()

    def done(self, result) -> None:
        if self._camera is not None:
            # Closing an already minimized window may produce no child hide
            # event, so release the session explicitly before the close fade.
            self._camera._poll.stop()
            self._camera.stop()
        if self._pip_tracker is not None:
            self._pip_tracker.stop()
        super().done(result)

    def retheme(self) -> None:
        """主题切换：面板底色 + 工作台头部按钮与功能区块重建。"""
        super().retheme()
        self._workbench.retheme()
        if self._camera is not None:
            self._style_camera_frame()
            self._title_bar.retheme()
            self._style_pip_bar()
            self._sync_mode_buttons()

    def _style_camera_frame(self):
        self._panel.setStyleSheet(f'QFrame#overlayPanel {{ background: {SiColors.WINDOW_BG}; border: 1px solid {SiColors.LINE}; border-radius: 0; }}')

    # ---------- 置顶与浮窗 ----------

    def _style_pip_bar(self):
        if self._pip_bar is not None:
            self._pip_bar.setStyleSheet('QFrame#pipBar { background: rgba(10, 13, 18, 190); border: none; }')

    def _sync_mode_buttons(self):
        """把置顶/浮窗状态同步到标题栏与浮窗工具条的图标和提示。"""
        if self._pin_button is not None:
            label = '取消置顶' if self._on_top else '窗口置顶'
            self._pin_button.set_icon_name('mdi.pin' if self._on_top else 'mdi.pin-outline')
            self._pin_button.setToolTip(label)
            self._pin_button.setAccessibleName(label)
        if self._float_button is not None:
            label = '还原窗口' if self._pip else '浮窗模式'
            self._float_button.set_icon_name('mdi.dock-window' if self._pip
                                             else 'mdi.picture-in-picture-top-right')
            self._float_button.setToolTip(label)
            self._float_button.setAccessibleName(label)
        if self._pip_bar is not None:
            label = '取消置顶' if self._on_top else '置顶'
            self._pip_pin.setToolTip(label)
            self._pip_pin.setAccessibleName(label)
            self._pip_pin.setIcon(qta.icon('mdi.pin' if self._on_top else 'mdi.pin-outline',
                                           color='#ffffff'))

    def toggle_on_top(self):
        self.set_on_top(not self._on_top)

    def set_on_top(self, on):
        on = bool(on)
        if on == self._on_top:
            self._sync_mode_buttons()
            return
        self._on_top = on
        self._apply_topmost()
        self._sync_mode_buttons()

    def _apply_topmost(self):
        """置顶不重建原生窗口，避免打断正在解码的视频流。"""
        if sys.platform == 'win32' and self._apply_native_topmost(self._on_top):
            return
        geometry, visible, maximized = self.geometry(), self.isVisible(), self.isMaximized()
        self._switching_mode = True
        try:
            self.setWindowFlag(Qt.WindowStaysOnTopHint, self._on_top)
            if visible:
                self.show()
                if maximized:
                    self.showMaximized()
                else:
                    self.setGeometry(geometry)
                self._enable_camera_shadow()
        finally:
            self._switching_mode = False

    def _apply_native_topmost(self, on):
        hwnd = int(self.winId() or 0)
        if not hwnd:
            return False
        try:
            user32 = ctypes.WinDLL('user32')
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            # HWND_TOPMOST / HWND_NOTOPMOST；SWP_NOSIZE|SWP_NOMOVE|SWP_NOACTIVATE
            insert_after = wintypes.HWND(-1 if on else -2)
            return bool(user32.SetWindowPos(wintypes.HWND(hwnd), insert_after, 0, 0, 0, 0, 0x0013))
        except (OSError, AttributeError, OverflowError):
            return False

    def _enable_native_resize(self):
        """无边框窗口没有 WS_THICKFRAME，边缘命中码不会真的进入缩放循环。

        Qt 的 FramelessWindowHint 会把窗口做成 WS_POPUP，Windows 只有在带
        “可调整大小的边框”时才处理 HTLEFT/HTBOTTOM 等命中码；补上这个样式位
        后，边缘拖动才真正缩放（客户区仍由 WM_NCCALCSIZE 保持整窗）。
        """
        if sys.platform != 'win32':
            return
        hwnd = int(self.winId() or 0)
        if not hwnd:
            return
        try:
            user32 = ctypes.WinDLL('user32')
            user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
            user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
            user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
            user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int,
                                            ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                            wintypes.UINT]
            user32.SetWindowPos.restype = wintypes.BOOL
            handle = wintypes.HWND(hwnd)
            style = int(user32.GetWindowLongPtrW(handle, GWL_STYLE)) & 0xFFFFFFFF
            if not style & WS_THICKFRAME:
                user32.SetWindowLongPtrW(handle, GWL_STYLE, style | WS_THICKFRAME)
                # 样式位改了要让边框重算一次，否则缩放特性要等窗口重建才生效
                user32.SetWindowPos(handle, None, 0, 0, 0, 0, SWP_FRAME_CHANGE)
            self._resize_enabled = True
        except (OSError, AttributeError):
            pass

    def zoom_by_wheel(self, delta, global_position):
        """滚轮无级缩放窗口，并让鼠标指针下的那一点保持不动。"""
        if self._camera is None or not delta:
            return False
        geometry = self.geometry()
        width, height = max(1, geometry.width()), max(1, geometry.height())
        factor = 1.0 + float(delta) / WHEEL_ZOOM_STEP
        if factor <= 0:
            return False
        floor_width, floor_height = PIP_MIN_SIZE if self._pip else NORMAL_MIN_SIZE
        factor = max(factor, floor_width / width, floor_height / height)
        screen = self.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else None
        if area is not None:
            limit = min(area.width() / width, area.height() / height)
            factor = min(factor, max(1.0, limit))
        new_width, new_height = round(width * factor), round(height * factor)
        if new_width == width and new_height == height:
            return False
        anchor_x = (global_position.x() - geometry.x()) / width
        anchor_y = (global_position.y() - geometry.y()) / height
        self.setGeometry(round(global_position.x() - anchor_x * new_width),
                         round(global_position.y() - anchor_y * new_height),
                         new_width, new_height)
        return True

    def zoom_video(self, delta, global_position):
        """滚轮缩放画面本身，窗口尺寸保持不变。"""
        if self._camera is None or not delta:
            return False
        canvas = self._camera._canvas
        point = canvas.mapFromGlobal(global_position.toPoint())
        if not canvas.rect().contains(point):
            point = canvas.rect().center()
        return canvas.zoom_by_wheel(delta, QPointF(point))

    def wheelEvent(self, event) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta:
            if event.modifiers() & Qt.ControlModifier:
                handled = self.zoom_by_wheel(delta, event.globalPosition())
            else:
                handled = self.zoom_video(delta, event.globalPosition())
            if handled:
                event.accept()
                return
        super().wheelEvent(event)

    def toggle_pip(self):
        self.set_pip(not self._pip)

    def set_pip(self, on):
        """切入/退出浮窗：只留画面，默认置顶，顶部工具条悬停出现。"""
        on = bool(on)
        if on == self._pip:
            self._sync_mode_buttons()
            return
        if on:
            if self.isMaximized():
                # 最大化窗口无法直接改成小窗尺寸，先还原再记录可恢复的几何
                self.showNormal()
            self._pip_restore_geometry = self.geometry()
            self._pip_restore_on_top = self._on_top
            self._pip = True
            self._title_bar.hide()
            self._camera.set_compact(True)
            self._body_layout.setContentsMargins(0, 0, 0, 0)
            self.setMinimumSize(*PIP_MIN_SIZE)
            self.setGeometry(self._pip_geometry())
            self._place_pip_bar()
            self._pip_bar.show()
            self._pip_bar.raise_()
            self.set_on_top(True)
            # 刚切进来先让工具条停留一会儿，避免小窗一出现就无影无踪
            self._pip_hover_grace_until = time.monotonic() + 1.5
            self._pip_tracker.start()
        else:
            self._pip = False
            self._pip_tracker.stop()
            self._pip_bar.hide()
            self._title_bar.show()
            self._camera.set_compact(False)
            self._body_layout.setContentsMargins(20, 8, 20, 16)
            self.setMinimumSize(*NORMAL_MIN_SIZE)
            if self._pip_restore_geometry is not None:
                self.setGeometry(self._pip_restore_geometry)
                self._pip_restore_geometry = None
            self.set_on_top(self._pip_restore_on_top)
        self._sync_mode_buttons()

    def _pip_geometry(self):
        """以小窗尺寸替换当前窗口：保持窗口中心，并夹在可用屏幕内。"""
        ratio = (self._camera.video_ratio if self._camera is not None else 0) or (16 / 9)
        screen = self.screen() or QGuiApplication.primaryScreen()
        area = screen.availableGeometry() if screen is not None else None
        width = PIP_DEFAULT_WIDTH
        if area is not None:
            width = min(width, max(PIP_MIN_SIZE[0], area.width() - 16))
        height = max(PIP_MIN_SIZE[1], round(width / ratio))
        if area is not None:
            height = min(height, max(PIP_MIN_SIZE[1], area.height() - 16))
        anchor = self.geometry().center()
        rect = QRect(anchor.x() - width // 2, anchor.y() - height // 2, width, height)
        if area is not None:
            rect.moveLeft(max(area.left() + 8, min(rect.left(), area.right() - width - 8)))
            rect.moveTop(max(area.top() + 8, min(rect.top(), area.bottom() - height - 8)))
        return rect

    def _build_pip_bar(self):
        bar = QFrame(self)
        bar.setObjectName('pipBar')
        bar.setFixedHeight(PIP_BAR_HEIGHT)
        self._pip_bar = bar
        self._style_pip_bar()
        row = QHBoxLayout(bar)
        row.setContentsMargins(8, 0, 6, 0)
        row.setSpacing(2)
        row.addStretch(1)
        self._pip_pin = self._pip_button('mdi.pin', '取消置顶', self.toggle_on_top)
        self._pip_restore = self._pip_button('mdi.window-restore', '还原窗口', self.toggle_pip)
        self._pip_close = self._pip_button('mdi.close', '关闭', self.close)
        for button in (self._pip_pin, self._pip_restore, self._pip_close):
            row.addWidget(button)
        bar.hide()
        self._pip_tracker = QTimer(self)
        self._pip_tracker.setInterval(120)
        self._pip_tracker.timeout.connect(self._track_pip_hover)

    def _pip_button(self, icon, tooltip, slot):
        button = QPushButton(self._pip_bar)
        button.setFixedSize(26, 22)
        button.setIconSize(QSize(15, 15))
        button.setIcon(qta.icon(icon, color='#ffffff'))
        button.setCursor(Qt.ArrowCursor)
        button.setToolTip(tooltip)
        button.setAccessibleName(tooltip)
        button.setStyleSheet('QPushButton { background: transparent; border: none; border-radius: 5px; } '
                             'QPushButton:hover { background: rgba(255,255,255,45); }')
        button.clicked.connect(slot)
        return button

    def _place_pip_bar(self):
        if self._pip_bar is not None:
            self._pip_bar.setGeometry(0, 0, self.width(), PIP_BAR_HEIGHT)

    def _track_pip_hover(self):
        """浮窗平时只有画面，鼠标移到顶部才浮出工具条（同时作为拖动条）。"""
        if not self._pip or self._pip_bar is None:
            return
        position = self.mapFromGlobal(QCursor.pos())
        visible = self._pip_bar.isVisible()
        if time.monotonic() < self._pip_hover_grace_until:
            show = True
        else:
            # 已出现时留一点余量，避免在边界上来回闪
            limit = PIP_BAR_HEIGHT + (16 if visible else 0)
            show = self.rect().contains(position) and position.y() < limit
        if show == visible:
            return
        self._pip_bar.setVisible(show)
        if show:
            self._pip_bar.raise_()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        # 浮窗里按 Esc 先退出浮窗，而不是直接把预览关掉
        if event.key() == Qt.Key_Escape and self._pip:
            self.set_pip(False)
            event.accept()
            return
        super().keyPressEvent(event)

    def event(self, event) -> bool:  # noqa: N802
        # 失去焦点后让底部控件延时收起，重新激活时立刻回来
        camera = getattr(self, '_camera', None)
        if event.type() == QEvent.ActivationChange and camera is not None:
            camera.set_window_active(self.isActiveWindow())
        return super().event(event)

    def _enable_camera_shadow(self):
        """Let DWM draw the external shadow without blurring decoded video."""
        if QGuiApplication.platformName() != 'windows':
            return False
        class Margins(ctypes.Structure):
            _fields_ = [(name, ctypes.c_int) for name in ('left', 'right', 'top', 'bottom')]
        try:
            dwm = ctypes.WinDLL('dwmapi')
            dwm.DwmSetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
            dwm.DwmSetWindowAttribute.restype = ctypes.c_long
            dwm.DwmExtendFrameIntoClientArea.argtypes = [wintypes.HWND, ctypes.POINTER(Margins)]
            dwm.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
            hwnd = wintypes.HWND(int(self.winId()))
            policy = ctypes.c_int(2)  # DWMNCRP_ENABLED, independent of frameless style.
            dwm.DwmSetWindowAttribute(hwnd, 2, ctypes.byref(policy), ctypes.sizeof(policy))
            margins = Margins(1, 1, 1, 1)
            return dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins)) >= 0
        except (OSError, AttributeError):
            return False

    def showMaximized(self):  # noqa: N802
        if getattr(self, '_camera', None) is not None and not self.isMaximized():
            # Windows can change a frameless QDialog's state without enlarging
            # its client area. Set the target bounds before changing state;
            # setting geometry afterwards would clear WindowMaximized again.
            self._camera_restore_geometry = self.normalGeometry() if self.isMinimized() else self.geometry()
            screen = self.screen()
            if screen is not None:
                self.setGeometry(screen.availableGeometry())
        super().showMaximized()

    def showNormal(self):  # noqa: N802
        restore = (getattr(self, '_camera_restore_geometry', None)
                   if self.isMaximized() else None)
        super().showNormal()
        if restore is not None:
            self.setGeometry(restore)
            self._camera_restore_geometry = None

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._place_overlay()
        if self._camera is not None:
            self._panel.setGeometry(self.rect())
            if self._pip:
                self._place_pip_bar()
                self._pip_bar.raise_()
            return
        pw = min(900, max(320, self.width() - 40))
        ph = min(640, self.height() - 40)
        x = (self.width() - pw) // 2
        y = (self.height() - ph) // 2
        self._panel.setGeometry(x, y, pw, ph)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if self._camera is not None:
            if not self._camera_positioned:
                self._camera_positioned = True
                self._center_on_screen(900, 600, margin=24)
            self._panel.setGeometry(self.rect())
            self._enable_native_resize()
            self._enable_camera_shadow()
            self.raise_()
            return
        if self._fill_parent_window():
            self.raise_()
            self._fade_in()
            return
        # 托盘独立弹出：铺满可用屏幕（遮罩盖住全屏，避免只罩一小块、
        # 周围露出桌面壁纸的突兀观感），面板由 resizeEvent 居中放置
        from PySide6.QtGui import QGuiApplication
        screen = QGuiApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(screen.availableGeometry())
        self.raise_()
        self._fade_in()

    def _camera_hit_test(self, x, y):
        """Logical coordinates; native window movement/resizing is owned by Windows."""
        if not self.isMaximized():
            left, right = x <= RESIZE_MARGIN, x >= self.width() - RESIZE_MARGIN
            top, bottom = y <= RESIZE_MARGIN, y >= self.height() - RESIZE_MARGIN
            if top and left:
                return 13
            if top and right:
                return 14
            if bottom and left:
                return 16
            if bottom and right:
                return 17
            if left:
                return 10
            if right:
                return 11
            if top:
                return 12
            if bottom:
                return 15
        if self._pip:
            # 浮窗没有标题栏，顶部工具条区域兼作拖动区；边缘仍可缩放
            if y < PIP_BAR_HEIGHT and not isinstance(self.childAt(int(x), int(y)), QAbstractButton):
                return 2  # HTCAPTION
            return 1
        header_bottom = self._camera._canvas.mapTo(self, QPoint(0, 0)).y()
        if y < header_bottom and not isinstance(self.childAt(int(x), int(y)), QAbstractButton):
            return 2  # HTCAPTION: drag title / double-click maximize.
        return 1

    def nativeEvent(self, eventType, message):  # noqa: N802
        if sys.platform == 'win32' and getattr(self, '_camera', None) is not None and eventType == 'windows_generic_MSG':
            msg = wintypes.MSG.from_address(int(message))
            if msg.message == 0x031e:  # WM_DWMCOMPOSITIONCHANGED
                self._enable_camera_shadow()
            if msg.message == WM_NCCALCSIZE and msg.wParam:
                # 加了 WS_THICKFRAME 后客户区会被缩进一圈边框；这里让客户区
                # 仍然等于整个窗口，画面不会突然多出 Windows 画的边框
                return True, 0
            if msg.message == 0x0084:  # WM_NCHITTEST
                point = wintypes.POINT(ctypes.c_short(msg.lParam & 0xffff).value,
                                       ctypes.c_short((msg.lParam >> 16) & 0xffff).value)
                ctypes.windll.user32.ScreenToClient(int(self.winId()), ctypes.byref(point))
                dpr = self.devicePixelRatioF() or 1
                return True, self._camera_hit_test(point.x / dpr, point.y / dpr)
            if msg.message == 0x00a3 and msg.wParam == 2 and not self._pip:
                # 浮窗双击不放大，避免小窗里误触变成全屏窗口
                self.showNormal() if self.isMaximized() else self.showMaximized()
                return True, 0
        return False, 0


