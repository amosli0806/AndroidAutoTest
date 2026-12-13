"""空状态提示的统一外观。

项目里「无自动化执行 / 请创建定时任务 / 暂未添加元素 …」这类空态文案，
历史上各写各的（14 / 16 / 20px 都有，颜色也不跟主题）。这里收成一套：
14px、次要文字色、居中、不吃鼠标事件。
"""

from PyQt6.QtCore import QEvent, Qt
from PyQt6.QtWidgets import QLabel


def empty_hint_style(is_dark: bool) -> str:
    color = "#9AA0AD" if is_dark else "#8A9199"
    return (f"color: {color};"
            " font-size: 14px; background: transparent;")


def make_empty_hint(text: str, parent=None, is_dark: bool = False) -> QLabel:
    """建一个统一样式的空态提示（默认隐藏，由调用方决定何时显示）。"""
    label = QLabel(text, parent)
    label.setAlignment(Qt.AlignmentFlag.AlignCenter)
    label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
    label.setStyleSheet(empty_hint_style(is_dark))
    label.hide()
    return label


def sync_empty_hint(label, is_dark: bool):
    """主题切换时刷新颜色。"""
    if label is not None:
        label.setStyleSheet(empty_hint_style(is_dark))


class EmptyOverlay(QLabel):
    """贴在某个控件上、居中显示的空态提示（跟随该控件尺寸）。

    用于树 / 列表这类「空的时候只剩一块背景」的容器：
    提示浮在上面，不吃鼠标事件，容器一有内容就 hide。
    """

    def __init__(self, target, text: str, is_dark: bool = False):
        super().__init__(text, target)
        self._target = target
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setStyleSheet(empty_hint_style(is_dark))
        target.installEventFilter(self)
        self.fit()
        self.hide()

    def set_theme(self, is_dark: bool):
        self.setStyleSheet(empty_hint_style(is_dark))

    def eventFilter(self, obj, event):
        if obj is self._target and event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.fit()
        return False

    def fit(self):
        """铺满目标控件。内容刷新后尺寸可能还没定稿，调用方也可以手动再调一次。"""
        self.setGeometry(0, 0, self._target.width(), self._target.height())
        self.raise_()
