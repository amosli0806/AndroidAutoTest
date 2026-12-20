# views/dialogs/data_package_dialog.py
"""数据包导入预览对话框 + 导出/导入后台 worker。

导出/导入都是「读几十 MB 文件 + 算 sha256」的活，必须放线程，否则设置页会卡死。
worker 只发信号，界面更新都在主线程做。
"""
import os
import time

from PyQt6.QtCore import QThread, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QCheckBox,
    QDialog,
    QFrame,
    QGraphicsDropShadowEffect,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from services.data_package import export_package, import_package
from utils.dialogs import AutoFreeDialog


class ExportWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, dest: str, include_history: bool, parent=None):
        super().__init__(parent)
        self._dest = dest
        self._include_history = include_history

    def run(self):
        try:
            result = export_package(
                self._dest, self._include_history,
                progress=lambda d, t, n: self.progress.emit(d, t, n))
            self.finished_ok.emit(result)
        except Exception as e:
            self.failed.emit(str(e))


class ImportWorker(QThread):
    progress = pyqtSignal(str, int, int, str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, path: str, snapshot_cb=None, backup_cb=None, parent=None):
        super().__init__(parent)
        self._path = path
        self._snapshot_cb = snapshot_cb
        self._backup_cb = backup_cb

    def run(self):
        try:
            result = import_package(
                self._path,
                progress=lambda s, d, t, n: self.progress.emit(s, d, t, n),
                snapshot_cb=self._snapshot_cb,
                backup_cb=self._backup_cb)
            self.finished_ok.emit(result)
        except ValueError as e:
            self.failed.emit(str(e))
        except Exception as e:
            self.failed.emit(f"导入失败：{type(e).__name__}: {e}")


