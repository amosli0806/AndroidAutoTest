# controllers/step_controller.py
import traceback
import subprocess
import threading
import time
import re
import os
import sys
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import QMessageBox, QDialog, QVBoxLayout, QFormLayout, QLineEdit, QComboBox, \
    QSpinBox, QDoubleSpinBox, QScrollArea, QWidget, QHBoxLayout, QToolButton, QLabel, QFrame, \
    QPushButton, QGraphicsDropShadowEffect, QListView, QCheckBox, QGridLayout
from PyQt6.QtCore import QObject, Qt, pyqtSignal
from models.step_model import StepModel, Step
from models.template_model import TemplateModel
from views.template_dialog import TemplatePickerDialog, SaveTemplateDialog
from utils.dialogs import (WarningDialog, ConfirmDeleteDialog, ErrorDialog,
                           QuestionDialog, make_separator)
from views.step_list_view import StepListView
from views.action_card_view import ActionCardView
from views.element_selector_dialog import ElementSelectorDialog
from utils.step_params import TYPE_NAMES
from utils.toast import show_toast
from utils.adb_path import get_adb_path
from utils.android_packages import is_system_ui_package
from utils.theme import ThemeMode
from utils.step_params import PARAM_LABELS, label_of
from utils.ui_tree import find_node_at, parse_xml
from views.dialogs.batch_edit_dialog import BatchEditStepsDialog
import qtawesome as qta


