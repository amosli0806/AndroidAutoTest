# views/logs_view.py
from PyQt6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QLabel, QTextEdit, QPushButton,
    QComboBox, QLineEdit
)
from PyQt6.QtCore import Qt, QRectF, QThread, pyqtSignal
from PyQt6.QtGui import QPainter, QColor, QPen, QBrush, QFont
from models.execution_model import ExecutionModel
from utils.theme import ThemeMode
from utils.settings import Settings
from utils import log_colors
from utils.toast import show_toast


class AIAnalyzeWorker(QThread):
    """后台跑 AI 失败分析，避免阻塞 UI 线程"""
    one_ready = pyqtSignal(int, object)   # (failure_index, FailureSuggestion)
    all_done = pyqtSignal(int, int)       # (成功数, 总数)

    def __init__(self, contexts, parent=None):
        super().__init__(parent)
        self.contexts = contexts

    def run(self):
        from services.ai_service import AIService
        service = AIService()
        ok = 0
        for i, ctx in enumerate(self.contexts):
            if ctx.ai_suggestion is not None:
                # 已经分析过，不重复请求
                ok += 1
                continue
            try:
                suggestion = service.analyze_failure(
                    step={
                        "type": ctx.step_type,
                        "name": ctx.step_name,
                        "params": ctx.step_params,
                    },
                    prev_steps=ctx.prev_steps,
                    error_msg=ctx.error_msg,
                    screenshot_path=ctx.screenshot_path,
                )
            except Exception:
                suggestion = None
            if suggestion is not None:
                ctx.ai_suggestion = suggestion
                ok += 1
                self.one_ready.emit(i, suggestion)
        self.all_done.emit(ok, len(self.contexts))


