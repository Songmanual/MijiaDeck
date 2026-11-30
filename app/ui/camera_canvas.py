# SPDX-License-Identifier: GPL-3.0-or-later
"""Aspect-preserving camera canvas with controls painted above decoded video."""
from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QSize, QTimer, Qt, Signal
from PySide6.QtGui import QColor, QImage, QLinearGradient, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QLayout, QPushButton, QWidget
import qtawesome as qta
import time

# 滚轮一格 120 对应 10%，高精度滚轮的小增量即连续缩放
WHEEL_ZOOM_STEP = 1200.0
MAX_ZOOM = 8.0
# 底部控件在窗口失去鼠标/焦点后保留的毫秒数
CONTROLS_HIDE_DELAY = 3000


class AspectVideoLayout(QLayout):
    """Keep the canvas itself proportional, not only the image painted inside."""
    def __init__(self):
        super().__init__()
        self._item = None
        self._ratio = 16 / 9
        # 浮窗模式会调小这个下限，否则面板尺寸再小也缩不回来
        self._minimum = QSize(338, 147)
        self.setContentsMargins(49, 12, 49, 0)

    @property
    def ratio(self):
        return self._ratio

    def set_minimum_size(self, width, height):
        size = QSize(max(0, int(width)), max(0, int(height)))
        if size != self._minimum:
            self._minimum = size
            self.invalidate()

    def addItem(self, item):
        self._item = item
        self.invalidate()

    def count(self):
        return int(self._item is not None)

    def itemAt(self, index):
        return self._item if index == 0 else None

    def takeAt(self, index):
        if index != 0:
            return None
        item, self._item = self._item, None
        self.invalidate()
        return item

    def sizeHint(self):
        return QSize(738, 372)

    def minimumSize(self):
        return self._minimum if self._item is not None else QSize(0, 0)

    def set_ratio(self, width, height):
        if width > 0 and height > 0:
            ratio = width / height
            if abs(ratio - self._ratio) > .001:
                self._ratio = ratio
                self.invalidate()

    def setGeometry(self, rect):
        super().setGeometry(rect)
        if self._item is None:
            return
        bounds = self.contentsRect()
        width = min(bounds.width(), round(bounds.height() * self._ratio))
        height = round(width / self._ratio)
        self._item.setGeometry(QRect(bounds.x() + (bounds.width()-width)//2,
                                     bounds.y(), max(0, width), max(0, height)))


