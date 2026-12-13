# utils/widget_helpers.py
"""下拉框弹出面板的统一处理。

应用里各处下拉框原先各写一套弹出面板样式（有的干脆没写，用的是 Qt 默认样式），
风格不一致。这里统一用 Theme.COMBO_POPUP_LIGHT/DARK 一份样式，
直接设在弹出面板的 view 上 —— view 是面板里最"靠近"的控件，QSS 优先级最高，
可以盖过各对话框自己写的 QComboBox QAbstractItemView 规则，做到全应用一致。
"""
from PyQt6.QtCore import QEvent, QObject, Qt
from PyQt6.QtGui import QColor, QPainter, QPen
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QListView,
                             QStyle, QStyleOptionButton, QStyledItemDelegate)


class BorderedCheckBox(QCheckBox):
    """复选框：保留 Fusion 默认绘制（勾选时有 √），额外叠加明显的边框。

    设置页、阈值页等深色界面上，默认指示器边框很淡，用户不容易看出
    「这里是个开关」。只加边框、不改尺寸/布局，和普通 QCheckBox 可以混用。
    """

    def paintEvent(self, event):
        super().paintEvent(event)
        try:
            opt = QStyleOptionButton()
            self.initStyleOption(opt)
            rect = self.style().subElementRect(
                QStyle.SubElement.SE_CheckBoxIndicator, opt, self
            )
            if rect.isValid() and rect.width() > 0:
                painter = QPainter(self)
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor(120, 120, 120), 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawRect(rect.adjusted(0, 0, -1, -1))
                painter.end()
        except Exception:
            pass


# 当前生效的下拉面板样式
_popup_qss = ""

# 当前是否为暗色（供弹出容器同步底色用）
_is_dark = False

# 下拉每一项的最小高度：全应用统一兜底，避免某些环境下 QSS 的 min-height 没落到面板上
_MIN_ROW_HEIGHT = 32

# Qt 弹出面板的容器类名（不是导出类型，只能用字符串比对）
_CONTAINER_CLASS = "QComboBoxPrivateContainer"



class _MinHeightDelegate(QStyledItemDelegate):
    """给下拉列表的每一项兜一个最小高度。

    QSS 里的 `min-height` 在部分环境下没有落到弹出面板上，行高会退化成
    「字体高度」，导致选项被压扁、文字显示不全。这里用 sizeHint 兜一个下限，
    不依赖 QSS 是否生效。
    """

    def __init__(self, min_height, parent=None):
        super().__init__(parent)
        self._min_height = int(min_height)

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        if size.height() < self._min_height:
            size.setHeight(self._min_height)
        return size


def _canonical_popup_qss(is_dark: bool) -> str:
    from utils.theme import Theme
    return Theme.COMBO_POPUP_DARK if is_dark else Theme.COMBO_POPUP_LIGHT


def _resolve_theme_is_dark() -> bool:
    try:
        from utils.settings import Settings
        return Settings.get_theme_mode() == "dark"
    except Exception:
        return False


def _style_popup_container(view):
    """同步弹出容器的底色。

    弹出面板本体是 view，但外面还套着 Qt 的 QComboBoxPrivateContainer
    （以及它在需要滚动时插入的上下小箭头），这些都不是 view 的子控件，
    不受 view 上的样式影响，底色会取自全局调色板（浅色），
    于是夜间模式下会在面板顶部/底部露出一条白边。这里显式把容器底色设成面板底色。
    """
    container = view.parentWidget()
    if container is None:
        return
    try:
        from PyQt6.QtGui import QPalette, QColor
        from utils.theme import Theme
        color = Theme.COMBO_POPUP_BG["dark" if _is_dark else "light"]
        pal = container.palette()
        for role in (QPalette.ColorRole.Window, QPalette.ColorRole.Base,
                     QPalette.ColorRole.Button, QPalette.ColorRole.AlternateBase):
            pal.setColor(role, QColor(color))
        container.setPalette(pal)
        container.setAutoFillBackground(True)
        # 再显式给容器自己写一条背景规则：有的环境里容器是走 QSS 绘制的，
        # 光设调色板压不住（表现就是面板上下两端露出白条）
        qss = ("QComboBoxPrivateContainer { background-color: %s; border: none; }"
               % color)
        if container.styleSheet() != qss:
            container.setStyleSheet(qss)
    except Exception:
        pass


def _sync_popup_width(view):
    """按最长选项把弹出面板的最小宽度撑到够用。

    背景：弹层默认宽度 = max(控件宽度, view.sizeHintForColumn)。前者常常更宽，
    于是一刀切用了控件宽度 —— 性能页「间隔」下拉只有 78px，而「100 毫秒」
    需要 85px，首项被裁成「：0 毫秒」（2026-10-31 用户反馈）。
    """
    try:
        model = view.model()
        if model is None or model.rowCount() == 0:
            return
        need = view.sizeHintForColumn(0) + 8
        if need > view.minimumWidth():
            view.setMinimumWidth(need)
    except Exception:
        pass