class LogsView(QWidget):
    # AI 失败分析收尾：(成功归因数, 失败总数)。
    # 视图只负责报事件，不直接碰消息中心 —— 由 main.py 接到 NotificationController
    ai_analysis_done = pyqtSignal(int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("LogsView")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.model = None
        self._ai_worker = None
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
        # AI 按钮配色（是否高亮取决于 AI 是否启用）
        self._apply_ai_style(theme_mode == ThemeMode.DARK)

    def _apply_ai_style(self, dark: bool):
        """AI 按钮常驻样式：已启用 AI → 紫色高亮；未启用 → 置灰。"""
        if Settings.is_ai_ready():
            disabled = "#555" if dark else "#b0b0b0"
            disabled_text = "#999" if dark else "#e0e0e0"
            self.ai_btn.setStyleSheet(f"""
                QPushButton#aiAnalyzeBtn {{
                    background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 {"#4C8DFF" if dark else "#4989F8"}, stop:1 {"#3B78F5" if dark else "#2563EB"});
                    color: #ffffff;
                    border: 1px solid {"#2F6BE0" if dark else "#1D4FD7"};
                    border-radius: 6px;
                    font-weight: 500;
                    padding: 0 14px;
                }}
                QPushButton#aiAnalyzeBtn:hover {{ background: {"#5C99FF" if dark else "#2F6EEF"}; }}
                QPushButton#aiAnalyzeBtn:pressed {{ background: {"#2F6BE0" if dark else "#1D4FD7"}; }}
                QPushButton#aiAnalyzeBtn:disabled {{ background-color: {disabled}; color: {disabled_text}; }}
            """)
            self.ai_btn.setToolTip("让 AI 结合步骤、日志、截图给出失败归因")
        else:
            bg, hover, text = ("#3a3a3a", "#454545", "#8a8a8a") if dark \
                else ("#e4e4e4", "#dadada", "#909090")
            self.ai_btn.setStyleSheet(f"""
                QPushButton#aiAnalyzeBtn {{
                    background-color: {bg};
                    color: {text};
                    border: none;
                    border-radius: 4px;
                    font-weight: 500;
                    padding: 0 14px;
                }}
                QPushButton#aiAnalyzeBtn:hover {{ background-color: {hover}; }}
            """)
            self.ai_btn.setToolTip("在 设置 → AI 辅助 中启用后可用")

    def setup_ui(self):
        layout = QVBoxLayout(self)
        # 留出边距让圆角边框可见
        layout.setContentsMargins(8, 8, 8, 8)

        # 顶部栏：类型筛选 / 搜索 / AI 分析（整宽，压在统计与日志之上）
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

        self.ai_btn = QPushButton("✨ AI 分析失败")
        self.ai_btn.setObjectName("aiAnalyzeBtn")
        self.ai_btn.setFixedHeight(28)
        self.ai_btn.setMinimumWidth(120)
        self.ai_btn.clicked.connect(self._on_ai_analyze)
        top_bar.addWidget(self.ai_btn)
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

        顶部栏（筛选/搜索/AI）约 28px，加边距与间距按 88px 预留；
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
        # 新一轮执行（日志被清空）后，旧的 AI 结论缓存一并作废
        if not self.model.logs:
            self._ai_blocks = []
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

        # 重渲染后补回已缓存的 AI 分析结论（原 __init__ 里没有初始化列表，此处惰性建）
        for i, s in getattr(self, '_ai_blocks', []):
            self._append_suggestion_block(i, s)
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

    # ---------- AI 分析 ----------
    def set_ai_available(self, available: bool):
        """执行结束后由控制器调用。按钮常驻，这里只刷新文案与状态：
        AI 已启用 → 高亮可用；未启用 → 置灰（样式在 _apply_ai_style）"""
        self.ai_btn.setVisible(True)
        self._apply_ai_style(self._dark)
        if available:
            self.ai_btn.setEnabled(True)
            self.ai_btn.setText("✨ AI 分析失败")

    def _on_ai_analyze(self):
        if not Settings.is_ai_ready():
            show_toast(self.window(), "请先在 设置 → AI 辅助 中启用 AI", duration=2500)
            return
        if self.model is None or not self.model.failure_contexts:
            show_toast(self.window(), "暂无失败用例可分析", duration=2500)
            return
        if self._ai_worker is not None:
            if self._ai_worker.isRunning():
                return
            # 上一轮的 all_done 已处理、但 finished 还没到：这里兜底收尾
            old = self._ai_worker
            self._ai_worker = None
            old.wait(1000)
            old.deleteLater()

        # 已经全部分析过就直接重渲染
        if all(ctx.ai_suggestion for ctx in self.model.failure_contexts):
            self._render_ai_suggestions()
            return

        self.ai_btn.setEnabled(False)
        self.ai_btn.setText("分析中…")

        worker = AIAnalyzeWorker(self.model.failure_contexts)
        self._ai_worker = worker
        worker.one_ready.connect(self._on_one_suggestion)
        worker.all_done.connect(self._on_analysis_done)
        # all_done 是在 run() 里发的，此时 QThread 可能还没退出；必须等
        # finished 再释放引用，否则析构运行中的线程会让 Qt 直接 abort。
        worker.finished.connect(lambda w=worker: self._release_ai_worker(w))
        worker.start()

    def _release_ai_worker(self, worker):
        """线程真正退出后再丢掉最后一个引用。"""
        worker.wait(1000)
        if self._ai_worker is worker:
            self._ai_worker = None
        worker.deleteLater()

    def _on_one_suggestion(self, index, suggestion):
        # 缓存起来，切换筛选/搜索导致重渲染后仍能补回
        if not hasattr(self, '_ai_blocks'):
            self._ai_blocks = []
        if all(i != index for i, _ in self._ai_blocks):
            self._ai_blocks.append((index, suggestion))
        # 单条到达就可以先追加展示，让用户尽早看到
        self.log_text.append("")
        self._append_suggestion_block(index, suggestion)

    def _on_analysis_done(self, ok, total):
        # 这里不能置空 _ai_worker：all_done 由 run() 发出，线程可能还在收尾。
        # 引用释放交给 finished → _release_ai_worker。
        self.ai_btn.setEnabled(True)
        if ok == 0:
            self.ai_btn.setText("✨ AI 分析失败")
            self.log_text.append(
                f'<span style="color:{log_colors.log_color(log_colors.ERROR)};">'
                f'AI 分析未返回结果，请检查 API Key / 网络 / 模型名</span>'
            )
        else:
            self.ai_btn.setText("✨ 重新分析")
        # 消息中心据此留痕（重复点击走 _render_ai_suggestions，不会发这个信号）
        self.ai_analysis_done.emit(ok, total)

    def _render_ai_suggestions(self):
        """对已缓存的 suggestion 统一渲染（用于重复点击、切主题等场景）"""
        self._ai_blocks = []
        for i, ctx in enumerate(self.model.failure_contexts):
            if ctx.ai_suggestion:
                self._ai_blocks.append((i, ctx.ai_suggestion))
                self._append_suggestion_block(i, ctx.ai_suggestion)

    def _append_suggestion_block(self, index, suggestion):
        """把一条 FailureSuggestion 渲染到日志区"""
        ctx = self.model.failure_contexts[index]
        title = log_colors.log_color(log_colors.RESULT)
        info = log_colors.log_color(log_colors.INFO)
        warn = log_colors.log_color(log_colors.WARNING)

        self.log_text.append(
            f'<span style="color:{title};font-weight:bold;">'
            f'✨ [AI 分析] 用例「{ctx.case_name}」步骤 {ctx.step_index} · {ctx.step_name}'
            f'</span>'
        )
        self.log_text.append(f'<span style="color:{info};">  结论：{suggestion.summary}</span>')

        if suggestion.cause:
            self.log_text.append(f'<span style="color:{info};">  可能原因：</span>')
            for line in suggestion.cause.splitlines():
                line = line.strip()
                if line:
                    self.log_text.append(f'<span style="color:{info};">    {line}</span>')

        if suggestion.actions:
            self.log_text.append(f'<span style="color:{warn};">  建议动作：</span>')
            for act in suggestion.actions:
                if act.type == "none":
                    continue
                self.log_text.append(
                    f'<span style="color:{warn};">    · {act.label}</span>'
                )

        self.log_text.append("")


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