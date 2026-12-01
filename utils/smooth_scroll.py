# utils/smooth_scroll.py
"""全局平滑滚轮：所有带竖向滚动条的区域统一走「短动画」而不是一格一跳。

为什么放在 QApplication 上做事件过滤器，而不是逐个控件改造：
  * QListWidget / QTreeWidget / QTableWidget / QTextEdit / QScrollArea 都是
    QAbstractScrollArea，逐个子类化会漏掉后续新增的控件；
  * 统一处理才能保证滚轮手感一致，且不影响键盘、拖动滚动条等路径。

几个刻意保留默认行为的场景：
  * 带 Ctrl / Alt / Shift 的滚轮（缩放、横向等）不拦截；
  * 鼠标在 QSpinBox / QComboBox / QSlider 上时不拦截 —— 它们自己要用滚轮改值，
    不能变成「滚动外层页面」；
  * 横向滚轮不拦截。
"""
from PyQt6.QtCore import QEasingCurve, QEvent, QObject, QPropertyAnimation, Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QAbstractScrollArea, QAbstractSlider, QAbstractSpinBox,
    QComboBox, QWidget,
)

WHEEL_STEP_PX = 84      # 一格滚轮的目标距离（约 1.8 个 47px 列表项）
ANIM_MS = 160           # 缓出动画时长


def _areas_of(obj):
    """从事件目标往上收集所有可竖向滚动的 QAbstractScrollArea（由内到外）。"""
    areas = []
    w = obj
    while w is not None:
        if isinstance(w, QAbstractScrollArea):
            areas.append(w)
        w = w.parentWidget()
    return areas


def _has_interactive_control(obj, area):
    """事件目标到 area 之间是否有需要自己吃滚轮的控件。"""
    w = obj
    while w is not None and w is not area:
        if isinstance(w, (QAbstractSpinBox, QComboBox, QAbstractSlider)):
            return True
        w = w.parentWidget()
    return False


def _find_target_area(obj, delta):
    """找最内层「当前方向还能滚」的区域；内层到边界时让外层继续滚。"""
    for area in _areas_of(obj):
        if _has_interactive_control(obj, area):
            return None
        if isinstance(area, QAbstractItemView):
            # 条目视图默认按条目滚；不改成像素，动画目标就不是连续像素
            area.setVerticalScrollMode(
                QAbstractItemView.ScrollMode.ScrollPerPixel)
        bar = area.verticalScrollBar()
        if bar is None or bar.maximum() <= bar.minimum():
            continue
        if delta < 0 and bar.value() <= bar.minimum():
            continue
        if delta > 0 and bar.value() >= bar.maximum():
            continue
        return area
    return None


def _animate(bar, delta, duration):
    anim = getattr(bar, "_smooth_anim", None)
    if anim is None:
        anim = QPropertyAnimation(bar, b"value", bar)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        bar._smooth_anim = anim

    running = anim.state() == QPropertyAnimation.State.Running
    base = getattr(bar, "_smooth_target", bar.value()) if running else bar.value()
    target = max(bar.minimum(), min(bar.maximum(), int(round(base + delta))))
    bar._smooth_target = target

    anim.stop()
    anim.setStartValue(bar.value())
    anim.setEndValue(target)
    anim.setDuration(duration)
    anim.start()


class SmoothWheelFilter(QObject):
    """QApplication 级事件过滤器：把滚轮事件换成滚动条动画。"""

    def eventFilter(self, obj, event):
        if event.type() != QEvent.Type.Wheel:
            return False
        if not isinstance(obj, QWidget):
            return False
        try:
            return self._handle(obj, event)
        except Exception:
            # 平滑滚动只是体验优化，任何异常都退回 Qt 默认行为
            return False

    @staticmethod
    def _handle(obj, event):
        modifiers = event.modifiers()
        if modifiers & (
                Qt.KeyboardModifier.ControlModifier
                | Qt.KeyboardModifier.AltModifier
                | Qt.KeyboardModifier.ShiftModifier):
            return False

        angle = event.angleDelta()
        if angle.y() == 0 or abs(angle.x()) > abs(angle.y()):
            return False

        pixel_dy = event.pixelDelta().y()
        if pixel_dy:
            # 触控板/高精度滚轮本身就是连续像素流，直接用原值，再套动画反而滞后
            area = _find_target_area(obj, -pixel_dy)
            if area is None:
                return False
            bar = area.verticalScrollBar()
            _cancel_anim(bar)
            bar.setValue(max(bar.minimum(),
                             min(bar.maximum(), bar.value() - pixel_dy)))
            event.accept()
            return True

        notches = angle.y() / 120.0
        delta = -notches * WHEEL_STEP_PX
        area = _find_target_area(obj, delta)
        if area is None:
            return False
        bar = area.verticalScrollBar()
        _animate(bar, delta, ANIM_MS)
        event.accept()
        return True


def _cancel_anim(bar):
    anim = getattr(bar, "_smooth_anim", None)
    if anim is not None:
        anim.stop()


def install_smooth_wheel(app):
    """在 QApplication 上装一次即可（幂等）。"""
    if getattr(app, "_smooth_wheel_filter", None) is not None:
        return
    flt = SmoothWheelFilter(app)
    app._smooth_wheel_filter = flt
    app.installEventFilter(flt)
