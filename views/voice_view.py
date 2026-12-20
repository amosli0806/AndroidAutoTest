# views/voice_view.py
"""语音播报页：把写好的文案用电脑扬声器读出来，供车机语音助手拾取。

能力定位：声学耦合 —— 电脑播放，车机麦克风拾取后交给它自己的语音助手。
所以这个页面要解决的核心问题是「声音从哪个扬声器出去」以及「每句之间等多久」，
而不是跟车机做协议对接。

三栏结构（观感与「自动化编辑」「自动化执行」两页一致）：
    左  语音管理  —— 独立的「语音用例」列表，可新建/删除/导入/导出
    中  播报文案  —— 选中用例的文案列表（增删改 + 单条播报）
    右  执行      —— 勾选要播的语音用例、全选、执行选中（播报中变「停止」）

重要：**语音用例与「自动化编辑」里的用例是两套独立的东西**。
那边是 App 操作序列（点击/输入/断言…），这里是纯播报脚本，互不影响。
（自动化编辑页的 `voice` 步骤类型仍然保留，用于把一句播报插进 App 操作用例，
那是另一条路径。）

两个实现要点：
  1. 「执行选中」跑在后台线程，用异步播报 + 分片轮询，这样「停止」能立刻
     打断当前这句。SAPI 的 voice 对象按线程持有，打断必须由播放线程自己调
     stop()，主线程调是打不断的。
  2. SAPI 是 COM 组件，播放线程首次调用时会自行 CoInitialize。
"""
import os
import re
import time

from PyQt6.QtCore import QRectF, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPainter, QPalette, QPen
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QDoubleSpinBox, QFileDialog,
    QFrame, QGroupBox, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QPushButton, QScrollArea, QSpinBox, QSplitter,
    QStyle, QStyledItemDelegate, QStyleOptionViewItem, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)
import qtawesome as qta
from utils.icons import menu_icon, MENU_PRIMARY, MENU_DANGER

from models.voice_model import (
    DEFAULT_DELAY, DEFAULT_WAKE_WORD, KIND_PHRASE, KIND_VERIFY, KIND_WAKE,
    KIND_ASSERT, WAKE_DELAY, VoiceModel, get_loop, get_wake_word, get_wake_words)
from services.voice_player import VoicePlaybackWorker
from views.dialogs.voice_assert_dialog import VoiceAssertDialog, assert_label
from services.voice_service import VoiceError
from utils import busy, tree_state, voice_table
# InputDialog 是项目自定义的圆角卡片式对话框，与编辑页"创建项目"用同一个
from utils.dialogs import (
    ConfirmDeleteDialog, ErrorDialog, InputDialog, WarningDialog)
from utils.theme import ThemeMode


class _VoiceImportWorker(QThread):
    """后台导入语音用例表格：读 xlsx / 解析 / 建用例最慢，放线程里不卡界面。"""
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, model, path, parent=None):
        super().__init__(parent)
        self._model = model
        self._path = path

    def run(self):
        try:
            from services.voice_import import import_voice_cases
            result = import_voice_cases(
                self._model, self._path,
                progress=lambda d, t, text: self.progress.emit(d, t, text))
            self.finished_ok.emit(result)
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)


class _BorderedTreeItemDelegate(QStyledItemDelegate):
    """树节点复选框：修正在原生绘制上叠加清晰边框的 delegate。

    为什么不能复用 BorderedCheckBox：那是给真正的 QCheckBox 控件用的，
    通过 subElementRect(SE_CheckBoxIndicator) 拿位置。而树节点上的复选框
    不是独立控件 —— 它由 style 在绘制整行 item 时顺手画上去，拿不到控件引用。

    这里用 delegate 先让基类正常绘制（保留勾号 / 减号 / 部分选中的方块），
    再用 SE_ItemViewItemCheckIndicator 拿到复选框矩形，叠一圈边框。
    paint() 里还会修正被 QSS 规则污染的调色板 Base（见 paint 内注释），
    否则壁纸的半透明树底下勾选框会变成黑块。
    """

    def __init__(self, border_color, selected_border_color, parent=None):
        super().__init__(parent)
        self._border_color = QColor(border_color)
        self._selected_border_color = QColor(selected_border_color)

    def set_border_colors(self, border_color, selected_border_color):
        self._border_color = QColor(border_color)
        self._selected_border_color = QColor(selected_border_color)

    def paint(self, painter, option, index):
        # 树的 ::item 规则带 background（哪怕 transparent）时，QStyleSheetStyle
        # 会把规则笔刷配置进绘制调色板（QRenderRule::configurePalette）；壁纸的
        # 半透明树底下，这个 Base 变成不透明黑，Fusion 原生勾选框的框体填充
        # （用 palette.base() 画渐变）在选中/聚焦行就被填充成纯黑方块（日夜模式
        # 下 Base 是透明笔刷所以无此问题）。这里把 Base 置回全透明 —— 勾选框
        # 内部本来就不画填充（日夜模式已验证的观感），内部由行底透出。
        # 注意：PyQt6 里直接 option.palette.setBrush(...) 会段错误，必须
        # 拷贝一份 QPalette 改完再整体赋值回去。
        fixed_palette = QPalette(option.palette)
        fixed_palette.setBrush(QPalette.ColorRole.Base, QColor(0, 0, 0, 0))
        option.palette = fixed_palette
        super().paint(painter, option, index)

        opt = QStyleOptionViewItem(option)
        self.initStyleOption(opt, index)

        # 只处理带 checkbox 的 item（分组 / 用例才有，纯文字行没有）。
        # 必须用这里 initStyleOption 出来的 opt 判断：传进来的 option 里没有
        # HasCheckIndicator —— 这个标志是 QStyledItemDelegate 在自己的 paint
        # 内部对 option 副本 initStyleOption 之后才置上的。靠传进来的 option
        # 判断会恒为 False，边框永远画不出来（这就是改之前那圈边框失效的原因）。
        if not (opt.features
                & QStyleOptionViewItem.ViewItemFeature.HasCheckIndicator):
            return

        style = (option.widget.style() if option.widget is not None
                 else QApplication.style())
        rect = style.subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator,
            opt, option.widget)
        if not (rect.isValid() and rect.width() > 0):
            return

        if opt.state & QStyle.StateFlag.State_Selected:
            pen_color = self._selected_border_color
        else:
            pen_color = self._border_color

        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(pen_color, 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # 半像素对齐：rect 的边界落在像素中心上，1px 的边框才会正好压在
        # 原生方框那一圈像素上（14x14），和里面的方块同心。
        # 早先写的是 rect.adjusted(0, 0, -1, -1)：边框比原生方框小 1px 且偏左上，
        # 加上抗锯齿在左上溢出 1px，视觉上外框就比方块偏左上，方块看着像「偏右下角」。
        painter.drawRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5))
        painter.restore()


class _ClickAnywhereCheckTree(QTreeWidget):
    """整行可勾选的勾选树：点行内任意位置都能勾选/取消，不必对准那个小方框。

    为什么不直接连 clicked 信号去改状态：点在复选框本身时 Qt 自己已经切过一次
    （QStyledItemDelegate::editorEvent 负责 indicator 的点击），再切一次就抵掉了。
    所以这里在 mousePressEvent 里按落点分流，保证任何位置都恰好切换一次：
      - 分支列（缩进 + 展开箭头）-> 交给基类，否则点箭头会把展开/收起吃掉
      - 复选框本身              -> 也交给基类，走 Qt 那一次切换
      - 其余位置（图标/文案/右侧空白）-> 自己切换并消费事件
    部分选中（分组）按 Qt 的老规矩回到「全选」。
    """

    def mousePressEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return super().mousePressEvent(event)
        pos = event.position().toPoint()
        index = self.indexAt(pos)
        item = self.itemFromIndex(index) if index.isValid() else None
        if item is None:
            return super().mousePressEvent(event)

        # 分支列不碰：缩进列的宽度 = indentation * (深度 + 1)
        depth, parent = 0, item.parent()
        while parent is not None:
            depth += 1
            parent = parent.parent()
        if pos.x() < self.indentation() * (depth + 1):
            return super().mousePressEvent(event)

        if self._hit_check_indicator(index, pos):
            return super().mousePressEvent(event)

        state = item.checkState(0)
        item.setCheckState(
            0,
            Qt.CheckState.Unchecked if state == Qt.CheckState.Checked
            else Qt.CheckState.Checked)
        event.accept()

    def _hit_check_indicator(self, index, pos) -> bool:
        """落点是否在复选框矩形内（delegate 拿到的 rect 就是 Qt 画 indicator 的位置）"""
        opt = QStyleOptionViewItem()
        self.itemDelegate().initStyleOption(opt, index)
        opt.rect = self.visualRect(index)
        rect = self.style().subElementRect(
            QStyle.SubElement.SE_ItemViewItemCheckIndicator, opt, self)
        return rect.isValid() and rect.contains(pos)


class _PhraseRow(QFrame):
    """一条文案的编辑行（按下标回调，因为文案是按下标存的）。"""

    play_requested = pyqtSignal(int)
    copy_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    estimate_requested = pyqtSignal(int)
    text_changed = pyqtSignal(int, str)
    delay_changed = pyqtSignal(int, float)

    def __init__(self, index, phrase, parent=None):
        super().__init__(parent)
        self.index = index
        self.setObjectName("PhraseRow")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)

        self.no_label = QLabel(str(index + 1))
        self.no_label.setObjectName("PhraseNo")
        self.no_label.setFixedWidth(26)
        self.no_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_label)

        self.text_edit = QLineEdit(phrase.text)
        self.text_edit.setObjectName("PhraseText")
        self.text_edit.setPlaceholderText("要播报的文案，例如：你好，虫师")
        self.text_edit.editingFinished.connect(self._on_text_edited)
        layout.addWidget(self.text_edit, 1)

        layout.addWidget(QLabel("播后等待"))
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setObjectName("PhraseDelay")
        self.delay_spin.setRange(0.0, 60.0)
        self.delay_spin.setSingleStep(0.5)
        self.delay_spin.setDecimals(1)
        self.delay_spin.setSuffix(" 秒")
        self.delay_spin.setFixedWidth(90)
        self.delay_spin.setValue(float(phrase.delay or 0))
        self.delay_spin.valueChanged.connect(
            lambda v: self.delay_changed.emit(self.index, float(v)))
        layout.addWidget(self.delay_spin)

        # 估算：按文案长度与当前语速，把「播后等待」自动填成一个建议值
        self.estimate_btn = QToolButton()
        self.estimate_btn.setObjectName("PhraseEstimateBtn")
        self.estimate_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.estimate_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.estimate_btn.setFixedSize(26, 26)
        self.estimate_btn.setAutoRaise(True)
        self.estimate_btn.clicked.connect(
            lambda: self.estimate_requested.emit(self.index))
        layout.addWidget(self.estimate_btn)

        # 行内按钮改成无边框图标按钮：不占地方、不抢视觉，
        # 图标颜色由 apply_theme 按当前主题刷新（qta 图标是位图，QSS 管不到颜色）
        self.play_btn = QToolButton()
        self.play_btn.setObjectName("PhrasePlayBtn")
        self.play_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_btn.setFixedSize(26, 26)
        self.play_btn.setAutoRaise(True)
        self.play_btn.clicked.connect(lambda: self.play_requested.emit(self.index))
        layout.addWidget(self.play_btn)

        # 复制：把这一条文案连播后等待一起复制一份，插在它后面
        self.copy_btn = QToolButton()
        self.copy_btn.setObjectName("PhraseCopyBtn")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_btn.setFixedSize(26, 26)
        self.copy_btn.setAutoRaise(True)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.index))
        layout.addWidget(self.copy_btn)

        self.del_btn = QToolButton()
        self.del_btn.setObjectName("PhraseDelBtn")
        self.del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.del_btn.setFixedSize(26, 26)
        self.del_btn.setAutoRaise(True)
        self.del_btn.clicked.connect(lambda: self.remove_requested.emit(self.index))
        layout.addWidget(self.del_btn)

    def _on_text_edited(self):
        self.text_changed.emit(self.index, self.text_edit.text())

    def set_playing(self, playing: bool):
        self.setProperty("playing", "true" if playing else "false")
        self.style().unpolish(self)
        self.style().polish(self)

    def apply_theme(self, theme_mode):
        """刷新行内图标颜色。

        估算 / 播放 / 复制 统一用灰阶，**与自动化编辑页「步骤卡片」的复制按钮同色**
        （2026-10-17 用户要求对齐）；删除仍用红色，避免误点。
        """
        if theme_mode == ThemeMode.DARK:
            icon_color = "#bbbbbb"   # 深色底：中亮灰
            del_color = "#ff6b6b"    # 亮红
            icon_off = "#565a61"     # 禁用：暗到几乎只剩轮廓
        else:
            icon_color = "#555555"   # 浅色底：中深灰
            del_color = "#e74c3c"    # 主题红
            icon_off = "#c2c6cd"     # 禁用：淡灰，明显弱于常态
        # 必须显式给 color_disabled：qtawesome 的 QIconEngine 不生成 Disabled
        # 位图，只给 color 时禁用态仍画原色 —— 实色图标（播放三角就是实心）
        # 会看着和可点的一模一样，用户分不出「执行中不能点」。
        # 也不能用 QIcon.addPixmap 补 Disabled 位图：那个引擎没实现 clone()，
        # 补位图会在 detach 时直接崩进程（见 2026-10-14 那次）。
        self.play_btn.setIcon(qta.icon(
            'fa6s.play', color=icon_color, color_disabled=icon_off))
        self.copy_btn.setIcon(qta.icon(
            'fa6s.copy', color=icon_color, color_disabled=icon_off))
        self.estimate_btn.setIcon(qta.icon(
            'fa6s.calculator', color=icon_color, color_disabled=icon_off))
        self.del_btn.setIcon(qta.icon(
            'fa6s.trash-can', color=del_color, color_disabled=icon_off))


