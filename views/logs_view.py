# views/logs_view.py
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit,
    QComboBox, QLineEdit
)
from PyQt6.QtCore import Qt, QRectF
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QFont
from models.execution_model import ExecutionModel
from utils.theme import ThemeMode
from utils import log_colors


class LogsView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LogsView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.model = None
        self._dark = False
        self.setup_ui()

    def apply_theme(self, theme_mode: ThemeMode):
        # 日志行内颜色优先于控件配色，这里同步刷新日志配色表，
        # 否则切到夜间模式后日志文字仍是深色
        self._dark = theme_mode == ThemeMode.DARK
        log_colors.refresh(self._dark)
        # 已输出的日志颜色写死在 HTML 里，需要按新主题整体重渲染一遍
        if self.model is not None and getattr(self.model, "logs", None):
            self._on_logs_changed()
        # 甜甜圈中心的 0% / 100% 文案颜色跟随主题
        if theme_mode == ThemeMode.DARK:
            self.donut.set_text_color("#eeeeee")
        else:
            self.donut.set_text_color("#323232")

    def setup_ui(self):
        layout = QVBoxLayout(self)
        # 留出边距让圆角边框可见
        layout.setContentsMargins(8, 8, 8, 8)

        # 顶部栏：类型筛选 / 搜索（整宽，压在统计与日志之上）
        top_bar = QHBoxLayout()
        top_bar.setSpacing(8)

        self.level_combo = QComboBox()
        self.level_combo.addItems(["全部类型", "错误", "成功", "警告", "信息"])
        self.level_combo.setFixedHeight(28)
        # 下拉面板宽度跟着控件走：太窄会把「全部类型」截成「全部类…」
        self.level_combo.setMinimumWidth(112)
        self.level_combo.setToolTip("按日志类型快速筛选")
        self.level_combo.currentIndexChanged.connect(self._on_filter_changed)
        top_bar.addWidget(self.level_combo)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("🔍 搜索日志内容…")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setFixedHeight(28)
        self.search_edit.setToolTip("按关键字过滤日志，命中内容高亮")
        self.search_edit.textChanged.connect(self._on_filter_changed)
        top_bar.addWidget(self.search_edit, 1)
        layout.addLayout(top_bar)

        # 下面左右分：左侧统计（圆环 + 通过/失败/通过率），右侧日志正文
        body_row = QHBoxLayout()
        body_row.setSpacing(10)

        stats_col = QWidget()
        stats_col.setObjectName("LogStatsCol")
        stats_col_layout = QHBoxLayout(stats_col)
        stats_col_layout.setContentsMargins(0, 0, 0, 0)
        stats_col_layout.setSpacing(6)

        self.donut = DonutWidget()
        stats_col_layout.addWidget(self.donut, 0, Qt.AlignmentFlag.AlignVCenter)

        # 三个数字放在圆环右边（竖排），统计块高度就只由圆环决定 ——
        # 这样日志条还能被拖得更薄，不至于被统计区卡住。
        # 用独立 widget + AlignVCenter 包一层，数字块和圆环才能垂直对齐
        # （直接 addLayout + stretch 会把数字顶到上面，与圆环错行）
        legend_widget = QWidget()
        legend_layout = QVBoxLayout(legend_widget)
        legend_layout.setContentsMargins(0, 0, 0, 0)
        legend_layout.setSpacing(2)
        self.pass_label = QLabel("通过: 0")
        self.fail_label = QLabel("失败: 0")
        self.rate_label = QLabel("通过率: 0%")
        for lbl in (self.pass_label, self.fail_label, self.rate_label):
            lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            legend_layout.addWidget(lbl)
        stats_col_layout.addWidget(legend_widget, 0, Qt.AlignmentFlag.AlignVCenter)
        body_row.addWidget(stats_col, 0)

        self.log_text = QTextEdit()
        self.log_text.setReadOnly(True)
        self.log_text.setFont(QFont("Consolas", 10))
        self.log_text.setMinimumHeight(80)      # 别让分割条把日志区压没
        body_row.addWidget(self.log_text, 1)

        layout.addLayout(body_row, 1)

    # 圆环尺寸区间：窄横条时不至于挤没，大窗口时足够醒目
    DONUT_MIN = 88
    DONUT_MAX = 168

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._fit_donut_size()

    def _fit_donut_size(self):
        """圆环跟着日志区高度走：有空间就放大（上限 168），窄了自动收小。

        顶部栏（筛选/搜索）约 28px，加边距与间距按 88px 预留；
        这样默认高度下约 150px，大窗口拉高后到 168px 封顶。
        """
        if not hasattr(self, 'donut'):
            return
        side = max(self.DONUT_MIN, min(self.DONUT_MAX, self.height() - 88))
        if self.donut.width() != side or self.donut.height() != side:
            self.donut.setFixedSize(side, side)

    def set_model(self, model: ExecutionModel):
        self.model = model
        self.model.logs_changed = self._on_logs_changed
        self.update_stats()

    def _on_logs_changed(self):
        self._render_logs()
        self.update_stats()

    # ---------- 日志过滤与搜索 ----------
    # 类型下拉与枚举值的对应关系（index -> 日志 typ）
    _LEVEL_KEYS = ['all', 'error', 'success', 'warning', 'info']

    def _on_filter_changed(self, *_):
        self._render_logs()

    def _render_logs(self):
        """按「类型筛选 + 关键字搜索」重渲染日志区（数据始终来自 model.logs）。"""
        if self.model is None:
            return
        self.log_text.clear()
        level_of = {
            'error': log_colors.ERROR,
            'success': log_colors.SUCCESS,
            'warning': log_colors.WARNING,
        }
        sel = self._LEVEL_KEYS[self.level_combo.currentIndex()] \
            if hasattr(self, 'level_combo') else 'all'
        kw = self.search_edit.text().strip().lower() \
            if hasattr(self, 'search_edit') else ''

        parts = []
        for msg, typ in self.model.logs:
            if sel != 'all' and typ != sel:
                continue
            if kw and kw not in msg.lower():
                continue
            color = log_colors.log_color(level_of.get(typ, log_colors.INFO))
            if kw:
                # 命中关键字高亮：保留原大小写、转义 HTML，避免日志里的 <>& 破坏标记
                highlighted = self._highlight(msg, kw)
                parts.append(f'<font color="{color}">{highlighted}</font>')
            else:
                parts.append(f'<font color="{color}">{msg}</font>')

        # 一次性 setHtml，而不是逐行 append：长日志时 append 每次都要重排/重绘，
        # 几千行会让切主题/刷新界面卡到「未响应」。
        sb = self.log_text.verticalScrollBar()
        keep_bottom = sb.value() >= sb.maximum() - 2
        self.log_text.setUpdatesEnabled(False)
        try:
            if parts:
                self.log_text.setHtml("<br>".join(parts))
            else:
                self.log_text.clear()
        finally:
            self.log_text.setUpdatesEnabled(True)

        if keep_bottom:
            sb.setValue(sb.maximum())

    @staticmethod
    def _highlight(msg: str, kw: str) -> str:
        """大小写不敏感地把 kw 包上高亮标记，保留原文本大小写，转义 HTML。"""
        import html
        out, low, klen, i = [], msg.lower(), len(kw), 0
        while i < len(msg):
            if low.startswith(kw, i):
                out.append(f'<span style="background-color:rgba(255,193,7,0.45);">'
                           f'{html.escape(msg[i:i + klen])}</span>')
                i += klen
            else:
                out.append(html.escape(msg[i]))
                i += 1
        return ''.join(out)

    def update_stats(self):
        if self.model:
            pass_count, fail_count, rate = self.model.get_stats()
            # 通过 - 绿色
            self.pass_label.setText(f"通过: {pass_count}")
            self.pass_label.setStyleSheet("font-weight: bold; font-size: 16px; color: #27ae60;")
            # 失败 - 红色
            self.fail_label.setText(f"失败: {fail_count}")
            self.fail_label.setStyleSheet("font-weight: bold; font-size: 16px; color: #e74c3c;")
            # 通过率 - 蓝色
            self.rate_label.setText(f"通过率: {rate}%")
            self.rate_label.setStyleSheet("font-weight: bold; font-size: 16px; color: #1976d2;")
            self.donut.set_stats(pass_count, fail_count)

    def add_log(self, message, log_type='info'):
        if not self.model:
            return
        self.model.add_log(message, log_type)

        # 没有筛选/搜索时只追加这一行，不再全量重渲染：
        # 长日志逐条重渲染是 O(n²)，执行久了点「应用」会直接卡成未响应。
        sel = self._LEVEL_KEYS[self.level_combo.currentIndex()] \
            if hasattr(self, 'level_combo') else 'all'
        kw = self.search_edit.text().strip().lower() \
            if hasattr(self, 'search_edit') else ''
        if sel == 'all' and not kw:
            level_of = {
                'error': log_colors.ERROR,
                'success': log_colors.SUCCESS,
                'warning': log_colors.WARNING,
            }
            color = log_colors.log_color(level_of.get(log_type, log_colors.INFO))
            sb = self.log_text.verticalScrollBar()
            keep_bottom = sb.value() >= sb.maximum() - 2
            self.log_text.append(f'<font color="{color}">{message}</font>')
            if keep_bottom:
                sb.setValue(sb.maximum())
        else:
            self._render_logs()
        self.update_stats()


