# views/dialogs/step_condition_dialog.py
"""步骤执行条件编辑框。

一个步骤可以挂一个条件：满足才执行，不满足就跳过（不算失败）。
典型的车机场景是「弹窗在就点掉、不在就继续」，没有条件就只能靠复制用例。

刻意做成**不新建页面**的小弹层：条件是一个附加属性，不值得为它开一个面板。
"""
import qtawesome as qta
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QComboBox, QDialog, QFormLayout, QGridLayout, QHBoxLayout, QLabel,
                             QLineEdit, QPushButton, QSpinBox, QToolButton,
                             QVBoxLayout, QWidget)

from models.step_model import (COND_EXISTS, COND_NOT_EXISTS, COND_TEXT_CONTAINS,
                               COND_TEXT_EQUALS)
from utils.settings import Settings, THEME_MODE_DARK
from utils.step_params import TYPE_NAMES

# 条件类型 → (显示名, 是否文本类)
COND_LABELS = [
    (COND_EXISTS, "元素存在"),
    (COND_NOT_EXISTS, "元素不存在"),
    (COND_TEXT_CONTAINS, "文本包含"),
    (COND_TEXT_EQUALS, "文本等于"),
]
TEXT_KINDS = (COND_TEXT_CONTAINS, COND_TEXT_EQUALS)

# 定位方式：**刻意不含「坐标」** —— device_service 的坐标定位返回 None，
# 条件判定没有可查的对象，选了会静默失效
LOC_TYPES = ["资源ID", "文本", "描述", "XPath", "图像"]

# 默认超时按定位方式分档（与 device_service 的常量对齐）
DEFAULT_TIMEOUT = {"图像": 4, "文本": 2, "描述": 2, "资源ID": 2, "XPath": 2}


