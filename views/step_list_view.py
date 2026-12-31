# views/step_list_view.py
import os
import time

import qtawesome as qta
from PyQt6.QtWidgets import (QListWidget, QListWidgetItem, QWidget, QHBoxLayout,
                             QVBoxLayout, QLabel, QPushButton, QSizePolicy, QMenu,
                             QSpinBox, QToolButton, QApplication,
                             QAbstractItemView)
from PyQt6.QtCore import (pyqtSignal, Qt, QTimer, QSize, QPoint, QPointF, QEvent)
from PyQt6.QtGui import QResizeEvent, QPainter, QPen, QColor
from models.step_model import Step
from utils.icons import IconManager, menu_icon, MENU_PRIMARY, MENU_DANGER
from utils.flow_layout import FlowLayout
from utils.smooth_scroll import WHEEL_STEP_PX
from utils.theme import Theme, ThemeMode
from utils.settings import Settings
from utils.step_params import PARAM_LABELS, TYPE_NAMES

_QTA_ICON_CACHE = {}


def _qta_icon(name, color):
    """qtawesome 图标按 (name, color) 缓存：50+ 步重建时同一图标复用同一个 QIcon，
    避免每张卡重复构造/绘制图标（构造与主题刷新时都会调用）。"""
    key = (name, color)
    icon = _QTA_ICON_CACHE.get(key)
    if icon is None:
        icon = qta.icon(name, color=color)
        _QTA_ICON_CACHE[key] = icon
    return icon


class ParamChipLabel(QLabel):
    """参数 chip 专用 QLabel。
    覆写 sizeHint / minimumSizeHint，保证高度不低于 20px，
    否则 FlowLayout 会用 QLabel 的默认 sizeHint（不含 QSS padding/border），
    导致 chip 被压扁、圆角被裁切。"""

    MIN_HEIGHT = 20

    def sizeHint(self):
        s = super().sizeHint()
        s.setHeight(max(s.height(), self.MIN_HEIGHT))
        return s

    def minimumSizeHint(self):
        s = super().minimumSizeHint()
        s.setHeight(max(s.height(), self.MIN_HEIGHT))
        return s