class DonutWidget(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.pass_count = 0
        self.fail_count = 0
        self._text_color = QColor(50, 50, 50)  # 默认亮色
        # 日志面板挪到底部后是横条，圆环要小一号；绘制按控件尺寸算，改大小不用改画法
        # 尺寸由 LogsView._fit_donut_size() 按日志区高度动态设置：
        # 写死 104px 在 1920 宽的大窗口里还是显得小（2026-10-18 反馈）
        self.resize(120, 120)

    def set_text_color(self, color):
        self._text_color = QColor(color)
        self.update()

    def set_stats(self, pass_count, fail_count):
        self.pass_count = pass_count
        self.fail_count = fail_count
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # 按控件尺寸算：原来写死 160px 的坐标，放进底部横条后要能跟着缩放
        side = min(self.width(), self.height())
        margin = side * 0.125
        rect = QRectF(margin, margin, side - 2 * margin, side - 2 * margin)
        pen_w = max(3.0, side * 0.1)
        total = self.pass_count + self.fail_count

        # 灰色背景圆环
        painter.setPen(QPen(QColor(220, 220, 220), pen_w))
        painter.drawEllipse(rect)

        if total > 0:
            # 通过 (绿色)
            start_angle = -90 * 16
            pass_angle = int(self.pass_count / total * 360 * 16)
            painter.setPen(QPen(QColor(39, 174, 96), pen_w))
            painter.drawArc(rect, start_angle, pass_angle)

            # 失败 (红色)
            fail_angle = int(self.fail_count / total * 360 * 16)
            painter.setPen(QPen(QColor(231, 76, 60), pen_w))
            painter.drawArc(rect, start_angle + pass_angle, fail_angle)

            rate = round(self.pass_count / total * 100)
            text = f"{rate}%"
        else:
            text = "0%"

        # 中心文字颜色跟随主题
        painter.setPen(QPen(self._text_color))
        painter.setFont(QFont("Arial", max(8, int(side * 0.16)), QFont.Weight.Bold))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)