class StepConditionDialog(QDialog):
    """返回 dict（condition）或 None。

    用 `dlg.condition` 取结果：None 表示「没有条件」，
    与「用户点了取消」用 `was_cleared` 区分。
    """

    def __init__(self, step, parent=None, device_service=None):
        super().__init__(parent)
        self.step = step
        self.device_service = device_service
        self.condition = None
        self.was_cleared = False
        self._is_dark = Settings.get_theme_mode() == THEME_MODE_DARK

        self.setWindowTitle("执行条件")
        self.setModal(True)
        self.setFixedWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        title = QLabel(f"步骤「{self._step_label()}」")
        title.setObjectName("condTitle")
        root.addWidget(title)

        tip = QLabel("条件满足才执行；不满足时这一步会被跳过，<b>不算失败</b>。")
        tip.setObjectName("condTip")
        tip.setWordWrap(True)
        root.addWidget(tip)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight
                               | Qt.AlignmentFlag.AlignVCenter)

        self.kind_combo = QComboBox()
        for key, label in COND_LABELS:
            self.kind_combo.addItem(label, key)
        self.kind_combo.currentIndexChanged.connect(self._sync_enabled)
        form.addRow("条件类型:", self.kind_combo)

        self.loc_combo = QComboBox()
        self.loc_combo.addItems(LOC_TYPES)
        self.loc_combo.currentTextChanged.connect(self._on_loc_changed)
        form.addRow("定位方式:", self.loc_combo)

        # 定位值 + 定位辅助按钮：与步骤卡片上的一模一样
        #   图像   → 相机（截屏框选，产生模板图）
        #   其余   → 准星（画面拾取，产生资源 ID / 文本 / 描述 / XPath）
        # 一个位置按定位方式换身份，不会把输入框挤窄。
        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("资源 ID / 文本内容 / XPath / 图片相对路径")
        self.loc_btn = QToolButton()
        self.loc_btn.setObjectName("LocatorPickBtn")
        self.loc_btn.setFixedSize(26, 26)
        self.loc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loc_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.loc_btn.clicked.connect(self._on_pick_locator)
        value_row = QWidget()
        value_layout = QHBoxLayout(value_row)
        value_layout.setContentsMargins(0, 0, 0, 0)
        value_layout.setSpacing(4)
        value_layout.addWidget(self.value_edit, 1)
        value_layout.addWidget(self.loc_btn)
        form.addRow("定位值:", value_row)

        self.expect_edit = QLineEdit()
        self.expect_edit.setPlaceholderText("要比对的文本，可用 ${变量}")
        form.addRow("期望文本:", self.expect_edit)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(0, 10)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("超时:", self.timeout_spin)

        root.addLayout(form)

        self.hint = QLabel("")
        self.hint.setObjectName("condHint")
        self.hint.setWordWrap(True)
        root.addWidget(self.hint)

        # 底栏三列等宽：左列放「清除条件」贴左，中列放「确定 / 取消」整组居中，
        # 右列留空配平，主操作在左、取消在右（2026-12-20 统一弹窗按钮排法）。
        buttons = QGridLayout()
        buttons.setHorizontalSpacing(8)
        self.clear_btn = QPushButton("清除条件")
        self.clear_btn.setObjectName("clearBtn")
        self.clear_btn.clicked.connect(self._on_clear)
        buttons.addWidget(self.clear_btn, 0, 0, Qt.AlignmentFlag.AlignLeft)
        self.ok_btn = QPushButton("确定")
        self.ok_btn.setObjectName("okBtn")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(self._on_accept)
        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.clicked.connect(self.reject)
        pair = QHBoxLayout()
        pair.setSpacing(8)
        pair.addWidget(self.ok_btn)
        pair.addWidget(self.cancel_btn)
        buttons.addLayout(pair, 0, 1)
        buttons.setColumnStretch(0, 1)
        buttons.setColumnStretch(1, 0)
        buttons.setColumnStretch(2, 1)
        root.addLayout(buttons)

        self._apply_style()
        self._load_existing()
        self._sync_locator_btn()

    # ------------------------------------------------------------------
    def _step_label(self) -> str:
        """步骤在标题里怎么称呼：优先用例里起的名字，没名字就用中文类型名。

        直接落到 `step.type` 会显示「步骤「wait」」这种半英文，
        与界面其它地方（卡片、模板预览）的叫法也不一致。
        """
        name = (self.step.name or "").strip()
        return name or TYPE_NAMES.get(self.step.type, self.step.type)

    def _apply_style(self):
        """浅 / 深两套配色。

        按钮原来是系统默认样式：灰底、圆角、字号都和项目里其它弹窗不一样，
        点起来像另一个软件的控件。这里按项目统一约定来——
        主按钮蓝底白字，次按钮白底描边，破坏性动作（清除条件）红字。
        """
        if self._is_dark:
            bg, card_bg, border = "#2D2D2D", "#383838", "#555555"
            text, sub = "#EEEEEE", "#9AA0A6"
            hover_bg = "#454545"
        else:
            bg, card_bg, border = "#FFFFFF", "#FFFFFF", "#D0D0D0"
            text, sub = "#333333", "#888888"
            hover_bg = "#F0F3F7"

        self.setStyleSheet(f"""
            QDialog {{ background-color: {bg}; }}
            QLabel {{ color: {text}; font-size: 13px; background: transparent; }}
            QLabel#condTitle {{ font-size: 14px; font-weight: 600; }}
            QLabel#condTip {{ color: {sub}; font-size: 12px; }}
            QLabel#condHint {{ color: #B26A00; font-size: 12px; }}
            QComboBox, QLineEdit, QSpinBox {{
                background-color: {card_bg};
                color: {text};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 4px 8px;
                min-height: 22px;
                font-size: 13px;
            }}
            QComboBox QAbstractItemView {{
                background-color: {card_bg};
                color: {text};
                border: 1px solid {border};
                selection-background-color: {'#3B78F5' if self._is_dark else '#2563EB'};
                selection-color: #FFFFFF;
                outline: none;
            }}
            /* 定位辅助按钮不加边框：它贴在输入框右侧，加框会在输入框外
               多出一道「第二个控件」的轮廓，看着像两个输入框（2026-11-29 用户要求）。
               悬浮时只给一层浅底，表示可按。 */
            QToolButton#LocatorPickBtn {{
                border: none;
                background: transparent;
                border-radius: 4px;
            }}
            QToolButton#LocatorPickBtn:hover {{ background-color: {hover_bg}; }}
            QPushButton {{
                background-color: {card_bg};
                color: {text};
                border: 1px solid {border};
                border-radius: 6px;
                padding: 6px 14px;
                font-size: 13px;
            }}
            QPushButton:hover {{ border-color: {'#6EA8FF' if self._is_dark else '#2563EB'}; }}
            QPushButton#okBtn {{
                background: {"qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5)" if self._is_dark else "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB)"};
                color: #FFFFFF;
                border: 1px solid {'#2F6BE0' if self._is_dark else '#1D4FD7'};
                border-radius: 6px;
            }}
            QPushButton#okBtn:hover {{ background: {'#5C99FF' if self._is_dark else '#2F6EEF'}; border-color: {'#5C99FF' if self._is_dark else '#2F6EEF'}; }}
            QPushButton#okBtn:pressed {{ background: {'#2F6BE0' if self._is_dark else '#1D4FD7'}; border-color: {'#2F6BE0' if self._is_dark else '#1D4FD7'}; }}
            /* 清除条件是不可撤销的破坏性动作：红字，但仍是次按钮的形制，
               不跟「确定」抢视觉重心 */
            QPushButton#clearBtn {{ color: #E74C3C; }}
            QPushButton#clearBtn:hover {{ border-color: #E74C3C; }}
            QPushButton#clearBtn:disabled {{
                color: {sub};
                border-color: {border};
            }}
        """)

        # 三个按钮等宽：QSS 里的字号此刻才生效，按实际字宽算，
        # 不写死像素（高 DPI 下写死会把字裁掉）
        for btn in (self.clear_btn, self.cancel_btn, self.ok_btn):
            btn.ensurePolished()
        fm = self.ok_btn.fontMetrics()
        btn_w = max(fm.horizontalAdvance(b.text())
                    for b in (self.clear_btn, self.cancel_btn, self.ok_btn)) + 44
        for btn in (self.clear_btn, self.cancel_btn, self.ok_btn):
            btn.setFixedWidth(btn_w)
        # 三个按钮同高（QSS 只给了 padding，字体不同平台会有 1~2px 差异）
        self.ok_btn.ensurePolished()
        h = max(b.sizeHint().height() for b in
                (self.clear_btn, self.cancel_btn, self.ok_btn))
        for btn in (self.clear_btn, self.cancel_btn, self.ok_btn):
            btn.setFixedHeight(h)

    def _load_existing(self):
        cond = getattr(self.step, "condition", None) or {}
        if cond:
            kind = cond.get("kind") or COND_EXISTS
            idx = self.kind_combo.findData(kind)
            self.kind_combo.setCurrentIndex(idx if idx >= 0 else 0)
            loc = cond.get("locationType") or "资源ID"
            if loc in LOC_TYPES:
                self.loc_combo.setCurrentText(loc)
            self.value_edit.setText(str(cond.get("locationValue") or ""))
            self.expect_edit.setText(str(cond.get("expect") or ""))
            try:
                self.timeout_spin.setValue(int(float(cond.get("timeout")
                                                     or DEFAULT_TIMEOUT.get(loc, 2))))
            except (TypeError, ValueError):
                self.timeout_spin.setValue(2)
            self.clear_btn.setEnabled(True)
        else:
            self.timeout_spin.setValue(2)
            self.clear_btn.setEnabled(False)
        self._sync_enabled()

    def _current_kind(self) -> str:
        return self.kind_combo.currentData() or COND_EXISTS

    def _sync_enabled(self, *_args):
        is_text = self._current_kind() in TEXT_KINDS
        is_image = self.loc_combo.currentText() == "图像"
        # 图像没有「文本」可言，文本类条件配上图像是无意义的组合
        self.expect_edit.setEnabled(is_text and not is_image)
        if not self.expect_edit.isEnabled():
            self.expect_edit.clear()
        if is_image and is_text:
            self.hint.setText("图像定位只支持「存在 / 不存在」——"
                              "图片没有可读取的文本内容。")
        else:
            self.hint.setText("")

    def _on_loc_changed(self, loc: str):
        self.timeout_spin.setValue(DEFAULT_TIMEOUT.get(loc, 2))
        self._sync_locator_btn()
        self._sync_enabled()

    # ------------------------------------------------------------------
    def _sync_locator_btn(self):
        """按当前定位方式换图标：图像=相机，其余=准星。

        与步骤卡片上的定位辅助按钮同一套：不挂悬停提示，图标本身已经
        说明动作（准星=画面拾取，相机=截屏取图）。
        """
        color = "#BBBBBB" if self._is_dark else "#555555"
        if self.loc_combo.currentText() == "图像":
            self.loc_btn.setIcon(qta.icon('fa6s.camera', color=color))
        else:
            self.loc_btn.setIcon(qta.icon('fa6s.crosshairs', color=color))

    def _on_pick_locator(self):
        """定位辅助：图像 → 截屏框选；其余 → 打开拾取面板选控件。"""
        from utils.dialogs import WarningDialog

        device_service = self.device_service
        if not device_service or not getattr(device_service, "device", None):
            WarningDialog.show_warning(self, "无法拾取", "未检测到设备")
            return

        if self.loc_combo.currentText() == "图像":
            from views.dialogs.image_crop_dialog import ImageCropDialog
            try:
                dlg = ImageCropDialog(device_service, self)
            except Exception as e:
                WarningDialog.show_warning(self, "截屏失败", str(e))
                return
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_path:
                self.value_edit.setText(dlg.result_path)
            return

        from views.dialogs.element_pick_dialog import ElementPickDialog
        try:
            dlg = ElementPickDialog(device_service, self)
        except Exception as e:
            WarningDialog.show_warning(self, "打不开拾取面板", str(e))
            return
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result:
            return
        res = dlg.result
        # 拾取结果带定位方式：以面板里实际的为准，免得用户还要手动再改一次
        loc_type = res.get("loc_type") or ""
        if loc_type and self.loc_combo.findText(loc_type) >= 0:
            self.loc_combo.setCurrentText(loc_type)
        self.value_edit.setText(res.get("loc_value") or "")
        self._sync_locator_btn()

    # ------------------------------------------------------------------
    def _on_clear(self):
        self.was_cleared = True
        self.condition = None
        self.accept()

    def _on_accept(self):
        value = self.value_edit.text().strip()
        if not value:
            self.hint.setText("定位值不能为空 —— 没有它无法判断条件。")
            return
        kind = self._current_kind()
        is_image = self.loc_combo.currentText() == "图像"
        if is_image and kind in TEXT_KINDS:
            self.hint.setText("图像定位只支持「存在 / 不存在」。")
            return
        cond = {
            "kind": kind,
            "locationType": self.loc_combo.currentText(),
            "locationValue": value,
            "timeout": int(self.timeout_spin.value()),
        }
        if kind in TEXT_KINDS:
            expect = self.expect_edit.text().strip()
            if not expect:
                self.hint.setText("文本类条件必须填「期望文本」。")
                return
            cond["expect"] = expect
        self.condition = cond
        self.accept()
