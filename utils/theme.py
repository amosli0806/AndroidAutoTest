# utils/theme.py
"""
主题管理模块
定义日间/夜间样式常量，并提供应用主题的统一接口
每个控件通过 objectName 精确定位，避免全局污染
"""
from enum import Enum
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QPalette, QColor
from PyQt6.QtWidgets import QWidget, QApplication


class ThemeMode(Enum):
    LIGHT = "light"
    DARK = "dark"
    SYSTEM = "system"


class Theme:
    """存放所有控件样式的字符串常量，每个控件独立"""

    # ---------- 全局调色板（QSS 管不到的原生控件用）----------
    # QMessageBox / QInputDialog / QFileDialog / QCalendarWidget 等内部绘制不看 QSS，
    # 只能靠 QApplication 的调色板跟随主题，键为 ThemeMode
    APP_PALETTE_COLORS = {
        ThemeMode.LIGHT: {
            QPalette.ColorRole.Window: "#f5f6fa",
            QPalette.ColorRole.WindowText: "#000000",
            QPalette.ColorRole.Base: "#ffffff",
            QPalette.ColorRole.AlternateBase: "#ebeef2",
            QPalette.ColorRole.Text: "#000000",
            QPalette.ColorRole.Button: "#f0f0f0",
            QPalette.ColorRole.ButtonText: "#000000",
            QPalette.ColorRole.BrightText: "#ff0000",
            QPalette.ColorRole.Highlight: "#1976d2",
            QPalette.ColorRole.HighlightedText: "#ffffff",
            QPalette.ColorRole.ToolTipBase: "#ffffff",
            QPalette.ColorRole.ToolTipText: "#000000",
            QPalette.ColorRole.PlaceholderText: "#9aa0a6",
            QPalette.ColorRole.Link: "#1565c0",
        },
        ThemeMode.DARK: {
            QPalette.ColorRole.Window: "#3c3c3c",
            QPalette.ColorRole.WindowText: "#eeeeee",
            QPalette.ColorRole.Base: "#2d2d2d",
            QPalette.ColorRole.AlternateBase: "#3a3a3a",
            QPalette.ColorRole.Text: "#eeeeee",
            QPalette.ColorRole.Button: "#3c3c3c",
            QPalette.ColorRole.ButtonText: "#eeeeee",
            QPalette.ColorRole.BrightText: "#ff5252",
            QPalette.ColorRole.Highlight: "#1976d2",
            QPalette.ColorRole.HighlightedText: "#ffffff",
            QPalette.ColorRole.ToolTipBase: "#3c3c3c",
            QPalette.ColorRole.ToolTipText: "#eeeeee",
            QPalette.ColorRole.PlaceholderText: "#8a8f98",
            QPalette.ColorRole.Link: "#64b5f6",
        },
    }

    APP_PALETTE_DISABLED_TEXT = {ThemeMode.LIGHT: "#a3a3a3", ThemeMode.DARK: "#6b6b6b"}

    # ---------- 基础通用样式（仅用于极少数全局控制，不建议使用）----------
    BASE_LIGHT = """
        QWidget { font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif; }
    """
    BASE_DARK = """
        QWidget { font-family: 'Segoe UI', 'Microsoft YaHei', sans-serif; }
    """

    # ---------- 主窗口 (objectName: MainWindow) ----------
    MAIN_WINDOW_LIGHT = """
        #MainWindow {
            background-color: #f5f6fa;
        }
        #MainWindow QToolBar {
            background-color: #f5f6fa;
            border: none;
            spacing: 1px;
        }
        #MainWindow QToolButton {
            border: none;
            border-radius: 3px;
            padding: 3px 1px;
            margin: 1px 2px;
        }
        #MainWindow QToolButton:hover {
            background-color: #e8edf2;
        }
        #MainWindow QToolButton:checked {
            background-color: #1976d2;
        }
        #MainWindow QStatusBar {
            background-color: #f5f6fa;
            color: #333;
        }

    """
    MAIN_WINDOW_DARK = """
        #MainWindow {
            background-color: #2c2c2c;
        }
        #MainWindow QToolBar {
            background-color: #2c2c2c;
            border: none;
            spacing: 1px;
        }
        #MainWindow QToolButton {
            border: none;
            border-radius: 3px;
            padding: 3px 1px;
            margin: 1px 2px;
        }
        #MainWindow QToolButton:hover {
            background-color: #3a3a3a;
        }
        #MainWindow QToolButton:checked {
            background-color: #90caf9;
        }
        #MainWindow QStatusBar {
            background-color: #2c2c2c;
            color: #eee;
        }

    """

    # ---------- 自动化编辑视图（容器，不直接设样式，其子控件各自独立）----------

    # ---------- 全局统一：所有下拉框的弹出面板样式 ----------
    # 各处下拉面板原先各写一套（有的干脆没写，用的是 Qt 默认样式），风格不一。
    # 这里统一成一份，由 utils.widget_helpers 应用到每个 QComboBox 的 view 上；
    # view 是弹出面板里最"靠近"的控件，QSS 优先级最高，能盖过对话框级别的规则。
    # 下拉弹出面板的底色。面板本体是 view（下面的 QSS 控制），但它外面还套着一个
    # QComboBoxPrivateContainer（Qt 的弹出窗口），那个容器不受 view 样式影响，底色
    # 可能取自全局调色板（浅色），夜间模式下会露出白边，所以这里单独给出底色，
    # 由 utils.widget_helpers 同步设到容器上。改下面 QSS 里的底色时这里要一起改。
    COMBO_POPUP_BG = {"light": "#ffffff", "dark": "#3c3c3c"}

    COMBO_POPUP_LIGHT = """
        QListView {
            background-color: #ffffff;
            color: #333333;
            /* 不加边框/圆角：弹出面板保持方角，和改之前的观感一致
               （之前 prepare_combo_view 里的 border:none 会盖掉各对话框自己写的圆角边框） */
            border: none;
            border-radius: 0px;
            outline: none;
            padding: 4px;
            margin: 0px;
        }
        QListView::item {
            background-color: #ffffff;
            color: #333333;
            min-height: 24px;
            padding: 4px 10px;
            margin: 1px 2px;
            border: none;
            border-radius: 4px;
        }
        QListView::item:selected {
            background-color: #1976d2;
            color: #ffffff;
        }
        /* 下拉弹窗的滚动条：原来没写规则，吃的是系统默认粗条
           （性能页「进程」下拉尤其明显，2026-12-13 用户反馈）。
           这里与项目树 / 动作卡片区统一成 6px 细条。 */
        QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 2px 0px;
        }
        QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 24px;
        }
        QScrollBar::handle:vertical:hover {
            background: #a8a8a8;
        }
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {
            height: 0px;
            border: none;
            background: none;
        }
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {
            background: none;
        }
    """
    COMBO_POPUP_DARK = """
        QListView {
            background-color: #3c3c3c;
            color: #eeeeee;
            /* 同亮色：不加边框/圆角，保持方角 */
            border: none;
            border-radius: 0px;
            outline: none;
            padding: 4px;
            margin: 0px;
        }
        QListView::item {
            background-color: #3c3c3c;
            color: #eeeeee;
            min-height: 24px;
            padding: 4px 10px;
            margin: 1px 2px;
            border: none;
            border-radius: 4px;
        }
        QListView::item:pressed {
            background-color: #3a3a3a;
            color: #ffffff;
        }
        QListView::item:selected {
            background-color: #1976d2;
            color: #ffffff;
        }
        /* 同亮色：下拉弹窗统一 6px 细滚动条 */
        QScrollBar:vertical {
            width: 6px;
            background: #3a3a3a;
            border-radius: 3px;
            margin: 2px 0px;
        }
        QScrollBar::handle:vertical {
            background: #666666;
            border-radius: 3px;
            min-height: 24px;
        }
        QScrollBar::handle:vertical:hover {
            background: #888888;
        }
        QScrollBar::add-line:vertical,
        QScrollBar::sub-line:vertical {
            height: 0px;
            border: none;
            background: none;
        }
        QScrollBar::add-page:vertical,
        QScrollBar::sub-page:vertical {
            background: none;
        }
    """

    # 项目树 (objectName: ProjectTreeView)
    PROJECT_TREE_LIGHT = """
        #ProjectTreeView {
            background-color: #e8eaed;
            border: none;
            border-radius: 6px;
            padding: 4px;
            outline: none;
        }
        #ProjectTreeView::item {
            height: 30px;
            color: #333;
            border: none;
            outline: none;
        }
        #ProjectTreeView::item:selected,
        #ProjectTreeView::item:selected:active,
        #ProjectTreeView::item:selected:!active,
        #ProjectTreeView::item:selected:focus {
            background-color: #d0e4f7;
            color: #1a1a1a;
            border: none;
            outline: none;
        }
        #ProjectTreeView::item:hover:!selected {
            background-color: #dfe2e6;
        }
        /* 这里刻意不写 ::branch 规则：只要给 ::branch 指定了任何属性
           （哪怕只是 background: transparent），Qt 就会接管分支列的绘制，
           从而不再画展开/折叠箭头 —— 「选中项目/功能模块后箭头消失」就是这个原因。
           选中行不出现蓝色色块靠 ProjectTreeView 构造里把 palette.Highlight 置透明。 */
        #ProjectTreeView QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
        }
        #ProjectTreeView QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #ProjectTreeView QScrollBar::add-line:vertical,
        #ProjectTreeView QScrollBar::sub-line:vertical {
            height: 0px;
        }
    """
    PROJECT_TREE_DARK = """
        #ProjectTreeView {
            background-color: rgba(60, 60, 60, 0.7);
            border: none;
            border-radius: 6px;
            padding: 4px;
            outline: none;
        }
        #ProjectTreeView::item {
            height: 30px;
            color: #eee;
            border: none;
            outline: none;
        }
        #ProjectTreeView::item:selected,
        #ProjectTreeView::item:selected:active,
        #ProjectTreeView::item:selected:!active,
        #ProjectTreeView::item:selected:focus {
            background-color: rgba(30, 58, 95, 0.85);
            color: #ffffff;
            border: none;
            outline: none;
        }
        /* 必须不透明：半透明色会被 QTreeView 的「缩进列 / 内容列」两个单元格
           以不同次数叠加，同一行会出现色差 */
        #ProjectTreeView::item:hover:!selected {
            background-color: #4a4a4a;
        }
        /* 同亮色主题：不写 ::branch 规则，否则展开/折叠箭头会被 Qt 接管后不画 */
        #ProjectTreeView QScrollBar:vertical {
            width: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
        }
        #ProjectTreeView QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #ProjectTreeView QScrollBar::add-line:vertical,
        #ProjectTreeView QScrollBar::sub-line:vertical {
            height: 0px;
        }
    """

    # 步骤列表 (objectName: StepListView)
    # 注意：滚动条样式由 StepListView._apply_scrollbar_style 单独设置，
    # 因为 QListWidget 的样式表里同时包含 ::item 和 QScrollBar 时，
    # 部分 Qt 版本会忽略 QScrollBar 规则。
    STEP_LIST_LIGHT = """
        #StepListView {
            background-color: transparent;
            border: none;
            outline: none;
            selection-background-color: transparent;
            selection-color: transparent;
        }
        #StepListView::item {
            background: transparent;
            background-color: transparent;
            border: none;
            padding: 0px;
            margin: 0px;
            outline: none;
        }
        #StepListView::item:selected,
        #StepListView::item:selected:active,
        #StepListView::item:selected:!active,
        #StepListView::item:selected:focus {
            background: transparent;
            background-color: transparent;
            border: none;
            outline: none;
            color: transparent;
        }
        #StepListView::item:hover,
        #StepListView::item:focus,
        #StepListView::item:pressed {
            background: transparent;
            background-color: transparent;
            border: none;
            outline: none;
        }
    """
    STEP_LIST_DARK = """
        #StepListView {
            background-color: transparent;
            border: none;
            outline: none;
            selection-background-color: transparent;
            selection-color: transparent;
        }
        #StepListView::item {
            background: transparent;
            background-color: transparent;
            border: none;
            padding: 0px;
            margin: 0px;
            outline: none;
        }
        #StepListView::item:selected,
        #StepListView::item:selected:active,
        #StepListView::item:selected:!active,
        #StepListView::item:selected:focus {
            background: transparent;
            background-color: transparent;
            border: none;
            outline: none;
            color: transparent;
        }
        #StepListView::item:hover,
        #StepListView::item:focus,
        #StepListView::item:pressed {
            background: transparent;
            background-color: transparent;
            border: none;
            outline: none;
        }
    """

    # 步骤卡片 (objectName: StepCard) - 卡片本身的样式在 StepCardWidget 中动态设置
    # 但是其内部子控件样式可以统一
    STEP_CARD_LIGHT = """
        QWidget#StepCard {
            background-color: white;
            border: 1px solid #d0d0d0;
            border-radius: 8px;
            margin: 1px 0px;
            padding: 2px;
        }
        /* 循环块头：比步骤卡片浅一档、带左侧色条，一眼看出它是个容器 */
        QWidget#LoopHeader {
            background-color: #EEF3FA;
            border: 1px solid #C7D8EC;
            border-left: 3px solid #4A7EBB;
            border-radius: 8px;
            margin: 4px 0px 2px 0px;
            padding: 1px;
        }
        QWidget#LoopHeader QLabel#LoopHeaderTitle {
            color: #2C4A6B;
            font-weight: 600;
            font-size: 12px;
        }
        QWidget#LoopHeader QLabel#LoopHeaderHint {
            color: #6B7C90;
            font-size: 11px;
        }
        QWidget#LoopHeader QSpinBox#LoopCountBox {
            background: white;
            border: 1px solid #C7D8EC;
            border-radius: 4px;
            color: #2C4A6B;
            padding: 1px 2px;
        }
        QWidget#LoopHeader QToolButton {
            border: none;
            background: transparent;
            color: #4A7EBB;
            font-size: 12px;
        }
        QWidget#LoopHeader QToolButton:hover {
            background: #DCE7F5;
            border-radius: 4px;
        }
        QWidget#LoopHeader QToolButton#LoopDissolveBtn {
            color: #6B7C90;
            padding: 1px 6px;
        }
        QWidget#LoopHeader QToolButton#LoopDissolveBtn:hover {
            color: #C0392B;
            background: #F7E7E7;
            border-radius: 4px;
        }
        QWidget#StepCard QLabel {
            color: #333;
        }
        QWidget#StepCard QLabel#StepCondBadge {
            background-color: #E8F5E9;
            color: #2E7D32;
            border-radius: 4px;
            padding: 2px 6px;
            font-size: 11px;
        }
        QWidget#StepCard QPushButton {
            border: none;
            background: transparent;
        }
        QWidget#StepCard QPushButton:hover {
            background-color: #f0f0f0;
        }
        QWidget#StepCard QPushButton:pressed {
            background-color: #e0e0e0;
        }
    """
    STEP_CARD_DARK = """
        QWidget#StepCard {
            background-color: #3c3c3c;
            border: 1px solid #555;
            border-radius: 8px;
            margin: 1px 0px;
            padding: 2px;
        }
        QWidget#LoopHeader {
            background-color: #2B3A4A;
            border: 1px solid #3E5470;
            border-left: 3px solid #5B87BF;
            border-radius: 8px;
            margin: 4px 0px 2px 0px;
            padding: 1px;
        }
        QWidget#LoopHeader QLabel#LoopHeaderTitle {
            color: #BFD4EC;
            font-weight: 600;
            font-size: 12px;
        }
        QWidget#LoopHeader QLabel#LoopHeaderHint {
            color: #8DA0B5;
            font-size: 11px;
        }
        QWidget#LoopHeader QSpinBox#LoopCountBox {
            background: #232C36;
            border: 1px solid #3E5470;
            border-radius: 4px;
            color: #BFD4EC;
            padding: 1px 2px;
        }
        QWidget#LoopHeader QToolButton {
            border: none;
            background: transparent;
            color: #8FB4DC;
            font-size: 12px;
        }
        QWidget#LoopHeader QToolButton:hover {
            background: #35485C;
            border-radius: 4px;
        }
        QWidget#LoopHeader QToolButton#LoopDissolveBtn {
            color: #8DA0B5;
            padding: 1px 6px;
        }
        QWidget#LoopHeader QToolButton#LoopDissolveBtn:hover {
            color: #E88A80;
            background: #4A2E2E;
            border-radius: 4px;
        }
        QWidget#StepCard QLabel {
            color: #eee;
        }
        QWidget#StepCard QLabel#StepCondBadge {
            background-color: #24382A;
            color: #8FD69B;
            border-radius: 4px;
            padding: 2px 6px;
            font-size: 11px;
        }
        QWidget#StepCard QPushButton {
            border: none;
            background: transparent;
        }
        QWidget#StepCard QPushButton:hover {
            background-color: #4a4a4a;
        }
        QWidget#StepCard QPushButton:pressed {
            background-color: #3a3a3a;
        }
    """

    # 动作卡片 (objectName: ActionCard)
    ACTION_CARD_LIGHT = """
        #ActionCard {
            background-color: rgba(240, 242, 245, 0.85);
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            margin-top: 6px;
            padding: 6px;
        }
        #ActionCard::title {
            color: #333;
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 5px;
        }
        #ActionCard QComboBox, #ActionCard QLineEdit, #ActionCard QSpinBox, #ActionCard QDoubleSpinBox, #ActionCard QLabel {
            font-size: 9pt;
            color: #333;
        }
        #ActionCard QComboBox {
            border: 1px solid #555;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: rgba(255, 255, 255, 0.9);
            outline: none;
        }
        #ActionCard QLineEdit, #ActionCard QSpinBox, #ActionCard QDoubleSpinBox {
            border: 1px solid #555;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: rgba(255, 255, 255, 0.9);
            outline: none;
        }
        #ActionCard QComboBox:focus, #ActionCard QLineEdit:focus, #ActionCard QSpinBox:focus, #ActionCard QDoubleSpinBox:focus {
            border-color: #1976d2;
        }
        #ActionCard QPushButton {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            border: 1px solid #1D4FD7;
            border-radius: 6px;
            padding: 2px;
            color: white;
        }
        #ActionCard QPushButton:hover {
            background: #2F6EEF;
        }
        #ActionCard QPushButton:pressed {
            background: #1D4FD7;
        }
    """

    ACTION_CARD_DARK = """
        #ActionCard {
            background-color: rgba(60, 60, 60, 0.85);
            border: 1px solid #555;
            border-radius: 6px;
            margin-top: 6px;
            padding: 6px;
        }
        #ActionCard::title {
            color: #eee;
            subcontrol-origin: margin;
            left: 10px;
            padding: 0 5px;
        }
        #ActionCard QComboBox, #ActionCard QLineEdit, #ActionCard QSpinBox, #ActionCard QDoubleSpinBox, #ActionCard QLabel {
            font-size: 9pt;
            color: #eee;
        }
        #ActionCard QComboBox {
            border: 1px solid #bbb;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: rgba(45, 45, 45, 0.9);
            color: #eee;
        }
        #ActionCard QLineEdit, #ActionCard QSpinBox, #ActionCard QDoubleSpinBox {
            border: 1px solid #bbb;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: rgba(45, 45, 45, 0.9);
            color: #eee;
        }
        #ActionCard QComboBox:focus, #ActionCard QLineEdit:focus, #ActionCard QSpinBox:focus, #ActionCard QDoubleSpinBox:focus {
            border-color: #90caf9;
        }
        #ActionCard QPushButton {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            border: 1px solid #2F6BE0;
            border-radius: 6px;
            padding: 2px;
            color: white;
        }
        #ActionCard QPushButton:hover {
            background: #5C99FF;
        }
        #ActionCard QPushButton:pressed {
            background: #2F6BE0;
        }
    """

    # ---------- 动作卡片滚动区 (objectName: ActionCardView) ----------
    ACTION_CARD_VIEW_LIGHT = """
        #ActionCardView {
            background: transparent;
            border: none;
        }
        /* 卡片列表的滚动容器：底色跟「动作卡片」分组区域保持一致（由分组决定），
           否则它会用调色板底色刷一层实色，比分组区域偏灰 */
        #ActionCardScrollContainer {
            background: transparent;
        }
        #ActionCardView QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
        }
        #ActionCardView QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #ActionCardView QScrollBar::add-line:vertical,
        #ActionCardView QScrollBar::sub-line:vertical {
            height: 0px;
        }
    """
    ACTION_CARD_VIEW_DARK = """
        #ActionCardView {
            background: transparent;
            border: none;
        }
        /* 同亮色：卡片列表容器透明，底色与壁纸透明度都跟随分组区域 */
        #ActionCardScrollContainer {
            background: transparent;
        }
        #ActionCardView QScrollBar:vertical {
            width: 6px;
            background: #3a3a3a;
            border-radius: 3px;
        }
        #ActionCardView QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #ActionCardView QScrollBar::add-line:vertical,
        #ActionCardView QScrollBar::sub-line:vertical {
            height: 0px;
        }
    """

    # ---------- 自动化编辑主区域组 (EditProjectGroup, EditStepGroup, EditActionGroup) ----------
    EDIT_GROUP_LIGHT = """
        QGroupBox {
            background-color: #ffffff;
            border: 1px solid #d0d0d0;
            border-radius: 8px;
            padding: 6px;
        }
        QGroupBox::title {
            color: #333;
        }
    """

    EDIT_GROUP_DARK = """
        QGroupBox {
            background-color: #191a1c;
            border: 1px solid #555;
            border-radius: 8px;
            padding: 6px;
        }
        QGroupBox::title {
            color: #ffffff;
        }
    """

    # ---------- 自动化执行视图 (ExecuteView) ----------
    EXECUTE_VIEW_LIGHT = """
        #ExecuteView {
            background-color: transparent;
            border: 1px solid #d0d0d0;
            border-radius: 12px;
            padding: 8px;
        }
        #ExecuteView QTreeView {
            padding: 4px;
            margin: 0px;
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            background-color: #e8eaed;
        }
        #ExecuteView QTreeView::item {
            height: 30px;
            min-height: 30px;
            max-height: 30px;
            color: #333;
        }
        #ExecuteView QTreeView::item:selected {
            background-color: #cfe3f7;
        }
    """
    EXECUTE_VIEW_DARK = """
        #ExecuteView {
            background-color: #191a1c;
            border: 1px solid #555;
            border-radius: 12px;
            padding: 8px;
        }
        #ExecuteView QTreeView {
            padding: 4px;
            margin: 0px;
            border: 1px solid #555;
            border-radius: 4px;
            background-color: #373737;
        }
        #ExecuteView QTreeView::item {
            height: 30px;
            min-height: 30px;
            max-height: 30px;
            color: #eee;
        }
        #ExecuteView QTreeView::item:selected {
            background-color: #1e3a5f;
        }
        #ExecuteView QLabel {
            color: #eee;
            background: transparent;
        }
    """
    # ---------- 日志视图 (LogsView) ----------
    LOGS_VIEW_LIGHT = """
        #LogsView {
            background-color: transparent;
            border: 1px solid #d0d0d0;
            border-radius: 12px;
            padding: 8px;
        }
        #LogsView QTextEdit {
            padding: 4px;
            border: none;
            background-color: transparent;
            color: #333;
            font-family: Consolas, monospace;
            font-size: 10pt;
        }
        #LogsView QLabel {
            color: #333;
            background: transparent;
        }
        #LogsView QComboBox, #LogsView QLineEdit {
            background-color: #ffffff;
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            padding: 2px 8px;
            color: #333;
            font-size: 12px;
        }
        #LogsView QComboBox:focus, #LogsView QLineEdit:focus {
            border-color: #1976d2;
        }
        #LogsView QComboBox QAbstractItemView {
            background-color: #ffffff;
            color: #333;
            selection-background-color: #e3f2fd;
            selection-color: #333;
        }
    """
    LOGS_VIEW_DARK = """
        #LogsView {
            background-color: #191a1c;
            border: 1px solid #555;
            border-radius: 12px;
        }
        #LogsView QTextEdit {
            padding: 4px;
            border: none;
            background-color: transparent;
            color: #eee;
            font-family: Consolas, monospace;
            font-size: 10pt;
        }
        #LogsView QLabel {
            color: #eee;
            background: transparent;
        }
        #LogsView QComboBox, #LogsView QLineEdit {
            background-color: #242528;
            border: 1px solid #555;
            border-radius: 4px;
            padding: 2px 8px;
            color: #eee;
            font-size: 12px;
        }
        #LogsView QComboBox:focus, #LogsView QLineEdit:focus {
            border-color: #64b5f6;
        }
        #LogsView QComboBox QAbstractItemView {
            background-color: #242528;
            color: #eee;
            selection-background-color: #37474f;
            selection-color: #eee;
        }
    """

    # ---------- 定时任务视图 (TaskView) ----------

    TASK_VIEW_LIGHT = """
        #TaskView {
            background-color: transparent;
            border: none;
            padding: 8px;
        }
        #TaskView QListWidget {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            background: #e8eaed;
            padding: 4px;
        }
        #TaskView QListWidget::item {
            padding: 0px;
            border-bottom: 1px solid #dfe1e5;
        }
        #TaskView QListWidget::item:selected {
            background-color: transparent;
        }
        #TaskView QListWidget QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 0px;
        }
        #TaskView QListWidget QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #TaskView QListWidget QScrollBar::add-line:vertical,
        #TaskView QListWidget QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #TaskView QListWidget QScrollBar::add-page:vertical,
        #TaskView QListWidget QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #TaskView QLabel { color: #333; }
        /* 宽度由执行区按当前字体现算后推过来（见 task_view.set_tool_btn_width），
           这里再写死 min-width 会把 setFixedWidth 盖掉 */
        #TaskView #taskAddBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            border: 1px solid #1D4FD7;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
        }
        #TaskView #taskAddBtn:hover { background: #2F6EEF; }
        #TaskView #taskAddBtn:pressed { background: #1D4FD7; }
        #TaskView #taskDeleteBtn {
            background: transparent;
            color: #D14343;
            border: 1px solid transparent;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
        }
        #TaskView #taskDeleteBtn:hover { background: #FDECEC; }
        #TaskView #taskDeleteBtn:pressed { background: #F8DCDC; }
        #TaskView #taskAddBtn:disabled, #TaskView #taskDeleteBtn:disabled {
            background-color: #EEF1F5;
            color: #9AA4B2;
            border-color: #E3E7EE;
        }
        #TaskView QCheckBox { color: #333; }
    """

    TASK_VIEW_DARK = """
        #TaskView {
            background-color: #191a1c;
            border: none;
            padding: 8px;
        }
        #TaskView QListWidget {
            border: 1px solid #555;
            border-radius: 6px;
            background: #373737;
            padding: 4px;
        }
        #TaskView QListWidget::item {
            padding: 0px;
            border-bottom: 1px solid #3a3a3a;
        }
        #TaskView QListWidget::item:selected {
            background-color: transparent;
        }
        #TaskView QListWidget QScrollBar:vertical {
            width: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
            margin: 0px;
        }
        #TaskView QListWidget QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #TaskView QListWidget QScrollBar::add-line:vertical,
        #TaskView QListWidget QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #TaskView QListWidget QScrollBar::add-page:vertical,
        #TaskView QListWidget QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #TaskView QLabel { color: #eee; }
        /* 宽度由执行区按当前字体现算后推过来（见 task_view.set_tool_btn_width），
           这里再写死 min-width 会把 setFixedWidth 盖掉 */
        #TaskView #taskAddBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            border: 1px solid #2F6BE0;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
        }
        #TaskView #taskAddBtn:hover { background: #5C99FF; }
        #TaskView #taskAddBtn:pressed { background: #2F6BE0; }
        #TaskView #taskDeleteBtn {
            background: transparent;
            color: #F08A8A;
            border: 1px solid transparent;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
        }
        #TaskView #taskDeleteBtn:hover { background: #3A2426; }
        #TaskView #taskDeleteBtn:pressed { background: #4A2A2D; }
        #TaskView #taskAddBtn:disabled, #TaskView #taskDeleteBtn:disabled {
            background-color: #22262C;
            color: #5C6572;
            border-color: #30363F;
        }
        #TaskView QCheckBox { color: #eee; }
    """

    # ---------- 元素管理器 (ElementManagerView) ----------
    ELEMENT_MANAGER_LIGHT = """
        #ElementManagerView {
            background-color: transparent;
        }
        #ElementManagerView QTableWidget {
            gridline-color: #d0d0d0;
            border: none;
            background-color: #e8eaed;
        }
        #ElementManagerView QTableWidget::item {
            border: none;
            background-color: #e8eaed;
            color: black;
        }
        #ElementManagerView QTableWidget::item:selected {
            background-color: #e3f2fd;
        }
        #ElementManagerView QTableCornerButton::section {
            background-color: #e8eaed;
            border: 1px solid #d0d0d0;
        }
        #ElementManagerView QHeaderView::section {
            background-color: #e8eaed;
            color: #333;
            border: 1px solid #d0d0d0;
            padding: 4px;
            font-weight: bold;
        }
        #ElementManagerView QPushButton {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            border: 1px solid #1D4FD7;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
            /* 64 而非 100：这一行的 5 个按钮各占 124px 会把页面最小宽度顶到 867，
               1366×768@150% 时可用宽只有 814。文字短（新增/编辑/删除/更多），
               64px 够用；「抓取界面」按文字自然撑开，不受影响 */
            min-width: 64px;
        }
        #ElementManagerView QPushButton:hover {
            background: #2F6EEF;
        }
        #ElementManagerView QPushButton:pressed {
            background: #1D4FD7;
        }
        #ElementManagerView QPushButton:disabled {
            background: #EEF1F5;
            color: #9AA4B2;
            border: 1px solid #E3E7EE;
        }
        #ElementManagerView QLineEdit, #ElementManagerView QComboBox {
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: white;
            color: #333;
        }
        #ElementManagerView QLineEdit:focus, #ElementManagerView QComboBox:focus {
            border-color: #1976d2;
        }
        #ElementManagerView QComboBox QAbstractItemView {
            background-color: white;
            color: #333;
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            selection-background-color: #1976d2;
            selection-color: white;
            outline: none;
            padding: 2px;
        }
        #ElementManagerView QComboBox QAbstractItemView::item {
            background-color: white;
            color: #333;
            min-height: 22px;
            padding: 2px 8px;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:hover {
            background-color: #1565c0;
            color: white;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:pressed {
            background-color: #0d47a1;
            color: white;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:selected {
            background-color: #1976d2;
            color: white;
        }
        #ElementManagerView QTableWidget QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-line:vertical,
        #ElementManagerView QTableWidget QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-page:vertical,
        #ElementManagerView QTableWidget QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #ElementManagerView QTableWidget QScrollBar:horizontal {
            height: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::handle:horizontal {
            background: #c0c0c0;
            border-radius: 3px;
            min-width: 20px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-line:horizontal,
        #ElementManagerView QTableWidget QScrollBar::sub-line:horizontal {
            height: 0px;
            width: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-page:horizontal,
        #ElementManagerView QTableWidget QScrollBar::sub-page:horizontal {
            background: transparent;
        }
    """
    ELEMENT_MANAGER_DARK = """
        #ElementManagerView {
            background-color: transparent;
        }
        #ElementManagerView QTableWidget {
            gridline-color: #555;
            border: none;
            background-color: #323232;
        }
        #ElementManagerView QTableWidget::item {
            border: none;
            background-color: #323232;
            color: #eee;
        }
        #ElementManagerView QTableWidget::item:selected {
            background-color: #1e3a5f;
        }
        #ElementManagerView QTableCornerButton::section {
            background-color: #3a3a3a;
            border: 1px solid #555;
        }
        #ElementManagerView QHeaderView::section {
            background-color: #3a3a3a;
            color: #eee;
            border: 1px solid #555;
            padding: 4px;
            font-weight: bold;
        }
        #ElementManagerView QPushButton {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            border: 1px solid #2F6BE0;
            padding: 5px 12px;
            border-radius: 6px;
            font-weight: 500;
            /* 64 而非 100：这一行的 5 个按钮各占 124px 会把页面最小宽度顶到 867，
               1366×768@150% 时可用宽只有 814。文字短（新增/编辑/删除/更多），
               64px 够用；「抓取界面」按文字自然撑开，不受影响 */
            min-width: 64px;
        }
        #ElementManagerView QPushButton:hover {
            background: #5C99FF;
        }
        #ElementManagerView QPushButton:pressed {
            background: #2F6BE0;
        }
        #ElementManagerView QPushButton:disabled {
            background: #22262C;
            color: #5C6572;
            border: 1px solid #30363F;
        }
        #ElementManagerView QLineEdit, #ElementManagerView QComboBox {
            border: 1px solid #555;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: #3c3c3c;
            color: #eee;
        }
        #ElementManagerView QLineEdit:focus, #ElementManagerView QComboBox:focus {
            border-color: #90caf9;
        }
        #ElementManagerView QComboBox QAbstractItemView {
            background-color: #3c3c3c;
            color: #eee;
            border: 1px solid #555;
            border-radius: 4px;
            selection-background-color: #90caf9;
            selection-color: #1e1e1e;
            outline: none;
            padding: 2px;
        }
        #ElementManagerView QComboBox QAbstractItemView::item {
            background-color: #3c3c3c;
            color: #eee;
            min-height: 22px;
            padding: 2px 8px;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:hover {
            background-color: #64b5f6;
            color: #1e1e1e;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:pressed {
            background-color: #42a5f5;
            color: #1e1e1e;
        }
        #ElementManagerView QComboBox QAbstractItemView::item:selected {
            background-color: #90caf9;
            color: #1e1e1e;
        }
        #ElementManagerView QTableWidget QScrollBar:vertical {
            width: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
            margin: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-line:vertical,
        #ElementManagerView QTableWidget QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-page:vertical,
        #ElementManagerView QTableWidget QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #ElementManagerView QTableWidget QScrollBar:horizontal {
            height: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
            margin: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::handle:horizontal {
            background: #666;
            border-radius: 3px;
            min-width: 20px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-line:horizontal,
        #ElementManagerView QTableWidget QScrollBar::sub-line:horizontal {
            height: 0px;
            width: 0px;
        }
        #ElementManagerView QTableWidget QScrollBar::add-page:horizontal,
        #ElementManagerView QTableWidget QScrollBar::sub-page:horizontal {
            background: transparent;
        }
    """

    # ---------- 帮助视图 (HelpView) ----------
    HELP_VIEW_LIGHT = """
        #HelpView {
            background-color: transparent;
            border: 1px solid #d0d0d0;
            border-radius: 8px;
            padding: 4px;
        }
        #HelpView QTreeView {
            background-color: transparent;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item {
            height: 30px;
            color: #333;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item:selected,
        #HelpView QTreeView::item:selected:active,
        #HelpView QTreeView::item:selected:!active,
        #HelpView QTreeView::item:selected:focus {
            background-color: #d0e4f7;
            color: #1a1a1a;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item:hover:!selected {
            background-color: #dfe2e6;
        }
        /* 这里刻意不写 ::branch 规则，否则展开/折叠箭头会被 Qt 接管后不画
           （帮助中心的箭头消失就是这个原因），分支列的色块由 palette 兜底 */
        #HelpView QTreeView QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 0px;
        }
        #HelpView QTreeView QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #HelpView QTreeView QScrollBar::add-line:vertical,
        #HelpView QTreeView QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #HelpView QTreeView QScrollBar::add-page:vertical,
        #HelpView QTreeView QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #HelpView QTextEdit {
            border: none;
            background: transparent;
            color: #333;
            padding: 20px 24px;
            font-size: 14px;
            line-height: 1.8;
        }
        #HelpView QTextEdit QScrollBar:vertical {
            width: 6px;
            background: #e0e0e0;
            border-radius: 3px;
            margin: 0px;
        }
        #HelpView QTextEdit QScrollBar::handle:vertical {
            background: #c0c0c0;
            border-radius: 3px;
            min-height: 20px;
        }
        #HelpView QTextEdit QScrollBar::add-line:vertical,
        #HelpView QTextEdit QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #HelpView QTextEdit QScrollBar::add-page:vertical,
        #HelpView QTextEdit QScrollBar::sub-page:vertical {
            background: transparent;
        }
    """

    HELP_VIEW_DARK = """
        #HelpView {
            background-color: transparent;
            border: 1px solid #555;
            border-radius: 8px;
            padding: 4px;
        }
        #HelpView QTreeView {
            background-color: transparent;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item {
            height: 30px;
            color: #eee;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item:selected,
        #HelpView QTreeView::item:selected:active,
        #HelpView QTreeView::item:selected:!active,
        #HelpView QTreeView::item:selected:focus {
            background-color: #1e3a5f;
            color: #ffffff;
            border: none;
            outline: none;
        }
        #HelpView QTreeView::item:hover:!selected {
            background-color: rgba(74, 74, 74, 0.6);
        }
        /* 同上：不写 ::branch 规则，否则展开/折叠箭头不画 */
        #HelpView QTreeView QScrollBar:vertical {
            width: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
            margin: 0px;
        }
        #HelpView QTreeView QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #HelpView QTreeView QScrollBar::add-line:vertical,
        #HelpView QTreeView QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #HelpView QTreeView QScrollBar::add-page:vertical,
        #HelpView QTreeView QScrollBar::sub-page:vertical {
            background: transparent;
        }
        #HelpView QTextEdit {
            border: none;
            background: transparent;
            color: #eee;
            padding: 20px 24px;
            font-size: 14px;
            line-height: 1.8;
        }
        #HelpView QTextEdit QScrollBar:vertical {
            width: 6px;
            background: rgba(58, 58, 58, 0.5);
            border-radius: 3px;
            margin: 0px;
        }
        #HelpView QTextEdit QScrollBar::handle:vertical {
            background: #666;
            border-radius: 3px;
            min-height: 20px;
        }
        #HelpView QTextEdit QScrollBar::add-line:vertical,
        #HelpView QTextEdit QScrollBar::sub-line:vertical {
            height: 0px;
            width: 0px;
        }
        #HelpView QTextEdit QScrollBar::add-page:vertical,
        #HelpView QTextEdit QScrollBar::sub-page:vertical {
            background: transparent;
        }
    """

    # ---------- 各种对话框 ----------
    # 确认删除对话框 (ConfirmDeleteDialog) - objectName: ConfirmDeleteDialog
    CONFIRM_DELETE_LIGHT = """
        #ConfirmDeleteDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #ConfirmDeleteDialog QLabel {
            color: #2B313B;
        }
        #ConfirmDeleteDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
            /* 尺寸必须写死。弹窗的 parent 是某个页面，页面的通用
               「#XxxView QPushButton { min-height: 24px }」会顺着父链漏进来
               （弹窗也是它的子控件），把 34px 的按钮压成 24px —— 两个按钮还会
               因为各自的 border/padding 不同而高度不一致（2026-11-01 用户反馈）。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn {
            background-color: #FFFFFF;
            border: 1px solid #D8DEE8;
            color: #2B313B;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn:hover {
            background-color: #F4F7FB;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn:pressed {
            background-color: #E9EFF8;
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EB6C6C, stop:1 #CC3E3E);
            color: white;
            border: 1px solid #AC3030;
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn:hover {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F07A7A, stop:1 #D64A4A);
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #C43A3A, stop:1 #A93030);
        }
    """
    CONFIRM_DELETE_DARK = """
        #ConfirmDeleteDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #ConfirmDeleteDialog QLabel {
            color: #eee;
        }
        #ConfirmDeleteDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
            /* 尺寸必须写死。弹窗的 parent 是某个页面，页面的通用
               「#XxxView QPushButton { min-height: 24px }」会顺着父链漏进来
               （弹窗也是它的子控件），把 34px 的按钮压成 24px —— 两个按钮还会
               因为各自的 border/padding 不同而高度不一致（2026-11-01 用户反馈）。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn {
            background-color: #2A3038;
            color: #DDE3EC;
            border: 1px solid #3C4552;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn:hover {
            background-color: #343C46;
        }
        #ConfirmDeleteDialog QPushButton#cancelBtn:pressed {
            background-color: #232930;
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #E66F6F, stop:1 #C54444);
            color: white;
            border: 1px solid #9F3333;
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn:hover {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EF7E7E, stop:1 #D15454);
        }
        #ConfirmDeleteDialog QPushButton#confirmBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #BA3D3D, stop:1 #9F3131);
        }
    """

    # 输入对话框 (InputDialog) - objectName: InputDialog
    INPUT_DIALOG_LIGHT = """
        #InputDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #InputDialog QLabel {
            color: #2B313B;
        }
        #InputDialog QLineEdit {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            padding: 8px 12px;
            font-size: 14px;
            background-color: #f8f9fa;
            color: #2B313B;
        }
        #InputDialog QLineEdit:focus {
            border-color: #2563EB;
            background-color: white;
        }
        #InputDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
            /* 同 ConfirmDeleteDialog：挡住父页面通用按钮样式漏进来的 min-height */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
        }
        #InputDialog QPushButton#cancelBtn {
            background-color: #FFFFFF;
            border: 1px solid #D8DEE8;
            color: #2B313B;
        }
        #InputDialog QPushButton#cancelBtn:hover {
            background-color: #F4F7FB;
        }
        #InputDialog QPushButton#cancelBtn:pressed {
            background-color: #E9EFF8;
        }
        #InputDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #InputDialog QPushButton#confirmBtn:hover {
            background: #2F6EEF;
        }
        #InputDialog QPushButton#confirmBtn:pressed {
            background: #1D4FD7;
        }
    """
    INPUT_DIALOG_DARK = """
        #InputDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #InputDialog QLabel {
            color: #eee;
        }
        #InputDialog QLineEdit {
            border: 1px solid #555;
            border-radius: 6px;
            padding: 8px 12px;
            font-size: 14px;
            background-color: #2d2d2d;
            color: #eee;
        }
        #InputDialog QLineEdit:focus {
            border-color: #6EA8FF;
            background-color: #3c3c3c;
        }
        #InputDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
            /* 同 ConfirmDeleteDialog：挡住父页面通用按钮样式漏进来的 min-height */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
        }
        #InputDialog QPushButton#cancelBtn {
            background-color: #2A3038;
            color: #DDE3EC;
            border: 1px solid #3C4552;
        }
        #InputDialog QPushButton#cancelBtn:hover {
            background-color: #343C46;
        }
        #InputDialog QPushButton#cancelBtn:pressed {
            background-color: #232930;
        }
        #InputDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
        }
        #InputDialog QPushButton#confirmBtn:hover {
            background: #5C99FF;
        }
        #InputDialog QPushButton#confirmBtn:pressed {
            background: #2F6BE0;
        }
    """

    # 警告对话框 (WarningDialog) - objectName: WarningDialog
    WARNING_DIALOG_LIGHT = """
        #WarningDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #WarningDialog QLabel {
            color: #2B313B;
        }
        #WarningDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #WarningDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            /* 尺寸写死：弹窗 parent 是页面，页面 QSS 的通用 min/max-height
               会顺着父链漏进弹窗，把按钮压成 20 来像素（2026-11-21 用户实测尺寸被压回默认）。ConfirmDeleteDialog 同样处理过。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
            font-size: 14px;
            font-weight: 600;
            border-radius: 6px;
        }
        #WarningDialog QPushButton#okBtn:hover {
            background: #2F6EEF;
        }
        #WarningDialog QPushButton#okBtn:pressed {
            background: #1D4FD7;
        }
    """
    WARNING_DIALOG_DARK = """
        #WarningDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #WarningDialog QLabel {
            color: #eee;
        }
        #WarningDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #WarningDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            /* 尺寸写死：弹窗 parent 是页面，页面 QSS 的通用 min/max-height
               会顺着父链漏进弹窗，把按钮压成 20 来像素（2026-11-21 用户实测尺寸被压回默认）。ConfirmDeleteDialog 同样处理过。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
            font-size: 14px;
            font-weight: 600;
            border-radius: 6px;
        }
        #WarningDialog QPushButton#okBtn:hover {
            background: #5C99FF;
        }
        #WarningDialog QPushButton#okBtn:pressed {
            background: #2F6BE0;
        }
    """

    # 错误对话框 (ErrorDialog) - objectName: ErrorDialog
    ERROR_DIALOG_LIGHT = """
        #ErrorDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #ErrorDialog QLabel {
            color: #2B313B;
        }
        #ErrorDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ErrorDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            /* 尺寸写死：弹窗 parent 是页面，页面 QSS 的通用 min/max-height
               会顺着父链漏进弹窗，把按钮压成 20 来像素（2026-11-21 用户实测尺寸被压回默认）。ConfirmDeleteDialog 同样处理过。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
            font-size: 14px;
            font-weight: 600;
            border-radius: 6px;
        }
        #ErrorDialog QPushButton#okBtn:hover {
            background: #2F6EEF;
        }
        #ErrorDialog QPushButton#okBtn:pressed {
            background: #1D4FD7;
        }
    """
    ERROR_DIALOG_DARK = """
        #ErrorDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #ErrorDialog QLabel {
            color: #eee;
        }
        #ErrorDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ErrorDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            /* 尺寸写死：弹窗 parent 是页面，页面 QSS 的通用 min/max-height
               会顺着父链漏进弹窗，把按钮压成 20 来像素（2026-11-21 用户实测尺寸被压回默认）。ConfirmDeleteDialog 同样处理过。 */
            min-height: 34px;
            max-height: 34px;
            min-width: 100px;
            max-width: 100px;
            padding: 0px;
            font-size: 14px;
            font-weight: 600;
            border-radius: 6px;
        }
        #ErrorDialog QPushButton#okBtn:hover {
            background: #5C99FF;
        }
        #ErrorDialog QPushButton#okBtn:pressed {
            background: #2F6BE0;
        }
    """


    # 通用问题询问对话框 (QuestionDialog) - objectName: QuestionDialog
    QUESTION_DIALOG_LIGHT = """
        #QuestionDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #QuestionDialog QLabel {
            color: #2B313B;
        }
        #QuestionDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #QuestionDialog QPushButton#cancelBtn {
            background-color: #FFFFFF;
            border: 1px solid #D8DEE8;
            color: #2B313B;
        }
        #QuestionDialog QPushButton#cancelBtn:hover {
            background-color: #F4F7FB;
        }
        #QuestionDialog QPushButton#cancelBtn:pressed {
            background-color: #E9EFF8;
        }
        #QuestionDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #QuestionDialog QPushButton#confirmBtn:hover {
            background: #2F6EEF;
        }
        #QuestionDialog QPushButton#confirmBtn:pressed {
            background: #1D4FD7;
        }
        #QuestionDialog QPushButton#dangerBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EB6C6C, stop:1 #CC3E3E);
            color: white;
            border: 1px solid #AC3030;
        }
        #QuestionDialog QPushButton#dangerBtn:hover {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F07A7A, stop:1 #D64A4A);
        }
        #QuestionDialog QPushButton#dangerBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #C43A3A, stop:1 #A93030);
        }
    """
    QUESTION_DIALOG_DARK = """
        #QuestionDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #QuestionDialog QLabel {
            color: #eee;
        }
        #QuestionDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #QuestionDialog QPushButton#cancelBtn {
            background-color: #2A3038;
            color: #DDE3EC;
            border: 1px solid #3C4552;
        }
        #QuestionDialog QPushButton#cancelBtn:hover {
            background-color: #343C46;
        }
        #QuestionDialog QPushButton#cancelBtn:pressed {
            background-color: #232930;
        }
        #QuestionDialog QPushButton#confirmBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
        }
        #QuestionDialog QPushButton#confirmBtn:hover {
            background: #5C99FF;
        }
        #QuestionDialog QPushButton#confirmBtn:pressed {
            background: #2F6BE0;
        }
        #QuestionDialog QPushButton#dangerBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #E66F6F, stop:1 #C54444);
            color: white;
            border: 1px solid #9F3333;
        }
        #QuestionDialog QPushButton#dangerBtn:hover {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EF7E7E, stop:1 #D15454);
        }
        #QuestionDialog QPushButton#dangerBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #BA3D3D, stop:1 #9F3131);
        }
    """
    # ---------- 设置对话框 (SettingsDialog) ----------
    SETTINGS_DIALOG_LIGHT = """
        #SettingsDialog {
            background-color: white;
        }
        #SettingsDialog QLabel {
            color: #333;
        }
        #SettingsDialog QLineEdit, #SettingsDialog QComboBox, #SettingsDialog QSlider {
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: white;
            color: #333;
        }
        #SettingsDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #SettingsDialog QPushButton#browseBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #SettingsDialog QPushButton#browseBtn:hover {
            background: #2F6EEF;
        }
        #SettingsDialog QPushButton#browseBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
        }
        #SettingsDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #SettingsDialog QPushButton#okBtn:hover {
            background: #2F6EEF;
        }
        #SettingsDialog QPushButton#okBtn:pressed {
            background: #1D4FD7;
        }
        #SettingsDialog QPushButton#cancelBtn {
            background-color: #f0f0f0;
            color: #333;
        }
        #SettingsDialog QPushButton#cancelBtn:hover {
            background-color: #e0e0e0;
        }
        #SettingsDialog QPushButton#cancelBtn:pressed {
            background-color: #d0d0d0;
        }
    """
    SETTINGS_DIALOG_DARK = """
        #SettingsDialog {
            background-color: #2d2d2d;
        }
        #SettingsDialog QLabel {
            color: #eee;
        }
        #SettingsDialog QLineEdit, #SettingsDialog QComboBox, #SettingsDialog QSlider {
            border: 1px solid #555;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: #3c3c3c;
            color: #eee;
        }
        #SettingsDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #SettingsDialog QPushButton#browseBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #SettingsDialog QPushButton#browseBtn:hover {
            background: #2F6EEF;
        }
        #SettingsDialog QPushButton#browseBtn:pressed {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
        }
        #SettingsDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
        }
        #SettingsDialog QPushButton#okBtn:hover {
            background: #2F6EEF;
        }
        #SettingsDialog QPushButton#okBtn:pressed {
            background: #1D4FD7;
        }
        #SettingsDialog QPushButton#cancelBtn {
            background-color: #555;
            color: #eee;
        }
        #SettingsDialog QPushButton#cancelBtn:hover {
            background-color: #666;
        }
        #SettingsDialog QPushButton#cancelBtn:pressed {
            background-color: #555;
        }
    """

    # ---------- 元素选择对话框 (ElementSelectorDialog) ----------
    ELEMENT_SELECTOR_LIGHT = """
        #ElementSelectorDialog {
            background-color: white;
        }
        #ElementSelectorDialog QTableWidget {
            background-color: white;
            gridline-color: #d0d0d0;
            border: 1px solid #d0d0d0;
        }
        #ElementSelectorDialog QTableWidget::item {
            color: #333;
        }
        #ElementSelectorDialog QHeaderView::section {
            background-color: #f5f6fa;
            color: #333;
            border: 1px solid #d0d0d0;
        }
        #ElementSelectorDialog QLineEdit, #ElementSelectorDialog QComboBox {
            border: 1px solid #d0d0d0;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: white;
            color: #333;
        }
        #ElementSelectorDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ElementSelectorDialog QPushButton#selectBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            border: 1px solid #1D4FD7;
        }
        #ElementSelectorDialog QPushButton#selectBtn:hover {
            background: #2F6EEF;
        }
        #ElementSelectorDialog QPushButton#selectBtn:pressed {
            background: #1D4FD7;
        }
        #ElementSelectorDialog QPushButton#cancelBtn {
            background-color: #f0f0f0;
            color: #333;
        }
        #ElementSelectorDialog QPushButton#cancelBtn:hover {
            background-color: #e0e0e0;
        }
        #ElementSelectorDialog QPushButton#cancelBtn:pressed {
            background-color: #d0d0d0;
        }
    """
    ELEMENT_SELECTOR_DARK = """
        #ElementSelectorDialog {
            background-color: #2d2d2d;
        }
        #ElementSelectorDialog QTableWidget {
            background-color: #2d2d2d;
            gridline-color: #555;
            border: 1px solid #555;
        }
        #ElementSelectorDialog QTableWidget::item {
            color: #eee;
        }
        #ElementSelectorDialog QHeaderView::section {
            background-color: #3a3a3a;
            color: #eee;
            border: 1px solid #555;
        }
        #ElementSelectorDialog QLineEdit, #ElementSelectorDialog QComboBox {
            border: 1px solid #555;
            border-radius: 4px;
            padding: 4px 6px;
            background-color: #3c3c3c;
            color: #eee;
        }
        #ElementSelectorDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ElementSelectorDialog QPushButton#selectBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            border: 1px solid #2F6BE0;
        }
        #ElementSelectorDialog QPushButton#selectBtn:hover {
            background: #5C99FF;
        }
        #ElementSelectorDialog QPushButton#selectBtn:pressed {
            background: #2F6BE0;
        }
        #ElementSelectorDialog QPushButton#cancelBtn {
            background-color: #555;
            color: #eee;
        }
        #ElementSelectorDialog QPushButton#cancelBtn:hover {
            background-color: #666;
        }
        #ElementSelectorDialog QPushButton#cancelBtn:pressed {
            background-color: #555;
        }
    """

    # ---------- 编辑任务对话框 (TaskEditDialog) ----------
    TASK_EDIT_DIALOG_LIGHT = """
        #TaskEditDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #TaskEditDialog QLabel {
            color: #333;
        }
        #TaskEditDialog QLineEdit, #TaskEditDialog QComboBox, #TaskEditDialog QDateTimeEdit, #TaskEditDialog QSpinBox {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: white;
            color: #333;
        }
        #TaskEditDialog QLineEdit:focus, #TaskEditDialog QComboBox:focus, #TaskEditDialog QDateTimeEdit:focus, #TaskEditDialog QSpinBox:focus {
            border-color: #1976d2;
        }
        #TaskEditDialog QRadioButton {
            color: #333;
            /* 不设透明底时，暗色主题下原生指示器会被样式填成白底圆点，看不见圆环 */
            background: transparent;
        }
        #TaskEditDialog QRadioButton:checked {
            color: #1976d2;
            font-weight: 600;
        }
        #TaskEditDialog QCheckBox {
            color: #333;
        }
        #TaskEditDialog QComboBox QAbstractItemView {
            background-color: white;
            color: #333;
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            selection-background-color: #1976d2;
            selection-color: white;
            outline: none;
            padding: 4px;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item {
            background-color: white;
            color: #333;
            min-height: 24px;
            padding: 4px 10px;
            margin: 1px 2px;
            border: none;
            border-radius: 4px;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item:hover {
            background-color: #e8f0fe;
            color: #1976d2;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item:selected {
            background-color: #1976d2;
            color: white;
        }
        #TaskEditDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #TaskEditDialog QPushButton#cancelBtn {
            background-color: #FFFFFF;
            color: #2B313B;
            border: 1px solid #D8DEE8;
        }
        #TaskEditDialog QPushButton#cancelBtn:hover {
            background-color: #F4F7FB;
        }
        #TaskEditDialog QPushButton#cancelBtn:pressed {
            background-color: #E9EFF8;
        }
        #TaskEditDialog QPushButton#saveBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            border: 1px solid #1D4FD7;
        }
        #TaskEditDialog QPushButton#saveBtn:hover {
            background: #2F6EEF;
        }
        #TaskEditDialog QPushButton#saveBtn:pressed {
            background: #1D4FD7;
        }
    """
    TASK_EDIT_DIALOG_DARK = """
        #TaskEditDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #TaskEditDialog QLabel {
            color: #eee;
        }
        #TaskEditDialog QLineEdit, #TaskEditDialog QComboBox, #TaskEditDialog QDateTimeEdit, #TaskEditDialog QSpinBox {
            border: 1px solid #555;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: #2d2d2d;
            color: #eee;
        }
        #TaskEditDialog QLineEdit:focus, #TaskEditDialog QComboBox:focus, #TaskEditDialog QDateTimeEdit:focus, #TaskEditDialog QSpinBox:focus {
            border-color: #90caf9;
        }
        #TaskEditDialog QRadioButton {
            color: #eee;
            /* 不设透明底时，暗色主题下原生指示器会被样式填成白底圆点，看不见圆环 */
            background: transparent;
        }
        #TaskEditDialog QRadioButton:checked {
            color: #90caf9;
            font-weight: 600;
        }
        #TaskEditDialog QCheckBox {
            color: #eee;
        }
        #TaskEditDialog QComboBox QAbstractItemView {
            background-color: #3c3c3c;
            color: #eee;
            border: 1px solid #555;
            border-radius: 6px;
            selection-background-color: #90caf9;
            selection-color: #1e1e1e;
            outline: none;
            padding: 4px;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item {
            background-color: #3c3c3c;
            color: #eee;
            min-height: 24px;
            padding: 4px 10px;
            margin: 1px 2px;
            border: none;
            border-radius: 4px;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item:hover {
            background-color: #64b5f6;
            color: #1e1e1e;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item:pressed {
            background-color: #42a5f5;
            color: #1e1e1e;
        }
        #TaskEditDialog QComboBox QAbstractItemView::item:selected {
            background-color: #90caf9;
            color: #1e1e1e;
        }
        #TaskEditDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #TaskEditDialog QPushButton#cancelBtn {
            background-color: #2A3038;
            color: #DDE3EC;
            border: 1px solid #3C4552;
        }
        #TaskEditDialog QPushButton#cancelBtn:hover {
            background-color: #343C46;
        }
        #TaskEditDialog QPushButton#cancelBtn:pressed {
            background-color: #232930;
        }
        #TaskEditDialog QPushButton#saveBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            border: 1px solid #2F6BE0;
        }
        #TaskEditDialog QPushButton#saveBtn:hover {
            background: #5C99FF;
        }
        #TaskEditDialog QPushButton#saveBtn:pressed {
            background: #2F6BE0;
        }
    """

    # ---------- 元素编辑对话框 (ElementEditDialog) ----------
    ELEMENT_EDIT_LIGHT = """
        #ElementEditDialog QFrame#container {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #ElementEditDialog QLabel {
            color: #333;
        }
        #ElementEditDialog QLineEdit, #ElementEditDialog QComboBox {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: #f8f9fa;
            color: #333;
        }
        #ElementEditDialog QLineEdit:focus, #ElementEditDialog QComboBox:focus {
            border-color: #1976d2;
            background-color: white;
        }

        #ElementEditDialog QComboBox QAbstractItemView {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            background-color: white;
            selection-background-color: #1976d2;
            selection-color: white;
            color: black;
            outline: none;
        }
        #ElementEditDialog QComboBox QAbstractItemView::item {
            padding: 5px 10px;
            color: black;
        }
        #ElementEditDialog QComboBox QAbstractItemView::item:hover {
            background-color: #e3f2fd;
            color: black;
        }
        #ElementEditDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ElementEditDialog QPushButton#cancelBtn {
            background-color: #FFFFFF;
            color: #2B313B;
            border: 1px solid #D8DEE8;
        }
        #ElementEditDialog QPushButton#cancelBtn:hover {
            background-color: #F4F7FB;
        }
        #ElementEditDialog QPushButton#cancelBtn:pressed {
            background-color: #E9EFF8;
        }
        #ElementEditDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
            color: white;
            border: 1px solid #1D4FD7;
        }
        #ElementEditDialog QPushButton#okBtn:hover {
            background: #2F6EEF;
        }
        #ElementEditDialog QPushButton#okBtn:pressed {
            background: #1D4FD7;
        }
    """
    ELEMENT_EDIT_DARK = """
        #ElementEditDialog QFrame#container {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #ElementEditDialog QLabel {
            color: #eee;
        }
        #ElementEditDialog QLineEdit, #ElementEditDialog QComboBox {
            border: 1px solid #555;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: #2d2d2d;
            color: #eee;
        }
        #ElementEditDialog QLineEdit:focus, #ElementEditDialog QComboBox:focus {
            border-color: #90caf9;
            background-color: #3c3c3c;
        }
        #ElementEditDialog QComboBox QAbstractItemView {
            border: 1px solid #555;
            border-radius: 6px;
            background-color: #3c3c3c;
            selection-background-color: #90caf9;
            selection-color: #1e1e1e;
            color: #eee;
            outline: none;
        }
        #ElementEditDialog QComboBox QAbstractItemView::item {
            padding: 5px 10px;
            color: #eee;
        }
        #ElementEditDialog QComboBox QAbstractItemView::item:hover {
            background-color: #1e3a5f;
            color: #eee;
        }
        #ElementEditDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
        #ElementEditDialog QPushButton#cancelBtn {
            background-color: #2A3038;
            color: #DDE3EC;
            border: 1px solid #3C4552;
        }
        #ElementEditDialog QPushButton#cancelBtn:hover {
            background-color: #343C46;
        }
        #ElementEditDialog QPushButton#cancelBtn:pressed {
            background-color: #232930;
        }
        #ElementEditDialog QPushButton#okBtn {
            background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5);
            color: white;
            border: 1px solid #2F6BE0;
        }
        #ElementEditDialog QPushButton#okBtn:hover {
            background: #5C99FF;
        }
        #ElementEditDialog QPushButton#okBtn:pressed {
            background: #2F6BE0;
        }
    """

    # ---------- 更新步骤对话框 (UpdateStepDialog) ----------
    UPDATE_STEP_DIALOG_LIGHT = """
        #UpdateStepDialog QFrame#updateStepContainer {
            background-color: white;
            border-radius: 12px;
            border: 1px solid #d0d0d0;
        }
        #UpdateStepDialog QLabel {
            color: #333;
        }
        #UpdateStepDialog QLineEdit,
        #UpdateStepDialog QComboBox,
        #UpdateStepDialog QSpinBox,
        #UpdateStepDialog QDoubleSpinBox {
            border: 1px solid #d0d0d0;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: white;
            color: #333;
        }
        #UpdateStepDialog QLineEdit:focus,
        #UpdateStepDialog QComboBox:focus,
        #UpdateStepDialog QSpinBox:focus,
        #UpdateStepDialog QDoubleSpinBox:focus {
            border-color: #1976d2;
        }
        #UpdateStepDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
    """
    UPDATE_STEP_DIALOG_DARK = """
        #UpdateStepDialog QFrame#updateStepContainer {
            background-color: #3c3c3c;
            border-radius: 12px;
            border: 1px solid #555;
        }
        #UpdateStepDialog QLabel {
            color: #eee;
        }
        #UpdateStepDialog QLineEdit,
        #UpdateStepDialog QComboBox,
        #UpdateStepDialog QSpinBox,
        #UpdateStepDialog QDoubleSpinBox {
            border: 1px solid #555;
            border-radius: 6px;
            padding: 6px 10px;
            font-size: 14px;
            background-color: #2d2d2d;
            color: #eee;
        }
        #UpdateStepDialog QLineEdit:focus,
        #UpdateStepDialog QComboBox:focus,
        #UpdateStepDialog QSpinBox:focus,
        #UpdateStepDialog QDoubleSpinBox:focus {
            border-color: #90caf9;
        }
        #UpdateStepDialog QPushButton {
            border: none;
            border-radius: 6px;
            font-size: 14px;
            font-weight: 600;
        }
    """

    # ---------- 应用主题的方法 ----------
    @classmethod
    def apply_theme_to_widget(cls, widget: QWidget, theme_mode: ThemeMode):
        """为单个控件应用主题样式（通过 objectName 匹配）"""
        if theme_mode == ThemeMode.DARK:
            # 根据控件类型或 objectName 选择暗色样式
            style = cls._get_dark_style(widget)
        else:
            style = cls._get_light_style(widget)
        if style is not None:
            widget.setStyleSheet(style)

        # 下拉框的弹出面板全应用统一一份样式（内部会在样式未变化时直接返回）
        try:
            from utils import widget_helpers
            widget_helpers.set_combo_popup_theme(theme_mode == ThemeMode.DARK)
        except Exception as e:
            print(f"[Theme] 统一下拉面板样式失败: {e}")

    @classmethod
    def _get_light_style(cls, widget):
        obj_name = widget.objectName()
        if obj_name == "MainWindow":
            return cls.MAIN_WINDOW_LIGHT
        elif obj_name == "ProjectTreeView":
            return cls.PROJECT_TREE_LIGHT
        elif obj_name == "StepListView":
            return cls.STEP_LIST_LIGHT
        elif obj_name == "ExecuteView":
            return cls.EXECUTE_VIEW_LIGHT
        elif obj_name == "LogsView":
            return cls.LOGS_VIEW_LIGHT
        elif obj_name == "TaskView":
            return cls.TASK_VIEW_LIGHT
        elif obj_name == "ElementManagerView":
            return cls.ELEMENT_MANAGER_LIGHT
        elif obj_name == "HelpView":
            return cls.HELP_VIEW_LIGHT
        elif obj_name == "ConfirmDeleteDialog":
            return cls.CONFIRM_DELETE_LIGHT
        elif obj_name == "InputDialog":
            return cls.INPUT_DIALOG_LIGHT
        elif obj_name == "WarningDialog":
            return cls.WARNING_DIALOG_LIGHT
        elif obj_name == "ErrorDialog":
            return cls.ERROR_DIALOG_LIGHT
        elif obj_name == "QuestionDialog":
            return cls.QUESTION_DIALOG_LIGHT
        elif obj_name == "SettingsDialog":
            return cls.SETTINGS_DIALOG_LIGHT
        elif obj_name == "ElementSelectorDialog":
            return cls.ELEMENT_SELECTOR_LIGHT
        elif obj_name == "TaskEditDialog":
            return cls.TASK_EDIT_DIALOG_LIGHT
        elif obj_name == "ElementEditDialog":
            return cls.ELEMENT_EDIT_LIGHT
        elif obj_name == "UpdateStepDialog":
            return cls.UPDATE_STEP_DIALOG_LIGHT
        elif obj_name == "ActionCard":
            return cls.ACTION_CARD_LIGHT
        elif obj_name == "ActionCardView":
            return cls.ACTION_CARD_VIEW_LIGHT
        elif obj_name in ("EditProjectGroup", "EditStepGroup", "EditActionGroup"):
            return cls.EDIT_GROUP_LIGHT
        # 对于未单独定义的控件，可返回 None（保持原样）
        return None

    @classmethod
    def _get_dark_style(cls, widget):
        obj_name = widget.objectName()
        if obj_name == "MainWindow":
            return cls.MAIN_WINDOW_DARK
        elif obj_name == "ProjectTreeView":
            return cls.PROJECT_TREE_DARK
        elif obj_name == "StepListView":
            return cls.STEP_LIST_DARK
        elif obj_name == "ExecuteView":
            return cls.EXECUTE_VIEW_DARK
        elif obj_name == "LogsView":
            return cls.LOGS_VIEW_DARK
        elif obj_name == "TaskView":
            return cls.TASK_VIEW_DARK
        elif obj_name == "ElementManagerView":
            return cls.ELEMENT_MANAGER_DARK
        elif obj_name == "HelpView":
            return cls.HELP_VIEW_DARK
        elif obj_name == "ConfirmDeleteDialog":
            return cls.CONFIRM_DELETE_DARK
        elif obj_name == "InputDialog":
            return cls.INPUT_DIALOG_DARK
        elif obj_name == "WarningDialog":
            return cls.WARNING_DIALOG_DARK
        elif obj_name == "ErrorDialog":
            return cls.ERROR_DIALOG_DARK
        elif obj_name == "QuestionDialog":
            return cls.QUESTION_DIALOG_DARK
        elif obj_name == "SettingsDialog":
            return cls.SETTINGS_DIALOG_DARK
        elif obj_name == "ElementSelectorDialog":
            return cls.ELEMENT_SELECTOR_DARK
        elif obj_name == "TaskEditDialog":
            return cls.TASK_EDIT_DIALOG_DARK
        elif obj_name == "ElementEditDialog":
            return cls.ELEMENT_EDIT_DARK
        elif obj_name == "UpdateStepDialog":
            return cls.UPDATE_STEP_DIALOG_DARK
        elif obj_name == "ActionCard":  # 修正：返回暗色样式
            return cls.ACTION_CARD_DARK
        elif obj_name == "ActionCardView":
            return cls.ACTION_CARD_VIEW_DARK
        elif obj_name in ("EditProjectGroup", "EditStepGroup", "EditActionGroup"):
            return cls.EDIT_GROUP_DARK
        return None

    @classmethod
    def apply_theme_to_all(cls, theme_mode: ThemeMode):
        """遍历所有顶层窗口，应用主题"""
        for widget in QApplication.topLevelWidgets():
            cls.apply_theme_to_widget(widget, theme_mode)
        # 对于非顶层但已设置 objectName 的对话框，可单独处理，但这里简化

    @classmethod
    def apply_app_palette(cls, theme_mode):
        """把深/浅色调色板应用到 QApplication

        只影响 QSS 覆盖不到的部分（原生弹窗、日历弹出面板、无样式控件），
        不会清掉全局样式表。由 MainWindow.apply_theme 在切换主题时调用。
        """
        app = QApplication.instance()
        if app is None:
            return

        key = ThemeMode.DARK if theme_mode == ThemeMode.DARK else ThemeMode.LIGHT
        palette = QPalette()
        for role, color in cls.APP_PALETTE_COLORS[key].items():
            palette.setColor(role, QColor(color))
        disabled = QColor(cls.APP_PALETTE_DISABLED_TEXT[key])
        for role in (QPalette.ColorRole.WindowText, QPalette.ColorRole.Text,
                     QPalette.ColorRole.ButtonText, QPalette.ColorRole.PlaceholderText):
            palette.setColor(QPalette.ColorGroup.Disabled, role, disabled)
        app.setPalette(palette)