class _VerifyRow(QFrame):
    """一条检测步骤（预期结果）的编辑行。

    与播报行并排在步骤列表里，只带复制/删除 —— 没有播放、估算和播后等待：
    检测步骤不发声、不占时长，它只是"前面那句播报的预期结果"。
    """

    copy_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    keywords_changed = pyqtSignal(int, str)   # (下标, 原始文本，逗号分隔)

    def __init__(self, index, step, parent=None):
        super().__init__(parent)
        self.index = index
        # objectName 复用 PhraseRow：底色 / 分隔线 / 悬停 / 播放高亮那套样式直接共用
        self.setObjectName("PhraseRow")
        self.setProperty("verify", "true")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)

        self.no_label = QLabel(str(index + 1))
        self.no_label.setObjectName("PhraseNo")
        self.no_label.setFixedWidth(26)
        self.no_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_label)

        tag = QLabel("预期")
        tag.setObjectName("VerifyTag")
        layout.addWidget(tag)

        self.text_edit = QLineEdit("，".join(step.keywords))
        self.text_edit.setObjectName("PhraseText")
        self.text_edit.setPlaceholderText(
            "预期结果关键词，多个用逗号分隔（命中任一即通过），如：已为您导航,导航到")
        self.text_edit.editingFinished.connect(self._on_edited)
        layout.addWidget(self.text_edit, 1)

        # 检测行没有「播后等待 / 估算 / 播放」这些控件，但**不要**用固定占位去补这段空。
        # 复制 / 删除按钮本来就靠输入框的 stretch 顶到行尾，与播报行天然对齐（实测两行
        # 的复制按钮同在 x=632）；补一个 158px 占位反而把输入框挤窄 158px，
        # 白白浪费一行宽度 —— 预期关键词往往挺长，这些宽度给输入框更划算。
        self.delay_spin = None
        self.estimate_btn = None
        self.play_btn = None

        self.copy_btn = QToolButton()
        self.copy_btn.setObjectName("PhraseCopyBtn")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_btn.setFixedSize(26, 26)
        self.copy_btn.setAutoRaise(True)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.index))
        layout.addWidget(self.copy_btn)

        self.del_btn = QToolButton()
        self.del_btn.setObjectName("PhraseDelBtn")
        self.del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.del_btn.setFixedSize(26, 26)
        self.del_btn.setAutoRaise(True)
        self.del_btn.clicked.connect(lambda: self.remove_requested.emit(self.index))
        layout.addWidget(self.del_btn)

    def _on_edited(self):
        self.keywords_changed.emit(self.index, self.text_edit.text())

    def set_playing(self, playing: bool):
        pass   # 检测步骤不发声，无播放高亮

    def apply_theme(self, theme_mode):
        # 复制按钮与播报行、步骤卡片保持一致（灰阶）
        if theme_mode == ThemeMode.DARK:
            color = "#bbbbbb"
            del_color = "#ff6b6b"
            icon_off = "#565a61"
        else:
            color = "#555555"
            del_color = "#e74c3c"
            icon_off = "#c2c6cd"
        # 与播报行同理：不给 color_disabled，执行中被禁用的图标还是原色
        self.copy_btn.setIcon(qta.icon(
            'fa6s.copy', color=color, color_disabled=icon_off))
        self.del_btn.setIcon(qta.icon(
            'fa6s.trash-can', color=del_color, color_disabled=icon_off))


# 「唤醒词与设置不一致」这类警告在整表导入时会有上千条（862 个用例几乎人人都中），
# 逐条列出来既看不清也没意义，先按类型合并再展示。
_WAKE_MISMATCH_RE = re.compile(
    r"唤醒词「(.+?)」与设置里的不一致，已按设置（(.+?)）处理")


def _summarize_import_warnings(warnings):
    """把重复度高的同类警告合并成一条，其余原样保留。"""
    from collections import Counter
    words = []
    configured = ""
    rest = []
    for text in warnings:
        m = _WAKE_MISMATCH_RE.search(text)
        if m:
            words.append(m.group(1))
            configured = configured or m.group(2)
        else:
            rest.append(text)
    if not words:
        return rest
    top, top_n = Counter(words).most_common(1)[0]
    detail = f"都是「{top}」" if top_n == len(words) else f"多为「{top}」"
    suffix = f"，已按设置「{configured}」处理" if configured else "，已按设置处理"
    merged = f"{len(words)} 处唤醒词与设置不一致（{detail}）{suffix}"
    return [merged] + rest


class _WakeRow(QFrame):
    """一条唤醒步骤：文案**不存用例**，执行时跟随设置里的唤醒词。

    与播报行的区别就是文本不可编辑 —— 想改唤醒词去设置页改，
    所有用例一起生效。播后等待仍然可调（不同车型进入聆听态的延迟不一样）。
    """

    copy_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    delay_changed = pyqtSignal(int, float)

    def __init__(self, index, step, wake_word, parent=None):
        super().__init__(parent)
        self.index = index
        self.setObjectName("PhraseRow")       # 复用播报行的底色/分隔线/悬停样式
        self.setProperty("wake", "true")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)

        self.no_label = QLabel(str(index + 1))
        self.no_label.setObjectName("PhraseNo")
        self.no_label.setFixedWidth(26)
        self.no_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_label)

        tag = QLabel("唤醒")
        tag.setObjectName("VerifyTag")        # 和「预期」标签同一套样式
        layout.addWidget(tag)

        self._wake_word = (wake_word or "").strip()
        self.text_label = QLabel()
        self.text_label.setObjectName("WakeText")
        layout.addWidget(self.text_label, 1)
        self._render_text()

        # 与播报行同样带「播后等待」标签、同样用「秒」作单位 —— 两行并排时
        # 只有单位不同（s / 秒）会显得像两个不同系统的控件
        layout.addWidget(QLabel("播后等待"))
        self.delay_spin = QDoubleSpinBox()
        self.delay_spin.setObjectName("PhraseDelay")
        self.delay_spin.setDecimals(1)
        self.delay_spin.setRange(0, 60)
        self.delay_spin.setSingleStep(0.5)
        self.delay_spin.setSuffix(" 秒")
        self.delay_spin.setValue(float(step.delay or WAKE_DELAY))
        self.delay_spin.setFixedWidth(90)
        self.delay_spin.setToolTip("播完这句后等待多久（车机进入聆听态需要时间）")
        self.delay_spin.valueChanged.connect(
            lambda v: self.delay_changed.emit(self.index, float(v)))
        layout.addWidget(self.delay_spin)

        self.estimate_btn = None
        self.play_btn = None

        self.copy_btn = QToolButton()
        self.copy_btn.setObjectName("PhraseCopyBtn")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_btn.setFixedSize(26, 26)
        self.copy_btn.setAutoRaise(True)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.index))
        layout.addWidget(self.copy_btn)

        self.del_btn = QToolButton()
        self.del_btn.setObjectName("PhraseDelBtn")
        self.del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.del_btn.setFixedSize(26, 26)
        self.del_btn.setAutoRaise(True)
        self.del_btn.clicked.connect(lambda: self.remove_requested.emit(self.index))
        layout.addWidget(self.del_btn)

    def set_wake_word(self, wake_word: str):
        self._wake_word = (wake_word or "").strip()
        self._render_text()

    def _render_text(self):
        """唤醒词用主题色，「（跟随设置）」压成灰色 —— 两者同色会糊成一句。"""
        if not self._wake_word:
            self.text_label.setText(
                "<span style='color:#c0392b'>设置里还没填唤醒词</span>")
            return
        muted = "#8a929e" if self._theme_is_dark() else "#98a2b3"
        main = "#7fd4c1" if self._theme_is_dark() else "#0b6e5b"
        self.text_label.setText(
            f"<span style='color:{main}'>{self._wake_word}</span>"
            f"<span style='color:{muted}'>（跟随设置）</span>")

    def _theme_is_dark(self) -> bool:
        try:
            from utils.settings import THEME_MODE_DARK, Settings
            return Settings.get_theme_mode() == THEME_MODE_DARK
        except Exception:
            return False

    def set_playing(self, playing: bool):
        pass   # 唤醒行不单独高亮（它是执行时才会被播报的一句）

    def apply_theme(self, theme_mode):
        if theme_mode == ThemeMode.DARK:
            color, del_color, icon_off = "#bbbbbb", "#ff6b6b", "#565a61"
            text_color = "#7fd4c1"
        else:
            color, del_color, icon_off = "#555555", "#e74c3c", "#c2c6cd"
            text_color = "#0b6e5b"
        self.text_label.setStyleSheet("font-size:12px;")
        self._render_text()
        self.copy_btn.setIcon(qta.icon(
            'fa6s.copy', color=color, color_disabled=icon_off))
        self.del_btn.setIcon(qta.icon(
            'fa6s.trash-can', color=del_color, color_disabled=icon_off))


class _AssertRow(QFrame):
    """一条界面断言行：只显示摘要，双击或点铅笔进对话框改。

    与「预期检测」（验证车机有没有听懂）刻意做出视觉区分：标签、摘要、
    图标都走橙色系，一眼能看出这两类检查不是一回事。
    """

    copy_requested = pyqtSignal(int)
    remove_requested = pyqtSignal(int)
    edit_requested = pyqtSignal(int)

    def __init__(self, index, step, parent=None):
        super().__init__(parent)
        self.index = index
        self.setObjectName("PhraseRow")
        self.setProperty("assert", "true")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 5, 8, 5)
        layout.setSpacing(8)

        self.no_label = QLabel(str(index + 1))
        self.no_label.setObjectName("PhraseNo")
        self.no_label.setFixedWidth(26)
        self.no_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(self.no_label)

        tag = QLabel("断言")
        # 复用「唤醒 / 预期」那个绿框绿字的徽标样式：三类行用同一套标签外观，
        # 差别靠后面的正文颜色（唤醒绿、断言橙）来区分
        tag.setObjectName("VerifyTag")
        layout.addWidget(tag)

        self.text_label = QLabel(assert_label(step.params or {}))
        self.text_label.setObjectName("AssertText")
        layout.addWidget(self.text_label, 1)

        self.edit_btn = QToolButton()
        self.edit_btn.setObjectName("PhraseCopyBtn")   # 复用行内图标按钮样式
        self.edit_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.edit_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.edit_btn.setFixedSize(26, 26)
        self.edit_btn.setAutoRaise(True)
        self.edit_btn.clicked.connect(lambda: self.edit_requested.emit(self.index))
        layout.addWidget(self.edit_btn)

        self.copy_btn = QToolButton()
        self.copy_btn.setObjectName("PhraseCopyBtn")
        self.copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.copy_btn.setFixedSize(26, 26)
        self.copy_btn.setAutoRaise(True)
        self.copy_btn.clicked.connect(lambda: self.copy_requested.emit(self.index))
        layout.addWidget(self.copy_btn)

        self.del_btn = QToolButton()
        self.del_btn.setObjectName("PhraseDelBtn")
        self.del_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.del_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.del_btn.setFixedSize(26, 26)
        self.del_btn.setAutoRaise(True)
        self.del_btn.clicked.connect(lambda: self.remove_requested.emit(self.index))
        layout.addWidget(self.del_btn)

        self.delay_spin = None
        self.estimate_btn = None
        self.play_btn = None
        self.text_edit = None

    def mouseDoubleClickEvent(self, event):
        self.edit_requested.emit(self.index)
        super().mouseDoubleClickEvent(event)

    def set_playing(self, playing: bool):
        pass   # 断言不发声

    def apply_theme(self, theme_mode):
        if theme_mode == ThemeMode.DARK:
            color, del_color, icon_off = "#bbbbbb", "#ff6b6b", "#565a61"
            text_color = "#e0a86a"
        else:
            color, del_color, icon_off = "#555555", "#e74c3c", "#c2c6cd"
            text_color = "#b26b00"
        # 与唤醒行同一套：纯文字 + 主题色，不加背景块
        self.text_label.setStyleSheet(f"color:{text_color};font-size:12px;")
        self.edit_btn.setIcon(qta.icon('fa6s.pen-to-square', color=color,
                                       color_disabled=icon_off))
        self.copy_btn.setIcon(qta.icon('fa6s.copy', color=color,
                                       color_disabled=icon_off))
        self.del_btn.setIcon(qta.icon('fa6s.trash-can', color=del_color,
                                      color_disabled=icon_off))