class _PopupWidthFilter(QObject):
    """每次弹出前重算一次弹层宽度（选项在构造后才填充的下拉也能生效）。"""

    def eventFilter(self, obj, ev):
        if ev.type() == QEvent.Type.Show:
            _sync_popup_width(obj)
        return False


def _apply_view_style(view):
    """把一个弹出面板的 view 设成统一样式（含容器底色与行高下限）。"""
    if view.styleSheet() != _popup_qss:
        view.setStyleSheet(_popup_qss)
    if not isinstance(view.itemDelegate(), _MinHeightDelegate):
        view.setItemDelegate(_MinHeightDelegate(_MIN_ROW_HEIGHT, view))
    _sync_popup_width(view)
    # 选项常在构造之后才填充（套件、应用列表等），弹层每次显示前再算一次；
    # 过滤器挂在 view 上（不是 app 级），控件销毁时随之释放
    if getattr(view, "_width_filter", None) is None:
        view._width_filter = _PopupWidthFilter(view)
        view.installEventFilter(view._width_filter)
    _style_popup_container(view)


def _apply_popup_style(combo: QComboBox):
    """把统一样式和行高下限设到某个下拉框的弹出面板上。"""
    try:
        view = combo.view()
        if view is not None:
            _apply_view_style(view)
    except RuntimeError:
        # 控件已被销毁
        pass


def set_combo_popup_theme(is_dark: bool) -> bool:
    """设置下拉面板样式，并刷新所有已存在的下拉框。

    每次都会扫一遍控件树：应用里有些下拉框没有走 prepare_combo_view
    （例如性能检测页的），只靠构造时设置会漏掉它们，必须在这里兜住。
    真正重设样式表的只有那些还不一致的控件，所以开销很小。
    返回样式是否发生了变化。

    注意：这里只能覆盖「已经创建出来」的下拉框。之后才弹出的对话框里的下拉，
    需要在它自己的 apply_theme 里再调一次本函数（例如设置页、性能检测页）。
    （曾试过用全局事件过滤器在控件显示时补样式，但那样会让进程退出时崩溃，
    所以改回这种显式调用的方式。）
    """
    global _popup_qss, _is_dark
    qss = _canonical_popup_qss(is_dark)
    changed = qss != _popup_qss
    _popup_qss = qss
    _is_dark = bool(is_dark)

    app = QApplication.instance()
    if app is not None:
        for widget in app.allWidgets():
            if isinstance(widget, QComboBox):
                _apply_popup_style(widget)
    return changed


def prepare_combo_view(combo: QComboBox, min_row_height: int = _MIN_ROW_HEIGHT,
                       min_popup_width: int = 0):
    """给 QComboBox 换上统一样式的弹出面板。

    min_row_height   下拉每一项的最小高度，默认 32（传 0 表示不干预）
    min_popup_width  下拉面板最小宽度（0 表示不干预）
    """
    global _popup_qss, _is_dark
    if not _popup_qss:
        # 还没有人刷过主题：先按当前配置兜一个，保证样式不为空
        _is_dark = _resolve_theme_is_dark()
        _popup_qss = _canonical_popup_qss(_is_dark)

    view = QListView()
    view.setAutoFillBackground(False)
    view.setStyleSheet(_popup_qss)
    if min_row_height:
        view.setItemDelegate(_MinHeightDelegate(min_row_height, view))
        # 弹窗最多 8 行：套件 / 进程一多，面板不会一路顶到屏幕外，超出即出滚动条
        # （custom view 下 QComboBox.maxVisibleItems 不一定生效，这里显式限高）
        view.setMaximumHeight(min_row_height * 8 + 16)
    if min_popup_width:
        view.setMinimumWidth(min_popup_width)
    combo.setView(view)
    # 滚轮滚动后 Qt 不会重算 :hover 落在哪一行，浅色高亮会停在旧行上（错位色块）。
    # 滚动时主动清掉 hover 状态，直到鼠标再次移动（2026-12-13 用户反馈）
    view.verticalScrollBar().valueChanged.connect(
        lambda _v, _view=view: clear_hover(_view))
    _sync_popup_width(view)
    # setView() 之后弹出容器才存在，这时才能同步它的底色
    _style_popup_container(view)
    return view


def clear_hover(widget):
    """清掉控件残留的 :hover 状态。

    场景：点击「指标 / 更多」后用 QMenu.popup() 弹出面板，鼠标虽然已经进了
    面板，但按钮收不到 Leave 事件，QSS 的 :hover 会一直亮着。这里主动补一个
    Leave，把 WA_UnderMouse / State_MouseOver 复位；用户把鼠标移回按钮时，
    Qt 会重新发 Enter，悬停色照常出现。
    """
    if widget is None:
        return
    QApplication.sendEvent(widget, QEvent(QEvent.Type.Leave))
    widget.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, False)
    widget.update()