class StepListView(QListWidget):
    # (源步骤 id, 目标步骤 id, 是否落在目标之后)
    step_dropped = pyqtSignal(int, int, bool)
    # 循环块操作：(结构下标, 新次数) / 结构下标
    loop_count_changed = pyqtSignal(int, int)
    loop_dissolve_requested = pyqtSignal(int)
    loop_duplicate_requested = pyqtSignal(int)   # 整块复制：结构下标
    loop_delete_requested = pyqtSignal(int)      # 整块删除：结构下标
    update_step = pyqtSignal(int)
    delete_step = pyqtSignal(int)
    delete_steps = pyqtSignal(list)     # 批量删除：选中步骤的 id 列表
    batch_edit_steps = pyqtSignal(list)  # 批量修改参数：选中步骤的 id 列表
    duplicate_step = pyqtSignal(int)
    save_as_template = pyqtSignal(list)   # 存为模板：选中步骤的 id（按列表顺序）
    insert_template = pyqtSignal(int)     # 插入模板：插入位置索引（-1 = 末尾）
    make_loop_requested = pyqtSignal(list)   # 包成循环：选中步骤的 id
    edit_condition = pyqtSignal(int)         # 编辑条件：步骤 id
    recording_state_changed = pyqtSignal(bool)

    # 卡片最小高度。单看「等待」（只有一行参数）比「滑动」矮一截，是兜底值偏小；
    # 取 64 让它和常见单行参数卡片齐平（2026-12-12 用户对比截图）。
    MIN_CARD_HEIGHT = 64

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("StepListView")
        # 列表内所有步骤卡片统一到的高度（0 = 还没算）；见 _unify_card_heights
        self._unified_card_height = 0
        self.element_controller = None
        self._current_steps = []
        self._all_steps = []
        self._filter_text = ""
        self._original_steps = []
        self._structure = None        # [步骤 id | LoopBlock]，None = 纯扁平
        self._steps_by_id = {}
        self._collapsed_loops = set()  # 折叠的块（按结构下标记）
        # 行号 → 步骤 id。结构态下列表里有块头行，行号与步骤顺序不再一一对应，
        # 拖拽落点必须靠这张表换算，不能拿行号当数据层下标
        self._row_to_step = {}
        self._current_theme = ThemeMode.LIGHT
        self._has_wallpaper = False
        self._refresh_timer = QTimer()
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh_visible_items)
        # 分批建卡：_rebuild 只同步建首屏若干张，其余排队由事件循环分帧补齐，
        # 50+ 步切换用例时不再一次性阻塞几百毫秒
        self._pending_cards = []        # [(item, step, indent_from, display_no)]
        self._pending_flash_ids = set()  # 还没建出来的卡先记着，建好时补闪
        self._materialize_timer = QTimer(self)
        self._materialize_timer.setSingleShot(True)
        self._materialize_timer.timeout.connect(self._on_materialize_timeout)
        # 自定义拖拽状态（见 _begin_drag / eventFilter / _finish_drag）
        self._drag_press_pos = None       # 刚按下时的全局坐标（尚未进入拖拽）
        self._drag_press_row = -1         # 按下的是哪一行
        self._drag_active = False
        self._drag_from_row = -1
        self._drag_from_step_id = None
        self._drag_target = None          # (row, step_id, after) / None
        self._drag_last_global = QPoint()  # 拖拽中最后一次鼠标全局坐标（滚轮时靠它重算落点）
        self._drag_source_widget = None
        self._drag_auto_timer = QTimer(self)   # 拖到上下边缘的自动滚动
        self._drag_auto_timer.setInterval(16)
        self._drag_auto_timer.timeout.connect(self._on_drag_auto_scroll)

        # 拖拽由本控件自己实现（_begin_drag + 应用级事件过滤器）：原生 QDrag 的
        # OLE 拖放循环会吞掉滚轮事件，拖动中没法用滚轮滚列表；长列表里想把步骤
        # 挪远只能干等边缘自动滚，很别扭。下面把 Qt 原生拖放关闭，避免两套打架。
        self.setDragEnabled(False)
        self.setAcceptDrops(False)
        self.setDragDropMode(QListWidget.DragDropMode.NoDragDrop)
        self.setDefaultDropAction(Qt.DropAction.MoveAction)
        # 多选模式（与项目树一致）：Ctrl 点选 / Shift 范围选 / Ctrl+A 全选，
        # 配合 Delete 键与右键菜单批量删除
        self.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.setSpacing(2)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 隐藏纵向滚动条但保留滚动能力（滚轮/触控板仍可滚动）
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        # 按像素滚动：与全局平滑滚轮（utils/smooth_scroll.py）的口径一致；
        # 拖拽中滚轮 / 边缘自动滚也按像素推进（默认 ScrollPerItem 的单位是"行"，
        # 84 像素会被当成 84 行直接滚到头）
        self.setVerticalScrollMode(
            QAbstractItemView.ScrollMode.ScrollPerPixel)
        # 注意：选中高亮清除 + 滚动条样式统一由 apply_theme 通过主题机制设置
        # 见 theme.py 的 STEP_LIST_LIGHT / STEP_LIST_DARK

        # 占位标签
        from utils.empty_state import make_empty_hint
        self.placeholder_label = make_empty_hint("请创建用例，添加步骤", self)

        self.verticalScrollBar().valueChanged.connect(self._on_scroll)
        self.currentItemChanged.connect(self._on_current_item_changed)
        # 选中态同步必须挂在 itemSelectionChanged：Qt 点击时先发 currentItemChanged
        # 后更新选择集，只挂 currentItemChanged 会让 selectedItems() 拿到上一次的
        # 选择，卡片选中态滞后一次点击（用户实测：点第二张卡时第一张才亮）
        self.itemSelectionChanged.connect(self._sync_selected_cards)
        # 初始化时直接应用一次滚动条样式（亮色），保证即使 apply_theme 未触发也有效
        self._apply_scrollbar_style(ThemeMode.LIGHT)
        # 初始化时也屏蔽选中高亮，防止第一次选中时露出 #1976d2
        self._disable_selection_highlight()

    def apply_theme(self, theme_mode: ThemeMode):
        Theme.apply_theme_to_widget(self, theme_mode)
        from utils.empty_state import sync_empty_hint
        sync_empty_hint(self.placeholder_label, theme_mode == ThemeMode.DARK)
        self._current_theme = theme_mode
        self._apply_scrollbar_style(theme_mode)
        self._disable_selection_highlight()
        path = Settings.get_wallpaper_path()
        self._has_wallpaper = bool(path and os.path.exists(path))

        # 直接清空步骤列表（不重建）
        self._clear_all_cards()

    def _clear_all_cards(self):
        """清空列表，彻底销毁所有 itemWidget"""
        if self._drag_active:
            self._end_drag()
        self._cancel_pending_cards()
        self.blockSignals(True)
        try:
            # 从后往前遍历，每处理一个就 takeItem 移除，避免索引错乱
            for i in range(self.count() - 1, -1, -1):
                item = self.takeItem(i)
                if item is None:
                    continue
                w = self.itemWidget(item)
                if w is not None:
                    # 关键：立即 hide，避免异步删除期间视觉残留
                    w.hide()
                    self.removeItemWidget(item)
                    w.setParent(None)
                    w.deleteLater()
                del item
            # 兜底再 clear 一次
            self.clear()
            self.setCurrentItem(None)
        finally:
            self.blockSignals(False)

        # 清空所有缓存数据，避免后续 refresh_steps 把旧卡片重建回来
        self._all_steps = []
        self._original_steps = []
        self._current_steps = []
        self._filter_text = ""

        # 显示占位提示
        self.placeholder_label.show()
        self.placeholder_label.setGeometry(self.viewport().rect())
        self.placeholder_label.raise_()

        self.viewport().update()
        self.update()
        self.repaint()

    def _cancel_pending_cards(self):
        """丢弃还没建完的占位队列（重建 / 清空时调用，防止旧 item 被复用）。"""
        timer = getattr(self, '_materialize_timer', None)
        if timer is not None:
            timer.stop()
        self._pending_cards = []
        self._pending_flash_ids = set()

    def _disable_selection_highlight(self):
        """从 palette 层面把选中高亮色和文字色改成透明，
        彻底避免 QListWidget 绘制 #1976d2 背景高亮"""
        from PyQt6.QtGui import QPalette, QColor
        pal = self.palette()
        # 用透明的颜色取代默认的 Highlight（#1976d2）
        pal.setColor(QPalette.ColorRole.Highlight, QColor(0, 0, 0, 0))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0, 0))
        # 应用到自身和 viewport
        self.setPalette(pal)
        vp = self.viewport()
        if vp is not None:
            vp.setPalette(pal)
            vp.setAutoFillBackground(False)

    def _apply_scrollbar_style(self, theme_mode: ThemeMode):
        """单独给垂直滚动条设置样式，并强制 Qt 重新应用"""
        if theme_mode == ThemeMode.DARK:
            sb_bg = "#3a3a3a"
            sb_handle = "#666"
            sb_handle_hover = "#888"
        else:
            sb_bg = "#e0e0e0"
            sb_handle = "#c0c0c0"
            sb_handle_hover = "#a0a0a0"

        sb = self.verticalScrollBar()
        if sb is None:
            return
        sb.setStyleSheet(f"""
            QScrollBar:vertical {{
                width: 6px;
                background: {sb_bg};
                border-radius: 3px;
                margin: 0px;
            }}
            QScrollBar::handle:vertical {{
                background: {sb_handle};
                border-radius: 3px;
                min-height: 20px;
            }}
            QScrollBar::handle:vertical:hover {{
                background: {sb_handle_hover};
            }}
            QScrollBar::add-line:vertical,
            QScrollBar::sub-line:vertical {{
                height: 0px;
                width: 0px;
                background: transparent;
                border: none;
            }}
            QScrollBar::add-page:vertical,
            QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            QScrollBar::up-arrow:vertical,
            QScrollBar::down-arrow:vertical {{
                background: transparent;
                border: none;
                width: 0px;
                height: 0px;
            }}
        """)
        # 关键：强制 Qt 重新应用样式表
        sb.style().unpolish(sb)
        sb.style().polish(sb)
        sb.update()
        sb.repaint()

    def _on_scroll(self, value):
        self._refresh_timer.start(50)

    def _refresh_visible_items(self):
        viewport = self.viewport()
        if not viewport:
            return
        # 还有没建出来的占位行：先把滚动到可见区域的补上，再按老逻辑刷新已建卡
        if self._pending_cards:
            self._materialize_visible_pending()
        rect = viewport.rect()
        for i in range(self.count()):
            item = self.item(i)
            if not item:
                continue
            pos = self.visualItemRect(item)
            if rect.intersects(pos):
                widget = self.itemWidget(item)
                # 循环块头不是步骤卡片，没有 update_display / _refresh_layout；
                # 不判一下会抛 AttributeError，而 Qt 在槽里遇到异常会直接崩进程
                if widget is not None and hasattr(widget, 'update_display'):
                    # 不传行号：结构态下行号含块头，会把序号带偏
                    widget.update_display()
                    widget._refresh_layout()
        self.update()

    def set_element_controller(self, controller):
        self.element_controller = controller

    def on_element_changed(self):
        if self._all_steps:
            self.set_steps(self._all_steps)

    def set_recording_state(self, is_recording):
        self.recording_state_changed.emit(is_recording)

    def showEvent(self, event):
        super().showEvent(event)
        QTimer.singleShot(50, self._refresh_visible_items)
        if self.placeholder_label.isVisible():
            self.placeholder_label.setGeometry(self.viewport().rect())
            self.placeholder_label.raise_()
        # 兜底：每次显示时重新应用滚动条样式（防止被系统重新初始化覆盖）
        QTimer.singleShot(0, lambda: self._apply_scrollbar_style(self._current_theme))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.placeholder_label.isVisible():
            self.placeholder_label.setGeometry(self.viewport().rect())
            self.placeholder_label.raise_()
        self._refresh_visible_items()

    def _on_current_item_changed(self, current, previous):
        self._sync_selected_cards()

    def _selected_steps(self):
        """当前多选中的步骤 id 列表（按列表显示顺序）

        分批建卡期间可能有还没建出 widget 的行：优先用行号 → 步骤 id 映射，
        取不到再退回卡片对象。
        """
        ids = []
        for it in self.selectedItems():
            sid = self._row_to_step.get(self.row(it))
            if sid is None:
                w = self.itemWidget(it)
                step = getattr(w, 'step', None) if w is not None else None
                sid = step.id if step is not None else None
            if sid is not None:
                ids.append(sid)
        return ids

    def _sync_selected_cards(self):
        """把 QListWidget 的多选状态同步到每张卡片的选中边框"""
        selected_widgets = {id(self.itemWidget(it)) for it in self.selectedItems()}
        for i in range(self.count()):
            item = self.item(i)
            widget = self.itemWidget(item)
            if widget is not None and hasattr(widget, 'set_selected'):
                widget.set_selected(id(widget) in selected_widgets)

    def keyPressEvent(self, event):
        # Delete/Backspace 批量删除选中的步骤（与项目树操作习惯一致）
        if event.key() in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            ids = self._selected_steps()
            if ids:
                self.delete_steps.emit(ids)
                return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):
        ids = self._selected_steps()
        # 插入位置：选中步骤里最靠下的那条之后；没选中就是末尾（-1）
        rows = sorted(self.row(it) for it in self.selectedItems())
        insert_at = (max(rows) + 1) if rows else -1

        menu = QMenu()
        # 图标用 menu_icon()：这个菜单没有自己的样式表，会走全局 Fusion 调色板的
        # 「蓝底白字」悬浮效果，本色图标（蓝 / 深红）在蓝底上会糊掉，
        # menu_icon 让图标在悬浮时自动转白。
        edit_act = None
        act = None
        tpl_save = None

        if ids:
            edit_act = menu.addAction(
                menu_icon('fa6s.pen-to-square', '#1976d2'), "批量修改参数")
            tpl_save = menu.addAction(
                menu_icon('fa6s.bookmark', '#1976d2'), "存为步骤模板")
            tpl_insert = menu.addAction(
                menu_icon('fa6s.file-import', '#1976d2'), "插入步骤模板")
            # 已经在循环块里的步骤不能再包一层（v1 不做嵌套块），
            # 这种情况直接不显示这一项 —— 显示出来点了才报错，等于挖坑
            in_loop = any(getattr(self.itemWidget(it), '_in_loop', False)
                          for it in self.selectedItems())
            loop_act = None if in_loop else menu.addAction(
                menu_icon('fa6s.rotate', '#7E57C2'), "包成循环块")
            cond_act = None
            if len(ids) == 1:
                cond_act = menu.addAction(
                    menu_icon('fa6s.filter', '#00897B'), "设置执行条件")
            # 选中的步骤全在同一个循环块里时，给整块复制 / 删除
            # （块头也有同样的菜单，但用户多半是从步骤上右键的）
            loop_idx = self._common_loop_index()
            loop_copy_act = loop_del_act = None
            if loop_idx is not None:
                loop_copy_act = menu.addAction(
                    menu_icon('fa6s.copy', MENU_PRIMARY), "复制整块")
                loop_del_act = menu.addAction(
                    menu_icon('fa6s.trash-can', MENU_DANGER), "删除整块")
            menu.addSeparator()
            if len(ids) == 1:
                act = menu.addAction(menu_icon('fa6s.trash-can', '#e74c3c'),
                                     "删除此步骤")
            else:
                act = menu.addAction(menu_icon('fa6s.trash-can', '#e74c3c'),
                                     "删除选中")
        else:
            # 没选中也要能插模板：新建用例时「先插一段标准前置」是最常见的用法
            tpl_insert = menu.addAction(
                menu_icon('fa6s.file-import', '#1976d2'), "插入步骤模板")
            loop_act = None
            cond_act = None
            loop_copy_act = loop_del_act = None
            loop_idx = None

        chosen = menu.exec(event.globalPos())
        if chosen is None:
            return
        if edit_act is not None and chosen == edit_act:
            self.batch_edit_steps.emit(ids)
        elif tpl_save is not None and chosen == tpl_save:
            self.save_as_template.emit(ids)
        elif chosen == tpl_insert:
            self.insert_template.emit(insert_at)
        elif loop_act is not None and chosen == loop_act:
            self.make_loop_requested.emit(ids)
        elif cond_act is not None and chosen == cond_act:
            self.edit_condition.emit(ids[0])
        elif loop_copy_act is not None and chosen == loop_copy_act:
            self.loop_duplicate_requested.emit(loop_idx)
        elif loop_del_act is not None and chosen == loop_del_act:
            self.loop_delete_requested.emit(loop_idx)
        elif act is not None and chosen == act:
            self.delete_steps.emit(ids)

    def _common_loop_index(self):
        """选中步骤若全在同一个循环块里，返回该块的结构下标；否则 None。"""
        owners = set()
        for it in self.selectedItems():
            widget = self.itemWidget(it)
            owner = getattr(widget, "loop_owner", None)
            if owner is None:
                return None
            owners.add(owner)
        return owners.pop() if len(owners) == 1 else None

    def flash_steps(self, step_ids):
        """插入模板后把新步骤闪一下再滚过去。

        不闪的话用户只看到列表变长了，不知道插在哪；滚动到第一个新步骤，
        是因为连续插入多个模板时最后插的那批才在视野里，容易漏看前面几批。
        """
        wanted = set(step_ids or [])
        if not wanted:
            return
        # 还没建出来的卡先记着，建好时（_create_card_widget）补闪
        self._pending_flash_ids |= wanted
        first_item = None
        for i, step in enumerate(self._current_steps):
            if getattr(step, 'id', None) not in wanted:
                continue
            item = self.item(i)
            widget = self.itemWidget(item)
            if widget is not None and hasattr(widget, 'flash'):
                widget.flash()
                self._pending_flash_ids.discard(step.id)
            if first_item is None:
                first_item = item
        if first_item is not None:
            self.scrollToItem(first_item, QListWidget.ScrollHint.PositionAtCenter)

    def set_steps(self, steps):
        """扁平渲染（无循环块时走这里，也是过滤态的唯一入口）。"""
        self._structure = None
        self._steps_by_id = {}
        self._original_steps = steps[:] if steps else []
        self._all_steps = steps
        self._filter_text = ""
        self._current_steps = steps[:]
        self._rebuild()

    def set_structure(self, structure, steps_by_id):
        """按结构渲染：structure 是 [步骤 id | LoopBlock]，块会画出块头 + 缩进子步骤。

        过滤态会自动退回扁平（见 filter_steps）—— 用户搜的是「某一步」，
        这时候还在意块边界反而挡事。
        """
        self._structure = list(structure or [])
        # 折叠标记按结构下标记；块被删 / 拆开后长度变短，越界的标记要清掉，
        # 否则后面新加的块会「继承」上一个块的折叠状态
        self._collapsed_loops = {i for i in self._collapsed_loops
                                 if i < len(self._structure)}
        self._steps_by_id = dict(steps_by_id or {})
        flat = []
        for item in self._structure:
            children = (getattr(item, "children", None)
                        if not isinstance(item, int) else None)
            ids = [item] if isinstance(item, int) else list(children or [])
            for sid in ids:
                step = self._steps_by_id.get(int(sid))
                if step is not None:
                    flat.append(step)
        self._all_steps = flat
        self._original_steps = flat[:]
        self._filter_text = ""
        self._current_steps = flat[:]
        self._rebuild()

    def filter_steps(self, text):
        self._filter_text = text.strip().lower()
        # 过滤态禁用拖拽（_can_start_drag 判断 _filter_text）：过滤后行号与数据层
        # 下标对不上，拖一下就会把步骤挪到别处
        if not self._filter_text:
            # 退出筛选：有结构就按结构复原，否则按扁平复原
            if self._structure is not None:
                self.set_structure(self._structure, self._steps_by_id)
            else:
                self.set_steps(self._original_steps if self._original_steps
                               else self._all_steps)
            return
        filtered = []
        for step in self._all_steps:
            if step.name and self._filter_text in step.name.lower():
                filtered.append(step)
                continue
            if step.type in TYPE_NAMES and self._filter_text in TYPE_NAMES[step.type].lower():
                filtered.append(step)
                continue
            match = False
            for key, value in step.params.items():
                if key == 'element_id':
                    continue
                if key == 'locationType' and isinstance(value, str):
                    if self._filter_text in value.lower():
                        match = True
                        break
                if isinstance(value, str) and self._filter_text in value.lower():
                    match = True
                    break
                elif isinstance(value, (int, float)) and self._filter_text in str(value):
                    match = True
                    break
            if match:
                filtered.append(step)
        self._current_steps = filtered
        self._rebuild()

    def _rebuild(self):
        scroll_bar = self.verticalScrollBar()
        scroll_value = scroll_bar.value() if scroll_bar else 0
        # 重建前把进行中的拖拽会话收掉，避免引用到要销毁的卡片
        if self._drag_active:
            self._end_drag()
        # 上一轮没建完的占位队列先丢掉（过滤 / 折叠 / 再次切用例都会重新进来）
        self._cancel_pending_cards()

        self.blockSignals(True)
        self.clear()
        self.blockSignals(False)
        self._row_to_step = {}

        if not self._current_steps:
            self.placeholder_label.show()
            self.placeholder_label.setGeometry(self.viewport().rect())
            self.placeholder_label.raise_()
            self._unified_card_height = 0
            QTimer.singleShot(10, self._refresh_items)
        else:
            self.placeholder_label.hide()
            self._unified_card_height = 0
            # 有结构且不在过滤态 → 画出循环块；否则一律扁平
            if self._structure is not None and not self._filter_text:
                self._rebuild_structure()
            else:
                for i, step in enumerate(self._current_steps, 1):
                    self._append_card(step, None, i)
            self.doItemsLayout()
            # 首屏先同步建好可见的那几张，其余由事件循环分帧补齐
            self._materialize_cards(limit=self._first_batch_count())
        self.setCurrentItem(None)

        if scroll_bar:
            scroll_bar.setValue(scroll_value)

    def _first_batch_count(self):
        """首屏同步建卡数量：按视口高度估算能看到的张数 + 2 张缓冲（6~14 张）。"""
        view_h = max(0, self.viewport().height())
        per = max(self.MIN_CARD_HEIGHT, self._unified_card_height or 0)
        return max(6, min(12, view_h // per + 1))

    def _on_materialize_timeout(self):
        # 每帧最多花 ~6ms / 4 张，保证不抢输入与重绘（单张卡建卡约 4ms）
        self._materialize_cards(limit=4, budget_ms=6.0)

    def _materialize_cards(self, limit: int = None, budget_ms: float = None):
        """把排队中的占位行批量建成真正的卡片；全部建完后统一高度并刷新。"""
        if not self._pending_cards:
            return
        built = []
        t0 = time.perf_counter()
        while self._pending_cards:
            if limit is not None and len(built) >= limit:
                break
            if built and budget_ms is not None and \
                    (time.perf_counter() - t0) * 1000.0 >= budget_ms:
                break
            item, step, indent_from, display_no = self._pending_cards.pop(0)
            if self.row(item) < 0:
                continue  # 已被清掉 / 重建
            built.append(self._create_card_widget(item, step, indent_from, display_no))
        if built:
            self._apply_materialized(built)
        if self._pending_cards:
            if not self._materialize_timer.isActive():
                self._materialize_timer.start(0)
        else:
            self._unify_card_heights()
            QTimer.singleShot(10, self._refresh_items)

    def _create_card_widget(self, item, step, indent_from, display_no):
        """给占位行建卡片并挂上去。"""
        # 主题/壁纸构造时直接传入：构造里只做一次 update_style（原先构造内一次 +
        # 这里 apply_theme 再一次，等于每张卡白做一整轮 setStyleSheet）
        widget = StepCardWidget(step, self.element_controller,
                                theme_mode=self._current_theme,
                                has_wallpaper=self._has_wallpaper)
        widget._list_item = item
        if display_no is not None:
            widget.update_display(display_no)
        if indent_from is not None:
            widget.set_indented(True)
            widget.loop_owner = indent_from
        widget.update_signal.connect(self.update_step)
        widget.delete_signal.connect(self.delete_step)
        widget.duplicate_signal.connect(self.duplicate_step)
        self.setItemWidget(item, widget)
        # 占位期间已被选中的行补上选中态；要求闪烁的卡补闪
        if item.isSelected():
            widget.set_selected(True)
        if step is not None and step.id in self._pending_flash_ids:
            widget.flash()
            self._pending_flash_ids.discard(step.id)
        return widget

    def _apply_materialized(self, built_widgets):
        """一批新卡建好：量它们的自然高度，必要时抬高全列表的统一高度。"""
        heights = []
        for w in built_widgets:
            w.ensurePolished()
            if w.layout() is not None:
                w.layout().activate()
            heights.append(w.sizeHint().height())
        h = max([self._unified_card_height, self.MIN_CARD_HEIGHT] + heights)
        if h != self._unified_card_height:
            self._unified_card_height = h
            self._apply_unified_height(h)

    def _materialize_visible_pending(self):
        """滚动/显示到还没建的占位区域时，优先把可见的几行建出来。"""
        rect = self.viewport().rect()
        built = []
        for i in range(self.count()):
            item = self.item(i)
            if self.itemWidget(item) is not None:
                continue
            if not (item.flags() & Qt.ItemFlag.ItemIsSelectable):
                continue
            if not rect.intersects(self.visualItemRect(item)):
                continue
            for j, entry in enumerate(self._pending_cards):
                if entry[0] is item or self.row(entry[0]) == i:
                    self._pending_cards.pop(j)
                    built.append(self._create_card_widget(
                        item, entry[1], entry[2], entry[3]))
                    break
        if built:
            self._apply_materialized(built)
            if not self._pending_cards:
                self._unify_card_heights()
                QTimer.singleShot(10, self._refresh_items)

    def _unify_card_heights(self):
        """把列表里所有步骤卡片统一成最高那张的高度（不低于 MIN_CARD_HEIGHT）。

        不同动作的参数行数不一样（物理按键没有定位、多步滑动有长路径），
        自然高度就会参差，整列看着不齐（2026-12-12 用户反馈）。
        循环块头不参与：它带次数/折叠按钮，是另一种结构，保持自身高度。
        分批建卡期间可能还留着占位 item（还没 widget）：占位行也跟着统一高度。
        """
        heights = []
        for i in range(self.count()):
            w = self.itemWidget(self.item(i))
            if isinstance(w, StepCardWidget):
                # 内容刚更新时 sizeHint 可能还是旧值：先让内部布局算一遍再量
                w.ensurePolished()
                if w.layout() is not None:
                    w.layout().activate()
                heights.append(w.sizeHint().height())
        if not heights:
            if not self._pending_cards:
                self._unified_card_height = 0
            return
        # 只有一张「等待」这类单行参数卡片时，没有更高的卡片可参照，
        # 统一高度会塌到内容本身，比多步骤时窄一截 —— 兜一个最小高度
        h = max(max(heights), self.MIN_CARD_HEIGHT)
        self._unified_card_height = h
        self._apply_unified_height(h)

    def _apply_unified_height(self, h):
        """把统一高度写到所有步骤行（已建卡 + 还没建的占位 item）；块头保持自身高度。"""
        for i in range(self.count()):
            item = self.item(i)
            w = self.itemWidget(item)
            if isinstance(w, LoopHeaderWidget):
                continue
            if w is None and not (item.flags() & Qt.ItemFlag.ItemIsSelectable):
                continue
            sh = item.sizeHint()
            if sh.height() != h:
                sh.setHeight(h)
                item.setSizeHint(sh)
        self.doItemsLayout()

    def _append_card(self, step, indent_from: int, display_no: int = None):
        """挂一个占位行（卡片本体由 _materialize_cards 分批创建）。

        indent_from 不为 None 表示它属于某个循环块；display_no 是显示用序号
        （块头不占号，块内用块内序号，所以不能拿列表行号顶替）。
        """
        item = QListWidgetItem()
        if step is not None:
            self._row_to_step[self.count()] = step.id
        item.setSizeHint(QSize(max(1, self.viewport().width() - 4),
                               max(self.MIN_CARD_HEIGHT,
                                   self._unified_card_height or 0)))
        self.addItem(item)
        self._pending_cards.append((item, step, indent_from, display_no))

    def _rebuild_structure(self):
        # 外层序号连续：**块本身不占号**，不这么算的话块后面会凭空跳几位
        # （之前块头占了一个行号，用户看到 1 2 4 5 6 —— 3 不见了）
        outer_no = 0
        for index, node in enumerate(self._structure or []):
            if isinstance(node, int):
                outer_no += 1
                self._append_card(self._steps_by_id.get(node), None, outer_no)
                continue
            # 循环块：块头 + 缩进子步骤（块内重新从 1 数）
            self._append_loop_header(index, node)
            if index in self._collapsed_loops:
                continue
            for inner_no, sid in enumerate(getattr(node, "children", None) or [], 1):
                step = self._steps_by_id.get(int(sid))
                if step is not None:
                    self._append_card(step, index, inner_no)

    def _append_loop_header(self, index: int, block):
        item = QListWidgetItem()
        widget = LoopHeaderWidget(int(getattr(block, "count", 1)),
                                  len(getattr(block, "children", None) or []),
                                  collapsed=index in self._collapsed_loops)
        widget.count_changed.connect(
            lambda value, i=index: self.loop_count_changed.emit(i, int(value)))
        widget.toggle_collapse.connect(lambda i=index: self._toggle_loop(i))
        widget.dissolve_requested.connect(
            lambda i=index: self.loop_dissolve_requested.emit(i))
        widget.duplicate_requested.connect(
            lambda i=index: self.loop_duplicate_requested.emit(i))
        widget.delete_requested.connect(
            lambda i=index: self.loop_delete_requested.emit(i))
        item.setSizeHint(widget.sizeHint())
        # 块头不可选：它不是步骤，混进多选会让「批量删除 / 拖拽」的 id 集合里
        # 冒出块来，语义说不清
        item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsSelectable)
        self.addItem(item)
        self.setItemWidget(item, widget)

    def _toggle_loop(self, index: int):
        if index in self._collapsed_loops:
            self._collapsed_loops.discard(index)
        else:
            self._collapsed_loops.add(index)
        self._rebuild()
        QTimer.singleShot(100, self._refresh_items)

    def _refresh_items(self):
        if self._pending_cards:
            # 还在分批建卡：等全部建完 _materialize_cards 会再安排刷新，
            # 这里先跳过，免得每帧都把已建的卡重新统一高度
            return
        self.doItemsLayout()
        self.updateGeometry()
        self.update()   # 异步重绘即可：repaint() 同步整表绘制会噎住事件循环一帧
        for i in range(self.count()):
            item = self.item(i)
            widget = self.itemWidget(item)
            # 块头没有 update_display（上面那处同理）
            if widget is not None and hasattr(widget, 'update_display'):
                # 不传行号：结构态下行号含块头，会把序号带偏
                widget.update_display()
                # 只让参数区重排，尺寸统一交给末尾 _unify_card_heights 一次算完：
                # 逐卡 _refresh_layout 会反复 sizeHint + setSizeHint + doItemsLayout
                if hasattr(widget, 'params_layout'):
                    widget.params_layout.update()
                widget.updateGeometry()
                widget.update()
        self.update()
        # **必须放在内容刷新之后**：先统一再刷新的话，widget 的 sizeHint 还是旧值，
        # 算出来的高度偏小，随后又被 _update_item_size 打回各自自然高度 ——
        # 表现就是卡片依旧高矮不齐（2026-12-12 用户复现）
        self._unify_card_heights()

    # ------------------------------------------------------------------
    # 自定义拖拽（替代原生 QDrag）：拖动中支持滚轮滚列表 + 边缘自动滚
    # ------------------------------------------------------------------
    def _can_start_drag(self, row: int) -> bool:
        if self._filter_text:
            return False
        if not (0 <= row < self.count()):
            return False
        if self._row_to_step.get(row) is None:
            return False  # 循环块头等非步骤行不可拖
        # 模型只支持单步移动：多选状态不启动拖拽（原来靠 dropEvent 忽略，体验更差）
        if len(self.selectedItems()) > 1:
            return False
        return True

    def start_card_drag(self, row: int, global_pos: QPoint):
        """卡片拖拽手柄按下时调用：让该卡成为唯一选中并开始拖拽。"""
        if self._drag_active or self._filter_text:
            return
        if not (0 <= row < self.count()):
            return
        item = self.item(row)
        if item is None or self._row_to_step.get(row) is None:
            return
        sel_rows = sorted(self.row(it) for it in self.selectedItems())
        if sel_rows != [row]:
            self.clearSelection()
            self.setCurrentItem(item)
            item.setSelected(True)
        if len(self.selectedItems()) > 1:
            return
        self._begin_drag(row, global_pos)

    def _begin_drag(self, row: int, global_pos: QPoint):
        item = self.item(row)
        sid = self._row_to_step.get(row)
        if item is None or sid is None:
            return
        self._drag_active = True
        self._drag_from_row = row
        self._drag_from_step_id = sid
        self._drag_target = None
        self._drag_last_global = QPoint(global_pos)
        self._drag_press_pos = None
        self._drag_press_row = -1
        w = self.itemWidget(item)
        self._drag_source_widget = w
        if w is not None:
            try:
                w.set_dragging(True)     # 拖起来的这张底色半透明，看得出正在挪它
            except Exception:
                pass
        try:
            QApplication.setOverrideCursor(Qt.CursorShape.ClosedHandCursor)
        except Exception:
            pass
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
        self._drag_auto_timer.start()
        self._update_drag(global_pos)

    def _end_drag(self):
        """结束（或取消）拖拽并恢复外观/光标；不发出 step_dropped。"""
        if not self._drag_active:
            return
        self._drag_active = False
        self._drag_auto_timer.stop()
        try:
            app = QApplication.instance()
            if app is not None:
                app.removeEventFilter(self)
        except Exception:
            pass
        w = self._drag_source_widget
        self._drag_source_widget = None
        if w is not None:
            try:
                w.set_dragging(False)
            except Exception:
                pass
        try:
            QApplication.restoreOverrideCursor()
        except Exception:
            pass
        self._drag_press_pos = None
        self._drag_press_row = -1
        self._drag_from_row = -1
        self._drag_from_step_id = None
        self._drag_target = None
        try:
            self.viewport().update()
        except Exception:
            pass

    def _finish_drag(self, global_pos: QPoint):
        if not self._drag_active:
            return
        self._update_drag(global_pos)
        target = self._drag_target
        from_id = self._drag_from_step_id
        self._end_drag()
        if not target or from_id is None:
            return
        _row, to_id, after = target
        if to_id is not None and to_id != from_id:
            self.step_dropped.emit(int(from_id), int(to_id), bool(after))

    def _calc_drop_target(self, global_pos: QPoint):
        """按鼠标位置算落点 (row, step_id, after)；无效 / 拖回自身返回 None。"""
        vp = self.viewport()
        if vp.width() <= 0 or vp.height() <= 0:
            return None
        pos = vp.mapFromGlobal(global_pos)
        n = self.count()
        if n <= 0:
            return None
        if pos.x() < 0 or pos.x() > vp.width():
            return None
        if pos.y() < 0:
            row, after = 0, False
        elif pos.y() >= vp.height():
            row, after = n - 1, True
        else:
            item = self.itemAt(pos)
            if item is None:
                row, after = n - 1, True
            else:
                row = self.row(item)
                after = pos.y() > self.visualItemRect(item).center().y()
        sid = self._row_to_step.get(row)
        if sid is None or sid == self._drag_from_step_id:
            return None
        return (row, sid, bool(after))

    def _update_drag(self, global_pos: QPoint):
        if not self._drag_active:
            return
        self._drag_last_global = QPoint(global_pos)
        target = self._calc_drop_target(global_pos)
        if target != self._drag_target:
            self._drag_target = target
            self.viewport().update()

    def _handle_drag_wheel(self, event):
        """拖拽中滚轮：滚动列表并按滚动后的位置重算落点，松手即落到新位置。"""
        bar = self.verticalScrollBar()
        if bar is None:
            return
        pixel = event.pixelDelta().y()
        if pixel:
            delta = -int(pixel)
        else:
            delta = -int(round(event.angleDelta().y() / 120.0 * WHEEL_STEP_PX))
        if delta == 0:
            return
        nv = max(bar.minimum(), min(bar.maximum(), bar.value() + delta))
        if nv != bar.value():
            bar.setValue(nv)
        self._update_drag(self._drag_last_global)

    def _on_drag_auto_scroll(self):
        """拖到列表上下边缘时持续滚动（滚轮之外，保留原来靠近边缘自动滚的便利）。"""
        if not self._drag_active:
            self._drag_auto_timer.stop()
            return
        vp = self.viewport()
        pos = vp.mapFromGlobal(self._drag_last_global)
        if pos.x() < 0 or pos.x() > vp.width():
            return
        margin = 24
        h = vp.height()
        step = 0
        if pos.y() < margin:
            step = -max(2, int((margin - pos.y()) / 3) + 2)
        elif pos.y() > h - margin:
            step = max(2, int((pos.y() - (h - margin)) / 3) + 2)
        if not step:
            return
        bar = self.verticalScrollBar()
        if bar is None:
            return
        nv = max(bar.minimum(), min(bar.maximum(), bar.value() + step))
        if nv != bar.value():
            bar.setValue(nv)
            self._update_drag(self._drag_last_global)

    def mousePressEvent(self, event):
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton and not self._drag_active:
            self._drag_press_pos = event.globalPosition().toPoint()
            item = self.itemAt(event.position().toPoint())
            self._drag_press_row = self.row(item) if item is not None else -1
        else:
            self._drag_press_pos = None
            self._drag_press_row = -1

    def mouseMoveEvent(self, event):
        if self._drag_active:
            self._update_drag(event.globalPosition().toPoint())
            event.accept()
            return
        if (self._drag_press_pos is not None and self._drag_press_row >= 0
                and (event.buttons() & Qt.MouseButton.LeftButton)):
            moved = event.globalPosition().toPoint() - self._drag_press_pos
            if (moved.manhattanLength() >= QApplication.startDragDistance()
                    and self._can_start_drag(self._drag_press_row)):
                self._begin_drag(self._drag_press_row,
                                 event.globalPosition().toPoint())
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self._drag_active:
            self._finish_drag(event.globalPosition().toPoint())
            event.accept()
            return
        self._drag_press_pos = None
        self._drag_press_row = -1
        super().mouseReleaseEvent(event)

    def eventFilter(self, obj, event):
        """拖拽会话期间接管鼠标移动 / 松开 / 滚轮 / Esc（挂在应用上的过滤器）。"""
        if not self._drag_active:
            return super().eventFilter(obj, event)
        et = event.type()
        if et in (QEvent.Type.ApplicationDeactivate,
                  QEvent.Type.WindowDeactivate):
            # 拖拽中切走窗口（Alt+Tab）：收不到松开事件，直接取消免得光标卡在抓取态
            self._end_drag()
            return False
        if et == QEvent.Type.MouseMove:
            self._update_drag(event.globalPosition().toPoint())
            return True
        if et == QEvent.Type.MouseButtonRelease:
            if event.button() == Qt.MouseButton.LeftButton:
                self._finish_drag(event.globalPosition().toPoint())
            return True
        if et == QEvent.Type.MouseButtonPress:
            return True
        if et == QEvent.Type.Wheel:
            self._handle_drag_wheel(event)
            return True
        if et == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Escape:
            self._end_drag()
            return True
        return super().eventFilter(obj, event)

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self._drag_active or not self._drag_target:
            return
        row, _sid, after = self._drag_target
        item = self.item(row)
        if item is None:
            return
        rect = self.visualItemRect(item)
        if rect.isNull():
            return
        y = float(rect.bottom() + 2) if after else float(rect.top() - 2)
        color = QColor("#6EA8FF" if self._current_theme == ThemeMode.DARK
                       else "#2563EB")
        painter = QPainter(self.viewport())
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setPen(QPen(color, 3.0, Qt.PenStyle.SolidLine,
                                Qt.PenCapStyle.RoundCap))
            x1, x2 = float(rect.left() + 10), float(rect.right() - 10)
            # 只画一条干净的横线（两端不再加圆点，2026-12-27 用户要求）
            painter.drawLine(QPointF(x1, y), QPointF(x2, y))
        finally:
            painter.end()

    def dropEvent(self, event):
        # 多选拖拽防护：数据层的 step_dropped 只支持单步移动，
        # 多选拖拽会造成 UI 与数据错乱——直接忽略并还原显示
        if event.source() is self and len(self.selectedItems()) > 1:
            event.ignore()
            return
        from_index = self.currentRow()
        super().dropEvent(event)
        to_index = self.currentRow()
        # 换算成步骤 id 再发出去：结构态下 currentRow 含块头行，
        # 直接当数据层下标用会挪错位置
        from_id = self._row_to_step.get(from_index)
        to_id = self._row_to_step.get(to_index)
        if from_id and to_id and from_id != to_id:
            self.step_dropped.emit(from_id, to_id, to_index > from_index)
            self._refresh_visible_items()

    def scroll_to_top(self):
        scroll_bar = self.verticalScrollBar()
        if scroll_bar:
            scroll_bar.setValue(0)


class LoopHeaderWidget(QWidget):
    """循环块的头：显示次数、可折叠、可改次数、可拆块。

    块头单独一张卡片（而不是把「×3」画在第一步上），是因为它代表的是
    「这一组重复几次」，属于容器的属性，不是某一步的属性。

    三个控件都不挂悬停提示：箭头=折叠、数字框=次数、「拆开」=解散，
    控件本身已经说清楚了，再弹一层文字反而挡视线（2026-11-29 用户要求去掉）。
    """

    count_changed = pyqtSignal(int)
    toggle_collapse = pyqtSignal()
    dissolve_requested = pyqtSignal()
    duplicate_requested = pyqtSignal()     # 整块复制
    delete_requested = pyqtSignal()        # 整块删除

    # 列表里有好几处是「遍历所有 itemWidget，调卡片的统一方法」
    # （同步选中态、刷新内容、插入后闪烁…）。块头虽然不是步骤卡片，
    # 也得能接住这些调用 —— 否则一个 AttributeError 就会让 Qt 崩进程
    # （2026-11-29 调循环次数时实测崩溃）。
    step = None

    def set_selected(self, selected):
        """块头不参与多选，接口留空。"""

    def update_display(self, index=None):
        """块头内容不随序号变化。"""

    def _refresh_layout(self):
        pass

    def __init__(self, count: int, child_count: int, collapsed: bool = False,
                 parent=None):
        super().__init__(parent)
        self.setObjectName("LoopHeader")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAutoFillBackground(False)

        row = QHBoxLayout(self)
        row.setContentsMargins(10, 6, 8, 6)
        row.setSpacing(8)

        self.collapse_btn = QToolButton()
        self.collapse_btn.setObjectName("LoopCollapseBtn")
        self.collapse_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.collapse_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.collapse_btn.clicked.connect(self.toggle_collapse.emit)
        row.addWidget(self.collapse_btn)
        self._set_collapsed(collapsed)

        title = QLabel("循环")
        title.setObjectName("LoopHeaderTitle")
        row.addWidget(title)

        self.count_box = QSpinBox()
        self.count_box.setObjectName("LoopCountBox")
        self.count_box.setRange(1, 999)
        self.count_box.setValue(max(1, int(count)))
        self.count_box.setFixedWidth(62)
        self.count_box.valueChanged.connect(self.count_changed.emit)
        row.addWidget(self.count_box)

        unit = QLabel("次")
        unit.setObjectName("LoopHeaderHint")
        row.addWidget(unit)

        hint = QLabel(f"· 内含 {child_count} 步")
        hint.setObjectName("LoopHeaderHint")
        row.addWidget(hint)
        row.addStretch()

        self.dissolve_btn = QToolButton()
        self.dissolve_btn.setObjectName("LoopDissolveBtn")
        self.dissolve_btn.setText("拆开")
        self.dissolve_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.dissolve_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.dissolve_btn.clicked.connect(self.dissolve_requested.emit)
        row.addWidget(self.dissolve_btn)

    def _set_collapsed(self, collapsed: bool):
        self._collapsed = bool(collapsed)
        # 箭头方向表达状态，不额外写「已折叠」三个字
        self.collapse_btn.setText("▸" if collapsed else "▾")

    def set_collapsed(self, collapsed: bool):
        self._set_collapsed(collapsed)

    def contextMenuEvent(self, event):
        """块头右键：整块复制 / 拆开 / 删除。

        「拆开」按钮本来就在块头上，这里再放一份是因为右键菜单是块级操作的
        唯一入口 —— 复制和删除没有按钮位，只能走菜单。
        """
        menu = QMenu(self)
        menu.addAction(menu_icon('fa6s.copy', MENU_PRIMARY), "复制整块",
                       self.duplicate_requested.emit)
        menu.addAction(menu_icon('fa6s.scissors', MENU_PRIMARY), "拆开（保留步骤）",
                       self.dissolve_requested.emit)
        menu.addSeparator()
        menu.addAction(menu_icon('fa6s.trash-can', MENU_DANGER), "删除整块",
                       self.delete_requested.emit)
        menu.exec(event.globalPos())


class StepCardWidget(QWidget):
    update_signal = pyqtSignal(int)
    delete_signal = pyqtSignal(int)
    duplicate_signal = pyqtSignal(int)

    COLOR_MAP = {
        'click': '#3498db',
        'double_click': '#9b59b6',
        'long_press': '#e67e22',
        'swipe': '#1abc9c',
        'drag_drop': '#8e44ad',
        'multi_swipe': '#16a085',
        'gesture_zoom': '#27ae60',
        'flick': '#2980b9',
        'gesture_seq': '#c0392b',
        'physical_key': '#7f8c8d',
        'screen_ctrl': '#2c3e50',
        'app_mgr': '#d35400',
        'screenshot': '#e91e63',
        'input': '#f39c12',
        'wait': '#95a5a6',
        'wait_for': '#78909c',
        'assert': '#ff9800',
        'voice': '#00bcd4',
        # 语音回执与语音播报同属语音链路，用同色系的稍深一档区分
        'voice_receipt': '#00879b',
    }

    # 注：这里原本还有一份完整的 LABEL_MAP，但全项目没有任何读取点
    #（步骤卡片的参数 chip 用下面的 COMPACT_LABEL_MAP，更新步骤弹窗用
    #  StepController 里那份），属于死代码，而且很容易"改了不生效"——已删除。

    # 参数 chip 的短标签（用于步骤卡片上的紧凑展示）
    COMPACT_LABEL_MAP = {
        'duration': '时长',
        'text': '文本',
        'longPressMs': '长按',
        'startX': 'X1', 'startY': 'Y1',
        'endX': 'X2', 'endY': 'Y2',
        'direction': '方向',
        'points': '路径',
        'swipeMode': '方式',
        'durationMs': '时长',
        'gestureType': '手势',
        'centerX': '中心X', 'centerY': '中心Y',
        'scale': '比例',
        'distance': '距离', 'velocity': '速度',
        'sequenceId': '序号', 'description': '描述',
        'keyName': '按键', 'action': '操作',
        'packageName': '包名', 'apkPath': 'APK',
        'savePath': '路径', 'fileName': '前缀',
        'assert_type': '断言', 'expected_value': '预期', 'timeout': '超时',
        'voiceText': '文案', 'afterDelay': '播后等待',
        'keywords': '关键字',
    }

    def __init__(self, step, element_controller=None, parent=None,
                 theme_mode=None, has_wallpaper=None):
        super().__init__(parent)
        self.setObjectName("StepCard")
        self.step = step
        self._selected = False
        self._flash = False        # 插入模板后的短暂高亮（见 flash()）
        self._dragging = False     # 正在被拖动：底色变半透明（见 set_dragging）
        # 主题 / 壁纸由列表在构造时传入（不在每张卡的 update_style 里反复读 Settings，
        # 50+ 步时每张卡读 4 次配置文件会明显拖慢切换用例）
        self._theme_mode = theme_mode or ThemeMode.LIGHT
        self._has_wallpaper = bool(has_wallpaper)
        self._in_loop = False       # 属于循环块：换底色 + 左侧色条
        self._style_key = None      # 上次应用样式时的状态组合（相同则跳过整段重算）
        self.element_controller = element_controller
        # 内容指纹，用于避免重复重建 chip
        self._content_signature = None
        # WA_StyledBackground 让 QSS 的 background/border 生效
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        # 关键：禁用 palette 自动填充，否则会按矩形填充导致圆角失效
        self.setAutoFillBackground(False)
        self.setMinimumWidth(280)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        self.setup_ui()
        self.update_style()

    def set_indented(self, indented: bool):
        """标成「属于循环块」：往里缩一点 + 换底色 + 左侧色条。

        缩进只给 16：再多卡片左边缘就离序号太远，中间空一块反而看不清从哪开始。
        底色与色条由 update_style 按 _in_loop 画 —— 不能在这里 setStyleSheet，
        那会整份覆盖卡片自己的背景/圆角样式。
        """
        self._in_loop = bool(indented)
        layout = self.layout()
        if layout is None:
            return
        left = 16 if indented else 10
        layout.setContentsMargins(left, 10, 10, 10)
        # 底色与左侧色条在 update_style 里按 _in_loop 画，这里要触发一次
        self.update_style()

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setSpacing(6)
        layout.setContentsMargins(10, 7, 10, 7)
        # 顶部弹簧：与底部那个配对，卡片被统一拉高时内容垂直居中，
        # 上下留白一样多（否则全挤上边、下边空一块，2026-12-12 用户反馈）
        layout.addStretch(1)

        row1 = QHBoxLayout()
        row1.setAlignment(Qt.AlignmentFlag.AlignVCenter)

        self.drag_btn = QPushButton()
        # 图标在 update_style 里按主题设置（构造末尾必走一次），这里不再先设一个默认色
        self.drag_btn.setFixedSize(20, 20)
        self.drag_btn.setStyleSheet("border: none; background: transparent;")
        self.drag_btn.setCursor(Qt.CursorShape.OpenHandCursor)
        self.drag_btn.mousePressEvent = self._start_drag
        row1.addWidget(self.drag_btn)

        self.index_label = QLabel()
        # 样式随卡片的 update_style 统一下发（见 QLabel#StepIndex），不再单独 setStyleSheet
        self.index_label.setObjectName("StepIndex")
        self.index_label.setFixedSize(20, 20)
        self.index_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row1.addWidget(self.index_label)

        self.type_label = QLabel()
        self.type_label.setFixedHeight(20)
        row1.addWidget(self.type_label)

        self.name_label = QLabel()
        # 文字颜色/样式由 _apply_name_style 统一下发（避免构造时连续多次 setStyleSheet）
        self.name_label.setWordWrap(False)
        self.name_label.setAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.name_label.setMinimumHeight(20)
        self.name_label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Minimum)
        row1.addWidget(self.name_label, 1)

        # 条件徽标：塞进标题行（类型标签之后、步骤名称之前），不单独占一行；
        # 只有挂了条件才显示
        self.cond_label = QLabel()
        self.cond_label.setObjectName("StepCondBadge")
        self.cond_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.cond_label.setFixedHeight(18)
        self.cond_label.setVisible(False)
        row1.insertWidget(3, self.cond_label)
        layout.addLayout(row1)

        layout.addSpacing(2)

        params_container = QWidget()
        params_container.setObjectName("ParamsContainer")
        self.params_container = params_container
        self.params_layout = FlowLayout(params_container, margin=0, spacing=2)
        # 关键：最小高度兜底防压扁，但不能比 chip 本身高 —— 多出来的几像素会变成
        # 参数行底部的空白，导致「下边比上边大」（2026-12-12 用户反馈）
        params_container.setMinimumHeight(20)
        layout.addWidget(params_container)

        # 编辑 / 复制 / 删除放在第一行末尾（与序号、动作类型同一行）：
        # 原来单独占一行且靠右下，卡片白多出一行高度，按钮还离内容很远。
        # 样式由卡片 QSS 统一给（QWidget#StepCard QPushButton），图标由 update_style 按主题设。
        self.update_btn = QPushButton()
        self.update_btn.setFixedSize(20, 20)
        self.update_btn.clicked.connect(lambda: self.update_signal.emit(self.step.id))
        row1.addWidget(self.update_btn)

        self.copy_btn = QPushButton()
        self.copy_btn.setFixedSize(20, 20)
        self.copy_btn.clicked.connect(lambda: self.duplicate_signal.emit(self.step.id))
        row1.addWidget(self.copy_btn)

        self.delete_btn = QPushButton()
        self.delete_btn.setFixedSize(20, 20)
        self.delete_btn.clicked.connect(lambda: self.delete_signal.emit(self.step.id))
        row1.addWidget(self.delete_btn)

        # 底部弹簧：卡片被列表拉到统一高度时，内容靠上、多余空间留在底部，
        # 而不是把「说明行」和参数行平均摊开（2026-12-12 卡片等高改造）
        layout.addStretch(1)

        self.update_display()

    def set_dragging(self, dragging: bool):
        """拖动中把卡片底色变半透明（原来给 widget 加 QGraphicsOpacityEffect 在
        列表子控件上不起作用，改走卡片自己的样式状态）。"""
        if self._dragging != bool(dragging):
            self._dragging = bool(dragging)
            self.update_style()

    def set_selected(self, selected):
        if self._selected != selected:
            self._selected = selected
            self.update_style()

    def apply_theme(self, theme_mode):
        """设置卡片主题"""
        self._theme_mode = theme_mode
        self.update_style()

    def flash(self):
        """闪一下：插入模板后告诉用户「新步骤在这儿」。1.6 秒后自动恢复。"""
        self._flash = True
        self.update_style()
        QTimer.singleShot(1600, self._end_flash)

    def _end_flash(self):
        self._flash = False
        self.update_style()

    def update_style(self):
        """根据主题和选中状态更新样式。

        选中态**不改变边框宽度**（固定 1px）：QSS 的 border 会计入 sizeHint，
        3px 的选中边框会让卡片比未选中的高 4px，同列卡片高度就对不齐
        （2026-12-12 用户选定方案 A）。选中改用「边框换主色 + 底色压深」区分。
        """
        # 主题 / 壁纸用构造时传入的快照（不再每张卡反复读 Settings.load）
        is_dark = (self._theme_mode == ThemeMode.DARK)
        has_wp = bool(self._has_wallpaper)
        # 同样的状态组合（主题/壁纸/是否块内/选中/闪烁）不必重复整份重设样式表：
        # setStyleSheet + unpolish/polish 是卡片重建里最贵的步骤之一
        style_key = (is_dark, has_wp, self._in_loop, self._selected, self._flash,
                     self._dragging)
        if style_key == self._style_key:
            return
        self._style_key = style_key

        border_color = self.COLOR_MAP.get(self.step.type, '#888888')
        if self._selected:
            # 主色描边：1px 也能一眼看出选中，且不影响布局高度
            border_color = "#64b5f6" if is_dark else "#1976d2"
        border_width = "1px"
        radius = "10px" if self._selected else "8px"

        if self._flash:
            # 高亮盖过主题底色；只是「刚插进来」的提示，不参与选中态。
            # 注意 text_color / hover_bg 也要一并给 —— 这三个变量后面样式表都要用，
            # 只赋 bg 会在 flash() 时抛 UnboundLocalError（2026-11-20 实际踩到）
            bg = "#1d3a57" if is_dark else "#d7e8fb"
            text_color = "#eee" if is_dark else "#333"
            hover_bg = ("rgba(255, 255, 255, 0.1)" if is_dark
                        else "rgba(0, 0, 0, 0.05)")
        elif is_dark:
            if has_wp:
                # 有壁纸时半透明，透出壁纸
                bg = "rgba(55, 55, 55, 0.85)"
            else:
                bg = "#373737"
            text_color = "#eee"
            hover_bg = "rgba(255, 255, 255, 0.1)"
        else:
            if has_wp:
                # 亮色 + 有壁纸：半透明
                bg = "rgba(232, 234, 237, 0.85)"
            else:
                bg = "#e8eaed"
            text_color = "#333"
            hover_bg = "rgba(0, 0, 0, 0.05)"

        # 循环块内的卡片：淡蓝底 + 左侧色条，让「块的范围」一眼可见。
        # 必须写在这份 setStyleSheet 里 —— theme.py 里那份会被它整份覆盖。
        if self._in_loop:
            bg = "#1E3348" if is_dark else "#F2F7FD"
            loop_left = "border-left: 3px solid #4A7EBB;"
        else:
            loop_left = ""
        cond_bg = "#24382A" if is_dark else "#E8F5E9"
        cond_fg = "#8FD69B" if is_dark else "#2E7D32"
        cond_border = "#3A5A40" if is_dark else "#C8E6C9"

        # 选中态：底色压深一档（边框宽度不变，靠「主色描边 + 深底色」区分）
        if self._selected:
            if is_dark:
                bg = "rgba(100, 181, 246, 0.22)" if has_wp else "#27405A"
            else:
                bg = "rgba(25, 118, 210, 0.14)" if has_wp else "#D8E7F8"
        # 被拖起来的那张：底色几乎掏空 + 虚线框，看得出它正被挪走（落点线由列表画）
        border_style = "solid"
        if self._dragging:
            border_style = "dashed"
            bg = "rgba(58, 62, 68, 0.18)" if is_dark else "rgba(214, 219, 226, 0.28)"

        # 用双重选择器（QWidget#StepCard + #StepCard），兼容性最好
        self.setStyleSheet(f"""
            QWidget#StepCard, #StepCard {{
                background-color: {bg};
                border: {border_width} {border_style} {border_color};
                border-radius: {radius};
                margin: 1px 0px;
                padding: 2px;
                {loop_left}
            }}
            QLabel#StepIndex {{
                background-color: #2563EB;
                color: white;
                border-radius: 10px;
                font-weight: bold;
                font-size: 10px;
            }}
            QLabel#StepCondBadge {{
                background-color: {cond_bg};
                color: {cond_fg};
                border: 1px solid {cond_border};
                border-radius: 4px;
                padding: 0px 6px;
                font-size: 10px;
            }}
            QWidget#StepCard QPushButton, #StepCard QPushButton {{
                border: none;
                background: transparent;
            }}
            QWidget#StepCard QPushButton:hover, #StepCard QPushButton:hover {{
                background-color: {hover_bg};
                border-radius: 4px;
            }}
        """)

        # ---- 根据主题刷新图标颜色 & name_label 颜色 ----
        # 统一用 is_dark（来自 Settings），保证与背景色判断一致
        if is_dark:
            icon_color = "#bbbbbb"
            name_color = "#eee"
            delete_color = "#ff6b6b"
        else:
            icon_color = "#555555"
            name_color = "#333"
            delete_color = "#e74c3c"

        # 拖拽手柄（绘制图标，颜色可定制）
        if hasattr(self, 'drag_btn') and self.drag_btn is not None:
            self.drag_btn.setIcon(IconManager.get_icon('drag', color=icon_color))
        # 编辑 / 复制按钮
        if hasattr(self, 'update_btn') and self.update_btn is not None:
            self.update_btn.setIcon(_qta_icon('fa6s.pen-to-square', icon_color))
        if hasattr(self, 'copy_btn') and self.copy_btn is not None:
            self.copy_btn.setIcon(_qta_icon('fa6s.copy', icon_color))
        # 删除按钮
        if hasattr(self, 'delete_btn') and self.delete_btn is not None:
            self.delete_btn.setIcon(_qta_icon('fa6s.trash-can', delete_color))

        # 步骤名称文案颜色
        if hasattr(self, 'name_label') and self.name_label is not None:
            self._apply_name_style(name_color)

        # 强制 Qt 重新应用样式表并立即重绘，
        # 否则切换主题后卡片可能等到下次交互（比如被选中）才变色
        try:
            self.style().unpolish(self)
            self.style().polish(self)
        except Exception:
            pass
        self.update()

    def _apply_name_style(self, color):
        """名称样式只在下发值变化时才 setStyleSheet（构造期原本会连设 3 次）。"""
        css = (f"font-weight: 600; font-size: 12px; color: {color}; "
               f"background: transparent;")
        if getattr(self, '_name_style', '') != css:
            self._name_style = css
            self.name_label.setStyleSheet(css)

    def _start_drag(self, event):
        """拖拽手柄按下：交给所在 StepListView 发起自定义拖拽。

        不再用 QDrag.exec：原生 OLE 拖放循环期间收不到滚轮事件，
        拖动中没法滚列表（长列表里想把步骤挪远只能干等边缘自动滚）。
        """
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        view = None
        p = self.parentWidget()
        while p is not None:
            if isinstance(p, StepListView):
                view = p
                break
            p = p.parentWidget()
        item = getattr(self, '_list_item', None)
        if view is not None and item is not None:
            row = view.row(item)
            if row >= 0:
                view.start_card_drag(row, event.globalPosition().toPoint())
        event.accept()

    def _compute_content_signature(self):
        """计算内容指纹，用于判断是否需要重建 chip"""
        if not self.step:
            return None
        params = self.step.params or {}
        elem_id = params.get('element_id')
        elem_sig = None
        if elem_id and self.element_controller:
            elem = self.element_controller.get_element_by_id(elem_id)
            if elem:
                elem_sig = (elem.loc_type, elem.loc_value, elem.name)
        # 排序后的参数列表作为指纹的一部分
        try:
            param_items = tuple(
                sorted((k, str(v)) for k, v in params.items() if k != 'element_id')
            )
        except Exception:
            param_items = tuple(params.items())
        return (
            self.step.type,
            self.step.name,
            elem_id,
            elem_sig,
            str(getattr(self.step, "condition", None) or ""),
            param_items,
        )

    def update_display(self, index=None):
        """刷新卡片内容。index 是**显示用序号**（从 1 开始），不是列表行号 ——
        结构态下列表里有块头行，行号和序号对不上。"""
        if not self.step:
            return

        # 序号更新（便宜，总是执行）
        if index is not None:
            self.index_label.setText(str(index))

        # 内容指纹比对，未变化则跳过重建（优化刷新性能）
        sig = self._compute_content_signature()
        if sig == self._content_signature:
            return
        self._content_signature = sig

        # 内容变化，重建显示
        self._refresh_content()

    def _refresh_content(self):
        """重建 type_label、name_label、参数 chips"""
        # 1. type_label
        self.type_label.setText(TYPE_NAMES.get(self.step.type, self.step.type))
        self.type_label.setStyleSheet(
            f"padding: 1px 6px; border-radius: 8px; font-weight: 600; color: white; "
            f"background-color: {self.COLOR_MAP.get(self.step.type, '#333')}; font-size: 11px;"
        )

        # 1.5 条件徽标（标题行紧凑标签）
        cond = getattr(self.step, "condition", None)
        if cond:
            self.cond_label.setText("仅当条件存在时")
            self.cond_label.setVisible(True)
        else:
            self.cond_label.setText("")
            self.cond_label.setVisible(False)

        # 2. name_label
        elem_id = self.step.params.get('element_id')
        display_name = ""
        if elem_id and self.element_controller:
            elem = self.element_controller.get_element_by_id(elem_id)
            if elem:
                display_name = f"元素：{elem.name}"
            else:
                # 卡片上不露内部 id（elem_658215130_0 这种）—— 对使用者没有意义，
                # 又把名称挤没了
                display_name = "元素：已失效"
        else:
            if self.step.name:
                raw_name = self.step.name
                max_len = 17
                display_name = raw_name[:max_len] + "..." if len(raw_name) > max_len else raw_name

        # name_label 颜色跟卡片主题快照走（不每次读 Settings）
        name_color = "#eee" if self._theme_mode == ThemeMode.DARK else "#333"
        self._apply_name_style(name_color)
        self.name_label.setText(display_name)
        self.name_label.setVisible(bool(display_name))

        # 3. 参数 chips
        self._rebuild_param_chips()

    def _rebuild_param_chips(self):
        """重建参数 chip。使用紧凑格式：
        - 合并 locationType/locationValue 为一个 chip
        - 合并 fromLocationType/fromValue、toLocationType/toValue
        - 用短标签
        - 最多 4 个 chip
        """
        # 清空旧 chip
        while self.params_layout.count():
            item = self.params_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        # 根据当前主题决定 chip 颜色（跟卡片主题快照走，不每次读 Settings）
        is_dark = (self._theme_mode == ThemeMode.DARK)
        if is_dark:
            chip_bg = "#4a4a4a"
            chip_fg = "#dcdcdc"
            chip_border = "#5a5a5a"
        else:
            chip_bg = "#eef1f5"
            chip_fg = "#4a5568"
            chip_border = "#d8dde3"

        # 用 ID 选择器 #ParamChip，确保优先级最高，不被父控件 QSS 污染
        chip_style = (
            f"#ParamChip {{"
            f" background-color: {chip_bg};"
            f" color: {chip_fg};"
            f" border: 1px solid {chip_border};"
            f" border-radius: 6px;"
            f" padding: 2px 8px;"
            f" font-size: 10px;"
            f"}}"
        )
        # chip 样式挂到父容器一次性下发（原来是每个 chip 单独 setStyleSheet，
        # 50+ 步时多出上百次样式重算；#ParamChip 选择器会匹配容器下的子 chip）
        self.params_container.setStyleSheet(
            "#ParamsContainer { background: transparent; }\n" + chip_style)

        def make_chip(text, max_len=28):
            if len(text) > max_len:
                text = text[:max_len - 1] + "…"
            chip = ParamChipLabel(text)
            chip.setObjectName("ParamChip")  # ← 关键
            chip.setFixedHeight(20)
            chip.setMinimumWidth(chip.sizeHint().width())
            chip.setSizePolicy(QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Fixed)
            return chip

        chips = []  # (展示文本) 列表
        elem_id = self.step.params.get('element_id')
        params = self.step.params or {}

        # ---------- 合并定位参数 ----------
        # 1) locationType / locationValue
        loc_type = params.get('locationType')
        loc_value = params.get('locationValue')
        if not loc_type and elem_id and self.element_controller:
            elem = self.element_controller.get_element_by_id(elem_id)
            if elem:
                loc_type = elem.loc_type
                loc_value = elem.loc_value
        if loc_type or loc_value:
            if loc_type and loc_value:
                chips.append(f"{loc_type}: {loc_value}")
            elif loc_value:
                chips.append(f"{loc_value}")

        # 2) fromLocationType / fromValue（拖拽起点）
        from_type = params.get('fromLocationType')
        from_value = params.get('fromValue')
        if from_type or from_value:
            if from_type and from_value:
                chips.append(f"起点 {from_type}: {from_value}")
            elif from_value:
                chips.append(f"起点 {from_value}")

        # 3) toLocationType / toValue（拖拽终点）
        to_type = params.get('toLocationType')
        to_value = params.get('toValue')
        if to_type or to_value:
            if to_type and to_value:
                chips.append(f"终点 {to_type}: {to_value}")
            elif to_value:
                chips.append(f"终点 {to_value}")

        # ---------- 其余参数 ----------
        skip_keys = {
            'locationType', 'locationValue',
            'fromLocationType', 'fromValue',
            'toLocationType', 'toValue',
            'element_id',
            # 归一化相关的内部字段，不在卡片上展示
            'screenWidth', 'screenHeight',
            'normalizedX', 'normalizedY',
            'normalizedStartX', 'normalizedStartY',
            'normalizedEndX', 'normalizedEndY',
        }
        for key, value in params.items():
            if key in skip_keys:
                continue
            if value is None or value == '':
                continue
            # 短标签优先；没登记的回落参数中文名（keyword 之类）；
            # 都没有才显示原 key —— 否则新参数一律以英文示人（2026-11-21 踩到）
            label = self.COMPACT_LABEL_MAP.get(key) or PARAM_LABELS.get(key) or key
            chips.append(f"{label}: {value}")

        # ---------- 添加到布局，最多 4 个 ----------
        max_chips = 4
        for text in chips[:max_chips]:
            self.params_layout.addWidget(make_chip(text))

    def _refresh_layout(self):
        self.params_layout.update()
        self.updateGeometry()
        self._update_item_size()

    def _update_item_size(self):
        parent_list = self.parent()
        if not isinstance(parent_list, QListWidget):
            return
        # 优先用建卡时记下的 item，避免每次 O(n) 遍历整张列表找自己
        item = getattr(self, '_list_item', None)
        if item is None or parent_list.itemWidget(item) is not self:
            for i in range(parent_list.count()):
                it = parent_list.item(i)
                if parent_list.itemWidget(it) is self:
                    item = it
                    self._list_item = item
                    break
            else:
                return
        new_hint = self.sizeHint()
        max_width = max(parent_list.viewport().width() - 4, self.minimumWidth())
        if new_hint.width() > max_width:
            new_hint.setWidth(max_width)
        # 高度跟列表统一值走，别在窗口缩放时被打回自然高度
        unified = getattr(parent_list, "_unified_card_height", 0)
        if unified > new_hint.height():
            new_hint.setHeight(unified)
        if item.sizeHint() != new_hint:
            item.setSizeHint(new_hint)
            parent_list.doItemsLayout()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.params_layout.update()
        self.updateGeometry()
        self._update_item_size()

    def showEvent(self, event):
        super().showEvent(event)
        self.params_layout.update()
        self.updateGeometry()
        self._update_item_size()