class ImportPreviewDialog(AutoFreeDialog):
    """导入前预览：包内清单 + 覆盖警告 + 「先备份当前数据」勾选。"""

    def __init__(self, info: dict, has_existing: bool, parent=None):
        super().__init__(parent)
        self.setWindowTitle("导入数据包")
        self.setModal(True)
        self.setFixedWidth(540)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        container = QFrame()
        container.setObjectName("pkgContainer")
        shadow = QGraphicsDropShadowEffect()
        # 阴影必须半透明：Qt.GlobalColor.black 是 100% 不透明，会晕出一圈灰边
        # （用户反馈「深得能看到边界」）。与 WarningDialog 用同一档透明度。
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 60))
        container.setGraphicsEffect(shadow)

        v = QVBoxLayout(container)
        v.setContentsMargins(24, 20, 24, 20)
        v.setSpacing(12)

        title = QLabel("导入数据包")
        title.setStyleSheet("font-size: 16px; font-weight: 600; color: #1F2733;")
        v.addWidget(title)

        # 基本信息
        counts = info.get("counts") or {}
        meta = QGridLayout()
        meta.setHorizontalSpacing(12)
        meta.setVerticalSpacing(6)
        rows = [
            ("来源", os.path.basename(info.get("path", ""))),
            ("导出于", f"{info.get('created_at', '')} · 虫师 {info.get('app_version', '')}"
                       + ("· 含历史改动" if info.get("includes_history") else "")),
            ("体积", f"{info.get('zip_size', 0) / 1024:.0f} KB"
                     f"（解压后 {info.get('unpacked_size', 0) / 1024:.0f} KB）"),
        ]
        for i, (k, val) in enumerate(rows):
            key = QLabel(k)
            key.setStyleSheet("color: #888780; font-size: 12px;")
            value = QLabel(str(val))
            value.setStyleSheet("color: #2C2C2A; font-size: 12px;")
            value.setWordWrap(True)
            meta.addWidget(key, i, 0)
            meta.addWidget(value, i, 1)
        meta.setColumnStretch(1, 1)
        v.addLayout(meta)

        line = QFrame()
        line.setFrameShape(QFrame.Shape.HLine)
        line.setStyleSheet("color: #EDEBE4;")
        v.addWidget(line)

        # 清单
        head = QLabel("包内包含")
        head.setStyleSheet("color: #5F5E5A; font-size: 12px; font-weight: 600;")
        v.addWidget(head)

        items = [
            ("用例", counts.get("cases", 0)),
            ("步骤", counts.get("steps", 0)),
            ("元素库", counts.get("elements", 0)),
            ("语音用例", counts.get("voice_cases", 0)),
            ("接口用例", counts.get("api_cases", 0)),
            ("套件 / 模板", f"{counts.get('suites', 0)} / {counts.get('templates', 0)}"),
            ("知识笔记", counts.get("knowledge_notes", 0)),
            ("资源文件", f"{counts.get('asset_files', 0)} 个"
                        f"（{counts.get('asset_bytes', 0) / 1024:.0f} KB）"),
        ]
        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(4)
        for i, (name, val) in enumerate(items):
            n = QLabel(name)
            n.setStyleSheet("color: #888780; font-size: 12px;")
            c = QLabel(str(val))
            c.setStyleSheet("color: #2C2C2A; font-size: 12px; font-weight: 500;")
            grid.addWidget(n, i // 2, (i % 2) * 2)
            grid.addWidget(c, i // 2, (i % 2) * 2 + 1)
        grid.setColumnStretch(1, 1)
        grid.setColumnStretch(3, 1)
        v.addLayout(grid)

        # 警告
        warn_box = QFrame()
        warn_box.setObjectName("pkgWarn")
        wl = QHBoxLayout(warn_box)
        wl.setContentsMargins(10, 8, 10, 8)
        wl.setSpacing(8)
        import qtawesome as _qta
        warn_icon = QLabel()
        warn_icon.setPixmap(_qta.icon('fa6s.triangle-exclamation', color='#C0392B')
                            .pixmap(14, 14))
        wl.addWidget(warn_icon, 0, Qt.AlignmentFlag.AlignTop)
        warn = QLabel("将覆盖当前全部数据（用例 / 元素 / 语音 / 接口 / 知识库 / 设置偏好）。\n"
                      "导入前会自动存一份历史快照，可回滚。")
        warn.setWordWrap(True)
        warn.setStyleSheet("color: #8C2B22; font-size: 12px; background: transparent;")
        wl.addWidget(warn, 1)
        v.addWidget(warn_box)

        # 备份勾选：已有数据时默认勾上，空目录时默认不勾
        self.backup_check = QCheckBox("导入前先导出当前数据包（多一层保险）")
        self.backup_check.setChecked(bool(has_existing))
        self.backup_check.setStyleSheet("font-size: 12px; color: #2C2C2A;")
        v.addWidget(self.backup_check)

        # 按钮
        btns = QHBoxLayout()
        btns.setSpacing(12)
        btns.addStretch()
        ok = QPushButton("开始导入")
        ok.setFixedSize(100, 34)
        ok.setObjectName("pkgOkBtn")
        ok.clicked.connect(self.accept)
        cancel = QPushButton("取消")
        cancel.setFixedSize(100, 34)
        cancel.clicked.connect(self.reject)
        btns.addWidget(ok)
        btns.addWidget(cancel)
        btns.addStretch()
        v.addLayout(btns)

        outer.addWidget(container)

        container.setStyleSheet("""
            #pkgContainer {
                background: #FFFFFF;
                border-radius: 12px;
                border: 1px solid #E3E1DA;
            }
            #pkgContainer QPushButton {
                background: #F1EFE8;
                border: 1px solid #D3D1C7;
                border-radius: 6px;
                color: #444441;
                font-size: 13px;
            }
            #pkgContainer QLabel { background: transparent; }
            #pkgContainer QFrame#pkgWarn {
                background: #FDF3F2;
                border: 1px solid #F3C9C4;
                border-radius: 6px;
            }
            #pkgContainer QPushButton:hover { background: #E8E6DF; }
            #pkgContainer QPushButton#pkgOkBtn {
                background: qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB);
                border: 1px solid #1D4FD7;
                color: #FFFFFF;
                font-weight: 500;
                border-radius: 6px;
            }
            #pkgContainer QPushButton#pkgOkBtn:hover { background: #2F6EEF; }
            #pkgContainer QPushButton#pkgOkBtn:pressed { background: #1D4FD7; }
        """)

    def backup_wanted(self) -> bool:
        return self.backup_check.isChecked()


class PackageProgressDialog(AutoFreeDialog):
    """自绘进度对话框。

    替代 QProgressDialog：那个在 Windows 上是系统原生小窗，白底方角、百分比
    压在进度条上，跟虫师其它弹窗完全不是一个世界。这里统一成无边框圆角 +
    主色进度条，且不可关闭（打包/导入中途关掉只会留下半个状态）。
    """

    def __init__(self, title: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setModal(True)
        self.setFixedWidth(380)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

        self._shown_at = 0.0

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 16, 16, 16)

        container = QFrame()
        container.setObjectName("progContainer")
        shadow = QGraphicsDropShadowEffect()
        # 阴影必须半透明：Qt.GlobalColor.black 是 100% 不透明，会晕出一圈灰边
        # （用户反馈「深得能看到边界」）。与 WarningDialog 用同一档透明度。
        shadow.setBlurRadius(24)
        shadow.setOffset(0, 2)
        shadow.setColor(QColor(0, 0, 0, 60))
        container.setGraphicsEffect(shadow)

        v = QVBoxLayout(container)
        v.setContentsMargins(22, 18, 22, 18)
        v.setSpacing(10)

        from utils.settings import Settings, THEME_MODE_DARK
        is_dark = Settings.get_theme_mode() == THEME_MODE_DARK
        if is_dark:
            card_bg, card_border = "#2B2D30", "#3C4046"
            title_fg, step_fg, detail_fg = "#EEEEEE", "#B8BDC5", "#8A9099"
            pct_fg, bar_bg, bar_chunk = "#6EA8FF", "#22262C", "#4C8DFF"
        else:
            card_bg, card_border = "#FFFFFF", "#E3E1DA"
            title_fg, step_fg, detail_fg = "#1F2733", "#5F5E5A", "#98A2B3"
            pct_fg, bar_bg, bar_chunk = "#2563EB", "#EEF1F5", "#2563EB"

        head = QHBoxLayout()
        title_label = QLabel(title)
        title_label.setStyleSheet(
            f"font-size: 14px; font-weight: 600; color: {title_fg};")
        head.addWidget(title_label)
        head.addStretch()
        self._pct = QLabel("0%")
        self._pct.setStyleSheet(
            f"font-size: 12px; color: {pct_fg}; font-weight: 600;")
        head.addWidget(self._pct)
        v.addLayout(head)

        self._step = QLabel("准备中…")
        self._step.setStyleSheet(f"font-size: 12px; color: {step_fg};")
        v.addWidget(self._step)

        self._bar = QProgressBar()
        self._bar.setTextVisible(False)
        self._bar.setFixedHeight(8)
        self._bar.setRange(0, 100)
        self._bar.setValue(0)
        v.addWidget(self._bar)

        self._detail = QLabel(" ")
        self._detail.setStyleSheet(f"font-size: 11px; color: {detail_fg};")
        self._detail.setWordWrap(False)
        v.addWidget(self._detail)

        outer.addWidget(container)

        container.setStyleSheet(f"""
            #progContainer {{
                background: {card_bg};
                border-radius: 12px;
                border: 1px solid {card_border};
            }}
            #progContainer QLabel {{ background: transparent; }}
            QProgressBar {{
                background: {bar_bg};
                border: none;
                border-radius: 4px;
            }}
            QProgressBar::chunk {{
                background: {bar_chunk};
                border-radius: 4px;
            }}
        """)

    def showEvent(self, event):
        self._shown_at = time.monotonic()
        super().showEvent(event)

    def finish(self, min_visible_ms: int = 450):
        """导入/导出结束后收起；保证进度框至少可见一小段时间。

        小文件可能几毫秒就处理完，立刻关闭会让人以为「根本没弹进度框」
        （2026-12-20 用户反馈）。延迟关窗时把对象一并回收。
        """
        elapsed_ms = (time.monotonic() - self._shown_at) * 1000.0 if self._shown_at else 1e9
        remaining = max(0, int(min_visible_ms - elapsed_ms))
        if remaining > 0:
            QTimer.singleShot(remaining, self.close)
            QTimer.singleShot(remaining + 100, self.deleteLater)
        else:
            self.close()
            self.deleteLater()

    def set_progress(self, step_text: str, done: int, total: int, detail: str = ""):
        total = max(1, int(total or 1))
        value = int(done * 100 / total)
        self._step.setText(step_text)
        self._bar.setValue(min(100, value))
        self._pct.setText(f"{min(100, value)}%")
        if detail:
            # 中间省略，保留文件名前后段（路径太长时前面全是目录，没用）
            text = detail if len(detail) <= 42 else detail[:18] + "…" + detail[-20:]
            self._detail.setText(text)