class VoiceView(QWidget):
    """语音播报页（左：语音用例 / 中：文案编辑 / 右：执行）。"""

    # 分组标题与自动化编辑页对齐（16px 粗体 + 同样的左右上下留白）
    GROUP_TITLE_PADDING_LEFT = 7
    GROUP_TITLE_PADDING_TOP = 3

    # 树节点上存的两个自定义角色：节点 id / 节点类型（group / case / ungrouped）
    ROLE_ID = int(Qt.ItemDataRole.UserRole)
    ROLE_KIND = int(Qt.ItemDataRole.UserRole) + 1

    # 语音套件增删后发出：性能检测页的「模式」下拉要跟着刷新
    # （与「自动化执行」页的 suites_changed 同思路，但两边数据互不相干）
    suites_changed = pyqtSignal()

    @classmethod
    def _group_title_qss(cls, color: str) -> str:
        return (
            f"font-weight: bold; font-size: 16px; background: transparent; "
            f"color: {color}; "
            f"padding-left: {cls.GROUP_TITLE_PADDING_LEFT}px; "
            f"padding-top: {cls.GROUP_TITLE_PADDING_TOP}px;"
        )

    def __init__(self, model=None, service=None, device_service=None, parent=None):
        super().__init__(parent)
        self.setObjectName("VoiceView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)

        self.model = model or VoiceModel()
        if service is None:
            from services.voice_service import get_voice_service
            service = get_voice_service()
        self.service = service
        # 可选：设备服务，用于播报后抓车机 logcat 回执验证；None 时不做验证
        self._device_service = device_service

        self._worker = None
        self._rows = []
        # 当前套用的语音套件名（空 = 未套用任何套件），只用于菜单里的勾选标记
        self._suite_name = ""
        self._current_case_id = None
        # 记录当前主题，_reload_steps 里新建的 _PhraseRow 需要用它上图标颜色
        self._current_theme = ThemeMode.LIGHT

        self._build_ui()
        self._load_settings_into_ui()
        self._reload_tree()
        self._reload_steps()
        self._sync_play_buttons()

    # ------------------------------------------------------------------
    # 构建
    # ------------------------------------------------------------------
    def _has_wallpaper(self) -> bool:
        """与 MainWindow._has_wallpaper 同源：以壁纸实际加载状态为准"""
        return bool(getattr(self.window(), "_wallpaper_loaded", False))

    def _build_ui(self):
        layout = QVBoxLayout(self)
        # 与「自动化编辑」页一致：三栏直接铺满，外边不留间距
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(self._build_left_pane())
        splitter.addWidget(self._build_middle_pane())
        splitter.addWidget(self._build_right_pane())
        splitter.setStretchFactor(0, 2)
        splitter.setStretchFactor(1, 4)
        splitter.setStretchFactor(2, 3)
        splitter.setSizes([300, 620, 460])
        layout.addWidget(splitter, 1)

    def _build_left_pane(self):
        group = QGroupBox()
        group.setObjectName("VoiceLeftGroup")
        self.left_group = group
        v = QVBoxLayout(group)
        # 标题到卡片边框的间距对齐「项目管理 ▾」（实测编辑页是 左13 / 上9）
        # 与编辑页的分组结构保持一致（它也是 0）；间距交给 QGroupBox 的 QSS padding
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)  # ← 与编辑页 title_layout 对齐
        self.voice_menu_btn = QToolButton()
        self.voice_menu_btn.setObjectName("VoiceMenuBtn")
        self.voice_menu_btn.setText("语音管理 ▾")
        self.voice_menu_btn.setPopupMode(
            QToolButton.ToolButtonPopupMode.InstantPopup)
        self.voice_menu_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.voice_menu = QMenu(self.voice_menu_btn)
        self.voice_menu.setObjectName("VoiceMenu")  # 供主题 QSS 精确定位
        self.voice_menu.addAction(
            qta.icon('fa6s.file-import', color='#555555'), "导入语音用例",
            self._on_import_all)
        self.voice_menu.addAction(
            qta.icon('fa6s.file-export', color='#555555'), "导出语音用例",
            self._on_export_all)
        self.voice_menu_btn.setMenu(self.voice_menu)
        title_row.addWidget(self.voice_menu_btn)
        # 说明：本页是"电脑扬声器放音、车机麦克风拾取"的纯播报，跟 App 操作无关，
        # 所以不强求连设备。位置和取值照抄编辑页「项目管理 ▾」旁边那句
        # 「点击节点可查看用例」（views/main_window.py 的同名 hint_label）：
        # color #999 / 12px / 透明底，两页放一起看才是同一套。
        no_device_hint = QLabel("无设备连接也可执行")
        no_device_hint.setStyleSheet(
            "color: #999; font-size: 12px; background: transparent;")
        title_row.addWidget(no_device_hint)
        title_row.addStretch()
        v.addLayout(title_row)

        self.tree = QTreeWidget()
        self.tree.setObjectName("VoiceTree")
        # 左栏空态：没有任何分组时给一句提示（否则只剩一块空背景）
        from utils.empty_state import EmptyOverlay
        self._left_empty = EmptyOverlay(
            self.tree, "还没有语音分组\n在空白处右键 → 新建分组")
        self.tree.setHeaderHidden(True)
        self.tree.setIndentation(14)
        # 支持 Ctrl / Shift 多选：批量删除分组或用例
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        v.addWidget(self.tree, 1)
        # 展开状态持久化：默认全折叠，记住用户上次展开的分组（存 data/config.json）
        self._tree_state = tree_state.bind_tree(self.tree, "voice_tree")
        return group

    def _build_middle_pane(self):
        group = QGroupBox()
        group.setObjectName("VoiceMiddleGroup")
        self.middle_group = group
        v = QVBoxLayout(group)
        # 与编辑页的分组结构保持一致（它也是 0）；间距交给 QGroupBox 的 QSS padding
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)  # ← 与编辑页 title_layout 对齐
        self.middle_title = QLabel("用例步骤")
        title_row.addWidget(self.middle_title)
        self.case_label = QLabel("未选用例")
        self.middle_hint = self.case_label
        title_row.addWidget(self.case_label)
        title_row.addStretch()
        # 唤醒词：一键把配置好的唤醒词追加成一条文案。
        # 和「添加步骤」一样，没选用例时置灰（启用态才是实心蓝）
        self.wake_btn = QPushButton("唤醒词")
        self.wake_btn.setObjectName("VoiceWakeBtn")
        self.wake_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.wake_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.wake_btn.setToolTip("在当前用例末尾追加一条唤醒词文案（文案在「设置 → 语音播报」里改）")
        self.wake_btn.clicked.connect(self._on_add_wake_word)
        title_row.addWidget(self.wake_btn)
        self.add_btn = QPushButton("添加步骤")
        self.add_btn.setObjectName("VoiceAddBtn")
        self.add_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_btn.clicked.connect(self._on_add_phrase)
        title_row.addWidget(self.add_btn)
        # 添加检测：往用例末尾追加一条「预期结果」步骤（回执验证关键词），
        # 它会作为独立的一行出现在步骤列表里，可复制/删除
        self.add_verify_btn = QPushButton("预期检测")
        self.add_verify_btn.setObjectName("VoiceAddBtn")
        self.add_verify_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_verify_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_verify_btn.clicked.connect(self._on_add_verify)
        title_row.addWidget(self.add_verify_btn)
        # 界面断言：与「预期检测」并列，但验证的是两件不同的事 ——
        # 前者抓 logcat 看车机听没听懂，后者查 UI 看界面变没变
        self.add_assert_btn = QPushButton("界面断言")
        self.add_assert_btn.setObjectName("VoiceAddBtn")
        self.add_assert_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.add_assert_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.add_assert_btn.clicked.connect(self._on_add_assert)
        title_row.addWidget(self.add_assert_btn)
        # 批量重算：把**全部用例**的「播后等待」按文案+语速重算一遍
        # （表格导入后一次性补齐用；实现上必须全部算完只落盘一次，见 _on_recalc_delays）
        self.recalc_btn = QPushButton("批量重算")
        self.recalc_btn.setObjectName("VoiceAddBtn")   # 复用「添加步骤」的样式
        self.recalc_btn.setToolTip("按语速重算全部用例的「播后等待」")
        self.recalc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.recalc_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.recalc_btn.clicked.connect(self._on_recalc_delays)
        title_row.addWidget(self.recalc_btn)
        v.addLayout(title_row)

        self.scroll = QScrollArea()
        self.scroll.setObjectName("VoiceScroll")
        self.scroll.setWidgetResizable(True)
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.viewport().setAutoFillBackground(False)
        # 视口自己会铺一层底色，必须显式透明，否则卡片里会有一块灰
        self.scroll.viewport().setStyleSheet("background: transparent;")

        self._container = QWidget()
        self._container.setObjectName("VoiceList")
        self._container.setAutoFillBackground(False)
        self._list_layout = QVBoxLayout(self._container)
        self._list_layout.setContentsMargins(0, 6, 0, 0)
        self._list_layout.setSpacing(0)
        self.scroll.setWidget(self._container)
        v.addWidget(self.scroll, 1)
        return group

    def _build_right_pane(self):
        group = QGroupBox()
        group.setObjectName("VoiceRightGroup")
        self.right_group = group
        v = QVBoxLayout(group)
        # 与编辑页的分组结构保持一致（它也是 0）；间距交给 QGroupBox 的 QSS padding
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(6)

        # 单行工具栏：全选 / 执行选中 / 更多
        # 语速与循环 2026-11-01 移到「设置 → 语音播报」；套件三件事（选择 / 保存 /
        # 删除）收进「更多」面板 —— 右栏可用宽只有 366px，五个控件一行约需 430，
        # 摊开会被压窄或折行（2026-11-01 用户定的方案）。
        title_row = QHBoxLayout()
        title_row.setContentsMargins(0, 0, 0, 0)
        title_row.setSpacing(6)

        # 「全选 / 取消全选」二合一：文案跟着树里实际勾选情况走，
        # 全勾着时显示「取消全选」，其余情况（含部分勾选）显示「全选」
        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.setObjectName("VoiceToolBtn")
        self.select_all_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.select_all_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.select_all_btn.setFixedHeight(26)
        self.select_all_btn.clicked.connect(self._on_select_all_clicked)
        title_row.addWidget(self.select_all_btn)

        # 「执行选中 / 停止」二合一：同一个按钮两种状态（蓝「执行选中」/ 红「停止」）。
        # 原来的两个按钮并排，空闲时「停止」恒灰，白占一格还让这一行显得挤
        # （2026-10-30 用户要求合并）。状态由 _set_play_stop_state 切换。
        self.play_stop_btn = QPushButton("执行选中")
        self.play_stop_btn.setObjectName("VoicePlayAllBtn")
        self.play_stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.play_stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.play_stop_btn.setFixedHeight(26)
        # 不加悬浮提示：「执行选中」「停止」文案本身够直白，多一层提示只是噪音
        self.play_stop_btn.clicked.connect(self._on_play_stop_clicked)
        title_row.addWidget(self.play_stop_btn)

        # 更多：选择套件 / 保存套件 / 删除套件（面板里全是文字项，不再加悬浮提示）
        self.more_btn = QPushButton("更多")
        self.more_btn.setObjectName("VoiceToolBtn")
        self.more_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.more_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.more_btn.setFixedHeight(26)
        self.more_btn.clicked.connect(self._show_more_menu)
        title_row.addWidget(self.more_btn)

        title_row.addStretch()

        v.addLayout(title_row)

        # 勾选树（分组 → 用例，用例节点带复选框）。
        # itemChanged 信号签名是 (item, column)，比 QListWidget 多一列参数。
        # 用 _ClickAnywhereCheckTree：整行点哪儿都能勾，不用对准小方框
        self.check_tree = _ClickAnywhereCheckTree()
        self.check_tree.setObjectName("VoiceCheckTree")
        # 右栏空态：没有可执行的用例时给一句提示
        from utils.empty_state import EmptyOverlay
        self._right_empty = EmptyOverlay(
            self.check_tree, "还没有可执行的语音用例\n先在左侧创建分组和用例")
        self.check_tree.setHeaderHidden(True)
        self.check_tree.setIndentation(14)
        self.check_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.NoSelection)
        self.check_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
        self.check_tree.itemChanged.connect(self._on_check_tree_item_changed)
        # 同上：viewport 透明，半透明底 + 圆角才生效
        self.check_tree.viewport().setAutoFillBackground(False)
        # 给树节点的复选框叠一圈明显边框：Fusion 默认画的框太淡，
        # 在深色底上几乎只剩一个勾号，用户感知不到"这里可以勾选"
        self._check_delegate = _BorderedTreeItemDelegate(
            border_color="#5a5a5a",  # 浅色主题默认值
            selected_border_color="#ffffff",
            parent=self.check_tree,
        )
        self.check_tree.setItemDelegate(self._check_delegate)
        # 展开状态持久化：默认全折叠，记住用户上次展开的分组（存 data/config.json）
        self._check_tree_state = tree_state.bind_tree(
            self.check_tree, "voice_check_tree")
        v.addWidget(self.check_tree, 1)

        # 状态标签保留对象（_on_playback_done 等仍会 setText），
        # 但不再加入布局：本页顶部按钮的启用/禁用状态已经能反映运行态，
        # 单独再摆一行"播报完成"属于冗余
        self.status_label = QLabel("")
        self.status_label.setObjectName("VoiceStatus")
        self.status_label.hide()
        return group

    # ------------------------------------------------------------------
    # 左：语音用例树（分组 → 语音用例，与项目树同一套层级观感）
    # ------------------------------------------------------------------
    def _reload_tree(self):
        # 重建前先把当前展开态收下来（clear() 会把展开态全部丢掉）
        self._tree_state.snapshot()
        self.tree.blockSignals(True)
        with self._tree_state.pause():
            self.tree.clear()

        for group in self.model.groups:
            node = QTreeWidgetItem([group.name or "(未命名分组)"])
            node.setData(0, self.ROLE_ID, group.id)
            node.setData(0, self.ROLE_KIND, "group")
            node.setIcon(0, qta.icon("fa6s.folder", color="#f0b429"))
            # 分组本身只用于展开/右键，不可选中（选中态留给用例）
            node.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
            for case in self.model.cases_of_group(group.id):
                node.addChild(self._make_case_item(case))
            self.tree.addTopLevelItem(node)

        # 按上次记录还原展开态；没有记录（首次运行）就保持全折叠（原来是无条件全展开）
        self._tree_state.restore()

        # 尽量选回原来那个用例；没有就保持"未选中"状态，
        # 让用户手动点选 —— 不默认选第一个，避免用户没注意就误播第一个用例
        if self._current_case_id:
            self._select_case_in_tree(self._current_case_id)
        self.tree.blockSignals(False)
        if getattr(self, "_left_empty", None) is not None:
            self._left_empty.setVisible(not self.model.groups)

    @staticmethod
    def _make_case_item(case):
        item = QTreeWidgetItem([case.name or "(未命名)"])
        item.setData(0, VoiceView.ROLE_ID, case.id)
        item.setData(0, VoiceView.ROLE_KIND, "case")
        item.setIcon(0, qta.icon("fa6s.comment-dots", color="#8a9099"))
        item.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
        return item

    def _all_case_items(self):
        items = []
        for i in range(self.tree.topLevelItemCount()):
            node = self.tree.topLevelItem(i)
            for j in range(node.childCount()):
                items.append(node.child(j))
        return items

    def _first_case_item(self):
        items = self._all_case_items()
        return items[0] if items else None

    def _select_case_in_tree(self, case_id) -> bool:
        for item in self._all_case_items():
            if item.data(0, self.ROLE_ID) == case_id:
                self.tree.setCurrentItem(item)
                return True
        return False

    def _on_tree_selection_changed(self):
        # 执行播报中不允许切换用例：切换会重建中栏编辑行，打乱正在进行的
        # 播报联动。提示并还原选中（勾选树的勾选变化不影响进行中的播报，
        # 那边不加限制）。
        if self._playback_running():
            from utils.toast import show_toast
            show_toast(self, "执行中，请先停止再切换用例", duration=1500)
            self.tree.blockSignals(True)
            try:
                target = self._find_case_item(self._current_case_id)
                if target is not None:
                    self.tree.setCurrentItem(target)
            finally:
                self.tree.blockSignals(False)
            return
        # 多选时 selectedItems() 的顺序不稳定（按树内顺序，不按点击顺序），
        # 中栏要跟「最后点的那个」走，所以取 currentItem
        item = self.tree.currentItem()
        kind = item.data(0, self.ROLE_KIND) if item is not None else None
        self._current_case_id = (
            item.data(0, self.ROLE_ID) if item is not None and kind == "case" else None)
        self._reload_steps()

    def _find_case_item(self, case_id):
        """在左树里按用例 id 找节点（找不到返回 None）。"""
        if not case_id:
            return None

        def walk(item):
            if (item.data(0, self.ROLE_ID) == case_id
                    and item.data(0, self.ROLE_KIND) == "case"):
                return item
            for i in range(item.childCount()):
                got = walk(item.child(i))
                if got is not None:
                    return got
            return None

        for i in range(self.tree.topLevelItemCount()):
            got = walk(self.tree.topLevelItem(i))
            if got is not None:
                return got
        return None

    def _current_case(self):
        if not self._current_case_id:
            return None
        return self.model.get_case(self._current_case_id)

    def _selected_group_id(self):
        """新建用例时归到哪个分组：优先当前用例所在分组，其次第一个分组。

        不再有"未分组"这一归宿：没有分组时返回 ""，由调用方拦住并提示。
        """
        case = self._current_case()
        if case is not None:
            return case.group_id
        if self.model.groups:
            return self.model.groups[0].id
        return ""

    # ------------------------------------------------------------------
    # 树的右键菜单：增 / 删 / 改
    # ------------------------------------------------------------------
    def _on_tree_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        kind = item.data(0, self.ROLE_KIND) if item is not None else None
        node_id = item.data(0, self.ROLE_ID) if item is not None else None

        menu = QMenu()

        # 与全局右键菜单同一套语义配色：常规动作蓝、删除红
        icon_color = MENU_PRIMARY

        # 「新建分组」任何时候都有：空白 / 分组 / 用例上右键都能建顶层分组
        menu.addAction(menu_icon('fa6s.plus', icon_color), "新建分组",
                       self._on_new_group)

        # 「新建语音用例」只在已存在至少一个分组时才出现：
        # 没有分组时用例无处安放，菜单里干脆不给入口，
        # 强制用户先走"建分组"这一步（与编辑页"先建模块再建用例"一致）。
        if self.model.groups:
            if kind == "group":
                target_group = node_id
            elif kind == "case":
                case = self.model.get_case(node_id)
                target_group = case.group_id if case else self._selected_group_id()
            else:
                target_group = self._selected_group_id()
            menu.addAction(
                menu_icon('fa6s.comment-dots', icon_color), "新建语音用例",
                lambda: self._on_new_case(target_group))

        selected = self._selected_nodes()
        multi = len(selected) > 1
        if multi:
            menu.addSeparator()
            menu.addAction(
                menu_icon('fa6s.trash-can', MENU_DANGER), f"删除选中的 {len(selected)} 项",
                self._on_delete_selected)
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return

        if kind in ("case", "group"):
            menu.addSeparator()
            # 复制：用例复制一条，分组连组内用例一起复制
            # （与「项目管理」树的 复制用例 / 复制功能模块 对齐）
            if kind == "case":
                menu.addAction(menu_icon('fa6s.copy', icon_color),
                               "复制语音用例",
                               lambda: self._on_copy_case(node_id))
                # 转成自动化用例：播报→语音播报、回执→语音回执、断言→断言，
                # 于是语音用例能进自动化套件，和点击类用例一起跑、一起出报告
                menu.addAction(menu_icon('fa6s.right-left', icon_color),
                               "转为自动化用例",
                               lambda: self._on_convert_to_automation(node_id))
            else:
                menu.addAction(menu_icon('fa6s.copy', icon_color),
                               "复制分组",
                               lambda: self._on_copy_group(node_id))
            menu.addSeparator()
            menu.addAction(menu_icon('fa6s.pen', icon_color), "重命名",
                           lambda: self._on_rename_node(kind, node_id))
            menu.addAction(menu_icon('fa6s.trash-can', MENU_DANGER), "删除",
                           lambda: self._on_delete_node(kind, node_id))

        menu.exec(self.tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # 中：文案编辑 / 右：执行清单
    # ------------------------------------------------------------------
    def _reload_steps(self):
        case = self._current_case()
        steps = list(case.steps) if case else []

        # ---- 中栏：编辑行 ----
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._rows = []

        if case is None:
            if not self.model.groups:
                hint = "还没有分组，请在左侧空白处右键 → 新建分组"
            elif not self.model.cases:
                hint = "还没有语音用例，右键分组 → 新建语音用例"
            else:
                hint = "先在左侧选一个语音用例"
            self._add_empty_hint(hint)
        elif not steps:
            self._add_empty_hint(
                "这个用例还没有步骤，点右上角「添加步骤」「添加检测」")
        else:
            for i, step in enumerate(steps):
                if step.kind == KIND_VERIFY:
                    row = _VerifyRow(i, step, self._container)
                    row.copy_requested.connect(self._on_copy_step)
                    row.remove_requested.connect(self._on_remove_step)
                    row.keywords_changed.connect(self._on_keywords_changed)
                elif step.kind == KIND_WAKE:
                    row = _WakeRow(i, step, self._wake_word(), self._container)
                    row.copy_requested.connect(self._on_copy_step)
                    row.remove_requested.connect(self._on_remove_step)
                    row.delay_changed.connect(self._on_delay_changed)
                elif step.kind == KIND_ASSERT:
                    row = _AssertRow(i, step, self._container)
                    row.copy_requested.connect(self._on_copy_step)
                    row.remove_requested.connect(self._on_remove_step)
                    row.edit_requested.connect(self._on_edit_assert)
                else:
                    row = _PhraseRow(i, step, self._container)
                    row.play_requested.connect(self._on_play_one)
                    row.copy_requested.connect(self._on_copy_step)
                    row.remove_requested.connect(self._on_remove_step)
                    row.estimate_requested.connect(self._on_estimate_delay)
                    row.text_changed.connect(self._on_text_changed)
                    row.delay_changed.connect(self._on_delay_changed)
                # 新建的行不会自动拿到当前主题，这里手动上一次
                row.apply_theme(self._current_theme)
                self._list_layout.addWidget(row)
                self._rows.append(row)
            self._list_layout.addStretch()

        # ---- 右栏：勾选树（分组 → 语音用例，用例可勾选）----
        checked_before = self._collect_checked_case_ids()
        # 默认全部不勾选：只恢复"之前勾过的"。首次进入右栏时一个都不勾，
        # 免得用户还没看清有哪些用例，就已经是一副"全选好了"的样子。

        self.check_tree.blockSignals(True)
        # 重建前先把当前展开态收下来（clear() 会把展开态全部丢掉）
        self._check_tree_state.snapshot()
        with self._check_tree_state.pause():
            self.check_tree.clear()
        for group in self.model.groups:
            group_item = QTreeWidgetItem([group.name or "(未命名分组)"])
            group_item.setData(0, Qt.ItemDataRole.UserRole, group.id)
            group_item.setData(0, Qt.ItemDataRole.UserRole + 1, "group")
            # 分组也带复选框：勾选 = 全选 / 全不选该组下的所有用例，
            # 部分勾选时显示为 PartiallyChecked（方块带减号）
            group_item.setFlags(
                group_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            group_item.setIcon(0, qta.icon("fa6s.folder", color="#f0b429"))

            cases = self.model.cases_of_group(group.id)
            for voice_case in cases:
                case_item = QTreeWidgetItem([voice_case.name or "(未命名)"])
                case_item.setData(0, Qt.ItemDataRole.UserRole, voice_case.id)
                case_item.setData(0, Qt.ItemDataRole.UserRole + 1, "case")
                case_item.setFlags(
                    case_item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                # 不再按"当前选中用例"打蓝点，右侧只体现"要不要播"，
                # 与左侧的选中态解耦（左侧点击不再联动右侧视觉）
                case_item.setIcon(
                    0, qta.icon("fa6s.comment-dots", color="#8a9099"))
                checked = voice_case.id in checked_before
                case_item.setCheckState(
                    0,
                    Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked)
                group_item.addChild(case_item)

            # 子节点都建好后，再按它们的勾选情况算分组的初始状态
            total = group_item.childCount()
            if total == 0:
                group_state = Qt.CheckState.Unchecked
            else:
                checked_count = sum(
                    1 for j in range(total)
                    if group_item.child(j).checkState(0) == Qt.CheckState.Checked)
                if checked_count == total:
                    group_state = Qt.CheckState.Checked
                elif checked_count == 0:
                    group_state = Qt.CheckState.Unchecked
                else:
                    group_state = Qt.CheckState.PartiallyChecked
            group_item.setCheckState(0, group_state)

            self.check_tree.addTopLevelItem(group_item)
        # 按上次记录还原展开态；没有记录（首次运行）就保持全折叠（原来是无条件全展开）
        self._check_tree_state.restore()
        self.check_tree.blockSignals(False)
        if getattr(self, "_right_empty", None) is not None:
            self._right_empty.setVisible(
                self.check_tree.topLevelItemCount() == 0)

        # 中栏标题旁不再显示"用例名 · N 条"（数量信息由右栏树自行体现）
        self.case_label.setText("")
        self._sync_play_buttons()

    def _add_empty_hint(self, text):
        label = QLabel(text)
        label.setObjectName("VoiceEmpty")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._list_layout.addStretch()
        self._list_layout.addWidget(label)
        self._list_layout.addStretch()

    # ------------------------------------------------------------------
    # 左栏菜单
    # ------------------------------------------------------------------
    def _current_node(self):
        """树上当前选中的节点 -> (kind, id)；没选中返回 (None, None)"""
        items = self.tree.selectedItems()
        if not items:
            return None, None
        return items[0].data(0, self.ROLE_KIND), items[0].data(0, self.ROLE_ID)

    def _on_new_group(self):
        name, ok = InputDialog.get_text(
            self,
            title="新建分组",
            label="请输入分组名称:",
            placeholder="例如：常用指令",
        )
        if not ok:
            return
        group = self.model.add_group((name or "").strip())
        self._reload_tree()
        self._reload_steps()
        self.status_label.setText(f"已新建分组「{group.name}」")

    def _on_new_case(self, group_id=None):
        # 没有分组时先提示建分组（右键菜单里已不给这个入口，这里兜底）
        if not self.model.groups:
            self.status_label.setText("请先创建分组，再在分组里创建语音用例")
            return
        name, ok = InputDialog.get_text(
            self,
            title="新建语音用例",
            label="请输入用例名称:",
            placeholder="例如：唤醒后打开地图",
        )
        if not ok:
            return
        if not group_id:
            group_id = self._selected_group_id()
        if not group_id:
            self.status_label.setText("请先在左侧选中一个分组")
            return
        case = self.model.add_case((name or "").strip(), group_id)
        self._current_case_id = case.id
        self._reload_tree()
        self._reload_steps()
        self.status_label.setText(f"已新建「{case.name}」")

    def _on_copy_case(self, case_id):
        new_case = self.model.copy_case(case_id)
        if new_case is None:
            return
        # 选中副本：与新建用例一样，落点就在用户眼前
        self._current_case_id = new_case.id
        self._reload_tree()
        self._reload_steps()
        self.status_label.setText(f"已复制为「{new_case.name}」")

    def _on_copy_group(self, group_id):
        new_group = self.model.copy_group(group_id)
        if new_group is None:
            return
        self._reload_tree()
        # 右栏勾选树列的是所有用例，复制出来的用例也要进去
        self._reload_steps()
        self.status_label.setText(f"已复制为「{new_group.name}」")

    def _on_rename_node(self, kind, node_id):
        if kind == "case":
            case = self.model.get_case(node_id)
            if case is None:
                return
            name, ok = InputDialog.get_text(
                self,
                title="重命名语音用例",
                label="请输入新名称:",
                default_text=case.name,
            )
            if not ok or not (name or "").strip():
                return
            self.model.rename_case(case.id, name)
        elif kind == "group":
            group = self.model.get_group(node_id)
            if group is None:
                return
            name, ok = InputDialog.get_text(
                self,
                title="重命名分组",
                label="请输入新名称:",
                default_text=group.name,
            )
            if not ok or not (name or "").strip():
                return
            self.model.rename_group(group.id, name)
        else:
            self.status_label.setText("请先在左侧选中一个分组或语音用例")
            return
        self._reload_tree()
        self._reload_steps()

    def _selected_nodes(self):
        """当前选中的 (kind, id) 列表。"""
        out = []
        for it in self.tree.selectedItems():
            k = it.data(0, self.ROLE_KIND)
            i = it.data(0, self.ROLE_ID)
            if k and i:
                out.append((k, i))
        return out

    def _on_delete_selected(self):
        """批量删除选中的分组与用例（一次确认、一次落盘）。"""
        from utils.dialogs import ConfirmDeleteDialog

        nodes = self._selected_nodes()
        groups = [i for k, i in nodes if k == "group"]
        cases = [i for k, i in nodes if k == "case"]
        # 分组里的用例会跟着删，别在提示里重复计数
        covered = set()
        for gid in groups:
            covered.update(c.id for c in self.model.cases_of_group(gid))
        extra_cases = [c for c in cases if c not in covered]
        if not groups and not extra_cases:
            return

        parts = []
        if groups:
            parts.append(f"{len(groups)} 个分组（含 {len(covered)} 个用例）")
        if extra_cases:
            parts.append(f"{len(extra_cases)} 个用例")
        if not ConfirmDeleteDialog.ask(
                self, title="删除选中项",
                message="确定删除选中项吗？删除后无法恢复。"):
            return

        removed = 0
        if groups:
            removed += self.model.remove_groups(groups, with_cases=True)
        if extra_cases:
            removed += self.model.remove_cases(extra_cases)

        # 当前编辑的用例被删掉时清空选择，避免中栏还挂着已消失的用例
        if self._current_case_id and self.model.get_case(self._current_case_id) is None:
            self._current_case_id = None

        self._reload_tree()
        self._reload_steps()
        if groups:
            self.status_label.setText(
                f"已删除 {len(groups)} 个分组、{len(extra_cases)} 个用例"
                f"（分组内共 {removed} 个用例）")
        else:
            self.status_label.setText(f"已删除 {len(extra_cases)} 个用例")

    def _on_delete_node(self, kind, node_id):
        if kind == "case":
            case = self.model.get_case(node_id)
            if case is None:
                return
            if not ConfirmDeleteDialog.ask(
                    self, title="删除语音用例",
                    message="确定删除该语音用例吗？该用例下的文案会一起删掉。"):
                return
            self.model.remove_case(case.id)
            if self._current_case_id == case.id:
                self._current_case_id = None
            self.status_label.setText(f"已删除「{case.name}」")
        elif kind == "group":
            group = self.model.get_group(node_id)
            if group is None:
                return
            count = len(self.model.cases_of_group(group.id))
            if not ConfirmDeleteDialog.ask(
                    self, title="删除分组",
                    message="确定删除该分组吗？组内语音用例会一起删掉。"):
                return
            current = (self.model.get_case(self._current_case_id)
                       if self._current_case_id else None)
            removed = self.model.remove_group(group.id, with_cases=True)
            if current is not None and current.group_id == group.id:
                self._current_case_id = None
            self.status_label.setText(
                f"已删除分组「{group.name}」（含 {removed} 个用例）")
        else:
            self.status_label.setText("请先在左侧选中一个分组或语音用例")
            return
        self._reload_tree()
        self._reload_steps()

    def _on_export_all(self):
        """导出全部语音用例为表格：**一个分组一张工作表**，表名即分组名。

        每张表三列 —— 用例名称 / 操作步骤 / 预期结果；一个用例占一行，
        步骤与预期都写在同一个单元格里（换行 + 序号，序号即步骤号）。
        """
        total_cases = len(self.model.cases)
        if not total_cases:
            self.status_label.setText("还没有语音用例可导出")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出语音用例表格", "语音用例.xlsx", "Excel 表格 (*.xlsx)")
        if not path:
            return
        if not path.lower().endswith(".xlsx"):
            path += ".xlsx"
        # 空分组不出表：导出的目的是用例，空表只会让文件多出一堆空 sheet
        sheets = []
        for group in self.model.groups:
            cases = self.model.cases_of_group(group.id)
            if cases:
                sheets.append((group.name, voice_table.group_to_sheet_rows(cases)))
        try:
            count = voice_table.write_xlsx(path, sheets)
        except Exception as e:
            ErrorDialog.show_error(self, "导出失败",
                                   f"导出语音用例表格时出错：\n{e}")
            return
        # 表格只有「用例名称 / 操作步骤 / 预期结果」三列，有两样东西进不去：
        # 播后等待（导入后批量重算）和界面断言（它不是话术，写进去会被误当成要念的话）
        with_assert = sum(1 for c in self.model.cases
                          if voice_table.case_has_assert(c))
        note = "播后等待不在表格里，导入后可点「批量重算」补齐"
        if with_assert:
            note += f"；{with_assert} 个用例的界面断言不导出"
        self.status_label.setText(
            f"已导出 {total_cases} 个用例 / {count} 张分组表到 "
            f"{os.path.basename(path)}（{note}）")

    def _on_import_all(self):
        """导入语音用例表格：**工作表 = 分组**，表名即分组名。

        大表格在后台线程读取/解析/落盘（整批只保存一次），并显示进度弹窗；
        组内按用例名称匹配：同名的覆盖其步骤，没有的按新用例建到该分组。
        """
        path, _ = QFileDialog.getOpenFileName(
            self, "导入语音用例表格", "", "Excel 表格 (*.xlsx)")
        if not path:
            return
        worker = getattr(self, "_voice_import_worker", None)
        if worker is not None and worker.isRunning():
            self.status_label.setText("正在导入，请稍候…")
            return

        from views.dialogs.data_package_dialog import PackageProgressDialog
        dlg = PackageProgressDialog("导入语音用例", self)
        dlg.show()
        QApplication.processEvents()   # 先画出来再启动后台导入

        worker = _VoiceImportWorker(self.model, path, self)
        self._voice_import_worker = worker

        def _on_progress(done, total, text):
            dlg.set_progress(text, done, total)

        def _finish():
            try:
                dlg.close()
                dlg.deleteLater()
            except Exception:
                pass
            self._voice_import_worker = None

        def _on_ok(result):
            _finish()
            self._finish_voice_import(result)

        def _on_fail(msg):
            _finish()
            ErrorDialog.show_error(self, "导入失败",
                                   f"读取或导入表格失败：\n{msg}")

        worker.progress.connect(_on_progress)
        worker.finished_ok.connect(_on_ok)
        worker.failed.connect(_on_fail)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _finish_voice_import(self, result):
        """导入线程完成后在界面线程刷新界面并汇报结果/警告。"""
        from collections import Counter

        new_groups = int(result.get("new_groups", 0))
        created = int(result.get("created", 0))
        overwritten = int(result.get("overwritten", 0))
        wake_converted = int(result.get("wake_converted", 0))
        filled = int(result.get("filled", 0))
        total_parsed = int(result.get("total_parsed", 0))
        first_texts = Counter(result.get("first_texts") or {})
        warnings = list(result.get("warnings") or [])
        wake_words = {w for w in get_wake_words() if w}

        self._reload_tree()
        self._reload_steps()
        parts = []
        if new_groups:
            parts.append(f"新建 {new_groups} 个分组")
        if overwritten:
            parts.append(f"覆盖 {overwritten} 个同名用例")
        if created:
            parts.append(f"新建 {created} 个用例")
        if filled:
            parts.append(f"估算 {filled} 条播后等待")
        if wake_converted:
            parts.append(f"{wake_converted} 条首步改为跟随设置的唤醒")
        self.status_label.setText(
            "导入完成：" + ("、".join(parts) if parts else "没有可导入的内容"))
        # 绝大多数用例首步都是同一句话、又不等于当前配置的唤醒词 —— 多半是
        # 旧表的固化唤醒词（设置里的词已经改过），提醒一句，否则用户会以为
        # 「唤醒没跟着设置走」是坏的
        if first_texts and total_parsed:
            text, cnt = first_texts.most_common(1)[0]
            if cnt >= max(3, total_parsed * 6 // 10) and text not in wake_words:
                warnings.append(
                    f"{cnt} 个用例的首步都是「{text}」，看起来是唤醒词，"
                    f"但和设置里的不一致，未自动识别。把它填进"
                    f"「设置 → 语音播报 → 唤醒词」后重新导入即可")

        warnings = _summarize_import_warnings(warnings)
        if warnings:
            shown = warnings[:8]
            if len(warnings) > len(shown):
                shown.append(f"……另有 {len(warnings) - len(shown)} 处")
            WarningDialog.show_warning(
                self, "导入完成，有几处需要留意", "\n".join(shown))

    # ------------------------------------------------------------------
    # 中栏编辑
    # ------------------------------------------------------------------
    def _on_add_phrase(self):
        case = self._current_case()
        if case is None:
            self.status_label.setText("先在左侧选一个语音用例")
            return
        self.model.add_phrase(case.id, "", DEFAULT_DELAY)
        self._reload_steps()
        self.status_label.setText("已新增一条文案")

    def _wake_word(self) -> str:
        """当前配置的唤醒词。

        唤醒词由「设置 → 语音播报」写进 voice_data.json，而设置对话框用的是另一个
        VoiceModel 实例（只往文件里写）。本页这个实例的 settings 是构造时的快照，
        所以这里先 load() 一次再取，否则在设置页改完文案，本页还是旧值。
        """
        self.model.load()
        return ((self.model.settings.get("wake_word") or "").strip()
                or DEFAULT_WAKE_WORD)

    def _on_add_wake_word(self):
        # 先取唤醒词（顺带把 model 重新读盘），再找用例，避免用到 load() 之前的旧对象
        wake_word = self._wake_word()
        case = self._current_case()
        if case is None:
            self.status_label.setText("先在左侧选一个语音用例")
            return
        # 插的是「唤醒步骤」而不是把词写成播报文本：之后在设置里改唤醒词，
        # 这条用例下一次执行就自动用新词（原先固化文本，改了设置不会同步）
        self.model.add_wake(case.id)
        self._reload_steps()
        self.status_label.setText(f"已追加唤醒步骤（跟随设置：{wake_word}）")

    def _on_add_assert(self):
        case = self._current_case()
        if case is None:
            self.status_label.setText("先在左侧选一个语音用例")
            return
        dlg = VoiceAssertDialog(self)
        if dlg.exec() != dlg.DialogCode.Accepted or not dlg.result_params:
            return
        self.model.add_assert(case.id, dlg.result_params)
        self._reload_steps()
        self.status_label.setText(f"已追加界面断言：{assert_label(dlg.result_params)}")

    def _on_edit_assert(self, index):
        case = self._current_case()
        if case is None or not (0 <= index < len(case.steps)):
            return
        step = case.steps[index]
        dlg = VoiceAssertDialog(self, step.params or {})
        if dlg.exec() != dlg.DialogCode.Accepted or not dlg.result_params:
            return
        self.model.update_step(case.id, index, params=dlg.result_params)
        self._reload_steps()

    def set_automation_models(self, project_model, step_model, refresh=None):
        """注入自动化的项目树、步骤模型与刷新回调（供「转为自动化用例」使用）。"""
        self._project_model = project_model
        self._step_model = step_model
        self._automation_refresh = refresh

    def _on_convert_to_automation(self, case_id):
        """把语音用例转成一条自动化用例（原用例保留）。"""
        case = self.model.get_case(case_id)
        if case is None:
            return
        pm = getattr(self, "_project_model", None)
        sm = getattr(self, "_step_model", None)
        if pm is None or sm is None:
            from utils.toast import show_toast
            show_toast(self, "未接入自动化数据，无法转换", 2500)
            return

        if not getattr(pm, "root_nodes", None):
            from utils.toast import show_toast
            show_toast(self, "请先在自动化编辑页创建一个项目", 2500)
            return

        # 目标位置交给用户选：原先固定落到第一个项目，项目一多就得手动挪
        from views.dialogs.convert_target_dialog import ConvertTargetDialog
        dlg = ConvertTargetDialog(self, pm.root_nodes, f"{case.name}（自动化）")
        if dlg.exec() != dlg.DialogCode.Accepted or not dlg.result:
            return
        target = dlg.result

        # 转换前先留一份快照：这一步会写项目树与步骤，出问题时能整库回退
        try:
            from models.history_model import HistoryModel
            HistoryModel().take_snapshot("before_convert", f"语音转自动化：{case.name}")
        except Exception:
            pass

        from models.voice_converter import convert_case_to_steps
        converted, skipped_verify = convert_case_to_steps(case, self._wake_word())

        if not converted:
            from utils.toast import show_toast
            show_toast(self, "这个用例没有可转换的步骤", 2500)
            return

        node = pm.create_case(target["parent_id"], target["name"])
        if node is None:
            from utils.toast import show_toast
            show_toast(self, "创建自动化用例失败", 2500)
            return
        sm.insert_steps_at(node.id, -1, converted)

        # 树与执行页要跟着刷新，否则新用例要重启才看得到
        try:
            if getattr(self, "_automation_refresh", None):
                self._automation_refresh()
        except Exception:
            pass

        # toast 只说结果：用例名和步骤数用户刚在对话框里填过 / 看得见，
        # 再念一遍是噪音；细节（生成到哪、跳过了几条空回执）写进虫师日志备查
        from utils import voice_log
        from utils.toast import show_toast
        show_toast(self, "转换成功", 2000)
        voice_log.emit(
            "success",
            f"已生成自动化用例「{node.name}」（{len(converted)} 个步骤）")
        if skipped_verify:
            voice_log.emit(
                "warning",
                f"转换时跳过 {skipped_verify} 条空回执（源用例里没有关键字）")

    def _on_remove_step(self, index):
        case = self._current_case()
        if case is None:
            return
        self.model.remove_step(case.id, index)
        self._reload_steps()

    def _on_copy_step(self, index):
        case = self._current_case()
        if case is None:
            return
        if self.model.copy_step(case.id, index):
            self._reload_steps()
            self.status_label.setText(f"已复制第 {index + 1} 步，加到末尾")

    def _on_text_changed(self, index, text):
        case = self._current_case()
        if case is None:
            return
        self.model.update_step(case.id, index, text=text)
        # 右栏不再显示"N 条"，无需再刷新计数

    def _on_delay_changed(self, index, delay):
        case = self._current_case()
        if case is None:
            return
        self.model.update_step(case.id, index, delay=delay)

    def _on_keywords_changed(self, index, raw):
        """检测步骤的关键词编辑：按中英文逗号拆开、去空，存成关键词列表。"""
        case = self._current_case()
        if case is None:
            return
        keywords = [k.strip() for k in (raw or "").replace("，", ",").split(",")]
        self.model.update_step(case.id, index, keywords=keywords)

    def _on_estimate_delay(self, index):
        """按文案长度与当前语速，把这一条的「播后等待」填成建议值（总等待）。"""
        case = self._current_case()
        if case is None or not (0 <= index < len(case.steps)):
            return
        step = case.steps[index]
        if step.kind != KIND_PHRASE:
            return   # 检测步骤没有播后等待
        text = (step.text or "").strip()
        if not text:
            self.status_label.setText("先填文案才能估算")
            return
        from services.voice_service import estimate_post_delay
        est = estimate_post_delay(text)
        self.model.update_step(case.id, index, delay=est)
        if 0 <= index < len(self._rows):
            spin = self._rows[index].delay_spin
            spin.blockSignals(True)   # 避免 setValue 再触发一次 _on_delay_changed 重复落盘
            spin.setValue(est)
            spin.blockSignals(False)
        self.status_label.setText(f"已估算播后等待：{est} 秒（播完之后的缓冲）")

    def _on_recalc_delays(self):
        """批量重算：把**全部用例**的播报步骤「播后等待」按文案长度重算一遍。

        与单条估算同公式（estimate_post_delay：基准 + 每字递增，**与语速无关**）；
        文案为空的步骤跳过不动，避免把没填文案的行改成无意义的默认值。
        检测步骤没有等待时长，不参与。

        什么时候用：表格导入现在会自动估算（见 _on_import_all），这里主要用于
        **批量改过文案之后**手动重算一次；改动只落在导入涉及的用例上时不会自动生效。
        """
        if not self.model.cases:
            self.status_label.setText("还没有语音用例")
            return
        changed, skipped = self._fill_post_delays(self.model.cases)
        if changed:
            self._reload_steps()      # 让中栏显示新的等待时间
        if changed == 0:
            self.status_label.setText("没有可重算的步骤（文案都为空）")
        elif skipped:
            self.status_label.setText(
                f"已重算全部用例的 {changed} 条播后等待（{skipped} 条空文案未动）")
        else:
            self.status_label.setText(f"已重算全部用例的 {changed} 条播后等待")

    def _fill_post_delays(self, cases) -> tuple:
        """按文案长度重算指定用例的「播后等待」，返回 (改动条数, 空文案跳过条数)。

        表格导入与「批量重算」共用这一套：导入只传本次涉及的用例（不碰用户
        手调过的其它用例），手动重算传全部。

        性能要点：必须**全部算完只落盘一次**。若沿用 model.update_step()，
        它每改一步就 save() 一次（整份 JSON 重写）；2000 多条播报要跑几十秒。
        这里直接改 step.delay、最后 save() 一次。
        """
        from services.voice_service import estimate_post_delay
        changed = skipped = 0
        for case in cases or []:
            for step in case.steps:
                if step.kind != KIND_PHRASE:
                    continue                      # 检测步骤没有等待时长
                text = (step.text or "").strip()
                if not text:
                    skipped += 1                  # 空文案不动
                    continue
                step.delay = estimate_post_delay(text)
                changed += 1
        if changed:
            self.model.save()
        return changed, skipped

    def _on_add_verify(self):
        """追加一条检测步骤（预期结果）到当前用例末尾。"""
        case = self._current_case()
        if case is None:
            self.status_label.setText("先在左侧选一个语音用例")
            return
        self.model.add_verify(case.id, [])
        self._reload_steps()
        self.status_label.setText("已新增一条检测步骤，填入预期结果关键词即可")

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------
    def _load_settings_into_ui(self, settings=None):
        """把整份配置（音色 / 输出设备 / 语速）套到引擎上。

        语速与循环 2026-11-01 移到「设置 → 语音播报」，本页不再有对应控件，
        所以这里只负责把配置套给引擎；播放时的轮数用 get_loop() 现读磁盘。

        settings 传 None 时用本页持有的 model 快照（启动那一刻就是磁盘上的值），
        不额外构造 VoiceModel —— 那会把上千条用例再读一遍。
        """
        self._apply(lambda: self.service.apply_cfg(settings or self.model.settings))

    def reload_voice_settings(self):
        """设置页保存后回调：重新读磁盘配置并套到引擎（语速改动立即生效）。"""
        try:
            self._load_settings_into_ui(VoiceModel().settings)
        except Exception as e:                      # noqa: BLE001 - 不能让设置保存失败
            print(f"[voice_view] 重新套用语音配置失败: {e}")

    def _apply(self, action):
        if not self.service.is_available():
            return
        try:
            action()
            self.status_label.setText("")
        except VoiceError as e:
            self.status_label.setText(str(e))

    # ------------------------------------------------------------------
    # 右栏执行
    # ------------------------------------------------------------------
    def _on_check_tree_item_changed(self, item, column):
        """勾选状态变化：
          - 分组变化 → 级联到所有子用例
          - 用例变化 → 反向更新父分组的勾选状态（全/部分/全不）
        注意：级联期间必须 blockSignals，否则会产生"改父→改子→再改父"的回环。
        """
        kind = item.data(0, Qt.ItemDataRole.UserRole + 1)

        if kind == "group":
            state = item.checkState(0)
            # 用户点分组时只会得到 Checked 或 Unchecked（点不出 Partially），
            # 直接按这个状态级联到子节点
            self.check_tree.blockSignals(True)
            for j in range(item.childCount()):
                item.child(j).setCheckState(0, state)
            self.check_tree.blockSignals(False)

        elif kind == "case":
            parent = item.parent()
            if parent is not None:
                self.check_tree.blockSignals(True)
                self._update_group_check_state(parent)
                self.check_tree.blockSignals(False)

        self._sync_play_buttons()

    def _update_group_check_state(self, group_item):
        """按子用例的勾选情况刷新分组的勾选状态：
          全选 → Checked；全不选 → Unchecked；部分 → PartiallyChecked
        只读子节点、只写父节点，不会递归触发其它变化。
        """
        total = group_item.childCount()
        if total == 0:
            group_item.setCheckState(0, Qt.CheckState.Unchecked)
            return
        checked = sum(
            1 for j in range(total)
            if group_item.child(j).checkState(0) == Qt.CheckState.Checked)
        if checked == total:
            state = Qt.CheckState.Checked
        elif checked == 0:
            state = Qt.CheckState.Unchecked
        else:
            state = Qt.CheckState.PartiallyChecked
        group_item.setCheckState(0, state)

    def _collect_checked_case_ids(self):
        """把右栏树里所有勾选的用例 id 收集成集合"""
        ids = set()
        for i in range(self.check_tree.topLevelItemCount()):
            group_item = self.check_tree.topLevelItem(i)
            for j in range(group_item.childCount()):
                case_item = group_item.child(j)
                if case_item.checkState(0) == Qt.CheckState.Checked:
                    ids.add(case_item.data(0, Qt.ItemDataRole.UserRole))
        return ids

    def _set_all_checked(self, checked):
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        self.check_tree.blockSignals(True)
        for i in range(self.check_tree.topLevelItemCount()):
            group_item = self.check_tree.topLevelItem(i)
            for j in range(group_item.childCount()):
                group_item.child(j).setCheckState(0, state)
            # 子节点已经全改成同一个状态，分组按新状态直接设即可，
            # 不需要再走 _update_group_check_state 逐个子节点去数
            group_item.setCheckState(0, state)
        self.check_tree.blockSignals(False)
        self._sync_play_buttons()

    def _checked_items(self):
        """勾选的语音用例 -> 播报组列表。

        每组 = (case_id, 播报步骤下标, 文案, 播后等待, [紧随的检测步骤...], 用例名)，
        检测步骤元素为 (步骤下标, [成功关键词])。检测步骤不单独成组 ——
        它总是跟着前面那句播报，作为那句的预期结果被执行时判定。
        用例名只用于日志里标注「这条播报属于哪个用例」。

        展开逻辑已挪到 VoiceModel.build_play_items（性能检测的「语音场景」共用），
        这里只负责按树的顺序把勾选的 id 排好传进去。
        """
        return self.model.build_play_items(self._ordered_checked_ids(),
                                           self._current_serial())

    def _current_serial(self) -> str:
        """当前设备序列号；没连设备返回空串（${serial} 渲染成空，不阻止播放）。"""
        ds = getattr(self, "_device_service", None)
        if ds is None:
            return ""
        try:
            return str(getattr(ds, "serial", None) or "")
        except Exception:
            return ""

    def _ordered_checked_ids(self):
        """勾选的用例 id，顺序与右栏树一致（分组顺序 → 组内用例顺序）。"""
        ids = []
        for i in range(self.check_tree.topLevelItemCount()):
            group_item = self.check_tree.topLevelItem(i)
            for j in range(group_item.childCount()):
                case_item = group_item.child(j)
                if case_item.checkState(0) == Qt.CheckState.Checked:
                    ids.append(case_item.data(0, Qt.ItemDataRole.UserRole))
        return ids

    def _sync_action_button_widths(self):
        """统一本页几组动作按钮的宽度。

        两条规则：
        1. 会切文案的按钮（「执行选中 ↔ 停止」「全选 ↔ 取消全选」）按**较长的那个
           状态**定最小宽 —— 只用 sizeHint 会在切换瞬间变窄，整行跟着抖一下。
        2. 「唤醒词 / 添加步骤 / 添加检测 / 批量重算」全部收敛到「执行选中」那一档。
           原来是按组内最宽值定宽（「+ 添加步骤」带加号最宽），四个按钮被撑得
           比右边的执行按钮宽一截；去掉加号后文字都是 4 字，与执行选中同宽最齐
           （2026-10-30 用户要求）。
        3. 右栏工具栏三个按钮（全选 / 执行选中 / 更多）也统一到这一档：
           「更多」只有 2 字，不补最小宽就会比旁边两个窄一截（2026-11-01 用户反馈）。
        必须在 QSS 下发之后调用，sizeHint 才是按按钮那套 12px 字号算出来的。
        """
        play = getattr(self, "play_stop_btn", None)
        if play is None:
            return

        def _widest(btn, texts):
            """临时换文案量 sizeHint，取最大值（不改按钮最终文案）。"""
            current = btn.text()
            widths = []
            for text in texts:
                btn.setText(text)
                widths.append(btn.sizeHint().width())
            btn.setText(current)
            return max(widths)

        play_w = _widest(play, ("执行选中", "停止"))
        play.setMinimumWidth(play_w)

        sel = getattr(self, "select_all_btn", None)
        if sel is not None:
            sel.setMinimumWidth(_widest(sel, ("全选", "取消全选")))

        # 「更多」只有两个字，按文字算会比其他两个窄一截（用户反馈宽窄不齐），
        # 直接对齐到「执行选中」那一档
        more = getattr(self, "more_btn", None)
        if more is not None:
            more.setMinimumWidth(play_w)

        for btn in (self.wake_btn, self.add_btn, self.add_verify_btn,
                    self.recalc_btn):
            btn.setFixedWidth(play_w)

    def _sync_play_buttons(self, running=None):
        # running 不传时自动探测：勾选树执行中保持可用，其勾选变化回调
        # 会走到这里，不能被当成"非运行态"把按钮重新放开
        if running is None:
            running = self._playback_running()
        available = self.service.is_available()
        has_checked = bool(self._collect_checked_case_ids())
        # 「执行选中 / 停止」二合一：先按运行态换外观，再定可用性。
        # 运行时它是「停止」，恒可点（那是唯一的打断入口）；空闲时按
        # 「语音引擎可用 + 至少勾了一条」放开，一条都没勾就直接禁用，
        # 比点了再弹提示更直观。
        self._set_play_stop_state(running)
        self.play_stop_btn.setEnabled(
            True if running else (available and has_checked))
        self.add_btn.setEnabled(not running and self._current_case() is not None)
        # 批量重算是全量操作，不依赖当前选中哪个用例，只要有用例就能点
        self.recalc_btn.setEnabled(not running and bool(self.model.cases))
        self.add_verify_btn.setEnabled(not running and self._current_case() is not None)
        self.add_assert_btn.setEnabled(not running and self._current_case() is not None)
        self.wake_btn.setEnabled(not running and self._current_case() is not None)
        # 「全选 / 取消全选」二合一：文案跟着树里实际勾选情况走
        self._sync_select_all_btn()
        self.select_all_btn.setEnabled(not running)
        # 语速 / 循环已移到设置页，本页没有对应控件可置灰
        # 左右两棵树执行中不再 setEnabled(False)：禁用会把整个树的图标
        # 压成灰样式（用户反馈"执行中树图标变了"）。树保持可用，交互
        # 风险在各自的处理入口里按 running 状态拦截（见下面两个方法）。
        for row in self._rows:
            row.copy_btn.setEnabled(not running)
            row.del_btn.setEnabled(not running)
            # 唤醒行没有输入框（文案跟随设置，不可编辑）—— 直接 row.text_edit
            # 会抛 AttributeError，把整个步骤列表刷新打断（2026-11-21 实测崩过）
            edit = getattr(row, "text_edit", None)
            if edit is not None:
                edit.setEnabled(not running)
            # 播后等待：播报行和唤醒行都有，检测行没有
            if getattr(row, "delay_spin", None) is not None:
                row.delay_spin.setEnabled(not running)
            if row.play_btn is not None:   # 播报行独有：播放 / 估算
                row.play_btn.setEnabled(available and not running)
                row.estimate_btn.setEnabled(not running)

    def _playback_running(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def _set_play_stop_state(self, running: bool):
        """「执行选中 / 停止」二合一按钮换状态。

        两种状态靠 objectName 区分配色（蓝底 VoicePlayAllBtn / 红底 VoiceStopBtn），
        **改完 objectName 必须 unpolish + polish** —— QSS 选择器是按写入时的
        objectName 匹配的，不重绘的话按钮会保持上一套配色（实测不变色）。
        文案与可用性不在这里管（可用性由 _sync_play_buttons 决定）。
        """
        btn = getattr(self, "play_stop_btn", None)
        if btn is None:
            return
        name = "VoiceStopBtn" if running else "VoicePlayAllBtn"
        text = "停止" if running else "执行选中"
        if btn.objectName() == name:
            if btn.text() != text:
                btn.setText(text)
            return
        btn.setObjectName(name)
        btn.setText(text)
        btn.style().unpolish(btn)
        btn.style().polish(btn)
        btn.update()

    def _check_counts(self):
        """勾选树里 (用例总数, 已勾选数)。"""
        total = checked = 0
        for i in range(self.check_tree.topLevelItemCount()):
            group_item = self.check_tree.topLevelItem(i)
            for j in range(group_item.childCount()):
                total += 1
                if group_item.child(j).checkState(0) == Qt.CheckState.Checked:
                    checked += 1
        return total, checked

    def _sync_select_all_btn(self):
        """「全选 / 取消全选」二合一的文案：全部勾满时显示「取消全选」。

        部分勾选也算「还没全选」，显示「全选」—— 再点一下把剩下的补齐，
        比显示「取消全选」把已有的清空更符合直觉。
        """
        btn = getattr(self, "select_all_btn", None)
        if btn is None:
            return
        total, checked = self._check_counts()
        text = "取消全选" if total and checked == total else "全选"
        if btn.text() != text:
            btn.setText(text)

    def _on_play_stop_clicked(self):
        """二合一按钮的派发：播报中 = 停止，空闲时 = 执行选中。"""
        if self._playback_running():
            self._on_stop()
        else:
            self._on_play_all()

    def _on_select_all_clicked(self):
        """二合一全选：当前已全勾就取消全选，否则全部勾上。"""
        total, checked = self._check_counts()
        self._set_all_checked(not (total and checked == total))

    # ------------------------------------------------------------------
    # 语音套件：把当前勾选存成命名组合，下次一键套回来
    # ------------------------------------------------------------------
    def _show_more_menu(self):
        """「更多」面板：选择套件 / 保存套件 / 删除套件。

        用子菜单而不是把 QComboBox 塞进菜单里 —— 下拉框放进 QMenu 后，
        点它展开列表会把菜单顶掉（Windows 上必现），子菜单是原生、稳的做法。
        """
        from utils.widget_helpers import clear_hover

        menu = QMenu(self)
        names = self.model.suite_names()
        current = self._suite_name

        pick = menu.addMenu("选择套件")
        if names:
            for name in names:
                act = pick.addAction(name)
                act.setCheckable(True)
                act.setChecked(name == current)
                act.triggered.connect(lambda _c=False, n=name: self._apply_suite(n))
        else:
            act = pick.addAction("（还没有套件）")
            act.setEnabled(False)

        menu.addSeparator()
        menu.addAction("保存套件…", self._on_save_suite)

        remove = menu.addMenu("删除套件")
        if names:
            for name in names:
                act = remove.addAction(name)
                act.triggered.connect(lambda _c=False, n=name: self._on_delete_suite(n))
        else:
            act = remove.addAction("（还没有套件）")
            act.setEnabled(False)

        menu.popup(self.more_btn.mapToGlobal(self.more_btn.rect().bottomLeft()))
        # 面板弹出后鼠标已不归按钮管，主动清掉残留悬停色（与性能页「指标」按钮同法）
        QTimer.singleShot(0, lambda: clear_hover(self.more_btn))

    def _apply_suite(self, name):
        """按套件里的用例 id 重设右栏勾选（其余全部取消）。"""
        suite = self.model.get_suite(name)
        if suite is None:
            return
        ids = set(suite.case_ids)
        tree = self.check_tree
        tree.blockSignals(True)
        hit = 0
        for i in range(tree.topLevelItemCount()):
            group_item = tree.topLevelItem(i)
            for j in range(group_item.childCount()):
                case_item = group_item.child(j)
                on = case_item.data(0, Qt.ItemDataRole.UserRole) in ids
                case_item.setCheckState(
                    0, Qt.CheckState.Checked if on else Qt.CheckState.Unchecked)
                if on:
                    hit += 1
            self._update_group_check_state(group_item)
        tree.blockSignals(False)
        self._suite_name = name
        self._sync_play_buttons()
        if hit:
            self.status_label.setText(f"已套用套件「{name}」（{hit} 个用例）")
        else:
            self.status_label.setText(f"套件「{name}」里的用例都已不存在")

    def _on_save_suite(self):
        """把当前勾选保存成套件；同名即更新。"""
        from utils.toast import show_toast

        ids = self._collect_checked_case_ids()
        if not ids:
            show_toast(self, "先勾选要保存的语音用例", duration=1800)
            return
        default = self._suite_name or f"套件{len(self.model.suites) + 1}"
        name, ok = InputDialog.get_text(
            self,
            title="保存语音套件",
            label="套件名称:",
            default_text=default,
            placeholder="例如：冒烟播报",
        )
        name = (name or "").strip()
        if not ok or not name:
            return
        existed = self.model.get_suite(name) is not None
        self.model.save_suite(name, ids)
        self._suite_name = name
        # 通知性能检测页刷新「模式」下拉（那边只做展示，见 perf_view 的处理）
        self.suites_changed.emit()
        self.status_label.setText(
            f"已{'更新' if existed else '保存'}套件「{name}」（{len(ids)} 个用例）")

    def _on_delete_suite(self, name):
        if self.model.get_suite(name) is None:
            return
        if not ConfirmDeleteDialog.ask(
                self, title="删除套件",
                message="确定删除该套件吗？只删除这个勾选组合，"
                        "里面的语音用例本身不受影响。"):
            return
        self.model.delete_suite(name)
        if self._suite_name == name:
            self._suite_name = ""
        self.suites_changed.emit()
        self.status_label.setText(f"已删除套件「{name}」")

    def _make_assert_runner(self):
        """界面断言的执行入口：直接复用设备服务的断言实现，不另写判定。"""
        ds = getattr(self, "_device_service", None)
        fn = getattr(ds, "_perform_assert", None)
        return fn if callable(fn) else None

    def _build_feedback(self):
        """按当前配置与设备状态构建回执抓取服务。

        返回 (服务, 回执总闸, 不可用原因, 唤醒配置)：
        * 服务为 None 时，回执总闸仍按设置页开关返回；
        * 不可用原因只针对「回执验证」：唤醒确认自己有独立开关，
          它拿不到设备时由 worker 单独提示，不混进回执的提示里。
        回执验证或唤醒确认任一开启，都需要一个 adb 日志通道。
        """
        from models.voice_model import get_verify_config
        cfg = get_verify_config()
        verify_enabled = bool(cfg["enabled"])
        wake_cfg = cfg["wake"]
        if not verify_enabled and not wake_cfg.get("enabled"):
            return None, verify_enabled, "", wake_cfg
        ds = getattr(self, "_device_service", None)
        if ds is None:
            return None, verify_enabled, ("设备服务未就绪" if verify_enabled else ""), wake_cfg
        try:
            devices = ds.get_devices()
        except Exception:
            devices = []
        if not devices:
            return None, verify_enabled, ("未连接设备" if verify_enabled else ""), wake_cfg
        from services.voice_feedback_service import VoiceFeedbackService
        serial = getattr(ds, "serial", None) or devices[0]
        return VoiceFeedbackService(serial), verify_enabled, "", wake_cfg

    def _start_playback(self, items, loop_count, label, verify=True):
        if self._worker is not None:
            if self._worker.isRunning():
                return
            # 上一轮的 done 已经处理过、但 finished 还没到：在这里兜底收尾，
            # 保证新线程不会和旧对象抢 self._worker
            old = self._worker
            self._worker = None
            old.wait(1000)
            old.deleteLater()
        if not self.service.is_available():
            self.status_label.setText("本机没有可用的语音引擎，无法播报")
            return
        # 未定义变量：按用例汇总成一行，不逐句刷屏（一句一句记会淹掉日志）
        try:
            from models.voice_model import summarize_missing
            from utils import voice_log
            for line in summarize_missing(items):
                voice_log.emit("warning", f"⚠ {line}")
        except Exception:
            pass
        # 单条试听不验证（人耳确认场景）；「执行选中」才抓回执/确认唤醒
        if verify:
            feedback, verify_enabled, verify_block, wake_cfg = self._build_feedback()
            wake_words = get_wake_words()
        else:
            feedback, verify_enabled, verify_block = None, False, ""
            wake_cfg, wake_words = {}, []
        worker = VoicePlaybackWorker(
            self.service, items, loop_count,
            feedback=feedback, verify_block=verify_block,
            wake_cfg=wake_cfg, wake_words=wake_words,
            verify_enabled=verify_enabled,
            assert_runner=self._make_assert_runner())
        self._worker = worker
        worker.progress.connect(self._on_progress)
        worker.round_changed.connect(self._on_round_changed)
        worker.done.connect(self._on_playback_done)
        # done 是在 run() 里发的，此时 QThread 可能还没真正退出；必须等
        # finished 再释放引用。若在 done 槽里直接 self._worker=None，会把
        # 仍在运行的 QThread 析构 —— Qt 直接 qFatal 退出进程（表现为播完闪退）。
        worker.finished.connect(lambda w=worker: self._release_worker(w))
        self._sync_play_buttons(running=True)
        self.status_label.setText(label)
        # 全局忙碌登记：播报期间禁止导出/导入数据包（导入会重启，掐断播放）
        busy.set_busy(busy.KEY_VOICE, "语音播报进行中")
        try:
            worker.start()
        except Exception:
            # 登记了就必须有对应的注销，否则设置页会永久禁用导出/导入。
            # 正常路径由 _release_worker 在 finished 时清掉。
            busy.clear_busy(busy.KEY_VOICE)
            raise

    def _release_worker(self, worker):
        """线程真正退出后再丢掉最后一个引用。"""
        # finished 发出时 running 可能还没置 false，先等它彻底停下
        worker.wait(1000)
        if self._worker is worker:
            self._worker = None
        busy.clear_busy(busy.KEY_VOICE)
        worker.deleteLater()

    def _on_play_one(self, index):
        # 执行中不允许再点单条试听：SAPI 是同一播放器实例，会打断正在
        # 进行的播报队列
        if self._playback_running():
            from utils.toast import show_toast
            show_toast(self, "执行中，请先停止再试听", duration=1500)
            return
        case = self._current_case()
        if case is None or not (0 <= index < len(case.steps)):
            return
        step = case.steps[index]
        if step.kind != KIND_PHRASE:
            return   # 检测步骤不发声，无从试听
        text = (step.text or "").strip()
        if not text:
            self.status_label.setText("这条是空的，先填文案")
            return
        # 走 build_play_items 挑出这一条，而不是手工拼元组：
        # 否则试听会念出字面量 ${date}，与正式播放不一致
        items = [it for it in
                 self.model.build_play_items([case.id], self._current_serial())
                 if it.step_index == index]
        if not items:
            self.status_label.setText("这条是空的，先填文案")
            return
        # 单条播报不等待后面的间隔，也不做回执验证（试听是人耳确认场景）
        self._start_playback(items, 1, "正在播报…", verify=False)

    def _on_play_all(self):
        items = self._checked_items()
        if not items:
            # 状态标签已隐藏，改为不打扰的 toast 提示
            from utils.toast import show_toast
            show_toast(self, "没有勾选可播报的文案", duration=1500)
            return
        # 轮数从磁盘现读（设置页 → 语音播报 → 循环）：本页 model.settings 是
        # 启动时的快照，设置页改完不会回写它
        loop_count = get_loop()
        case_count = len(self._collect_checked_case_ids())
        label = f"正在播报 {case_count} 个用例 / {len(items)} 条"
        if loop_count > 1:
            label += f" × {loop_count} 轮"
        self._start_playback(items, loop_count, label + "…")

    def _on_stop(self):
        if self._worker is not None:
            self._worker.stop()
            self.status_label.setText("正在停止…")

    def _on_progress(self, case_id, phrase_index):
        """高亮正在播的那条（只在它属于当前展示的用例时）"""
        for row in self._rows:
            playing = (case_id == self._current_case_id
                       and phrase_index >= 0 and row.index == phrase_index)
            row.set_playing(playing)

    def _on_round_changed(self, current, total):
        if total > 1:
            self.status_label.setText(f"正在播报 · 第 {current}/{total} 轮…")

    def _on_playback_done(self, ok, error):
        self._sync_play_buttons(running=False)
        for row in self._rows:
            row.set_playing(False)
        # 界面断言单独报一行：和「预期检测」混在一起说，用户就分不清
        # 是车机没听懂还是界面没变
        w = self._worker
        a_pass = getattr(w, "_assert_pass", 0) if w is not None else 0
        a_fail = getattr(w, "_assert_fail", 0) if w is not None else 0
        a_skip = getattr(w, "_assert_skipped", 0) if w is not None else 0
        tail = ""
        if a_pass or a_fail:
            tail = f"　｜　界面断言 {a_pass} 通过 / {a_fail} 失败"
        elif a_skip:
            tail = f"　｜　界面断言 {a_skip} 跳过（未连设备）"

        if error:
            self.status_label.setText(f"播报失败：{error}{tail}")
        elif ok:
            self.status_label.setText("播报完成" + tail)
        else:
            self.status_label.setText("已停止" + tail)
        # 这里**不能**把 self._worker 置空：done 是在 run() 里发出的，线程可能
        # 还没退出，析构运行中的 QThread 会让 Qt 直接 abort（播完闪退）。
        # 引用的释放交给 finished → _release_worker。

    def _iter_tree_items(self):
        return [self.tree.topLevelItem(i)
                for i in range(self.tree.topLevelItemCount())]

    def showEvent(self, event):
        """切回本页时重新读一遍（设置页可能改过音色/输出设备）"""
        super().showEvent(event)
        self._reload_tree()
        # 无条件刷新中栏：_current_case_id 可能因为树被重建、
        # 或对应用例被删掉而变化，中栏必须跟它保持同步
        self._reload_steps()

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------
    def _apply_voice_menu_theme(self, is_dark):
        """语音管理下拉菜单：与编辑页「项目管理 ▾」菜单使用同一套配色与排版。

        手法照抄 main_window._apply_project_menu_theme：
          - 去掉系统窗口装饰 + 允许透明背景，QSS 的圆角四角才真正生效
          - item 左 padding 32px 给图标留位，`::icon { left: 10px; }` 让图标居中
        """
        if self.voice_menu is None:
            return

        self.voice_menu.setWindowFlags(
            Qt.WindowType.Popup
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint
        )
        self.voice_menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)

        # 紧凑外观 + 图标悬停变色，与「指令管理」「接口管理」同一套（2026-12-13）。
        # 键必须与 _build_left_pane 里 addAction 的文案一字不差
        from utils.menu_style import apply_compact_menu
        apply_compact_menu(
            self.voice_menu,
            is_dark,
            {"导入语音用例": 'fa6s.file-import',
             "导出语音用例": 'fa6s.file-export'},
        )

        # 左右两栏的空态提示颜色跟着主题走（它们不在 QSS 的作用域里）
        for hint in (getattr(self, "_left_empty", None),
                     getattr(self, "_right_empty", None)):
            if hint is not None:
                hint.set_theme(is_dark)

    def apply_theme(self, theme_mode: ThemeMode):
        is_dark = (theme_mode == ThemeMode.DARK)
        has_wallpaper = self._has_wallpaper()
        # 记下当前主题：右键菜单（每次弹出新建）、以及之后重建的文案行
        # 都要按它挑图标颜色。以前这里没赋值，_current_theme 一直是初始的 LIGHT，
        # 夜间模式下这两处的图标就都还是浅色那套。
        self._current_theme = theme_mode


        # ---------- 三个分组卡片：与「自动化编辑」页同一套规则 ----------
        # 有壁纸时透明（由 MainWindow 的壁纸罩层透出来），无壁纸时纯色
        if is_dark:
            card_bg = "transparent" if has_wallpaper else "#191a1c"
            card_border = "rgba(85, 85, 85, 0.9)" if has_wallpaper else "#555"
            title_color, hint_color = "#ffffff", "#9aa0a6"
            text, muted = "#e8e8e8", "#9aa0a6"
            row_hover, row_border = "#33353a", "#3a3c42"
            row_playing = "#2f3a4a"
            # 「预期」徽标：深色底上用亮绿字 + 微透明的绿底
            verify_tag_fg, verify_tag_bg, verify_tag_border = (
                "#81c784", "rgba(129, 199, 132, 0.15)", "rgba(129, 199, 132, 0.4)")
            btn_bg, btn_hover, btn_border = "#3a3c42", "#46484f", "#4a4c53"
            # 方案 A「钴蓝中性」按钮令牌
            neutral_bg, neutral_fg, neutral_border = "#2A3038", "#DDE3EC", "#3C4552"
            neutral_hover, neutral_pressed = "#343C46", "#232930"
            dis_bg, dis_fg, dis_border = "#22262C", "#5C6572", "#30363F"
            pri_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5)"
            pri_border, pri_hover, pri_pressed = "#2F6BE0", "#5C99FF", "#2F6BE0"
            danger_bg_v, danger_border_v = "#C94747", "#AD3A3A"
            danger_hover_v, danger_pressed_v = "#AD3A3A", "#933030"
            input_bg = "#25262a"
            scroll_handle = "#5a5c63"
            # 树的底：与项目树（PROJECT_TREE_DARK）完全一致 —— 半透明，
            # 让中央区域那层 0.7 的深色罩 + 壁纸透出来。无壁纸时是叠加后的深灰，
            # 有壁纸时能隐约看到壁纸纹理，与「项目管理」观感一致
            tree_bg = "rgba(60, 60, 60, 0.7)"
            tree_border = "#4a4a4a"
            # 树节点选中态：项目树是 rgba(30, 58, 95, 0.85)，这里取它的等效实色
            # #1e3a5f。**必须实色**：半透明色会被「分支列」和「item 单元格」
            # 各叠一次，同一行从左到右会呈现两种蓝，选中行左端出现一道色差
            tree_sel_bg, tree_sel_text = "#1e3a5f", "#ffffff"
            # 树节点复选框的边框色：深色底上用亮灰才看得见
            check_border_color = "#b8b8b8"
            # QToolTip：输入框内嵌 action（麦克风）的悬浮提示会继承输入框的
            # 文字/背景色，不显式指定时会变成黑底黑字。这里统一成深色主题。
            tooltip_bg, tooltip_fg, tooltip_border = (
                "#3c3c3c", "#eeeeee", "#555555")
        else:
            card_bg = "transparent" if has_wallpaper else "#ffffff"
            card_border = ("rgba(208, 208, 208, 0.9)" if has_wallpaper
                           else "#d0d0d0")
            # 与编辑页的浅色规则保持完全一致（它用的是 #333 / #999）
            title_color, hint_color = "#333", "#999"
            text, muted = "#333333", "#8a9099"
            row_hover, row_border = "#f2f5fa", "#e6e8ec"
            row_playing = "#e3f0ff"
            # 「预期」徽标：浅色底上用深绿字 + 浅绿底
            verify_tag_fg, verify_tag_bg, verify_tag_border = (
                "#2e7d32", "rgba(46, 125, 50, 0.10)", "rgba(46, 125, 50, 0.35)")
            btn_bg, btn_hover, btn_border = "#eef0f4", "#e2e6ec", "#d8dce3"
            # 方案 A「钴蓝中性」按钮令牌
            neutral_bg, neutral_fg, neutral_border = "#FFFFFF", "#2B313B", "#D8DEE8"
            neutral_hover, neutral_pressed = "#F4F7FB", "#E9EFF8"
            dis_bg, dis_fg, dis_border = "#EEF1F5", "#9AA4B2", "#E3E7EE"
            pri_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB)"
            pri_border, pri_hover, pri_pressed = "#1D4FD7", "#2F6EEF", "#1D4FD7"
            danger_bg_v, danger_border_v = "#D14343", "#B93A3A"
            danger_hover_v, danger_pressed_v = "#B93A3A", "#9E2F2F"
            input_bg = "#ffffff"
            scroll_handle = "#c4c8cf"
            # 树的底：与项目树同款 —— 有壁纸时半透明（rgba 0.7），
            # 无壁纸时实色 #e8eaed
            if has_wallpaper:
                tree_bg = "rgba(232, 234, 237, 0.7)"
                tree_border = "rgba(208, 208, 208, 0.9)"
            else:
                tree_bg = "#e8eaed"
                tree_border = "#d0d0d0"
            # 树节点选中态：项目树（PROJECT_TREE_LIGHT）的 #d0e4f7 + 深色字。
            # 同样用实色 —— 壁纸分支那边项目树写的是 rgba(...,0.9)，会有一样的色差
            tree_sel_bg, tree_sel_text = "#d0e4f7", "#1a1a1a"
            # 树节点复选框的边框色：浅色底上用深灰保证对比度
            check_border_color = "#5a5a5a"
            # 与「执行选中」等普通按钮的提示保持一致：白底深灰字
            tooltip_bg, tooltip_fg, tooltip_border = (
                "#ffffff", "#333333", "#d0d0d0")

        card_qss = f"""
            QGroupBox {{
                background-color: {card_bg};
                border: 1px solid {card_border};
                border-radius: 8px;
                padding: 6px;
            }}
            QGroupBox::title {{ color: {title_color}; }}
        """
        for group in (self.left_group, self.middle_group, self.right_group):
            group.setStyleSheet(card_qss)

        # 右栏已改成纯工具栏（没有标题了），只剩中栏的标题需要上样式
        self.middle_title.setStyleSheet(self._group_title_qss(title_color))
        # 「语音管理 ▾」是 QToolButton，样式对齐编辑页的「项目管理 ▾」：
        # - padding 归零（靠 QToolButton 自带的 ~13px 内部水平边距对齐）
        # - ::menu-indicator 置空，去掉 Qt 默认画的那个暗色小三角
        #   （文本里已经有 ▾，两个箭头会并存）
        self.voice_menu_btn.setStyleSheet(
            f"QToolButton#VoiceMenuBtn {{"
            f" background: transparent;"
            f" border: none;"
            f" color: {title_color};"
            f" font-weight: bold;"
            f" font-size: 16px;"
            f" padding: 0px 0px;"
            f"}}"
            f"QToolButton#VoiceMenuBtn::menu-indicator {{"
            f" image: none;"
            f" width: 0px;"
            f" height: 0px;"
            f"}}"
        )
        # 下拉菜单样式：与编辑页「项目管理 ▾」完全一致
        self._apply_voice_menu_theme(is_dark)
        self.case_label.setStyleSheet(
            f"color: {hint_color}; font-size: 12px; background: transparent;")

        # 注意：页面本体不铺底色，让 MainWindow 的灰底/壁纸透上来，
        # 三张卡片才会像编辑页那样"浮"在页面上。
        # 三张卡片（分组框）与分组标题的样式在上面按「主题 × 壁纸」单独下发，
        # 这里不再统一指定 —— 也不要往下面这段 QSS 里写 # 开头的注释，
        # QSS 的注释是 /* */，# 会被当成选择器导致后面的规则全部失效。
        self.setStyleSheet(f"""
            #VoiceView {{ background: transparent; }}
            #VoiceView QLabel {{
                color: {text}; background: transparent; font-size: 13px;
            }}
            #VoiceView QLabel#VoiceStatus {{ color: {muted}; font-size: 12px; }}
            #VoiceView QLineEdit, #VoiceView QSpinBox, #VoiceView QDoubleSpinBox {{
                background-color: {input_bg};
                color: {text};
                border: 1px solid {btn_border};
                border-radius: 4px;
                padding: 3px 8px;
                min-height: 20px;
                font-size: 13px;
            }}
            /* 树自身：带底色 + 圆角；与编辑页的项目树 / 步骤列表同款 */
            #VoiceView QTreeWidget#VoiceTree, #VoiceView QTreeWidget#VoiceCheckTree {{
                background-color: {tree_bg};
                border: 1px solid {tree_border};
                border-radius: 6px;
                color: {text};
                font-size: 13px;
                outline: none;
                padding: 4px;
            }}
            /* viewport 会被 QTreeView 单独绘制一层底，必须显式透明，
               否则圆角处会露出直角方块的底色 */
            #VoiceView QTreeWidget#VoiceTree::viewport,
            #VoiceView QTreeWidget#VoiceCheckTree::viewport {{
                background: transparent;
            }}
            #VoiceView QTreeWidget#VoiceTree::item,
            #VoiceView QTreeWidget#VoiceCheckTree::item {{
                padding: 4px 2px;
                background: transparent;
            }}
            #VoiceView QTreeWidget#VoiceTree::item:hover,
            #VoiceView QTreeWidget#VoiceCheckTree::item:hover {{
                background: {row_hover};
            }}
            /* 分组 / 用例的选中态：跟「项目管理」的树保持一致（浅蓝底 + 深色字，
               深色主题是深蓝底 + 白字）。四个伪状态都要写 —— 树失焦时 Qt 会换成
               另一套高亮色，只写 :selected 会出现"点了别处选中行就变样" */
            #VoiceView QTreeWidget#VoiceTree::item:selected,
            #VoiceView QTreeWidget#VoiceTree::item:selected:active,
            #VoiceView QTreeWidget#VoiceTree::item:selected:!active,
            #VoiceView QTreeWidget#VoiceTree::item:selected:focus {{
                background: {tree_sel_bg}; color: {tree_sel_text};
            }}
            #VoiceView QTreeWidget#VoiceCheckTree::item:selected {{
                background: transparent; color: {text};
            }}
            #VoiceView QScrollArea#VoiceScroll, #VoiceView QWidget#VoiceList {{
                background: transparent; border: none;
            }}
            #VoiceView QScrollBar:vertical {{
                width: 6px; background: transparent; border-radius: 3px;
            }}
            #VoiceView QScrollBar::handle:vertical {{
                background: {scroll_handle}; border-radius: 3px; min-height: 20px;
            }}
            #VoiceView QScrollBar::add-line:vertical,
            #VoiceView QScrollBar::sub-line:vertical {{ height: 0px; }}
            #VoiceView QScrollBar::add-page:vertical,
            #VoiceView QScrollBar::sub-page:vertical {{ background: transparent; }}
            #VoiceView QFrame#PhraseRow {{
                background: transparent;
                border: none;
                border-bottom: 1px solid {row_border};
            }}
            #VoiceView QFrame#PhraseRow:hover {{ background: {row_hover}; }}
            #VoiceView QFrame#PhraseRow[playing="true"] {{ background: {row_playing}; }}
            #VoiceView QLabel#PhraseNo {{ color: {muted}; }}
            /* 检测步骤的「预期」徽标：绿色系，和播报行一眼区分开 */
            #VoiceView QLabel#VerifyTag {{
                color: {verify_tag_fg};
                background: {verify_tag_bg};
                border: 1px solid {verify_tag_border};
                border-radius: 3px;
                padding: 1px 6px;
                font-size: 11px;
            }}
            #VoiceView QLabel#VoiceEmpty {{ color: {muted}; padding: 16px 0; font-size: 14px; }}
            /* 本页按钮统一走方案 A「钴蓝中性」：
               普通动作（唤醒词 / 添加步骤 / 批量重算 / 全选 / 更多）为中性描边次按钮，
               唯一主操作「执行选中」为钴蓝微渐变；行内图标按钮仍走 QToolButton 规则。 */
            #VoiceView QPushButton {{
                background-color: {neutral_bg};
                color: {neutral_fg};
                border: 1px solid {neutral_border};
                border-radius: 6px;
                padding: 0px 12px;
                font-weight: 500;
                font-size: 12px;
                min-height: 24px;
            }}
            #VoiceView QPushButton:hover {{ background-color: {neutral_hover}; }}
            #VoiceView QPushButton:pressed {{ background-color: {neutral_pressed}; }}
            #VoiceView QPushButton:disabled {{
                background-color: {dis_bg};
                color: {dis_fg};
                border-color: {dis_border};
            }}
            /* 主操作「执行选中」：钴蓝微渐变 */
            #VoiceView QPushButton#VoicePlayAllBtn {{
                background: {pri_bg};
                color: #ffffff;
                border: 1px solid {pri_border};
            }}
            #VoiceView QPushButton#VoicePlayAllBtn:hover {{ background: {pri_hover}; }}
            #VoiceView QPushButton#VoicePlayAllBtn:pressed {{ background: {pri_pressed}; }}
            #VoiceView QPushButton#VoicePlayAllBtn:disabled {{
                background-color: {dis_bg};
                color: {dis_fg};
                border-color: {dis_border};
            }}
            /* 停止态：实心红（打断动作），由运行态把 objectName 换成 VoiceStopBtn 触发 */
            #VoiceView QPushButton#VoiceStopBtn {{
                background: {danger_bg_v};
                color: #ffffff;
                border: 1px solid {danger_border_v};
            }}
            #VoiceView QPushButton#VoiceStopBtn:hover {{
                background: {danger_hover_v};
                border-color: {danger_hover_v};
            }}
            #VoiceView QPushButton#VoiceStopBtn:pressed {{
                background: {danger_pressed_v};
                border-color: {danger_pressed_v};
            }}
            #VoiceView QPushButton#VoiceStopBtn:disabled {{
                background-color: {dis_bg};
                color: {dis_fg};
                border-color: {dis_border};
            }}
            /* 行内图标按钮：无边框、透明底，hover 时浅色底 */
            #VoiceView QToolButton#PhrasePlayBtn,
            #VoiceView QToolButton#PhraseDelBtn {{
                background: transparent;
                border: none;
                padding: 0px;
            }}
            #VoiceView QToolButton#PhrasePlayBtn:hover,
            #VoiceView QToolButton#PhraseDelBtn:hover {{
                background: {btn_hover};
                border-radius: 4px;
            }}
            #VoiceView QToolButton#PhrasePlayBtn:disabled,
            #VoiceView QToolButton#PhraseDelBtn:disabled {{
                background: transparent;
            }}
            /* 取消选择器限定：QLineEdit 内嵌的麦克风 action 提示是一个独立的
               QToolTip 顶层窗口，限定 #VoiceView 时匹配不到。 */
            QToolTip {{
                background-color: {tooltip_bg};
                color: {tooltip_fg};
                border: 1px solid {tooltip_border};
                border-radius: 4px;
                padding: 4px 8px;
            }}
        """)

        # 已存在的文案行的图标按钮也刷新一下图标颜色
        for row in self._rows:
            row.apply_theme(theme_mode)

        # 树节点复选框的边框色跟着主题走（delegate 是自绘的，QSS 管不到）
        if getattr(self, "_check_delegate", None) is not None:
            self._check_delegate.set_border_colors(
                check_border_color,
                "#ffffff" if is_dark else "#ffffff",
            )
        # 强制树重绘，边框色立即生效
        if getattr(self, "check_tree", None) is not None:
            self.check_tree.viewport().update()

        # 两排动作按钮等宽（要放在 QSS 下发之后，sizeHint 才按新字号算）
        if getattr(self, "wake_btn", None) is not None:
            self._sync_action_button_widths()