class CameraCanvas(QWidget):
    retry = Signal()
    dragged = Signal(int)
    mute_clicked = Signal()
    quality_clicked = Signal()
    fullscreen_clicked = Signal()
    zoom_changed = Signal(float)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._compact = False
        self.setMinimumSize(240, 135)
        self._image = QImage()
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._panning = False
        self._pan_start = None
        self._pan_origin = None
        self._press = None
        self._drag_anchor = None
        self._drag_enabled = False
        self.drag_busy = False
        self._gesture_sent = False
        self._last_drag_step = 0.0
        self._notice = QLabel(self)
        self._notice.setAlignment(Qt.AlignCenter)
        self._notice.setWordWrap(True)
        self._notice.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._notice.setStyleSheet('background: transparent; color: #cbd1da; font-size: 10pt; border: none;')
        self._symbol = QLabel(self)
        self._symbol.setAlignment(Qt.AlignCenter)
        self._symbol.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._symbol.setStyleSheet('background: transparent; border: none;')
        self._symbol.setPixmap(qta.icon('mdi.camera-off', color='#8d949f').pixmap(44, 44))
        self._zoom_badge = QLabel(self)
        self._zoom_badge.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._zoom_badge.setStyleSheet('background: rgba(10, 13, 18, 180); color: #e6ebf2;'
                                       ' border-radius: 10px; padding: 3px 9px; font-size: 8pt;')
        self._zoom_badge.hide()
        self._controls = QWidget(self)
        self._controls.setStyleSheet('background: transparent; border: none;')
        row = QHBoxLayout(self._controls)
        row.setContentsMargins(14, 0, 14, 0)
        row.setSpacing(10)
        self._controls_layout = row
        self.mute = self._button('mdi.volume-off', '开启声音')
        self.quality = QPushButton('流畅', self._controls)
        self.quality.setFixedSize(54, 36)
        self.quality.setCursor(Qt.PointingHandCursor)
        self.quality.setToolTip('切换画质')
        self.quality.setStyleSheet(self._quality_qss())
        self.fullscreen = self._button('mdi.fullscreen', '全屏观看')
        row.addWidget(self.mute)
        row.addStretch()
        row.addWidget(self.quality)
        row.addStretch()
        row.addWidget(self.fullscreen)
        self.mute.clicked.connect(self.mute_clicked)
        self.quality.clicked.connect(self.quality_clicked)
        self.fullscreen.clicked.connect(self.fullscreen_clicked)
        # 鼠标或窗口焦点离开后，底部三个控件自动收起
        self._controls_timer = QTimer(self)
        self._controls_timer.setSingleShot(True)
        self._controls_timer.setInterval(CONTROLS_HIDE_DELAY)
        self._controls_timer.timeout.connect(self._hide_controls)
        self.message('正在读取摄像头状态…')
        self.set_controls_enabled(False)

    def _button(self, icon, tooltip):
        button = QPushButton(self._controls)
        button.setIcon(qta.icon(icon, color='white', color_disabled='#646b74'))
        size, icon_size = self._control_metrics()
        button.setIconSize(icon_size)
        button.setFixedSize(size)
        button.setCursor(Qt.PointingHandCursor)
        button.setToolTip(tooltip)
        button.setStyleSheet('QPushButton { background: transparent; border: none; border-radius: 7px; } QPushButton:hover { background: rgba(255,255,255,25); }')
        return button

    def _control_metrics(self):
        return (QSize(32, 30), QSize(20, 20)) if self._compact else (QSize(42, 40), QSize(28, 28))

    def _quality_qss(self):
        point = '8pt' if self._compact else '10pt'
        return ('QPushButton { background: transparent; color: white; border: 1px solid '
                f'rgba(255,255,255,190); border-radius: 6px; font-size: {point}; font-weight: 600; }} '
                'QPushButton:hover { background: rgba(255,255,255,25); } '
                'QPushButton:disabled { color: #646b74; border-color: #646b74; }')

    def set_compact(self, compact):
        """浮窗模式：控件与留白按比例缩小，画面仍然铺满。"""
        compact = bool(compact)
        if compact == self._compact:
            return
        self._compact = compact
        size, icon_size = self._control_metrics()
        for button in (self.mute, self.fullscreen):
            button.setFixedSize(size)
            button.setIconSize(icon_size)
        self.quality.setFixedSize(QSize(42, 26) if compact else QSize(54, 36))
        self.quality.setStyleSheet(self._quality_qss())
        self._controls_layout.setContentsMargins(*(8, 0, 8, 0) if compact else (14, 0, 14, 0))
        self._controls_layout.setSpacing(6 if compact else 10)
        self._notice.setStyleSheet('background: transparent; color: #cbd1da; border: none;'
                                   f" font-size: {'8pt' if compact else '10pt'};")
        self.setMinimumSize(*((180, 101) if compact else (240, 135)))
        self._place_children()
        self.update()

    # ---------- 画面缩放（窗口尺寸不变） ----------

    def _fit_size(self):
        """画面按比例适配画布后的尺寸，即 1 倍时的绘制大小。"""
        if self._image.isNull():
            return QSize(0, 0)
        return self._image.size().scaled(self.size(), Qt.KeepAspectRatio)

    def _image_rect(self):
        """当前缩放/平移下画面在画布内的绘制矩形。"""
        fit = self._fit_size()
        if fit.isEmpty():
            return QRectF()
        width, height = fit.width() * self._zoom, fit.height() * self._zoom
        centre = QRectF(self.rect()).center() + self._pan
        return QRectF(centre.x() - width / 2, centre.y() - height / 2, width, height)

    def _clamp_pan(self):
        fit = self._fit_size()
        limit_x = max(0.0, (fit.width() * self._zoom - self.width()) / 2) if not fit.isEmpty() else 0.0
        limit_y = max(0.0, (fit.height() * self._zoom - self.height()) / 2) if not fit.isEmpty() else 0.0
        self._pan.setX(min(limit_x, max(-limit_x, self._pan.x())))
        self._pan.setY(min(limit_y, max(-limit_y, self._pan.y())))

    def zoom_by_wheel(self, delta, position):
        if not delta:
            return False
        return self.zoom_at(1.0 + float(delta) / WHEEL_ZOOM_STEP, position)

    def zoom_at(self, factor, position):
        """以 position（画布坐标）为中心缩放画面，窗口尺寸保持不变。"""
        if self._image.isNull() or factor <= 0:
            return False
        before = self._image_rect()
        zoom = min(MAX_ZOOM, max(1.0, self._zoom * factor))
        if abs(zoom - self._zoom) < 1e-4:
            return False
        width, height = max(1e-6, before.width()), max(1e-6, before.height())
        anchor_x = (position.x() - before.left()) / width
        anchor_y = (position.y() - before.top()) / height
        self._zoom = zoom
        fit = self._fit_size()
        scaled_width, scaled_height = fit.width() * zoom, fit.height() * zoom
        centre = QPointF(position.x() - anchor_x * scaled_width + scaled_width / 2,
                         position.y() - anchor_y * scaled_height + scaled_height / 2)
        self._pan = centre - QRectF(self.rect()).center()
        self._clamp_pan()
        self._sync_cursor()
        self._update_zoom_badge()
        self.zoom_changed.emit(self._zoom)
        self.update()
        return True

    def reset_zoom(self):
        if self._zoom == 1.0 and self._pan.isNull():
            return False
        self._zoom = 1.0
        self._pan = QPointF(0.0, 0.0)
        self._sync_cursor()
        self._update_zoom_badge()
        self.zoom_changed.emit(self._zoom)
        self.update()
        return True

    @property
    def zoom(self):
        return self._zoom

    def _update_zoom_badge(self):
        # 倍率提示属于底部控件的一部分：跟着一起收起、一起回来
        visible = self._zoom > 1.0001 and self._controls.isVisible()
        self._zoom_badge.setText(f'{self._zoom:.1f}×　双击还原')
        self._place_children()
        self._zoom_badge.setVisible(visible)
        if visible:
            self._zoom_badge.raise_()

    def _sync_cursor(self):
        if self.drag_busy:
            self.setCursor(Qt.BusyCursor)
        elif self._panning:
            self.setCursor(Qt.ClosedHandCursor)
        elif self._zoom > 1.0001 or self._drag_enabled:
            self.setCursor(Qt.OpenHandCursor)
        else:
            self.setCursor(Qt.ArrowCursor)

    def message(self, text, *, clear=True, sleeping=False):
        if clear:
            self._image = QImage()
            self.reset_zoom()
        self._notice.setText(text)
        self._notice.setVisible(bool(text))
        self._symbol.setVisible(sleeping)
        self.update()

    def set_frame(self, image):
        self._image = image
        self._clamp_pan()
        self._notice.hide()
        self._symbol.hide()
        self.update()

    def set_muted(self, muted):
        self.mute.setIcon(qta.icon('mdi.volume-off' if muted else 'mdi.volume-high', color='white', color_disabled='#646b74'))
        self.mute.setToolTip('开启声音' if muted else '静音')

    def set_fullscreen(self, fullscreen):
        self.fullscreen.setIcon(qta.icon('mdi.fullscreen-exit' if fullscreen else 'mdi.fullscreen', color='white', color_disabled='#646b74'))
        self.fullscreen.setToolTip('退出全屏（Esc）' if fullscreen else '全屏观看')

    def set_controls_enabled(self, enabled):
        self.mute.setEnabled(enabled)
        self.quality.setEnabled(enabled)
        self.fullscreen.setEnabled(True)

    # ---------- 底部控件的自动显隐 ----------

    def show_controls(self):
        self._controls_timer.stop()
        if not self._controls.isVisible():
            self._controls.show()
            self.update()
        self._update_zoom_badge()

    def schedule_controls_hide(self):
        if self._controls.isVisible():
            self._controls_timer.start()

    def _hide_controls(self):
        # 交互进行中时不收起，避免拖到一半控件消失
        if self._panning or self._press is not None or not self._controls.isVisible():
            return
        self._controls.hide()
        self.update()
        self._update_zoom_badge()

    def enterEvent(self, event):
        self.show_controls()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self.schedule_controls_hide()
        super().leaveEvent(event)

    def _place_children(self):
        if self._compact:
            inset, offset, height = 8, 44, 32
            badge_top = 38
        else:
            inset, offset, height = 14, 62, 46
            badge_top = 12
        self._controls.setGeometry(inset, max(0, self.height() - offset),
                                   max(0, self.width() - inset * 2), height)
        self._notice.setGeometry(24, max(0, self.height() // 2 - 15), max(0, self.width() - 48), 58)
        self._symbol.setGeometry(0, max(0, self.height() // 2 - 80), self.width(), 56)
        self._zoom_badge.adjustSize()
        self._zoom_badge.move(max(6, self.width() - self._zoom_badge.width() - 12), badge_top)

    def resizeEvent(self, event):
        self._clamp_pan()
        self._place_children()
        super().resizeEvent(event)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor('#080a0d'))
        target = self._image_rect()
        if not target.isEmpty():
            painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
            painter.drawImage(target, self._image)
        shade = 64 if self._compact else 100
        if self._controls.isVisible():
            # 控件收起时连底部压暗一起撤掉，否则会留一条空的黑边
            gradient = QLinearGradient(0, self.height() - shade, 0, self.height())
            gradient.setColorAt(0, QColor(0, 0, 0, 0))
            gradient.setColorAt(1, QColor(0, 0, 0, 155))
            painter.fillRect(0, max(0, self.height() - shade), self.width(), shade, gradient)
        painter.end()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            if self.drag_busy:
                event.accept()
                return
            if self._zoom > 1.0001:
                # 放大后用左键拖动平移画面，云台手势让位给平移
                self._panning = True
                self._pan_start = event.position()
                self._pan_origin = QPointF(self._pan)
                self._sync_cursor()
                event.accept()
                return
            self._press = event.position().toPoint()
            self._drag_anchor = self._press
            self._gesture_sent = False
            self._last_drag_step = 0.0
            if self.drag_enabled:
                self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseDoubleClickEvent(self, event):
        if event.button() == Qt.LeftButton and self._zoom > 1.0001:
            self.reset_zoom()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    @property
    def drag_enabled(self):
        return self._drag_enabled

    @drag_enabled.setter
    def drag_enabled(self, enabled):
        if self._drag_enabled == bool(enabled):
            return
        self._drag_enabled = bool(enabled)
        self._press = self._drag_anchor = None
        self._sync_cursor()

    def _send_drag_step(self, point):
        if not self.drag_enabled or self.drag_busy or self._gesture_sent or self._drag_anchor is None:
            return
        delta = point - self._drag_anchor
        now = time.monotonic()
        if max(abs(delta.x()), abs(delta.y())) < 12 or now - self._last_drag_step < .4:
            return
        # 拖的是画面而不是镜头：往哪边拖，画面内容就往哪边走，镜头朝反方向转。
        # 实测（小米智能摄像机 4 Pro，逐帧估位移）：操作码 1/2 让画面右/左移，
        # 3/4 让画面下/上移，即 1=左 2=右 3=上 4=下。
        if abs(delta.x()) >= abs(delta.y()):
            direction = 1 if delta.x() > 0 else 2
        else:
            direction = 3 if delta.y() > 0 else 4
        self._drag_anchor = point
        self._last_drag_step = now
        self._gesture_sent = True
        self.dragged.emit(direction)

    def set_drag_busy(self, busy):
        self.drag_busy = bool(busy)
        if busy:
            # Discard the held gesture; unlocking never replays queued movement.
            self._press = self._drag_anchor = None
        self._sync_cursor()

    def mouseMoveEvent(self, event):
        if self._panning and event.buttons() & Qt.LeftButton:
            self._pan = self._pan_origin + (event.position() - self._pan_start)
            self._clamp_pan()
            self.update()
            event.accept()
            return
        if self._press is not None and event.buttons() & Qt.LeftButton:
            self._send_drag_step(event.position().toPoint())
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self._panning:
            self._panning = False
            self._pan_start = self._pan_origin = None
            self._sync_cursor()
            event.accept()
            return
        if event.button() == Qt.LeftButton and self._press is not None:
            point = event.position().toPoint()
            delta = point - self._press
            self._send_drag_step(point)
            self._press = None
            self._drag_anchor = None
            self._sync_cursor()
            if not self._gesture_sent and self._image.isNull() and max(abs(delta.x()), abs(delta.y())) < 12:
                self.retry.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)

