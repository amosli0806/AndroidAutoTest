# views/adb_dialogs/search_results_dialog.py
"""搜索结果对话框（PyQt6 + 主题适配）"""
from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPushButton,
    QWidget, QSizePolicy
)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer, QEvent, QSize
from PyQt6.QtGui import QFont

import qtawesome as qta

from utils.theme import ThemeMode
from utils.settings import Settings, THEME_MODE_DARK


class SearchResultsDialog(QDialog):
    """展示预设/自定义/命令库的搜索结果"""

    execute_command = pyqtSignal(object)     # Command 对象
    copy_command = pyqtSignal(str)           # 命令文本

    def __init__(self, search_results: dict, parent=None):
        super().__init__(parent)
        self.search_results = search_results
        self._theme_mode = ThemeMode.LIGHT
        self._keyword = ""

        self.setWindowTitle("搜索结果")
        self.resize(640, 500)

        self.setup_ui()
        self.apply_theme()
        self.populate_results()

    # ------------------------------------------------------------------
    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        self.keyword_label = QLabel("")
        self.keyword_label.setObjectName("keywordLabel")
        layout.addWidget(self.keyword_label)

        self.list_widget = QListWidget()
        self.list_widget.setObjectName("resultsList")
        self.list_widget.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 竖向滚动条按需出现会把 viewport 变窄；item widget 若还按旧宽度摆，
        # 右侧「执行」按钮就会被滚动条压住，直到滚动触发重排才恢复
        # （2026-12-20 用户反馈）。监听 viewport 尺寸变化，主动把每个 item
        # widget 的宽度同步到当前 viewport 宽度。
        self.list_widget.viewport().installEventFilter(self)
        layout.addWidget(self.list_widget, 1)

    def eventFilter(self, obj, event):
        if (obj is self.list_widget.viewport()
                and event.type() == QEvent.Type.Resize):
            QTimer.singleShot(0, self._sync_item_widths)
        return super().eventFilter(obj, event)

    def showEvent(self, event):
        super().showEvent(event)
        # 首次显示时滚动条可能刚开始出现，等布局稳定后再同步一次宽度
        QTimer.singleShot(0, self._sync_item_widths)

    def _sync_item_widths(self):
        """把每个结果项的宽度对齐到当前 viewport（滚动条出现后自动收窄）。"""
        lw = self.list_widget
        w = lw.viewport().width()
        if w <= 0:
            return
        for i in range(lw.count()):
            item = lw.item(i)
            widget = lw.itemWidget(item)
            if widget is None:
                continue
            widget.setFixedWidth(w)
            h = widget.sizeHint().height()
            if h <= 0:
                h = item.sizeHint().height() or 40
            item.setSizeHint(QSize(w, h))

    def set_keyword(self, keyword: str):
        self._keyword = keyword
        self.keyword_label.setText(f"搜索关键词：{keyword}")

    # ------------------------------------------------------------------
    def populate_results(self):
        self.list_widget.clear()

        for cmd in self.search_results.get("preset", []):
            self._add_command_item(cmd, "预设", True)

        for cmd in self.search_results.get("custom", []):
            self._add_command_item(cmd, "自定义", True)

        for cmd in self.search_results.get("adb_library", []):
            self._add_adb_library_item(cmd)

        QTimer.singleShot(0, self._sync_item_widths)

    def _add_command_item(self, cmd, cmd_type: str, can_execute: bool):
        item = QListWidgetItem()
        widget = self._build_command_widget(cmd, cmd_type, can_execute)
        item.setSizeHint(widget.sizeHint())
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, widget)

    def _build_command_widget(self, cmd, cmd_type: str, can_execute: bool) -> QWidget:
        widget = QWidget()
        widget.setObjectName("resultItem")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # 标题行
        name_label = QLabel(f"【{cmd_type}】{cmd.name}")
        name_label.setObjectName("itemTitle")
        f = QFont()
        f.setBold(True)
        name_label.setFont(f)
        layout.addWidget(name_label)

        if cmd.description:
            desc_label = QLabel(cmd.description)
            desc_label.setObjectName("itemDesc")
            desc_label.setWordWrap(True)
            layout.addWidget(desc_label)

        cmd_label = QLabel(f"命令：{cmd.command_text}")
        cmd_label.setObjectName("itemCommand")
        cmd_label.setWordWrap(True)
        cmd_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        layout.addWidget(cmd_label)

        # 按钮行
        btn_layout = QHBoxLayout()
        btn_layout.addStretch()

        if can_execute:
            exec_btn = QPushButton("执行")
            exec_btn.setObjectName("itemExecBtn")
            exec_btn.setIcon(qta.icon('fa6s.play', color='white'))
            exec_btn.setFixedHeight(28)
            exec_btn.setMinimumWidth(90)
            exec_btn.clicked.connect(lambda: self.execute_command.emit(cmd))
            btn_layout.addWidget(exec_btn)

        layout.addLayout(btn_layout)
        return widget

    def _add_adb_library_item(self, cmd: dict):
        item = QListWidgetItem()
        widget = self._build_adb_widget(cmd)
        item.setSizeHint(widget.sizeHint())
        self.list_widget.addItem(item)
        self.list_widget.setItemWidget(item, widget)

    def _build_adb_widget(self, cmd: dict) -> QWidget:
        widget = QWidget()
        widget.setObjectName("resultItem")
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(6)

        # 命令 + 分类
        head = QHBoxLayout()
        cmd_label = QLabel(cmd["command"])
        cmd_label.setObjectName("itemCommand")
        f = QFont()
        f.setFamily("Consolas")
        f.setBold(True)
        cmd_label.setFont(f)
        cmd_label.setWordWrap(True)
        cmd_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        head.addWidget(cmd_label, 1)

        cat_label = QLabel(f"[{cmd['category']}]")
        cat_label.setObjectName("itemCategory")
        cat_label.setAlignment(Qt.AlignmentFlag.AlignRight)
        head.addWidget(cat_label, 0)
        layout.addLayout(head)

        if cmd.get("description"):
            desc_label = QLabel(cmd["description"])
            desc_label.setObjectName("itemDesc")
            desc_label.setWordWrap(True)
            layout.addWidget(desc_label)

        btn_layout = QHBoxLayout()
        btn_layout.addStretch()
        copy_btn = QPushButton("复制")
        copy_btn.setObjectName("itemCopyBtn")
        # 复制按钮是白底中性按钮，图标跟随文字色（白图标在白底上等于隐形）
        copy_color = ('#DDE3EC' if self._theme_mode == ThemeMode.DARK
                      else '#2B313B')
        copy_btn.setIcon(qta.icon('fa6s.copy', color=copy_color))
        copy_btn.setFixedHeight(28)
        copy_btn.setMinimumWidth(90)
        copy_btn.clicked.connect(lambda: self.copy_command.emit(cmd["command"]))
        btn_layout.addWidget(copy_btn)
        layout.addLayout(btn_layout)

        return widget

    # ------------------------------------------------------------------
    def apply_theme(self, theme_mode: ThemeMode = None):
        if theme_mode is None:
            theme_mode = (ThemeMode.DARK
                          if Settings.get_theme_mode() == THEME_MODE_DARK
                          else ThemeMode.LIGHT)
        self._theme_mode = theme_mode

        if theme_mode == ThemeMode.DARK:
            bg = "#2d2d2d"
            text = "#eeeeee"
            sub_text = "#999999"
            cmd_text = "#90caf9"
            border = "#555"
            list_bg = "#232323"
            item_bg = "#2b2b2b"
            item_hover = "#333333"
            title_color = "#ffffff"
            cat_color = "#888888"
            exec_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5)"
            exec_hover = "#5C99FF"
            copy_bg = "#2A3038"
            copy_hover = "#343C46"
            # 滚动条与项目树 / 动作卡片区保持同一套色（2026-12-12）
            scroll_bg, scroll_handle, scroll_hover = "#3a3a3a", "#666666", "#888888"
        else:
            bg = "#ffffff"
            text = "#333333"
            sub_text = "#7f8c8d"
            cmd_text = "#2980b9"
            border = "#d0d0d0"
            list_bg = "#ffffff"
            item_bg = "#f8f9fa"
            item_hover = "#eef1f5"
            title_color = "#1a1a1a"
            cat_color = "#95a5a6"
            exec_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB)"
            exec_hover = "#2F6EEF"
            copy_bg = "#FFFFFF"
            copy_hover = "#F4F7FB"
            scroll_bg, scroll_handle, scroll_hover = "#e0e0e0", "#c0c0c0", "#a8a8a8"

        self.setStyleSheet(f"""
            QDialog {{
                background-color: {bg};
            }}
            QDialog QLabel#keywordLabel {{
                color: {title_color};
                font-size: 14px;
                font-weight: bold;
                background: transparent;
                padding: 4px 0;
            }}
            QDialog QListWidget#resultsList {{
                background-color: {list_bg};
                border: 1px solid {border};
                border-radius: 6px;
                outline: none;
                padding: 4px;
            }}
            QDialog QListWidget#resultsList::item {{
                background: transparent;
                border-bottom: 1px solid {border};
                padding: 0px;
            }}
            QDialog QListWidget#resultsList::item:selected {{
                background: {item_hover};
            }}
            /* 细滚动条：与项目树 / 动作卡片区统一 6px（2026-12-12 用户要求） */
            QDialog QListWidget#resultsList QScrollBar:vertical {{
                width: 6px;
                background: {scroll_bg};
                border-radius: 3px;
                margin: 0px;
            }}
            QDialog QListWidget#resultsList QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 24px;
            }}
            QDialog QListWidget#resultsList QScrollBar::handle:vertical:hover {{
                background: {scroll_hover};
            }}
            QDialog QListWidget#resultsList QScrollBar::add-line:vertical,
            QDialog QListWidget#resultsList QScrollBar::sub-line:vertical {{
                height: 0px;
            }}
            QDialog QListWidget#resultsList QScrollBar::add-page:vertical,
            QDialog QListWidget#resultsList QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QWidget#resultItem {{
                background: {item_bg};
                border-radius: 6px;
            }}
            QWidget#resultItem QLabel#itemTitle {{
                color: {title_color};
                font-size: 14px;
                background: transparent;
            }}
            QWidget#resultItem QLabel#itemDesc {{
                color: {sub_text};
                font-size: 12px;
                background: transparent;
            }}
            QWidget#resultItem QLabel#itemCommand {{
                color: {cmd_text};
                font-size: 12px;
                font-family: Consolas, monospace;
                background: transparent;
            }}
            QWidget#resultItem QLabel#itemCategory {{
                color: {cat_color};
                font-size: 11px;
                background: transparent;
            }}
            QWidget#resultItem QPushButton#itemExecBtn {{
                background: {exec_bg};
                color: white;
                border: 1px solid {'#2F6BE0' if theme_mode == ThemeMode.DARK else '#1D4FD7'};
                border-radius: 6px;
                font-size: 12px;
                font-weight: 500;
            }}
            QWidget#resultItem QPushButton#itemExecBtn:hover {{
                background-color: {exec_hover};
            }}
            QWidget#resultItem QPushButton#itemExecBtn:pressed {{
                background-color: {'#2F6BE0' if theme_mode == ThemeMode.DARK else '#1D4FD7'};
            }}
            QWidget#resultItem QPushButton#itemCopyBtn {{
                background-color: {copy_bg};
                color: {text};
                border: 1px solid {'#3C4552' if theme_mode == ThemeMode.DARK else '#D8DEE8'};
                border-radius: 6px;
                font-size: 12px;
                font-weight: 500;
            }}
            QWidget#resultItem QPushButton#itemCopyBtn:hover {{
                background-color: {copy_hover};
            }}
            QWidget#resultItem QPushButton#itemCopyBtn:pressed {{
                background-color: {'#232930' if theme_mode == ThemeMode.DARK else '#E9EFF8'};
            }}
        """)
        # 已生成的复制按钮也同步图标颜色（apply_theme 可能晚于 populate）
        copy_color = '#DDE3EC' if theme_mode == ThemeMode.DARK else '#2B313B'
        for btn in self.findChildren(QPushButton, "itemCopyBtn"):
            btn.setIcon(qta.icon('fa6s.copy', color=copy_color))