class StepController(QObject):
    steps_ready = pyqtSignal(list)
    # 录制生成的步骤预览信号：后台线程生成完 → 投递到 GUI 线程弹预览对话框
    steps_preview = pyqtSignal(list)

    FIELD_OPTIONS = {
        'locationType': ['资源ID', '坐标', '文本', '描述', 'XPath', '图像'],
        'fromLocationType': ['资源ID', '坐标', '文本', '描述', 'XPath'],
        'toLocationType': ['资源ID', '坐标', '文本', '描述', 'XPath'],
        'keyName': ['返回', '主页', '菜单', '音量+', '音量-', '电源', '相机'],
        'gestureType': ['捏合（缩小）', '放大'],
        'swipeMode': ['单指轨迹', '双指同步'],
        'assert_type': ['元素存在', '元素不存在', '文本等于', '文本包含'],
        # 「显式等待」的等待方式：不加进来会渲染成英文 key 的文本框
        'wait_type': ['元素出现', '元素消失', '元素可点击'],
    }

    ACTION_OPTIONS = {
        'app_mgr': ['启动应用', '停止应用', '重启应用', '清空应用数据', '安装应用', '卸载应用'],
        'screen_ctrl': ['唤醒屏幕', '熄灭屏幕', '旋转屏幕', '固定方向(竖屏)', '固定方向(横屏)'],
    }

    def __init__(self, step_model: StepModel, step_view: StepListView, action_view: ActionCardView):
        super().__init__()
        self.model = step_model
        self.step_view = step_view
        # 步骤模板：跨用例复用的步骤片段（数据在 data/step_templates.json）
        self.template_model = TemplateModel()
        self.action_view = action_view
        self.element_controller = None
        self.current_case_id = None
        self.device_service = None

        self._recording = False
        self._recording_thread = None
        self._stop_event = None
        self._events = []
        self._screen_width = 1080
        self._screen_height = 1920

        # ---- 录制时异步反查控件（dump）相关 ----
        # 每个 down 事件会立即推入 _dump_queue，由独立线程消费
        self._dump_queue = None
        self._dump_stop = threading.Event()
        self._dump_thread = None
        self._dump_worker_alive = False
        self._element_cache = {}  # {(down_ts, x, y): elem_dict or None}
        self._element_cache_lock = threading.Lock()
        self._prefer_element_lookup = True  # 生成步骤时是否优先语义定位

        # ---- getevent 子进程引用（用于停止录制时强制终止）----
        self._getevent_process = None

        # ---- 车机多触摸屏：用户选定的目标触摸设备 ----
        # 结构: {'path': '/dev/input/eventN', 'name': str, 'max_x': int|None, 'max_y': int|None}
        self._selected_touch_device = None
        # 触摸量程缓存（从选定设备里取）
        self._touch_max_x = None
        self._touch_max_y = None
        # 录制开始时的屏幕旋转角度（0/1/2/3 对应 0/90/180/270 度）。
        # 触摸面板报的是**物理面板坐标**，不随显示旋转；横屏录制必须靠它做
        # 坐标映射，否则录下来的点和实际位置对不上（见 _raw_to_screen）。
        self._screen_rotation = 0

        self.steps_ready.connect(self._apply_steps_to_model)
        self.steps_preview.connect(self._on_steps_preview)

        self.step_view.step_dropped.connect(self._on_step_dropped)
        self.step_view.loop_count_changed.connect(self._on_loop_count_changed)
        self.step_view.loop_dissolve_requested.connect(self._on_loop_dissolve)
        self.step_view.loop_duplicate_requested.connect(self._on_loop_duplicate)
        self.step_view.loop_delete_requested.connect(self._on_loop_delete)
        self.step_view.make_loop_requested.connect(self._on_make_loop)
        self.step_view.edit_condition.connect(self._on_edit_condition)
        self.step_view.update_step.connect(self._on_update_step)
        self.step_view.delete_step.connect(self._on_delete_step)
        self.step_view.delete_steps.connect(self._on_delete_steps)
        self.step_view.batch_edit_steps.connect(self._on_batch_edit_steps)
        self.step_view.duplicate_step.connect(self._on_duplicate_step)
        self.step_view.save_as_template.connect(self._on_save_as_template)
        self.step_view.insert_template.connect(self._on_insert_template)
        self.action_view.add_step_signal.connect(self._on_add_step_from_card)

        self.refresh_steps()

    def apply_theme(self, theme_mode: ThemeMode):
        """应用主题到控制器及关联视图"""
        # 转发到步骤视图
        if self.step_view and hasattr(self.step_view, 'apply_theme'):
            self.step_view.apply_theme(theme_mode)
        # 转发到动作卡片视图（ActionCardView 本身没有 apply_theme，但其内部卡片由主题样式表控制）
        # 但为了保持一致性，如果将来需要，可以在这里添加

    def set_element_controller(self, controller):
        self.element_controller = controller
        self.action_view.set_element_controller(controller)
        self.step_view.set_element_controller(controller)

    def set_device_service(self, service):
        self.device_service = service

    def set_current_case(self, case_id: str):
        if case_id is not None and not self.model.get_steps_for_case(case_id) and case_id not in self.model.case_steps:
            pass
        self.current_case_id = case_id
        self.refresh_steps()
        self.step_view.scroll_to_top()
        main_window = self.step_view.window()
        if hasattr(main_window, '_update_record_button_state'):
            main_window._update_record_button_state()

    def refresh_steps(self):
        try:
            if self.current_case_id is None:
                self.step_view.set_steps([])
                return
            # 界面要「结构」（含循环块），执行要「展开」—— 两者不能混用：
            # 给扁平的会把一个循环块画成 N 张重复卡片
            structure = self.model.get_structure(self.current_case_id)
            steps_by_id = {sid: self.model.get_step(sid)
                           for sid in self.model.all_step_ids(self.current_case_id)}
            steps_by_id = {k: v for k, v in steps_by_id.items() if v is not None}
            self.step_view.set_structure(structure, steps_by_id)
            # set_structure 内部已完成建卡与布局对齐（并排了一次 10ms 后的参数区刷新），
            # 这里不再同步再跑一遍 _refresh_items + 同步 repaint —— 50+ 步时等于白等两轮
        except Exception as e:
            self.step_view.set_steps([])

    def remove_case_steps(self, case_id: str):
        if case_id in self.model.case_steps:
            # 用 all_step_ids 展开：case_steps 的元素可能是循环块 dict，
            # 直接遍历会把 dict 当 id 用，`sid in _steps` 抛 unhashable
            for sid in self.model.all_step_ids(case_id):
                self.model._steps.pop(sid, None)
            del self.model.case_steps[case_id]
            self.model.save()

    def copy_steps(self, src_case_id, dst_case_id):
        self.model.copy_steps_for_case(src_case_id, dst_case_id)

    def _on_step_dropped(self, from_id, to_id, after):
        """拖拽落点：视图已经把行号换算成步骤 id 发过来了。

        行号是「当前显示列表」的下标，过滤态与结构态下都与数据层 case_steps
        对不上（结构态还多了块头行），拿它改数据会把步骤挪到别处。
        """
        if not self.current_case_id:
            return
        self.model.move_step_to(self.current_case_id, int(from_id), int(to_id),
                                after=bool(after))
        self.refresh_steps()

    def _on_make_loop(self, step_ids):
        """把选中的连续步骤包成循环块。"""
        if not self.current_case_id or not step_ids:
            return
        ok, reason = self.model.make_loop(self.current_case_id, step_ids, 2)
        if not ok:
            show_toast(message=reason, duration=2500)
            return
        self.refresh_steps()

    def _on_edit_condition(self, step_id):
        """编辑一个步骤的执行条件。"""
        step = self.model.get_step(step_id)
        if step is None:
            return
        from views.dialogs.step_condition_dialog import StepConditionDialog
        # 传 device_service：条件对话框里的准星 / 相机按钮要用它截图与拾取
        dlg = StepConditionDialog(step, self.step_view,
                                  device_service=getattr(self, "device_service", None))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        if dlg.was_cleared:
            self.model.update_step(step_id, clear_condition=True)
        elif dlg.condition:
            self.model.update_step(step_id, condition=dlg.condition)
        self.refresh_steps()

    def _on_loop_duplicate(self, index):
        """整块复制：连次数一起复制，插在原块后面。"""
        if not self.current_case_id:
            return
        if not self.model.duplicate_loop(self.current_case_id, int(index)):
            show_toast(message="这个循环块已经不在了，请刷新后重试", duration=2000)
            return
        self.refresh_steps()

    def _on_loop_delete(self, index):
        """整块删除。块内步骤会一起删，所以先二次确认。"""
        if not self.current_case_id:
            return
        seq = self.model.case_steps.get(self.current_case_id) or []
        if not (0 <= int(index) < len(seq)):
            return
        node = seq[int(index)]
        if not isinstance(node, dict):
            return
        count = int(node.get("count") or 1)
        steps = len(node.get("children") or [])
        if not ConfirmDeleteDialog.ask(
                self.step_view,
                title="删除循环块",
                message="确定删除这个循环块吗？",
                detail="块里的步骤会一起删掉，删除后不可恢复。"):
            return
        removed = self.model.remove_loop(self.current_case_id, int(index))
        if not removed:
            show_toast(message="这个循环块已经不在了，请刷新后重试", duration=2000)
            return
        self.refresh_steps()

    def _on_loop_count_changed(self, index, count):
        if not self.current_case_id:
            return
        self.model.set_loop_count(self.current_case_id, int(index), int(count))
        # 延后一帧再重建：这个信号是块头里的 QSpinBox 发出来的，
        # 立刻 refresh 会在它的 valueChanged 槽里把 spinbox 自己删掉
        from PyQt6.QtCore import QTimer
        QTimer.singleShot(0, self.refresh_steps)

    def _on_loop_dissolve(self, index):
        if not self.current_case_id:
            return
        if QuestionDialog.ask(self.step_view, "拆开循环块",
                              "块里的步骤会平铺回用例，不再重复执行。继续？",
                              yes_text="拆开", no_text="取消"):
            self.model.dissolve_loop(self.current_case_id, int(index))
            self.refresh_steps()

    def _on_update_step(self, step_id):
        try:
            step = self.model._steps.get(step_id)
            if not step:
                WarningDialog.show_warning(self.step_view, "错误", "步骤不存在或已被删除")
                return

            dialog = QDialog(self.step_view)
            dialog.setObjectName("UpdateStepDialog")
            dialog.setWindowTitle("更新步骤")
            dialog.setFixedSize(560, 450)
            dialog.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
            dialog.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

            # 根据当前主题动态生成 QSS
            from utils.settings import Settings as _Settings, THEME_MODE_DARK as _TMD
            _is_dark_dlg = _Settings.get_theme_mode() == _TMD
            if _is_dark_dlg:
                dialog.setStyleSheet("""
                    #UpdateStepDialog QFrame#updateStepContainer {
                        background-color: #3c3c3c;
                        border-radius: 12px;
                        border: 1px solid #555;
                    }
                    #UpdateStepDialog QLabel {
                        color: #eee;
                        background: transparent;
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
                    #UpdateStepDialog QScrollArea,
                    #UpdateStepDialog QScrollArea > QWidget > QWidget {
                        background: transparent;
                        border: none;
                    }
                    /* 细滚动条（与动作卡片区域一致观感） */
                    #UpdateStepDialog QScrollBar:vertical {
                        width: 6px;
                        background: transparent;
                        border-radius: 3px;
                        margin: 0px;
                    }
                    #UpdateStepDialog QScrollBar::handle:vertical {
                        background: #555555;
                        border-radius: 3px;
                        min-height: 20px;
                    }
                    #UpdateStepDialog QScrollBar::handle:vertical:hover {
                        background: #777777;
                    }
                    #UpdateStepDialog QScrollBar:horizontal {
                        height: 6px;
                        background: transparent;
                        border-radius: 3px;
                        margin: 0px;
                    }
                    #UpdateStepDialog QScrollBar::handle:horizontal {
                        background: #555555;
                        border-radius: 3px;
                        min-width: 20px;
                    }
                    #UpdateStepDialog QScrollBar::add-line:vertical,
                    #UpdateStepDialog QScrollBar::sub-line:vertical,
                    #UpdateStepDialog QScrollBar::add-line:horizontal,
                    #UpdateStepDialog QScrollBar::sub-line:horizontal {
                        height: 0px;
                        width: 0px;
                        background: transparent;
                        border: none;
                    }
                    #UpdateStepDialog QScrollBar::add-page:vertical,
                    #UpdateStepDialog QScrollBar::sub-page:vertical,
                    #UpdateStepDialog QScrollBar::add-page:horizontal,
                    #UpdateStepDialog QScrollBar::sub-page:horizontal {
                        background: transparent;
                    }
                    #UpdateStepDialog QComboBox QAbstractItemView {
                        background-color: #3c3c3c;
                        color: #eee;
                        border: 1px solid #555;
                        selection-background-color: #1e3a5f;
                        selection-color: #eee;
                        outline: none;
                    }
                    #UpdateStepDialog QPushButton#cancelBtn {
                        background-color: #555;
                        color: #eee;
                        border: none;
                        border-radius: 6px;
                        font-size: 14px;
                        font-weight: 500;
                    }
                    #UpdateStepDialog QPushButton#cancelBtn:hover {
                        background-color: #666;
                    }
                """)
            else:
                dialog.setStyleSheet("""
                    #UpdateStepDialog QFrame#updateStepContainer {
                        background-color: white;
                        border-radius: 12px;
                        border: 1px solid #d0d0d0;
                    }
                    #UpdateStepDialog QLabel {
                        color: #333;
                        background: transparent;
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
                    #UpdateStepDialog QScrollArea,
                    #UpdateStepDialog QScrollArea > QWidget > QWidget {
                        background: transparent;
                        border: none;
                    }
                    /* 细滚动条（与动作卡片区域一致观感） */
                    #UpdateStepDialog QScrollBar:vertical {
                        width: 6px;
                        background: transparent;
                        border-radius: 3px;
                        margin: 0px;
                    }
                    #UpdateStepDialog QScrollBar::handle:vertical {
                        background: #c9ced6;
                        border-radius: 3px;
                        min-height: 20px;
                    }
                    #UpdateStepDialog QScrollBar::handle:vertical:hover {
                        background: #aeb5bf;
                    }
                    #UpdateStepDialog QScrollBar:horizontal {
                        height: 6px;
                        background: transparent;
                        border-radius: 3px;
                        margin: 0px;
                    }
                    #UpdateStepDialog QScrollBar::handle:horizontal {
                        background: #c9ced6;
                        border-radius: 3px;
                        min-width: 20px;
                    }
                    #UpdateStepDialog QScrollBar::add-line:vertical,
                    #UpdateStepDialog QScrollBar::sub-line:vertical,
                    #UpdateStepDialog QScrollBar::add-line:horizontal,
                    #UpdateStepDialog QScrollBar::sub-line:horizontal {
                        height: 0px;
                        width: 0px;
                        background: transparent;
                        border: none;
                    }
                    #UpdateStepDialog QScrollBar::add-page:vertical,
                    #UpdateStepDialog QScrollBar::sub-page:vertical,
                    #UpdateStepDialog QScrollBar::add-page:horizontal,
                    #UpdateStepDialog QScrollBar::sub-page:horizontal {
                        background: transparent;
                    }
                    #UpdateStepDialog QComboBox QAbstractItemView {
                        background-color: white;
                        color: #333;
                        border: 1px solid #d0d0d0;
                        selection-background-color: #1976d2;
                        selection-color: white;
                        outline: none;
                    }
                    #UpdateStepDialog QPushButton#cancelBtn {
                        background-color: #f0f0f0;
                        color: #333;
                        border: none;
                        border-radius: 6px;
                        font-size: 14px;
                        font-weight: 500;
                    }
                    #UpdateStepDialog QPushButton#cancelBtn:hover {
                        background-color: #e0e0e0;
                    }
                """)

            main_layout = QVBoxLayout(dialog)
            main_layout.setContentsMargins(10, 10, 10, 10)
            main_layout.setSpacing(0)

            container = QFrame()
            container.setObjectName("updateStepContainer")
            # 样式由 dialog 层的 #UpdateStepDialog QSS 统一控制
            shadow = QGraphicsDropShadowEffect()
            shadow.setBlurRadius(20)
            shadow.setOffset(0, 0)
            shadow.setColor(QColor(0, 0, 0, 80))
            container.setGraphicsEffect(shadow)

            container_layout = QVBoxLayout(container)
            container_layout.setContentsMargins(24, 20, 24, 20)
            container_layout.setSpacing(12)

            title_label = QLabel("更新步骤")
            title_label.setStyleSheet("font-size: 16px; font-weight: bold;")
            container_layout.addWidget(title_label)

            # 统一 1px 细线（QFrame.HLine 会按系统画框，深浅主题下线条发粗/发亮）
            container_layout.addWidget(make_separator())

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            # 背景由 #UpdateStepDialog QSS 控制
            container_layout.addWidget(scroll)

            form_widget = QWidget()
            # 背景由 #UpdateStepDialog QSS 控制
            scroll.setWidget(form_widget)
            form = QFormLayout(form_widget)
            form.setSpacing(10)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

            name_edit = QLineEdit(step.name)
            name_edit.setMinimumWidth(200)
            name_edit.setPlaceholderText("请输入步骤名称（可选）")
            # 样式由 #UpdateStepDialog QSS 控制
            form.addRow("步骤名称:", name_edit)

            # 参数中文名统一放在 utils/step_params.py（批量修改参数对话框共用同一份），
            # 这里只做个别名，别在本地再抄一份 —— 两份必然出现「改了一处不生效」。
            label_map = PARAM_LABELS

            # 各字段控件的样式由 dialog 层的 #UpdateStepDialog QSS 统一控制
            line_style = ""
            combo_style = ""
            spin_style = ""

            param_widgets = {}
            loc_type_widgets = {}
            loc_value_widgets = {}
            locator_btns = {}          # 定位值旁辅助按钮：图像=截屏取图，其余=准星拾取

            # 内部字段：不在 UI 上展示，提交时透传
            INTERNAL_KEYS = {
                'screenWidth', 'screenHeight',
                'normalizedX', 'normalizedY',
                'normalizedStartX', 'normalizedStartY',
                'normalizedEndX', 'normalizedEndY',
            }

            for key, value in step.params.items():
                if key in INTERNAL_KEYS:
                    continue
                widget = None
                if key in ('locationType', 'fromLocationType', 'toLocationType', 'fallbackType'):
                    widget = QComboBox()
                    # fallbackType（备用定位方式）复用 locationType 的选项集
                    widget.addItems(self.FIELD_OPTIONS.get(key, self.FIELD_OPTIONS['locationType']))
                    index = widget.findText(str(value))
                    if index >= 0:
                        widget.setCurrentIndex(index)
                    widget.setStyleSheet(combo_style)
                    if key != 'fallbackType':
                        loc_type_widgets[key] = widget
                elif key == 'action':
                    widget = QComboBox()
                    if step.type in self.ACTION_OPTIONS:
                        options = self.ACTION_OPTIONS[step.type]
                    else:
                        options = []
                    if options:
                        widget.addItems(options)
                        index = widget.findText(str(value))
                        if index >= 0:
                            widget.setCurrentIndex(index)
                        widget.setStyleSheet(combo_style)
                    else:
                        widget = QLineEdit(str(value))
                        widget.setStyleSheet(line_style)
                elif key == 'assert_type':
                    widget = QComboBox()
                    widget.addItems(self.FIELD_OPTIONS['assert_type'])
                    index = widget.findText(str(value))
                    if index >= 0:
                        widget.setCurrentIndex(index)
                    widget.setStyleSheet(combo_style)
                elif key in self.FIELD_OPTIONS:
                    widget = QComboBox()
                    options = self.FIELD_OPTIONS[key]
                    widget.addItems(options)
                    index = widget.findText(str(value))
                    if index >= 0:
                        widget.setCurrentIndex(index)
                    widget.setStyleSheet(combo_style)
                elif key == 'direction':
                    if step.type == 'flick':
                        options = ['上', '下', '左', '右']
                    else:
                        options = ['上滑', '下滑', '左滑', '右滑', '自定义坐标']
                    widget = QComboBox()
                    widget.addItems(options)
                    index = widget.findText(str(value))
                    if index >= 0:
                        widget.setCurrentIndex(index)
                    widget.setStyleSheet(combo_style)
                elif key in ('locationValue', 'fromValue', 'toValue'):
                    widget = QLineEdit(str(value))
                    widget.setStyleSheet(line_style)
                    loc_value_widgets[key] = widget
                    container_layout_widget = QHBoxLayout()
                    container_layout_widget.addWidget(widget)
                    select_btn = QToolButton()
                    # 图标颜色跟随弹窗主题（暗色弹窗上深灰图标看不清，与动作卡片同规则）
                    _sel_icon_color = "#bbbbbb" if _is_dark_dlg else "#555555"
                    select_btn.setIcon(qta.icon('fa6s.folder-open', color=_sel_icon_color))
                    select_btn.setFixedSize(24, 24)
                    select_btn.setStyleSheet("border: none; background: transparent;")
                    # 不挂悬停提示：文件夹图标本身已说明动作（与动作卡片的元素库按钮一致）
                    select_btn.setToolTip("")
                    loc_type_key = key.replace('Value', 'Type')
                    loc_type_widget = loc_type_widgets.get(loc_type_key)
                    select_btn.setProperty('loc_type_widget', loc_type_widget)
                    select_btn.setProperty('value_widget', widget)
                    select_btn.clicked.connect(self._on_update_select_element)
                    container_layout_widget.addWidget(select_btn)
                    # 定位辅助按钮：与动作卡片同一套交互 ——
                    #   图像   → 相机（截屏取图）
                    #   其他   → 准星（从设备画面拾取，自动回填定位方式与值）
                    loc_btn = QToolButton()
                    loc_btn.setIcon(qta.icon('fa6s.crosshairs', color=_sel_icon_color))
                    loc_btn.setFixedSize(24, 24)
                    loc_btn.setStyleSheet("border: none; background: transparent;")
                    loc_btn.setToolTip("")
                    loc_btn.setProperty('value_widget', widget)
                    loc_btn.setProperty('is_dark', _is_dark_dlg)
                    loc_btn.clicked.connect(self._on_update_locator_btn)
                    container_layout_widget.addWidget(loc_btn)
                    locator_btns[key] = loc_btn
                    widget = container_layout_widget
                elif isinstance(value, int):
                    widget = QSpinBox()
                    widget.setRange(-999999, 999999)
                    widget.setValue(value)
                    widget.setStyleSheet(spin_style)
                elif isinstance(value, float):
                    widget = QDoubleSpinBox()
                    widget.setRange(-999999.0, 999999.0)
                    widget.setValue(value)
                    widget.setStyleSheet(spin_style)
                else:
                    widget = QLineEdit(str(value))
                    widget.setStyleSheet(line_style)

                if key not in param_widgets:
                    param_widgets[key] = widget

                label_text = label_map.get(key, key)
                # 技术字段加 tooltip 说明用途（录制生成的定位增强字段）
                if key == 'instance':
                    widget.setToolTip("资源ID 在当前页面有重复时的序号（从 0 开始），一般保持录制值即可")
                elif key == 'fallbackType':
                    widget.setToolTip("备用定位方式：主定位（资源ID）失效时自动改用此方式重试")
                elif key == 'fallbackValue':
                    widget.setToolTip("备用定位值：与备用定位方式配套使用")
                form.addRow(f"{label_text}:", widget)

            # 定位辅助按钮图标/行为随定位方式切换。放在循环之后统一连线：
            # params 字典顺序不保证 locationType 先出现，循环内取可能取不到 combo。
            for value_key, loc_btn in locator_btns.items():
                loc_type_widget = loc_type_widgets.get(value_key.replace('Value', 'Type'))
                if loc_type_widget is None:
                    loc_btn.setVisible(False)
                    continue
                loc_btn.setProperty('loc_type_widget', loc_type_widget)
                self._sync_update_locator_btn(loc_btn)
                loc_type_widget.currentTextChanged.connect(
                    lambda _text, b=loc_btn: self._sync_update_locator_btn(b))

            # 拾取到带 instance 的资源 ID 时，同步更新弹窗里的实例序号控件
            instance_spin = param_widgets.get('instance')
            if instance_spin is not None:
                for value_widget in loc_value_widgets.values():
                    value_widget._instance_spin = instance_spin

            # 元素操作步骤（点击/双击/长按/输入）补一个「超时(秒)」控件：
            # 老步骤/录制步骤的 params 里没有 timeout 字段，遍历时不会生成该控件，
            # 但执行端默认会等 10 秒。这里补上，让用户编辑老步骤时也能看到并调整。
            _ELEMENT_ACTION_TYPES = ('click', 'double_click', 'long_press', 'input')
            if step.type in _ELEMENT_ACTION_TYPES and 'timeout' not in step.params:
                timeout_spin = QSpinBox()
                timeout_spin.setRange(0, 999999)
                timeout_spin.setValue(10)          # 与执行端 DEFAULT_ELEMENT_WAIT_TIMEOUT 一致
                timeout_spin.setStyleSheet(spin_style)
                param_widgets['timeout'] = timeout_spin
                form.addRow("超时(秒):", timeout_spin)

            # 多点滑动的「滑动方式」（单指轨迹 / 双指同步）：老步骤参数里没有该字段，
            # 遍历时不会生成控件，这里补一个下拉，改老步骤时也能切到双指同步。
            if step.type == 'multi_swipe' and 'swipeMode' not in step.params:
                mode_combo = QComboBox()
                mode_combo.addItems(self.FIELD_OPTIONS['swipeMode'])
                mode_combo.setStyleSheet(combo_style)
                param_widgets['swipeMode'] = mode_combo
                form.addRow("滑动方式:", mode_combo)

            btn_layout = QHBoxLayout()
            btn_layout.setSpacing(12)

            cancel_btn = QPushButton("取消")
            cancel_btn.setObjectName("cancelBtn")
            cancel_btn.setFixedSize(100, 34)
            # 样式由 #UpdateStepDialog QPushButton#cancelBtn QSS 控制
            cancel_btn.clicked.connect(dialog.reject)

            ok_btn = QPushButton("确定")
            ok_btn.setFixedSize(100, 34)
            ok_btn.setStyleSheet("""
                QPushButton {
                    background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
                    color: white;
                    border: 1px solid #1D4FD7;
                    border-radius: 6px;
                    font-size: 14px;
                    font-weight: 500;
                }
                QPushButton:hover { background: #2F6EEF; }
                QPushButton:pressed { background: #1D4FD7; }
            """)
            ok_btn.clicked.connect(dialog.accept)

            btn_layout.addStretch()
            btn_layout.addWidget(ok_btn)
            btn_layout.addWidget(cancel_btn)
            btn_layout.addStretch()
            container_layout.addLayout(btn_layout)

            main_layout.addWidget(container)

            if dialog.exec() == QDialog.DialogCode.Accepted:
                new_name = name_edit.text().strip()
                new_params = {}
                element_id = None
                picked_instance = None

                # 透传原有的内部字段（UI 里没展示，避免被覆盖丢失）
                for _k in ('screenWidth', 'screenHeight',
                           'normalizedX', 'normalizedY',
                           'normalizedStartX', 'normalizedStartY',
                           'normalizedEndX', 'normalizedEndY'):
                    if _k in step.params:
                        new_params[_k] = step.params[_k]

                for key, widget in param_widgets.items():
                    if isinstance(widget, QHBoxLayout):
                        item = widget.itemAt(0)
                        if item:
                            w = item.widget()
                            if w and hasattr(w, 'property'):
                                elem_id = w.property('element_id')
                                if elem_id:
                                    element_id = elem_id
                                if key == 'locationValue':
                                    inst = w.property('pick_instance')
                                    if inst:
                                        picked_instance = int(inst)
                            if isinstance(w, QLineEdit):
                                new_params[key] = w.text()
                            else:
                                continue
                        else:
                            continue
                    elif isinstance(widget, QComboBox):
                        new_params[key] = widget.currentText()
                    elif isinstance(widget, QLineEdit):
                        new_params[key] = widget.text()
                    elif isinstance(widget, QSpinBox):
                        new_params[key] = widget.value()
                    elif isinstance(widget, QDoubleSpinBox):
                        new_params[key] = widget.value()
                    else:
                        pass

                if element_id:
                    new_params['element_id'] = element_id
                if picked_instance and 'instance' not in new_params:
                    new_params['instance'] = picked_instance

                if 'element_id' in new_params and self.element_controller:
                    elem_id = new_params['element_id']
                    elem = self.element_controller.get_element_by_id(elem_id)
                    if elem:
                        loc_type_key = None
                        for k in ('locationType', 'fromLocationType', 'toLocationType'):
                            if k in new_params:
                                loc_type_key = k
                                break
                        if loc_type_key:
                            loc_value_key = loc_type_key.replace('Type', 'Value')
                            if (new_params.get(loc_type_key) != elem.loc_type or
                                    new_params.get(loc_value_key) != elem.loc_value):
                                del new_params['element_id']
                        else:
                            pass
                    else:
                        del new_params['element_id']

                self.model.update_step(step_id, name=new_name, params=new_params)
                self.refresh_steps()

        except Exception as e:
            ErrorDialog.show_error(self.step_view, "更新步骤错误",
                                 f"更新步骤时发生错误:\n{str(e)}\n\n详情请查看控制台输出。")
            traceback.print_exc()

    def _on_update_select_element(self):
        if not self.element_controller:
            WarningDialog.show_warning(self.step_view, "提示", "元素库未初始化")
            return

        btn = self.sender()
        if not btn:
            return
        loc_type_widget = btn.property('loc_type_widget')
        value_widget = btn.property('value_widget')
        if not loc_type_widget or not value_widget:
            return

        dialog = ElementSelectorDialog(self.element_controller.element_model, self.step_view)
        dialog.element_selected.connect(
            lambda elem: self._apply_selected_element(elem, loc_type_widget, value_widget)
        )
        dialog.exec()

    def _sync_update_locator_btn(self, btn):
        """更新步骤弹窗里按定位方式切换辅助按钮图标：图像=相机，其余=准星。"""
        combo = btn.property('loc_type_widget')
        loc_type = combo.currentText() if isinstance(combo, QComboBox) else ""
        icon_name = 'fa6s.camera' if loc_type == '图像' else 'fa6s.crosshairs'
        color = "#bbbbbb" if bool(btn.property('is_dark')) else "#555555"
        btn.setIcon(qta.icon(icon_name, color=color))

    def _on_update_locator_btn(self):
        """更新步骤弹窗定位辅助按钮：图像→截屏取图，其余→从设备画面拾取。"""
        btn = self.sender()
        if btn is None:
            return
        combo = btn.property('loc_type_widget')
        if isinstance(combo, QComboBox) and combo.currentText() == '图像':
            self._on_update_capture_image()
        else:
            self._on_update_pick_element()

    def _on_update_pick_element(self):
        """更新步骤弹窗里的准星拾取：打开元素拾取面板并回填定位方式与定位值。"""
        btn = self.sender()
        value_widget = btn.property('value_widget') if btn else None
        loc_type_widget = btn.property('loc_type_widget') if btn else None
        if value_widget is None:
            return
        device_service = getattr(self, 'device_service', None)
        if not device_service or not getattr(device_service, 'device', None):
            WarningDialog.show_warning(self.step_view, "无法拾取", "请先在顶部工具栏连接设备")
            return
        from views.dialogs.element_pick_dialog import ElementPickDialog
        element_model = None
        if self.element_controller:
            element_model = getattr(self.element_controller, 'element_model', None)
        preferred = loc_type_widget.currentText() if isinstance(loc_type_widget, QComboBox) else ""
        try:
            dlg = ElementPickDialog(device_service, self.step_view,
                                    element_model=element_model,
                                    preferred_loc_type=preferred)
        except Exception as e:
            WarningDialog.show_warning(self.step_view, "打不开拾取面板", str(e))
            return
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result:
            return
        res = dlg.result
        if isinstance(loc_type_widget, QComboBox):
            idx = loc_type_widget.findText(res.get('loc_type') or '')
            if idx >= 0:
                loc_type_widget.setCurrentIndex(idx)
        value_widget.setText(res.get('loc_value') or "")
        value_widget.setProperty('element_id', None)
        info = res.get('info') or {}
        inst = int(info.get('instance') or 0) if res.get('loc_type') == "资源ID" else 0
        value_widget.setProperty('pick_instance', inst)
        spin = getattr(value_widget, '_instance_spin', None)
        if spin is not None:
            spin.setValue(inst)
        self._sync_update_locator_btn(btn)

    def _on_update_capture_image(self):
        """「更新步骤」对话框里直接截屏取图（定位方式=图像）。"""
        btn = self.sender()
        value_widget = btn.property('value_widget') if btn else None
        if value_widget is None:
            return
        device_service = getattr(self, 'device_service', None)
        if not device_service or not getattr(device_service, 'device', None):
            WarningDialog.show_warning(self.step_view, "无法截屏", "请先在顶部工具栏连接设备")
            return
        from views.dialogs.image_crop_dialog import ImageCropDialog
        try:
            dlg = ImageCropDialog(device_service, self.step_view)
        except Exception as e:
            WarningDialog.show_warning(self.step_view, "截屏失败", str(e))
            return
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_path:
            value_widget.setText(dlg.result_path)

    def _apply_selected_element(self, elem, loc_type_widget, value_widget):
        index = loc_type_widget.findText(elem.loc_type)
        if index >= 0:
            loc_type_widget.setCurrentIndex(index)
        value_widget.setText(elem.loc_value)
        value_widget.setProperty('element_id', elem.id)
        value_widget.setProperty('pick_instance', 0)

    def _on_delete_step(self, step_id):
        step = self.model._steps.get(step_id)
        if not step:
            return

        # 确认文案不展示具体步骤名（2026-12-20 用户要求）
        message = "确定要删除此步骤吗？"

        # 弹出美观确认对话框
        if not ConfirmDeleteDialog.ask(
                self.step_view,
                title="确认删除",
                message=message,
                detail="删除后该步骤将不可恢复。"
        ):
            return

        self.model.remove_step(step_id, self.current_case_id)
        self.refresh_steps()

    def _on_delete_steps(self, step_ids):
        """批量删除选中的步骤（步骤列表 Ctrl 多选 + Delete/右键菜单）"""
        if not step_ids:
            return
        if not ConfirmDeleteDialog.ask(
                self.step_view,
                title="确认批量删除",
                message="确定要删除选中的步骤吗？",
                detail="删除后这些步骤将不可恢复。"
        ):
            return
        for step_id in step_ids:
            self.model.remove_step(step_id, self.current_case_id)
        self.refresh_steps()

    def _on_batch_edit_steps(self, step_ids):
        """批量修改选中步骤的某个参数（步骤列表右键 →「批量修改参数…」）。

        对话框负责让用户选字段与新值，并说明「会改动几个 / 跳过几个」；
        这里只做落盘与刷新。绑定元素库的步骤是否一并改（并解除绑定）由对话框
        里的「作用范围」决定 —— 因为那些步骤运行时以元素库为准。
        """
        if not step_ids:
            return
        steps = [self.model._steps.get(sid) for sid in step_ids]
        steps = [s for s in steps if s is not None]
        if not steps:
            show_toast(message="选中的步骤已不存在")
            return

        dialog = BatchEditStepsDialog(steps, parent=self.step_view)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        result = dialog.result_value()
        if not result:
            return
        key, value, unbind = result['key'], result['value'], result['unbind']
        # 只改对话框明确挑中的步骤：绑定元素库的步骤是否包含在内，由对话框的
        # 「作用范围」决定，控制器不要自己按「有没有这个字段」重新挑一遍。
        targets = set(result.get('step_ids') or ())

        changed = 0
        unbound = 0
        for step in steps:
            if step.id not in targets:
                continue
            if not isinstance(step.params, dict):
                step.params = {}
            params = step.params
            if key not in params:
                continue
            if unbind and params.get('element_id'):
                # 解除元素库绑定：之后直接用步骤里的定位方式 / 定位值
                params.pop('element_id', None)
                unbound += 1
            params[key] = value
            changed += 1

        if not changed:
            show_toast(message="没有步骤被修改")
            return

        self.model.save()
        self.refresh_steps()

        detail = f"已把 {changed} 个步骤的「{label_of(key)}」改为「{value}」"
        if unbound:
            detail += f"（其中 {unbound} 个已解除元素库绑定）"
        show_toast(message=detail, duration=3000)

    def _on_duplicate_step(self, step_id):
        if self.current_case_id:
            new_step = self.model.duplicate_step(step_id, self.current_case_id)
            if new_step:
                self.refresh_steps()

    # ========== 步骤模板 ==========
    def _on_save_as_template(self, step_ids):
        """把选中的步骤存成模板。"""
        if not self.current_case_id or not step_ids:
            show_toast(message="请先选中要保存的步骤")
            return
        # 按结构取（不是拿展开列表过滤）：循环体在展开列表里会出现 N 次，
        # 直接过滤会让模板里存进 N 份重复快照；顺带把结构一起拿到，
        # 插入时才能把循环块还原出来
        steps, structure = self.model.collect_template_selection(
            self.current_case_id, step_ids)
        if not steps:
            show_toast(message="选中的步骤已不存在，请刷新后重试")
            return

        dlg = SaveTemplateDialog(self.step_view, steps,
                                 existing_groups=sorted(self.template_model.groups().keys()))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        ok, msg = self.template_model.save_from_steps(
            dlg.result_name, dlg.result_group, steps, structure=structure)
        # 成功只提示「已保存」：模板名和步骤数用户自己刚填的，重复念一遍是噪音
        show_toast(message="已保存" if ok else msg, duration=2500)

    def _on_insert_template(self, index):
        """在 index 位置插入模板里的步骤（-1 = 末尾）。"""
        if self.current_case_id is None:
            show_toast(message="请先在项目树中选择一个用例")
            return

        current = self.model.get_steps_for_case(self.current_case_id)
        if index is None or index < 0 or index > len(current):
            position_text = "插入到末尾"
        elif index == 0:
            position_text = "插入到最前面"
        else:
            position_text = f"插入到第 {index} 步之后"

        dlg = TemplatePickerDialog(self.step_view, self.template_model, position_text)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        snapshots = dlg.result_steps or []
        if not snapshots:
            return

        steps = [Step(id=-1,
                      type=str(s.get("type") or ""),
                      name=str(s.get("name") or ""),
                      params=dict(s.get("params") or {}),
                      condition=(s.get("condition") or None))
                 for s in snapshots]
        # 带循环块的模板按结构插（块被还原）；老模板没有 structure，走扁平
        new_ids = self.model.insert_structure_at(
            self.current_case_id, index, steps, dlg.result_structure)
        self.refresh_steps()
        self.step_view.flash_steps(new_ids)
        show_toast(message="已插入", duration=2000)

    def _on_add_step_from_card(self, action_type, params, name):
        if self.current_case_id is None:
            show_toast(message="请先在项目树中选择一个用例")
            return
        step = Step(id=-1, type=action_type, name=name, params=params)
        self.model.add_step_to_case(self.current_case_id, step)
        self.refresh_steps()

    # ========== 录制功能 ==========
    def toggle_recording(self):
        if not self.device_service:
            show_toast(message="设备服务未初始化")
            return

        # 快速检查设备是否在线
        if not self.device_service.check_device_online():
            show_toast(message="未检测到设备")
            return

        if self.device_service.device is None:
            if self.device_service.serial:
                try:
                    self.device_service.connect(self.device_service.serial)
                    if self.device_service.device is None:
                        show_toast(message="设备连接失败")
                        return
                except Exception:
                    show_toast(message="设备连接失败")
                    return
            else:
                show_toast(message="请先选择设备")
                return

        if not self.current_case_id:
            show_toast(message="请先在项目树中选择一个用例")
            return

        if not self._recording:
            self._start_recording()
        else:
            self._stop_recording()

    def _start_recording(self):
        # ---- 防御：若上一次录制线程仍在跑（join 超时残留），强制清理 ----
        if self._recording_thread and self._recording_thread.is_alive():
            # 先杀旧 getevent 子进程，让 readline 立刻返回
            old_proc = getattr(self, '_getevent_process', None)
            if old_proc is not None:
                try:
                    old_proc.terminate()
                except Exception:
                    pass
                try:
                    old_proc.wait(timeout=1)
                except Exception:
                    try:
                        old_proc.kill()
                    except Exception:
                        pass
            # 强制等旧线程退出
            self._recording_thread.join(timeout=3)
            # 若还活着，说明 readline 完全卡死了，只能靠 daemon 在进程退出时回收

        # ---- 探测触摸设备（车机可能有多块屏）----
        devices = self._detect_touch_devices()
        if not devices:
            show_toast(message="未检测到触摸设备，无法录制")
            return

        if len(devices) == 1:
            self._selected_touch_device = devices[0]
        else:
            chosen = self._ask_touch_device(devices)
            if chosen is None:
                return  # 用户取消
            self._selected_touch_device = chosen

        # 把量程缓存到 self，供 _raw_to_screen 使用
        self._touch_max_x = self._selected_touch_device.get('max_x')
        self._touch_max_y = self._selected_touch_device.get('max_y')

        self._recording = True
        self._events = []
        self._stop_event = threading.Event()
        self._getevent_process = None  # 重置进程引用

        # ---- 初始化 dump 队列和缓存 ----
        import queue as _queue
        self._dump_queue = _queue.Queue()
        self._dump_stop = threading.Event()
        self._element_cache = {}
        self._element_cache_lock = threading.Lock()

        # ---- 先起 dump worker（保证第一个 down 就能被消费）----
        self._dump_worker_alive = True
        self._dump_thread = threading.Thread(
            target=self._dump_worker, daemon=True, name="u2-dump-worker"
        )
        self._dump_thread.start()

        # ---- 再起录制线程 ----
        self._recording_thread = threading.Thread(
            target=self._record_loop, daemon=True, name="recorder"
        )
        self._recording_thread.start()

        self.step_view.set_recording_state(True)
        main_window = self.step_view.window()
        if hasattr(main_window, '_update_record_button_state'):
            main_window._update_record_button_state()

    def _dump_worker(self):
        """
        独立线程：从 _dump_queue 取 (ts, x, y)，先等页面稳定再 dump 反查。
        - 由 up 事件（tap）喂数据，无轮询开销
        - 反查前先 sleep 一小段，等点击触发的动画/路由切换稳定下来，
          提高 dump 到的 UI 与用户实际点击目标的一致性
        - dump 失败时缓存 None，生成步骤时退化为坐标
        """
        import queue as _queue

        while self._dump_worker_alive:
            try:
                item = self._dump_queue.get(timeout=0.2)
            except _queue.Empty:
                if self._dump_stop.is_set():
                    break
                continue

            if item is None:                       # 哨兵，通知退出
                break

            ts, x, y = item
            # 页面稳定等待：点击后 UI 可能还在动（动画、列表刷新、路由切换），
            # 稍等片刻让界面落定，再 dump 反查才准。等的是这段 sleep，不阻塞录制主循环。
            # 若队列里还有待处理项（用户连续快速点击），跳过 sleep —— 排队时间已自然
            # 覆盖了稳定等待，再睡只会让整体反查更慢。
            if self._dump_queue.qsize() == 0:
                time.sleep(0.35)
            print(f"[dump worker] 开始反查 ({x},{y})，队列剩余 {self._dump_queue.qsize()}")
            try:
                elem = self._get_element_at(int(x), int(y))
            except Exception as e:
                print(f"[dump worker] ({x},{y}) 反查异常: {e}")
                elem = None
            print(f"[dump worker] ({x},{y}) 反查结果: {elem}")

            with self._element_cache_lock:
                self._element_cache[(ts, int(x), int(y))] = elem

        self._dump_worker_alive = False

    def _record_loop(self):
        # ---- 获取屏幕分辨率（优先 Override size），并换算到当前显示方向 ----
        # `wm size` 给的是**面板原始朝向**的尺寸：手机横屏游戏时它仍是竖屏的
        # 1084x2412，而触摸坐标、截图、input tap 用的都是 2412x1084。
        # 不换算的话，make_loc_params 里的 x/width 会超过 1，回放整体错位。
        try:
            size_output = self.device_service.device.shell("wm size")
            out_str = size_output
            if hasattr(size_output, 'output'):
                out_str = size_output.output or ''
            out_str = str(out_str)

            # ★ 优先 Override（车机/投屏场景常见）
            m = re.search(r'Override size:\s*(\d+)x(\d+)', out_str)
            if not m:
                m = re.search(r'Physical size:\s*(\d+)x(\d+)', out_str)
            if not m:
                m = re.search(r'(\d+)x(\d+)', out_str)

            if m:
                self._screen_width = int(m.group(1))
                self._screen_height = int(m.group(2))
            else:
                self._screen_width, self._screen_height = 1080, 1920
        except Exception:
            self._screen_width, self._screen_height = 1080, 1920

        # 取当前旋转角度：录制期间切了屏幕方向也得按新方向算，所以放在这里而不是缓存
        self._screen_rotation = self._query_display_rotation()
        if self._screen_rotation in (1, 3) and self._screen_width < self._screen_height:
            # 只在 panel 本身是竖的时候交换：车机 wm size 本来就是 2560x1440（宽>高），
            # 即使 rotation 报 1 也不能换，否则反而错。
            self._screen_width, self._screen_height = (
                self._screen_height, self._screen_width)

        # ---- 诊断日志 ----
        orientation = "横屏" if self._screen_width > self._screen_height else "竖屏"
        print(f"[录制] 屏幕: {self._screen_width}x{self._screen_height} ({orientation}), "
              f"rotation={self._screen_rotation}")

        dev = self._selected_touch_device or {}
        print(f"[录制] 使用触摸设备: {dev.get('path')} ({dev.get('name')})")
        print(f"[录制] 触摸量程: max_x={self._touch_max_x}, max_y={self._touch_max_y}")

        # ---- 量程-分辨率一致性校验（车机上很重要）----
        # 必须拿**面板朝向**的尺寸来比：_screen_width/height 已经换算成显示朝向，
        # 横屏下和触摸量程是差 90 度的，直接比会出现虚假的「量程比例异常」。
        if self._touch_max_x and self._touch_max_y and self._screen_width and self._screen_height:
            if self._screen_rotation in (1, 3):
                panel_w, panel_h = self._screen_height, self._screen_width
            else:
                panel_w, panel_h = self._screen_width, self._screen_height
            ratio_x = self._touch_max_x / panel_w
            ratio_y = self._touch_max_y / panel_h
            if ratio_x > 0 and ratio_y > 0:
                drift = abs(ratio_x - ratio_y) / max(ratio_x, ratio_y)
                if drift > 0.2:
                    print(f"[录制] ⚠ 量程比例异常: X缩放={ratio_x:.2f}, Y缩放={ratio_y:.2f}, "
                          f"偏差 {drift * 100:.1f}% —— 可能探测到了错误的触摸设备")
                else:
                    print(f"[录制] 量程比例正常: 触摸插值倍数 ≈ {ratio_x:.2f}")

        # 兼容两种 getevent 输出格式：
        #   指定设备:  [ 12.345678] 0003 0035 00000f3c
        #   不指定设备: [ 12.345678] /dev/input/event0: 0003 0035 00000f3c
        event_pattern = re.compile(
            r'\[\s*([\d.]+)\]\s+'
            r'(?:[^\s:]+:\s+)?'  # 可选的 "devicePath: " 前缀
            r'([0-9a-f]{4})\s+'
            r'([0-9a-f]{4})\s+'
            r'([0-9a-f]+)'
        )

        # ★ 只监听选定的触摸设备（车机多屏场景关键）
        device_path = dev.get('path')
        if device_path:
            cmd = [get_adb_path(), 'shell', 'getevent', '-t', device_path]
        else:
            cmd = [get_adb_path(), 'shell', 'getevent', '-t']

        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,  # ★ 合并到 stdout，方便看错误
            text=True,
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
        )

        # 保存引用，停止录制时可强制终止
        self._getevent_process = process

        # ============ 以下是主循环（上一轮漏掉的部分）============
        touch_down = False
        current_x = 0
        current_y = 0
        down_time = 0
        down_x = 0
        down_y = 0

        # 调试统计
        _read_lines = 0
        _matched_lines = 0
        _sample_printed = 0

        while not self._stop_event.is_set():
            line = process.stdout.readline()
            if not line:
                if process.poll() is not None:
                    break
                else:
                    continue
            line = line.strip()
            if not line:
                continue
            if 'add device' in line:
                continue

            _read_lines += 1
            # 打印前 5 条原始行，便于核对格式
            if _sample_printed < 5:
                print(f"[录制] 原始行[{_sample_printed}]: {line!r}")
                _sample_printed += 1

            match = event_pattern.match(line)
            if not match:
                continue

            _matched_lines += 1

            timestamp = float(match.group(1))
            ev_type = int(match.group(2), 16)
            ev_code = int(match.group(3), 16)
            ev_value = int(match.group(4), 16)

            if ev_type == 3:
                if ev_code == 0x35:
                    current_x = ev_value
                elif ev_code == 0x36:
                    current_y = ev_value

            elif ev_type == 1 and ev_code == 330:
                if ev_value == 1 and not touch_down:
                    # ========== down 事件 ==========
                    touch_down = True
                    down_time = timestamp

                    # ★ 把触摸屏原始坐标换算为屏幕坐标
                    screen_x, screen_y = self._raw_to_screen(current_x, current_y)
                    down_x = screen_x
                    down_y = screen_y

                    self._events.append({
                        'type': 'down',
                        'x': screen_x,
                        'y': screen_y,
                        'timestamp': timestamp
                    })

                    # 不再在 down 瞬间 dump：点击会触发页面动画/路由切换，
                    # 此时 dump 到的可能是点击前的旧 UI，反查出的控件对应不上。
                    # 改为 up 后、页面稳定了再反查（见 up 分支）。

                elif ev_value == 0 and touch_down:
                    # ========== up 事件 ==========
                    touch_down = False
                    screen_x, screen_y = self._raw_to_screen(current_x, current_y)

                    self._events.append({
                        'type': 'up',
                        'x': screen_x,
                        'y': screen_y,
                        'timestamp': timestamp
                    })

                    # swipe 判定（用换算后的屏幕坐标）
                    dx = screen_x - down_x
                    dy = screen_y - down_y
                    is_swipe = (dx * dx + dy * dy) ** 0.5 >= 80
                    if is_swipe:
                        # 滑动不反查（起点坐标会被置 None，生成步骤时退化为坐标滑动）
                        with self._element_cache_lock:
                            key = (down_time, int(down_x), int(down_y))
                            if key in self._element_cache:
                                self._element_cache[key] = None
                    else:
                        # tap：抬手后才反查。dump worker 拿到后会先等页面稳定再 dump
                        if self._dump_queue is not None:
                            try:
                                self._dump_queue.put_nowait(
                                    (down_time, down_x, down_y)
                                )
                            except Exception:
                                pass

        print(f"[录制] 循环退出：读到 {_read_lines} 行，正则匹配 {_matched_lines} 行")

        try:
            process.terminate()
        except Exception:
            pass
        try:
            process.wait(timeout=2)
        except Exception:
            try:
                process.kill()
            except Exception:
                pass

    def _detect_touch_devices(self):
        """
        解析 getevent -p 输出，返回所有触摸设备的列表。

        返回: [
            {'path': '/dev/input/event3', 'name': 'input_mt_wrapper',
             'max_x': 8671, 'max_y': 19295, 'has_prop_direct': True},
            ...
        ]

        识别条件（满足任一即可）：
        - input props 里含 INPUT_PROP_DIRECT（标准触摸屏）
        - 同时有 ABS_MT_POSITION_X (0x35) 和 Y (0x36) 的 max 值
        - 设备名含 touch / mt_wrapper / input_mt（车机常见命名）

        注意：getevent -p 里 ABS 事件用 16 进制码表示，0035=X, 0036=Y。
        """
        try:
            result = subprocess.run(
                [get_adb_path(), 'shell', 'getevent', '-p'],
                capture_output=True, text=True, timeout=8,
                creationflags=subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            )
            out = result.stdout or ""
        except Exception as e:
            print(f"[录制] 探测触摸设备失败: {e}")
            return []

        if not out.strip():
            print("[录制] getevent -p 无输出")
            return []

        # 按 "add device N: /dev/input/eventX" 切块
        blocks = re.split(
            r'(?=^add device\s+\d+:\s*/dev/input/event\d+)',
            out, flags=re.MULTILINE
        )

        devices = []
        for block in blocks:
            block = block.strip()
            if not block:
                continue

            m = re.match(r'add device\s+\d+:\s*(/dev/input/\S+)', block)
            if not m:
                continue
            path = m.group(1)

            # 提取 name
            name = ''
            nm = re.search(r'name:\s*"([^"]*)"', block)
            if nm:
                name = nm.group(1)

            # 提取 max_x / max_y（16 进制码 0035/0036）
            max_x = None
            max_y = None
            for line in block.splitlines():
                m2 = re.match(
                    r'\s*(0035|0036)\s*:\s*value\s+\S+,\s*min\s+\S+,\s*max\s+(-?\d+)',
                    line
                )
                if m2:
                    code = m2.group(1)
                    val = int(m2.group(2))
                    if code == '0035':
                        max_x = val
                    else:
                        max_y = val
                    continue
                # 兜底：部分 ROM 输出带名字
                if 'ABS_MT_POSITION_X' in line and max_x is None:
                    m3 = re.search(r'\bmax\s+(-?\d+)', line)
                    if m3:
                        max_x = int(m3.group(1))
                elif 'ABS_MT_POSITION_Y' in line and max_y is None:
                    m3 = re.search(r'\bmax\s+(-?\d+)', line)
                    if m3:
                        max_y = int(m3.group(1))

            has_prop_direct = 'INPUT_PROP_DIRECT' in block

            # 识别条件
            name_lower = name.lower()
            name_hit = any(k in name_lower for k in ('touch', 'mt_wrapper', 'input_mt'))
            abs_hit = (max_x is not None and max_y is not None
                       and max_x > 0 and max_y > 0)
            is_touch = has_prop_direct or abs_hit or name_hit

            if is_touch:
                devices.append({
                    'path': path,
                    'name': name or path,
                    'max_x': max_x,
                    'max_y': max_y,
                    'has_prop_direct': has_prop_direct,
                })

        print(f"[录制] 探测到 {len(devices)} 个触摸设备:")
        for d in devices:
            print(f"  - {d['path']} ({d['name']}) "
                  f"max_x={d['max_x']} max_y={d['max_y']} "
                  f"direct={d['has_prop_direct']}")
        return devices

    def _ask_touch_device(self, devices):
        """
        多个触摸设备时，弹窗让用户选择。
        返回选中的设备 dict；用户取消返回 None。
        """
        from PyQt6.QtWidgets import QInputDialog

        items = []
        for d in devices:
            label = f"{d['name']}  ({d['path']})"
            if d['max_x'] and d['max_y']:
                label += f"  [{d['max_x']}×{d['max_y']}]"
            if d['has_prop_direct']:
                label += "  ✓"
            items.append(label)

        item, ok = QInputDialog.getItem(
            self.step_view,
            "选择触摸设备",
            f"检测到 {len(devices)} 个触摸设备，请选择要录制的屏幕：\n"
            f"（带 ✓ 的是标准触摸屏，推荐优先选）",
            items, 0, False
        )
        if not ok or not item:
            return None
        idx = items.index(item)
        return devices[idx]

    def _query_display_rotation(self) -> int:
        """当前屏幕旋转角度（0/1/2/3 对应 0/90/180/270 度）。取不到按 0 处理。"""
        try:
            info = self.device_service.device.info
            return int(info.get('displayRotation', 0))
        except Exception:
            return 0

    def _raw_to_screen(self, raw_x, raw_y):
        """把触摸面板原始坐标换算成**当前显示方向**的屏幕坐标。量程未知时原样返回。

        触摸面板报的是**物理面板坐标**，不随显示旋转 —— 量程 max_x/max_y 的比值
        等于面板朝向的宽高比（本机 8671:19295 ≈ 1084:2412，即面板是竖的）。
        横屏时必须再做一次旋转映射，否则录下来的点整体错位。

        实测（2026-11-07，部落冲突横屏 rotation=1）：点左下角战斗按钮，
        raw=(925,1477)。按量程映射得显示坐标 (185,968)，落在按钮范围
        x112~306 / y875~1045 内 —— 与直接按量程线性缩放得到的 (116,185) 完全不同。
        """
        mx = getattr(self, '_touch_max_x', None)
        my = getattr(self, '_touch_max_y', None)

        # 车机兼容：量程异常（为 None / <= 0 / 明显不合理）时不做换算
        if not mx or not my or mx <= 0 or my <= 0:
            return raw_x, raw_y

        # 归一化到面板比例（0~1）：与屏幕分辨率无关，所以先归一化再按方向映射
        nx = raw_x / mx
        ny = raw_y / my

        sw, sh = self._screen_width, self._screen_height
        rot = getattr(self, '_screen_rotation', 0)

        # 量程与屏幕几乎 1:1 且不旋转（车机最常见）：直接返回，避免 1px 漂移
        # 和「越界」误报（mx=2559、sw=2560 时 raw/(2559)*2560 会多出 1px）
        if rot == 0 and mx == sw - 1 and my == sh - 1:
            return raw_x, raw_y

        if rot == 1:       # 90 度：横轴来自面板纵轴，纵轴来自反过来的横轴
            fx, fy = ny, 1.0 - nx
        elif rot == 3:     # 270 度：与 90 度反向
            fx, fy = 1.0 - ny, nx
        elif rot == 2:     # 180 度：两轴都翻
            fx, fy = 1.0 - nx, 1.0 - ny
        else:              # 0 度：面板与显示同向（车机、竖屏手机走这里）
            fx, fy = nx, ny

        sx = int(round(fx * sw))
        sy = int(round(fy * sh))

        # 越界保护：换算后如果超出屏幕像素索引范围，说明量程探测可能错了
        # 注意：像素索引有效范围是 [0, screen_width - 1]，
        # 所以判断要用 >= 而不是 >，否则 sx == screen_width 会漏网
        if sx < 0 or sx >= sw or sy < 0 or sy >= sh:
            print(f"[录制] ⚠ 换算越界: raw=({raw_x},{raw_y}) → screen=({sx},{sy}), "
                  f"量程=({mx},{my}), 分辨率=({sw},{sh}), rotation={rot}")
            sx = max(0, min(sx, sw - 1))
            sy = max(0, min(sy, sh - 1))

        return sx, sy

    def _stop_recording(self):
        # ---- 1. 停录制线程 ----
        self._stop_event.set()

        # ★ 关键：杀掉 getevent 子进程，让 _record_loop 里的 readline 收到 EOF 返回，
        #   否则 join 会一直超时，线程残留，导致下次录制多线程叠加
        proc = getattr(self, '_getevent_process', None)
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=1)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
            self._getevent_process = None

        # 现在线程应该能正常退出了，join 基本瞬间返回
        if self._recording_thread and self._recording_thread.is_alive():
            self._recording_thread.join(timeout=3)
        self._recording = False

        # ---- 2. 停 dump worker，等队列消化完 ----
        self._dump_stop.set()
        if self._dump_thread and self._dump_thread.is_alive():
            # 按剩余任务数估算等待时长；每个 dump 约 0.3~0.8s
            remain = self._dump_queue.qsize() if self._dump_queue else 0
            max_wait = min(30.0, max(3.0, remain * 1.0))
            self._dump_thread.join(timeout=max_wait)

            # 超时兜底：强制喂哨兵并标记退出
            if self._dump_thread.is_alive():
                self._dump_worker_alive = False
                try:
                    self._dump_queue.put_nowait(None)
                except Exception:
                    pass
                self._dump_thread.join(timeout=2)

        self.step_view.set_recording_state(False)

        events_copy = self._events.copy()
        self._events = []

        main_window = self.step_view.window()
        if hasattr(main_window, '_update_record_button_state'):
            main_window._update_record_button_state()

        if not events_copy:
            show_toast(message="未录制到操作")
            return

        # ---- 3. 询问用户是否要反查控件（自定义样式，跟随主题）----
        from utils.dialogs import QuestionDialog
        tap_count = sum(1 for e in events_copy if e['type'] == 'down')
        self._prefer_element_lookup = QuestionDialog.ask(
            self.step_view,
            title="录制完成",
            message=f"共录制到 {tap_count} 次按下操作。\n是否自动反查控件（生成资源ID/文本定位）？",
            detail="是：更稳定，但生成步骤时会稍慢；否：只生成坐标步骤，速度快",
            yes_text="反查",
            no_text="不反查",
            default_yes=True,
        )

        # ---- 4. 异步生成步骤 ----
        # 提示用户正在生成（反查 + 生成需要几秒，没有反馈会像卡死）
        show_toast(message=f"正在生成步骤（{tap_count} 次点击反查中），请稍候…", duration=3000)

        def process_events():
            try:
                steps = self._build_steps_from_events(events_copy)
                self.steps_preview.emit(steps)
            except Exception:
                import traceback
                traceback.print_exc()
                self.steps_preview.emit([])

        threading.Thread(target=process_events, daemon=True).start()

    def _build_steps_from_events(self, events):
        gestures = self._detect_gestures(events)
        steps = []
        prefer_element = getattr(self, '_prefer_element_lookup', True)

        # ---------- 从异步缓存取元素，miss 时同步补一次 ----------
        def get_element_for_gesture(g):
            if not prefer_element:
                return None

            key = (g['down_time'], int(g['start_x']), int(g['start_y']))

            with self._element_cache_lock:
                if key in self._element_cache:
                    return self._element_cache[key]

            # 缓存 miss（极少见：down 事件被丢弃 / worker 被杀）
            try:
                elem = self._get_element_at(int(g['start_x']), int(g['start_y']))
            except Exception:
                elem = None

            with self._element_cache_lock:
                self._element_cache[key] = elem
            return elem

        def make_loc_params(x, y, gesture=None):
            """优先语义定位（资源ID/文本/描述），坐标兜底。
            所有分支都带上归一化坐标，回放时可按当前分辨率自适应。

            返回 (params, source_package)：source_package 是定位到的那条元素
            所属的包名，用于在录制预览里标出「这条步骤落在了系统 UI 上」。
            """
            cur_w = self._screen_width or 1080
            cur_h = self._screen_height or 1920
            norm_x = round(int(x) / cur_w, 4)
            norm_y = round(int(y) / cur_h, 4)

            base = {
                'screenWidth': self._screen_width,
                'screenHeight': self._screen_height,
                'normalizedX': norm_x,
                'normalizedY': norm_y,
            }

            if prefer_element and gesture is not None:
                elem = get_element_for_gesture(gesture)
                if elem:
                    rid = (elem.get('resourceId') or '').strip()
                    text = (elem.get('text') or '').strip()
                    desc = (elem.get('description') or '').strip()
                    pkg = (elem.get('package') or '').strip()

                    # 优先级：资源ID > 文本 > 描述
                    if rid:
                        params = dict(base, locationType='资源ID', locationValue=rid)
                        # 资源ID 有重复时带上实例序号，回放时精确定位到第 N 个
                        if (elem.get('resourceIdCount') or 1) > 1:
                            params['instance'] = elem.get('instance', 0)
                        # 双保险：同时保留文本，资源ID 失效时回放可退回文本定位
                        if text and len(text) <= 60:
                            params['fallbackType'] = '文本'
                            params['fallbackValue'] = text
                        return params, pkg
                    if text and len(text) <= 60:
                        return dict(base, locationType='文本', locationValue=text), pkg
                    if desc:
                        return dict(base, locationType='描述', locationValue=desc), pkg

            # 兜底：坐标
            return dict(base, locationType='坐标',
                        locationValue=f"{int(x)},{int(y)}"), ''

        def make_name(action, params):
            lt = params.get('locationType', '')
            lv = params.get('locationValue', '')
            if lt == '资源ID':
                short = lv.split('/')[-1] if '/' in lv else lv
                return f"{action} - {short}"
            if lt in ('文本', '描述'):
                short = lv[:20] + ('…' if len(lv) > 20 else '')
                return f"{action} - {short}"
            return f"{action} ({lv})"

        # ---------- 手势 → 步骤 ----------
        i = 0
        while i < len(gestures):
            g = gestures[i]

            # 双击合并
            if (i + 1 < len(gestures)
                    and g['type'] == 'tap'
                    and gestures[i + 1]['type'] == 'tap'
                    and gestures[i + 1]['down_time'] - g['up_time'] < 0.4
                    and abs(g['start_x'] - gestures[i + 1]['start_x']) < 80
                    and abs(g['start_y'] - gestures[i + 1]['start_y']) < 80):
                params, pkg = make_loc_params(g['start_x'], g['start_y'], g)
                steps.append({
                    'type': 'double_click',
                    'params': params,
                    'name': make_name('双击', params),
                    'sourcePackage': pkg,
                })
                i += 2
                continue

            if g['type'] == 'tap':
                if g['duration'] >= 0.8:
                    params, pkg = make_loc_params(g['start_x'], g['start_y'], g)
                    params['longPressMs'] = int(g['duration'] * 1000)
                    steps.append({
                        'type': 'long_press',
                        'params': params,
                        'name': make_name('长按', params),
                        'sourcePackage': pkg,
                    })
                else:
                    # 输入框识别：点击坐标若落在输入框上、且该框里已有文字，
                    # 就把这步升级为「输入」步骤（点击输入框 + 输入文字），
                    # 覆盖「点输入框 → 打字」这类软键盘操作（触摸 getevent 拿不到字符，
                    # 只能靠录制结束时反查输入框的最终文本）。
                    input_step = self._try_build_input_step(g, prefer_element)
                    if input_step:
                        steps.append(input_step)
                    else:
                        params, pkg = make_loc_params(g['start_x'], g['start_y'], g)
                        steps.append({
                            'type': 'click',
                            'params': params,
                            'name': make_name('点击', params),
                            'sourcePackage': pkg,
                        })
            else:
                dx = g['end_x'] - g['start_x']
                dy = g['end_y'] - g['start_y']
                distance = g['distance']
                if abs(dx) > abs(dy):
                    direction = '右滑' if dx > 0 else '左滑'
                else:
                    direction = '下滑' if dy > 0 else '上滑'

                cur_w = self._screen_width or 1080
                cur_h = self._screen_height or 1920
                steps.append({
                    'type': 'swipe',
                    'params': {
                        'direction': direction,
                        'startX': int(g['start_x']),
                        'startY': int(g['start_y']),
                        'endX': int(g['end_x']),
                        'endY': int(g['end_y']),
                        'screenWidth': self._screen_width,
                        'screenHeight': self._screen_height,
                        'normalizedStartX': round(g['start_x'] / cur_w, 4),
                        'normalizedStartY': round(g['start_y'] / cur_h, 4),
                        'normalizedEndX': round(g['end_x'] / cur_w, 4),
                        'normalizedEndY': round(g['end_y'] / cur_h, 4),
                    },
                    'name': f"{direction} ({int(distance)}px)"
                })

            i += 1

        return steps

    # 输入框 class 特征：uiautomator2 dump 里可输入文字的控件类名
    _INPUT_FIELD_CLASS_MARKERS = ('EditText', 'AutoCompleteTextView', 'SearchView')

    def _try_build_input_step(self, gesture, prefer_element):
        """判断一次 tap 是否落在输入框上、且该框里已有文字；是则构造 input 步骤。

        软键盘打字在触摸 getevent 里只有点击软键盘键位的坐标，拿不到字符本身，
        所以靠「录制结束时反查输入框的最终文本」来还原输入内容。
        返回 dict（input 步骤）或 None（不是输入框/没文字，保持普通 click）。

        性能关键：判断「是否输入框」优先用 dump worker 的缓存（tap 反查结果），
        **零额外 dump 开销**；只有确认是输入框、需要拿最终输入文字时才额外 dump
        一次（此时页面正停在输入框上，text 是用户打完的最终值）。
        之前版本对每个 tap 无条件重新 dump 一次（不走缓存），反查时间直接翻倍，
        且停止后页面已切换、反查出的是错误控件（用户实测日志定位到此问题）。
        """
        if not prefer_element:
            return None
        x, y = int(gesture['start_x']), int(gesture['start_y'])

        # 1) 先查缓存：dump worker 在 tap 反查时已存过该坐标的元素信息
        key = (gesture['down_time'], x, y)
        with self._element_cache_lock:
            elem = self._element_cache.get(key)

        if elem is None:
            # 缓存 miss（该 tap 没有反查记录）：保守起见不额外 dump，保持 click
            return None

        # 2) 用缓存的 className 判断是否输入框（类名不随打字变化，缓存值可信）
        cls = (elem.get('className') or '').strip()
        if not any(m in cls for m in self._INPUT_FIELD_CLASS_MARKERS):
            return None

        # 3) 确认是输入框：再反查一次拿**最终输入文字**
        #    （缓存里的 text 是点击时刻的值——当时用户还没打字，是空/旧值）
        try:
            final_elem = self._get_element_at(x, y)
        except Exception:
            final_elem = None
        text = ((final_elem or {}).get('text') or '').strip()
        if not text:
            # 没拿到最终文字（页面已切换/输入框为空）：退回普通 click
            return None

        # 4) 构造 input 步骤：定位到该输入框，输入 text
        params = {
            'screenWidth': self._screen_width,
            'screenHeight': self._screen_height,
            'normalizedX': round(x / (self._screen_width or 1080), 4),
            'normalizedY': round(y / (self._screen_height or 1920), 4),
            'text': text,
        }
        rid = ((final_elem or elem).get('resourceId') or '').strip()
        if rid:
            params['locationType'] = '资源ID'
            params['locationValue'] = rid
            if ((final_elem or elem).get('resourceIdCount') or 1) > 1:
                params['instance'] = (final_elem or elem).get('instance', 0)
        else:
            params['locationType'] = '文本'
            params['locationValue'] = text

        name = f"输入 {text[:20]}{'…' if len(text) > 20 else ''}"
        return {'type': 'input', 'params': params, 'name': name,
                'sourcePackage': ((final_elem or elem).get('package') or '').strip()}

    def _detect_gestures(self, events):
        gestures = []
        i = 0
        while i < len(events):
            ev = events[i]
            if ev['type'] == 'down':
                start_x = ev['x']
                start_y = ev['y']
                down_time = ev['timestamp']
                j = i + 1
                while j < len(events) and events[j]['type'] != 'up':
                    j += 1
                if j < len(events):
                    up_ev = events[j]
                    end_x = up_ev['x']
                    end_y = up_ev['y']
                    up_time = up_ev['timestamp']
                    duration = up_time - down_time
                    dx = end_x - start_x
                    dy = end_y - start_y
                    distance = (dx ** 2 + dy ** 2) ** 0.5
                    gesture_type = 'tap' if distance < 80 else 'swipe'
                    gestures.append({
                        'type': gesture_type,
                        'start_x': start_x,
                        'start_y': start_y,
                        'end_x': end_x,
                        'end_y': end_y,
                        'down_time': down_time,
                        'up_time': up_time,
                        'duration': duration,
                        'distance': distance
                    })
                    i = j + 1
                else:
                    i += 1
            else:
                i += 1
        return gestures

    def _on_steps_preview(self, steps):
        """录制生成的步骤预览（GUI 线程）：弹对话框让用户确认要保留的步骤。

        交互设计（用户反馈迭代后定稿）：
        - 复选框用执行页同款 BorderedCheckBox：Fusion 默认绘制（勾选显示 √），
          叠加明显边框，暗色下清晰——**不要**用 QSS 设 ::indicator，会丢 √ 变色块
        - 整行可点击：复选框占满整行宽度，点击行内任意位置即可切换
        - 副标题实时显示「已选择 N / M」
        """
        if not steps:
            show_toast(message="未识别到操作")
            return

        from utils.settings import Settings as _Settings, THEME_MODE_DARK as _TMD
        from views.execute_view import BorderedCheckBox

        is_dark = _Settings.get_theme_mode() == _TMD
        if is_dark:
            container_bg, container_border = "#3c3c3c", "#555"
            title_fg, sub_fg, text_fg = "#ffffff", "#999999", "#eeeeee"
            row_bg, row_border, row_hover = "#333333", "#4a4a4a", "#3d4652"
            row_border_hover = "#1976d2"
        else:
            container_bg, container_border = "#ffffff", "#d0d0d0"
            title_fg, sub_fg, text_fg = "#1a1a1a", "#999999", "#333333"
            row_bg, row_border, row_hover = "#fafbfc", "#d8dce2", "#eef3f9"
            row_border_hover = "#1976d2"

        # 与步骤卡片、步骤模板预览共用同一份中文名（原先这里另存了一份，
        # 且把 voice 叫「语音」、缺 voice_receipt —— 三处叫法不一致）
        type_names = TYPE_NAMES

        dlg = QDialog(self.step_view)
        dlg.setWindowTitle("录制完成 - 确认步骤")
        dlg.setFixedSize(540, 480)
        dlg.setStyleSheet(f"""
            QDialog {{
                background-color: {container_bg};
            }}
            QLabel {{ background: transparent; }}
            QScrollArea {{ background: transparent; border: none; }}
            QScrollArea > QWidget > QWidget {{ background: transparent; }}
            /* 每个步骤 = 一张圆角边框卡片；**不设 ::indicator**——
               让 Fusion 绘制默认带 √ 的复选框（执行页同款做法） */
            QCheckBox {{
                color: {text_fg};
                font-size: 13px;
                spacing: 10px;
                padding: 9px 12px;
                background-color: {row_bg};
                border: 1px solid {row_border};
                border-radius: 8px;
            }}
            QCheckBox:hover {{
                background-color: {row_hover};
                border-color: {row_border_hover};
            }}
        """)

        root = QVBoxLayout(dlg)
        root.setContentsMargins(22, 20, 22, 18)
        root.setSpacing(10)

        title = QLabel("录制完成")
        title.setStyleSheet(f"font-size: 17px; font-weight: bold; color: {title_fg};")
        root.addWidget(title)

        sub = QLabel("")
        sub.setStyleSheet(f"font-size: 12px; color: {sub_fg};")
        root.addWidget(sub)

        divider = QFrame()
        divider.setFrameShape(QFrame.Shape.HLine)
        divider.setFixedHeight(1)
        divider.setStyleSheet(f"background-color: {container_border}; max-height: 1px;")
        root.addWidget(divider)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        root.addWidget(scroll, 1)

        list_widget = QWidget()
        list_layout = QVBoxLayout(list_widget)
        list_layout.setSpacing(8)                      # 步骤卡片之间的间距
        list_layout.setContentsMargins(0, 2, 0, 2)

        checks = []
        for i, s in enumerate(steps):
            p = s.get('params', {})
            lt = p.get('locationType', '')
            lv = p.get('locationValue', '')
            if lt == '资源ID' and '/' in lv:
                lv = lv.split('/')[-1]
            tname = type_names.get(s.get('type', ''), s.get('type', ''))

            summary = f"第{i+1}步 {s.get('name', '')}"
            if lv:
                summary += f"（{lt}：{lv[:28]}{'…' if len(lv) > 28 else ''}）"
            # 落在系统栏 / 系统窗口上的步骤：回放依赖系统 UI、通常不该进用例，
            # 这里只标记不替用户决定（不默认取消勾选）
            if is_system_ui_package(s.get('sourcePackage', '')):
                summary += "　⚠ 系统 UI"

            cb = BorderedCheckBox(summary)
            cb.setChecked(True)
            # 占满整行宽度：点击行内任意位置（含文字右侧空白）都能切换勾选
            from PyQt6.QtWidgets import QSizePolicy
            cb.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            list_layout.addWidget(cb)
            checks.append(cb)

        list_layout.addStretch()
        scroll.setWidget(list_widget)

        sysui_count = sum(1 for s in steps
                          if is_system_ui_package(s.get('sourcePackage', '')))

        def _update_count():
            n = sum(1 for c in checks if c.isChecked())
            tip = (f"；其中 {sysui_count} 个落在系统 UI 上（标了 ⚠），一般不该加进用例"
                   if sysui_count else "")
            sub.setText(f"共录制到 {len(steps)} 个步骤，已选择 {n} / {len(steps)}"
                        f" —— 点击行即可勾选/取消{tip}")

        for c in checks:
            c.toggled.connect(_update_count)
        _update_count()

        btn_row = QGridLayout()
        btn_row.setHorizontalSpacing(8)

        ghost_style = f"""
            QPushButton {{
                background-color: {'#2A3038' if is_dark else '#FFFFFF'};
                color: {'#DDE3EC' if is_dark else '#2B313B'};
                border: 1px solid {'#3C4552' if is_dark else '#D8DEE8'};
                border-radius: 6px;
                padding: 6px 14px; font-size: 13px;
            }}
            QPushButton:hover {{ background-color: {'#343C46' if is_dark else '#F4F7FB'}; }}
        """
        primary_style = """
            QPushButton {
                background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
                color: white;
                border: 1px solid #1D4FD7; border-radius: 6px;
                padding: 6px 18px; font-size: 13px; font-weight: 500;
            }
            QPushButton:hover { background: #2F6EEF; }
            QPushButton:pressed { background: #1D4FD7; }
        """

        all_btn = QPushButton("全选")
        none_btn = QPushButton("全不选")
        all_btn.setStyleSheet(ghost_style)
        none_btn.setStyleSheet(ghost_style)
        all_btn.clicked.connect(lambda: [c.setChecked(True) for c in checks])
        none_btn.clicked.connect(lambda: [c.setChecked(False) for c in checks])
        left_row = QHBoxLayout()
        left_row.setSpacing(8)
        left_row.addWidget(all_btn)
        left_row.addWidget(none_btn)
        btn_row.addLayout(left_row, 0, 0)
        btn_row.setColumnStretch(0, 1)
        btn_row.setColumnStretch(2, 1)

        ok_btn = QPushButton("确认添加")
        ok_btn.setStyleSheet(primary_style)
        ok_btn.setFixedSize(100, 32)
        ok_btn.setDefault(True)
        cancel_btn = QPushButton("取消")
        cancel_btn.setStyleSheet(ghost_style)
        cancel_btn.setFixedSize(100, 32)
        ok_btn.clicked.connect(dlg.accept)
        cancel_btn.clicked.connect(dlg.reject)
        # 中间列放「确认添加 / 取消」，整组左右居中
        pair = QHBoxLayout()
        pair.setSpacing(8)
        pair.addWidget(ok_btn)
        pair.addWidget(cancel_btn)
        btn_row.addLayout(pair, 0, 1)
        root.addLayout(btn_row)

        if dlg.exec() != QDialog.DialogCode.Accepted:
            show_toast(message="已取消添加")
            return

        selected = [s for s, c in zip(steps, checks) if c.isChecked()]
        if not selected:
            show_toast(message="未选择任何步骤")
            return
        self.steps_ready.emit(selected)

    def _apply_steps_to_model(self, steps_data):
        if not steps_data:
            show_toast(message="未识别到操作")
            return

        self.step_view.setUpdatesEnabled(False)
        try:
            for step_data in steps_data:
                step = Step(
                    id=-1,
                    type=step_data['type'],
                    name=step_data['name'],
                    params=step_data['params']
                )
                self.model.add_step_to_case(self.current_case_id, step)
            self.refresh_steps()
        finally:
            self.step_view.setUpdatesEnabled(True)

        show_toast(message="添加步骤成功")

    # ---------- 自然语言生成步骤 ----------
    def generate_steps_from_text(self, text):
        if not self.current_case_id:
            show_toast(message="请先在项目树中选择一个用例")
            return
        if not text:
            return

        steps = self._parse_text_to_steps(text)

        if not steps:
            show_toast(message="未能识别有效操作")
            return

        self.step_view.setUpdatesEnabled(False)
        try:
            for step_data in steps:
                step = Step(
                    id=-1,
                    type=step_data['type'],
                    name=step_data.get('name', ''),
                    params=step_data['params']
                )
                self.model.add_step_to_case(self.current_case_id, step)
            self.refresh_steps()
        finally:
            self.step_view.setUpdatesEnabled(True)

        show_toast(message="生成步骤成功")

    def _parse_text_to_steps(self, text):
        """将文本解析为步骤列表，并合并 点击+输入 为 输入"""
        connectors = ['然后', '接着', '再', '之后', '随后', '并']
        pattern = '|'.join([re.escape(c) for c in connectors] + [r'[。；\n,，]'])
        parts = re.split(pattern, text)
        parts = [p.strip() for p in parts if p.strip()]

        steps = []
        for part in parts:
            step = self._parse_single_sentence(part)
            if step:
                steps.append(step)

        # 合并 点击 + 输入
        merged = []
        i = 0
        while i < len(steps):
            if (i + 1 < len(steps) and
                steps[i]['type'] == 'click' and
                steps[i+1]['type'] == 'input'):
                click_params = steps[i]['params']
                input_params = steps[i+1]['params']
                if 'locationType' in click_params:
                    input_params['locationType'] = click_params['locationType']
                if 'locationValue' in click_params:
                    input_params['locationValue'] = click_params['locationValue']
                if 'element_id' in click_params:
                    input_params['element_id'] = click_params['element_id']
                input_text = input_params.get('text', '')
                steps[i+1]['name'] = f"点击输入框并输入 {input_text}" if input_text else "点击输入框并输入"
                merged.append(steps[i+1])
                i += 2
            else:
                merged.append(steps[i])
                i += 1

        return merged

    def _parse_single_sentence(self, sent):
        """解析单个句子，支持动作识别、元素匹配、启动应用、断言、滑动变体、拖拽、手势缩放"""
        # ---------- 1. 动作关键词识别 ----------
        action = None
        if '点击' in sent or '单击' in sent:
            action = 'click'
        elif '双击' in sent:
            action = 'double_click'
        elif '长按' in sent:
            action = 'long_press'
        elif '输入' in sent or '键入' in sent:
            action = 'input'
        elif '等待' in sent or '暂停' in sent:
            action = 'wait'
        elif ('滑动' in sent or '上滑' in sent or '下滑' in sent or '左滑' in sent or '右滑' in sent or
              '上划' in sent or '下划' in sent or '左划' in sent or '右划' in sent or '划动' in sent):
            action = 'swipe'
        elif '拖拽' in sent or '拖动' in sent:
            action = 'drag_drop'
        elif '缩小' in sent or '放大' in sent:
            action = 'gesture_zoom'
        elif '启动' in sent or '打开' in sent or '运行' in sent:
            action = 'app_mgr'
            app_name = re.sub(r'启动|打开|运行', '', sent).strip()
            if not app_name:
                app_name = '应用'
            params = {'action': '启动应用', 'packageName': app_name}
            name = f"启动 {app_name}"
            return {'type': action, 'params': params, 'name': name}
        elif '返回' in sent or '主页' in sent or '菜单' in sent:
            action = 'physical_key'
        elif '截图' in sent:
            action = 'screenshot'
        elif '断言' in sent or '验证' in sent or '判断' in sent or '检查' in sent:
            action = 'assert'

        if not action:
            return None

        # ---------- 2. 通用元素匹配（预匹配） ----------
        matched_elem = None
        if self.element_controller:
            elements = self.element_controller.get_elements()
            # 精确匹配
            for e in elements:
                if e.name and e.name in sent:
                    matched_elem = e
                    break
            # 分词匹配
            if matched_elem is None:
                action_words = ['点击', '单击', '双击', '长按', '输入', '滑动', '返回', '断言', '验证', '判断', '检查',
                                '上划', '下划', '左划', '右划', '划动', '拖拽', '拖动', '缩小', '放大']
                clean_sent = sent
                for w in action_words:
                    clean_sent = clean_sent.replace(w, '')
                keywords = re.findall(r'[\u4e00-\u9fa5a-zA-Z0-9]+', clean_sent)
                stop_words = {'的', '了', '在', '是', '我', '有', '和', '就', '不', '人', '都', '一', '一个', '上', '也', '很', '至', '页面', '进入', '关闭', '返回', '点击', '输入', '滑动', '断言', '验证', '判断', '是否', '为'}
                keywords = [kw for kw in keywords if kw not in stop_words and len(kw) >= 2]
                if keywords:
                    candidates = []
                    for e in elements:
                        for kw in keywords:
                            if kw and (kw in e.name or e.name in kw):
                                candidates.append((e, kw, len(e.name)))
                                break
                    if candidates:
                        candidates.sort(key=lambda x: x[2])
                        matched_elem = candidates[0][0]

        # ---------- 3. 根据动作生成参数 ----------
        params = {}
        name = sent[:20]

        if action == 'click':
            if matched_elem:
                params = {
                    'locationType': matched_elem.loc_type,
                    'locationValue': matched_elem.loc_value,
                    'element_id': matched_elem.id
                }
            else:
                text_match = re.search(r'[“"]([^”"]+)[”"]', sent)
                if text_match:
                    params = {'locationType': '文本', 'locationValue': text_match.group(1)}
                else:
                    cleaned = re.sub(r'点击|单击|双击|长按', '', sent).strip()
                    cleaned = re.sub(r'进入|关闭|页面|打开', '', cleaned).strip()
                    params = {'locationType': '文本', 'locationValue': cleaned if cleaned else '元素'}

        elif action == 'input':
            # 提取输入文本
            input_text = ''
            input_match = re.search(r'输入\s*[“"]([^”"]+)[”"]', sent)
            if input_match:
                input_text = input_match.group(1).strip()
            else:
                input_match = re.search(r'(?:输入框|搜索框|编辑框)\s*输入\s*([^，,。；]+)', sent)
                if input_match:
                    raw = input_match.group(1).strip()
                    raw = re.sub(r'^(输入框|搜索框|编辑框)', '', raw).strip()
                    input_text = raw
                else:
                    input_match = re.search(r'输入\s*([^，,。；]+)', sent)
                    if input_match:
                        raw = input_match.group(1).strip()
                        raw = re.sub(r'^(输入框|搜索框|编辑框)', '', raw).strip()
                        input_text = raw
            if not input_text:
                cleaned = re.sub(r'输入|点击|单击|等', '', sent).strip()
                if cleaned:
                    input_text = cleaned

            # 优先匹配输入框元素
            box_elem = None
            if self.element_controller:
                for e in self.element_controller.get_elements():
                    if ('输入框' in e.name or '搜索框' in e.name) and (e.name in sent or '输入框' in sent):
                        box_elem = e
                        break
            if box_elem:
                matched_elem = box_elem

            if matched_elem:
                params = {
                    'locationType': matched_elem.loc_type,
                    'locationValue': matched_elem.loc_value,
                    'text': input_text,
                    'element_id': matched_elem.id
                }
            else:
                box_match = re.search(r'(输入框|搜索框|编辑框)', sent)
                box_name = box_match.group(1) if box_match else '输入框'
                params = {'locationType': '文本', 'locationValue': box_name, 'text': input_text}
            name = f"输入 {input_text}" if input_text else "输入"

        elif action == 'wait':
            time_match = re.search(r'(\d+)\s*秒', sent)
            duration = int(time_match.group(1)) if time_match else 3
            params = {'duration': duration}
            name = f"等待 {duration} 秒"

        elif action == 'swipe':
            # 检测方向：支持"滑"和"划"两种写法
            if '上滑' in sent or '上划' in sent:
                params = {'direction': '上滑', 'startX': 500, 'startY': 800, 'endX': 500, 'endY': 200}
                name = "上划" if '上划' in sent else "上滑"
            elif '下滑' in sent or '下划' in sent:
                params = {'direction': '下滑', 'startX': 500, 'startY': 200, 'endX': 500, 'endY': 800}
                name = "下划" if '下划' in sent else "下滑"
            elif '左滑' in sent or '左划' in sent:
                params = {'direction': '左滑', 'startX': 800, 'startY': 500, 'endX': 200, 'endY': 500}
                name = "左划" if '左划' in sent else "左滑"
            elif '右滑' in sent or '右划' in sent:
                params = {'direction': '右滑', 'startX': 200, 'startY': 500, 'endX': 800, 'endY': 500}
                name = "右划" if '右划' in sent else "右滑"
            elif '划动' in sent or '滑动' in sent:
                params = {'direction': '上滑', 'startX': 500, 'startY': 800, 'endX': 500, 'endY': 200}
                name = "滑动"
            else:
                params = {'direction': '自定义坐标', 'startX': 200, 'startY': 500, 'endX': 800, 'endY': 500}
                name = "滑动"

        elif action == 'drag_drop':
            # ---------- 拖拽动作 ----------
            from_part = sent
            to_part = ''
            if '到' in sent:
                parts = sent.split('到')
                from_part = parts[0].strip()
                to_part = parts[1].strip() if len(parts) > 1 else ''
            elif '至' in sent:
                parts = sent.split('至')
                from_part = parts[0].strip()
                to_part = parts[1].strip() if len(parts) > 1 else ''

            # 尝试匹配源元素
            from_elem = None
            to_elem = None
            if self.element_controller:
                # 从 from_part 中匹配元素
                for e in self.element_controller.get_elements():
                    if e.name and e.name in from_part:
                        from_elem = e
                        break
                if to_part:
                    for e in self.element_controller.get_elements():
                        if e.name and e.name in to_part:
                            to_elem = e
                            break

            if from_elem:
                params['fromLocationType'] = from_elem.loc_type
                params['fromValue'] = from_elem.loc_value
            else:
                # 尝试从 from_part 提取文本作为源
                cleaned_from = re.sub(r'拖拽|拖动', '', from_part).strip()
                if cleaned_from:
                    params['fromLocationType'] = '文本'
                    params['fromValue'] = cleaned_from
                else:
                    params['fromLocationType'] = '坐标'
                    params['fromValue'] = '200,500'

            if to_elem:
                params['toLocationType'] = to_elem.loc_type
                params['toValue'] = to_elem.loc_value
            else:
                if to_part:
                    cleaned_to = to_part.strip()
                    if cleaned_to:
                        params['toLocationType'] = '文本'
                        params['toValue'] = cleaned_to
                    else:
                        params['toLocationType'] = '坐标'
                        params['toValue'] = '800,500'
                else:
                    params['toLocationType'] = '坐标'
                    params['toValue'] = '800,500'

            name = f"拖拽 {from_part} 到 {to_part}" if to_part else "拖拽"

        elif action == 'gesture_zoom':
            # ---------- 手势缩放 ----------
            gesture_type = '放大' if '放大' in sent else '捏合（缩小）'
            params = {
                'gestureType': gesture_type,
                'centerX': 540,
                'centerY': 960,
                'scale': 1.5
            }
            name = gesture_type

        elif action == 'physical_key':
            key_map = {'返回': '返回', '主页': '主页', '菜单': '菜单'}
            for key in key_map:
                if key in sent:
                    params = {'keyName': key}
                    name = f"按 {key}"
                    break
            else:
                params = {'keyName': '返回'}
                name = "按 返回"

        elif action == 'screenshot':
            params = {'savePath': '/sdcard/', 'fileName': 'screenshot'}
            name = "截图"

        elif action == 'assert':
            # ---------- 断言专用处理 ----------
            assert_type = '元素存在'
            expected_value = ''
            if '不存在' in sent:
                assert_type = '元素不存在'
            elif '等于' in sent:
                assert_type = '文本等于'
                val_match = re.search(r'等于\s*[“"]([^”"]+)[”"]', sent)
                if not val_match:
                    val_match = re.search(r'等于\s*([^，,。；]+)', sent)
                if val_match:
                    expected_value = val_match.group(1).strip()
            elif '为' in sent and ('判断' in sent or '是否' in sent):
                assert_type = '文本等于'
                val_match = re.search(r'为\s*[“"]([^”"]+)[”"]', sent)
                if not val_match:
                    val_match = re.search(r'为\s*([^，,。；]+)', sent)
                if val_match:
                    expected_value = val_match.group(1).strip()
                else:
                    cleaned = re.sub(r'判断|是否为|验证|检查', '', sent).strip()
                    if cleaned:
                        expected_value = cleaned
            elif '包含' in sent:
                assert_type = '文本包含'
                val_match = re.search(r'包含\s*[“"]([^”"]+)[”"]', sent)
                if not val_match:
                    val_match = re.search(r'包含\s*([^，,。；]+)', sent)
                if val_match:
                    expected_value = val_match.group(1).strip()

            # 提取定位值
            loc_type = '文本'
            loc_value = '元素'
            element_id = None

            if assert_type in ('元素存在', '元素不存在'):
                cleaned = re.sub(r'验证|判断|是否为|检查|断言', '', sent).strip()
                if not cleaned:
                    cleaned = sent
                # 尝试匹配元素库
                elem = None
                if self.element_controller:
                    keywords = re.findall(r'[\u4e00-\u9fa5a-zA-Z0-9]+', cleaned)
                    stop_words = {'的', '了', '在', '是', '我', '有', '和', '就', '不', '人', '都', '一', '一个', '上', '也', '很', '至', '页面', '进入', '关闭', '返回', '点击', '输入', '滑动', '断言', '验证', '判断', '是否', '为'}
                    keywords = [kw for kw in keywords if kw not in stop_words and len(kw) >= 2]
                    if keywords:
                        keywords.sort(key=len, reverse=True)
                        for e in self.element_controller.get_elements():
                            for kw in keywords:
                                if kw and (kw in e.name or e.name in kw):
                                    elem = e
                                    break
                            if elem:
                                break
                if elem:
                    loc_type = elem.loc_type
                    loc_value = elem.loc_value
                    element_id = elem.id
                else:
                    loc_value = keywords[0] if keywords else cleaned
            else:
                # 文本等于/包含：预期值作为定位值
                loc_value = expected_value if expected_value else '元素'
                if self.element_controller and expected_value:
                    for e in self.element_controller.get_elements():
                        if e.name and e.name == expected_value:
                            loc_type = e.loc_type
                            loc_value = e.loc_value
                            element_id = e.id
                            break

            params = {
                'assert_type': assert_type,
                'timeout': 5,
                'locationType': loc_type,
                'locationValue': loc_value,
            }
            if element_id:
                params['element_id'] = element_id
            if expected_value:
                params['expected_value'] = expected_value

            name = f"断言 {assert_type}"
            if expected_value:
                name += f" '{expected_value}'"

        else:
            # 兜底（不应发生）
            if matched_elem:
                params = {'locationType': matched_elem.loc_type, 'locationValue': matched_elem.loc_value, 'element_id': matched_elem.id}
            else:
                params = {'locationType': '文本', 'locationValue': sent}
            name = sent[:20]

        return {'type': action, 'params': params, 'name': name}

    # ---------- 增强的 _get_element_at 方法 ----------
    def _get_element_at(self, x, y):
        """按坐标反查控件（录制用）：dump 一次层级，再用共用规则命中。

        dump 与命中判定都不在本类里：前者在 DeviceService.dump_ui_xml（含 adb 回退），
        后者在 utils.ui_tree.find_node_at（元素拾取器共用同一份规则）。
        """
        try:
            root = parse_xml(self.device_service.dump_ui_xml())
            if root is None:
                print("[反查] dump 为空或 XML 无法解析")
                return None
            return find_node_at(root, x, y)
        except Exception as e:
            print(f"获取元素信息失败: {e}")
            return None

