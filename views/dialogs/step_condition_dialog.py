# views/dialogs/step_condition_dialog.py
"""步骤执行条件编辑框。

一个步骤可以挂一个条件：满足才执行，不满足就跳过（不算失败）。
典型的车机场景是「弹窗在就点掉、不在就继续」，没有条件就只能靠复制用例。

刻意做成**不新建页面**的小弹层：条件是一个附加属性，不值得为它开一个面板。
"""
from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel,
                             QLineEdit, QPushButton, QSpinBox, QVBoxLayout)

from models.step_model import (COND_EXISTS, COND_NOT_EXISTS, COND_TEXT_CONTAINS,
                               COND_TEXT_EQUALS)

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

    def __init__(self, step, parent=None):
        super().__init__(parent)
        self.step = step
        self.condition = None
        self.was_cleared = False

        self.setWindowTitle("执行条件")
        self.setModal(True)
        self.setFixedWidth(460)

        root = QVBoxLayout(self)
        root.setContentsMargins(20, 18, 20, 16)
        root.setSpacing(12)

        title = QLabel(f"步骤「{step.name or step.type}」")
        title.setStyleSheet("font-size: 14px; font-weight: 600;")
        root.addWidget(title)

        tip = QLabel("条件满足才执行；不满足时这一步会被跳过，<b>不算失败</b>。")
        tip.setWordWrap(True)
        tip.setStyleSheet("color: #666; font-size: 12px;")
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

        self.value_edit = QLineEdit()
        self.value_edit.setPlaceholderText("资源 ID / 文本内容 / XPath / 图片相对路径")
        form.addRow("定位值:", self.value_edit)

        self.expect_edit = QLineEdit()
        self.expect_edit.setPlaceholderText("要比对的文本，可用 ${变量}")
        form.addRow("期望文本:", self.expect_edit)

        self.timeout_spin = QSpinBox()
        self.timeout_spin.setRange(0, 10)
        self.timeout_spin.setSuffix(" 秒")
        form.addRow("超时:", self.timeout_spin)

        root.addLayout(form)

        self.hint = QLabel("")
        self.hint.setWordWrap(True)
        self.hint.setStyleSheet("color: #8A6D3B; font-size: 12px;")
        root.addWidget(self.hint)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        self.clear_btn = QPushButton("清除条件")
        self.clear_btn.clicked.connect(self._on_clear)
        buttons.addWidget(self.clear_btn)
        buttons.addStretch()
        cancel_btn = QPushButton("取消")
        cancel_btn.clicked.connect(self.reject)
        buttons.addWidget(cancel_btn)
        ok_btn = QPushButton("确定")
        ok_btn.setDefault(True)
        ok_btn.clicked.connect(self._on_accept)
        buttons.addWidget(ok_btn)
        root.addLayout(buttons)

        self._load_existing()

    # ------------------------------------------------------------------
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
        self._sync_enabled()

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
