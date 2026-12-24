# views/dialogs/settings_dialog.py
import logging
import os
import sys

from PyQt6.QtWidgets import (
    QDialog, QVBoxLayout, QHBoxLayout, QFormLayout, QGridLayout,
    QLineEdit, QPushButton, QFileDialog, QSlider, QLabel,
    QComboBox, QWidget, QStackedWidget, QTreeWidget, QTreeWidgetItem,
    QFrame, QScrollArea, QKeySequenceEdit, QToolButton, QAbstractButton,
    QButtonGroup,
    QTableWidget, QTableWidgetItem, QHeaderView, QSpinBox, QDoubleSpinBox
)
from PyQt6.QtCore import Qt, QObject, QThread, pyqtSignal, QSize, QRectF
from PyQt6.QtGui import (QKeySequence, QIcon, QPixmap, QImageReader,
                         QPainter, QPainterPath, QColor, QPen, QFont)

from models.var_model import VarModel, name_error
from utils import tree_state
from utils import vars as var_utils
from utils.widget_helpers import BorderedCheckBox


# 快捷键 key -> 中文名映射
_SHORTCUT_LABELS = {
    "help_center": "帮助中心",
    "knowledge_base": "个人知识库",
    "open_settings": "打开设置",
    "refresh_devices": "刷新设备列表",
    "toggle_log_panel": "显示/隐藏日志面板",
    "restore_ime": "恢复设备输入法",
    "toggle_record": "开始/停止录制",
    "focus_step_search": "聚焦步骤搜索",
    "import_cases": "导入自动化用例",
    "export_cases": "导出自动化用例",
    "execute_cases": "执行选中用例",
    "toggle_select_all": "全选/取消全选",
    "save_suite": "保存套件",
    "delete_suite": "删除套件",
    "generate_report": "生成测试报告",
    "adb_search": "指令搜索",
    "adb_add_command": "创建指令",
    "adb_edit_command": "编辑指令",
    "adb_delete_command": "删除指令",
    "adb_import_commands": "导入指令",
    "adb_export_commands": "导出指令",
    "adb_execute_selected": "执行选中指令",
    "adb_wireless": "无线联调",
    "adb_scrcpy": "投屏",
    "adb_install": "安装 APK",
    "adb_push": "推送文件",
    "adb_device_info": "硬件信息",
    "adb_hprof": "堆转储",
    "adb_monkey": "Monkey 测试",
    "adb_crash": "Crash 日志",
    "adb_anr": "ANR 日志",
    "adb_md5": "MD5 查询",
    "adb_weak_network": "弱网模拟",
    "perf_toggle_monitor": "开始/停止监控",
    "perf_export_csv": "导出 CSV",
    "perf_save_baseline": "保存基线",
    "elem_add": "创建元素",
    "elem_edit": "编辑元素",
    "elem_delete": "删除元素",
    "elem_verify": "验证元素",
}
import qtawesome as qta
from utils.settings import Settings, THEME_MODE_SYSTEM, THEME_MODE_LIGHT, THEME_MODE_DARK
from utils.dialogs import InputDialog, QuestionDialog, ConfirmDeleteDialog, WarningDialog
from utils.toast import show_toast
from utils.btn_gradients import danger_btn

logger = logging.getLogger(__name__)


# 试听念什么见 _on_test_voice：**当前唤醒词本身**。
# 原来这里写死一句跟唤醒词无关的样例文案，改了唤醒词再点试听，听到的还是老句子。


class WallpaperThumbLoader(QThread):
    """后台加载预设壁纸缩略图，避免解码高清大图卡住设置对话框"""
    thumbs_ready = pyqtSignal(list)  # [(path, QImage), ...]

    def __init__(self, paths, tw, th, parent=None):
        super().__init__(parent)
        self._paths = paths
        self._tw = tw
        self._th = th

    def run(self):
        thumbs = []
        try:
            for path in self._paths:
                img = self._make_thumb(path)
                if img is not None:
                    thumbs.append((path, img))
        except Exception as e:
            print(f"[WallpaperThumbLoader] 缩略图加载失败: {e}")
        self.thumbs_ready.emit(thumbs)

    def _make_thumb(self, path):
        tw, th = self._tw, self._th
        reader = QImageReader(path)
        reader.setAutoTransform(True)
        orig = reader.size()
        # 解码时直接缩到覆盖尺寸（JPEG 硬解缩放，避免解全图）
        if orig.isValid() and orig.width() > 0 and orig.height() > 0:
            s = max(tw / orig.width(), th / orig.height())
            if s < 1.0:
                reader.setScaledSize(QSize(
                    max(tw, int(round(orig.width() * s))),
                    max(th, int(round(orig.height() * s))),
                ))
        img = reader.read()
        if img.isNull():
            return None
        # 覆盖式缩放到恰好覆盖 tw×th（小图会放大），再居中裁剪
        filled = img.scaled(
            tw, th,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        x = (filled.width() - tw) // 2
        y = (filled.height() - th) // 2
        return filled.copy(x, y, tw, th)


class VoiceTestWorker(QThread):
    """后台试听一句，避免 SAPI 阻塞设置对话框"""
    done = pyqtSignal(bool, str)

    def __init__(self, text, parent=None):
        super().__init__(parent)
        self.text = text

    def run(self):
        try:
            from services.voice_service import get_voice_service
            get_voice_service().speak(self.text)
            self.done.emit(True, "")
        except Exception as e:
            self.done.emit(False, str(e))


class AIConnectTestWorker(QThread):
    """后台跑「测试连接」，避免网络请求卡住设置对话框"""
    done = pyqtSignal(bool, str)

    def __init__(self, cfg, parent=None):
        super().__init__(parent)
        self.cfg = cfg

    def run(self):
        try:
            from services.ai_service import AIService
            ok, msg = AIService().test_connection(self.cfg)
        except Exception as e:
            ok, msg = False, f"测试失败：{str(e)[:80]}"
        self.done.emit(ok, msg)


class _PerfCleanupWorker(QThread):
    """在后台归档并清理性能历史，避免 100+ 会话写盘时冻住设置页。"""

    done = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, handler, days, parent=None):
        super().__init__(parent)
        self._handler = handler
        self._days = days

    def run(self):
        try:
            self.done.emit(self._handler(self._days) or {})
        except Exception as e:          # noqa: BLE001 - 交给界面显示
            self.failed.emit(f"{type(e).__name__}: {e}")


def _restart_app():
    """重启本程序：打包版直接拉 exe，开发模式拉 python main.py。"""
    import sys

    from PyQt6.QtCore import QProcess
    from PyQt6.QtWidgets import QApplication

    if getattr(sys, "frozen", False):
        program, args = sys.executable, sys.argv[1:]
    else:
        program = sys.executable
        args = [os.path.abspath(sys.argv[0])] + sys.argv[1:]
    if not QProcess.startDetached(program, args):
        from utils.dialogs import WarningDialog
        WarningDialog.show_warning(None, "重启失败", "请手动关闭虫师后重新打开。")
        return
    QApplication.instance().quit()


class _ThumbCard(QAbstractButton):
    """缩略图卡片基类：上半圆角预览图（自绘）+ 下半名称。

    主题选项（_ThemePreviewCard）与预设壁纸（_WallpaperCard）共用同一套外观：
    16:9 圆角预览、常态外侧 1px 细边、悬停/选中 2px 主色描边、名称随状态变色。
    2026-12-19 用户要求两者展示效果一致。
    """

    WIDTH = 164
    PREVIEW_H = 92  # 预览区约 16:9（内宽 160 × 90）
    RADIUS = 10.0

    def __init__(self, label: str, parent=None):
        super().__init__(parent)
        self.setText(label)
        self.setCheckable(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(self.WIDTH, self.PREVIEW_H + 30)
        self._hover = False
        self._ui_dark = False  # 设置对话框当前所处主题（外框 / 文字用色）

    def set_ui_dark(self, is_dark: bool):
        self._ui_dark = is_dark
        self.update()

    def enterEvent(self, event):
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hover = False
        self.update()
        super().leaveEvent(event)

    # ------------------------------------------------------------------
    def _accent(self) -> QColor:
        return QColor("#64b5f6" if self._ui_dark else "#1976D2")

    def paint_content(self, painter: QPainter, rect: QRectF, clip: QPainterPath):
        """子类实现：在已按 rect 圆角裁剪好的 painter 上画预览内容。"""
        raise NotImplementedError

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        w, h = self.width(), self.height()
        preview = QRectF(2, 2, w - 4, self.PREVIEW_H)
        radius = self.RADIUS

        # --- 预览底图（按圆角裁剪） ---
        clip = QPainterPath()
        clip.addRoundedRect(preview, radius, radius)
        p.save()
        p.setClipPath(clip)
        self.paint_content(p, preview, clip)
        p.restore()

        # --- 外框 ---
        checked = self.isChecked()
        if checked or self._hover:
            # 选中/悬停：2px 主色描边画在预览内侧，外沿与预览圆角重合
            pen = QPen(self._accent(), 2)
            pw = pen.widthF()
            frame = preview.adjusted(pw / 2, pw / 2, -pw / 2, -pw / 2)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(frame, radius - pw / 2, radius - pw / 2)
        else:
            # 常态细边画在预览**外侧**一圈（同心，半径 +0.5）：
            # 画在内侧时浅色边会压在深色预览的圆角上，角上看起来像漏了个浅色小方块
            # （2026-12-19 用户反馈「暗夜 / 跟随系统」右上角）。
            p.setPen(QPen(QColor("#45494F" if self._ui_dark else "#DDE1E6"), 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawRoundedRect(preview.adjusted(-0.5, -0.5, 0.5, 0.5),
                              radius + 0.5, radius + 0.5)

        # --- 名称 ---
        font = QFont(self.font())
        font.setPixelSize(13)
        font.setWeight(QFont.Weight.DemiBold if checked else QFont.Weight.Normal)
        p.setFont(font)
        if checked or self._hover:
            color = self._accent()
        else:
            color = QColor("#DFE3E8" if self._ui_dark else "#2B2F36")
        p.setPen(color)
        p.drawText(QRectF(0, self.PREVIEW_H + 2, w, h - self.PREVIEW_H - 2),
                   int(Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter),
                   self.text())
        p.end()


class _ThemePreviewCard(_ThumbCard):
    """主题卡片：预览是一张缩小的界面示意（左栏 + 内容块 + 文字条）。"""

    def __init__(self, key: str, label: str, parent=None):
        super().__init__(label, parent)
        self._key = key

    def _paint_preview(self, painter: QPainter, rect: QRectF, dark: bool):
        if dark:
            page, panel, side = QColor("#24262a"), QColor("#32353a"), QColor("#2a2d31")
            block, line, line_dim = QColor("#3d4148"), QColor("#5a6068"), QColor("#474c54")
        else:
            page, panel, side = QColor("#eef1f5"), QColor("#ffffff"), QColor("#f4f6f9")
            block, line, line_dim = QColor("#e4e8ee"), QColor("#c9d0d9"), QColor("#dfe4ea")

        # 页面底
        painter.fillRect(rect, page)

        # 窗口面板
        win = rect.adjusted(14, 12, -14, -12)
        path = QPainterPath()
        path.addRoundedRect(win, 6, 6)
        painter.fillPath(path, panel)

        # 左侧栏
        sw = win.width() * 0.30
        painter.save()
        painter.setClipPath(path)
        painter.fillRect(QRectF(win.x(), win.y(), sw, win.height()), side)
        # 分隔线
        painter.setPen(QPen(line_dim, 1))
        painter.drawLine(int(win.x() + sw), int(win.y()), int(win.x() + sw), int(win.bottom()))
        painter.restore()

        # 侧栏里的导航条
        x0 = win.x() + 7
        w_bar = sw - 14
        for i, frac in enumerate((0.30, 0.55, 0.40)):
            y = win.y() + 12 + i * 11
            r = QRectF(x0, y, w_bar * (0.75 if frac < 0.5 else 1.0), 4)
            p = QPainterPath(); p.addRoundedRect(r, 2, 2)
            painter.fillPath(p, line if i == 0 else line_dim)

        # 主内容区：标题条 + 卡片块 + 两行文字条
        cx = win.x() + sw + 10
        cw = win.right() - cx - 10
        # 标题条
        r = QRectF(cx, win.y() + 12, cw * 0.45, 5)
        p = QPainterPath(); p.addRoundedRect(r, 2.5, 2.5)
        painter.fillPath(p, line)
        # 主卡片块
        r = QRectF(cx, win.y() + 24, cw, win.height() * 0.34)
        p = QPainterPath(); p.addRoundedRect(r, 4, 4)
        painter.fillPath(p, block)
        # 两行文字条
        base_y = r.bottom() + 9
        for i, frac in enumerate((0.85, 0.55)):
            r = QRectF(cx, base_y + i * 9, cw * frac, 4)
            p = QPainterPath(); p.addRoundedRect(r, 2, 2)
            painter.fillPath(p, line_dim)

    def paint_content(self, painter, rect, clip):
        if self._key == "system":
            # 左半浅色 / 右半深色，对半切开。
            # 注意必须用「圆角路径 ∩ 右半矩形」：直接 setClipRect 会把圆角裁剪顶掉，
            # 右半的深色就会以直角冲出圆角（2026-12-19 用户反馈的角上小方块）。
            self._paint_preview(painter, rect, dark=False)
            right = QPainterPath()
            right.addRect(QRectF(rect.center().x(), rect.y(),
                                 rect.width() / 2, rect.height()))
            painter.save()
            painter.setClipPath(clip.intersected(right))
            self._paint_preview(painter, rect, dark=True)
            painter.restore()
        else:
            self._paint_preview(painter, rect, dark=(self._key == "dark"))


class _WallpaperCard(_ThumbCard):
    """预设壁纸卡片：预览区铺满 16:9 缩略图（居中裁切），外观与主题卡片一致。"""

    def __init__(self, label: str, pixmap: QPixmap, parent=None):
        super().__init__(label, parent)
        self._pixmap = pixmap

    def paint_content(self, painter, rect, clip):
        if self._pixmap is None or self._pixmap.isNull():
            painter.fillRect(rect, QColor("#e9ecf1" if not self._ui_dark else "#303338"))
            return
        iw, ih = self._pixmap.width(), self._pixmap.height()
        if iw <= 0 or ih <= 0:
            return
        # cover：等比放大到铺满预览区，多余部分居中裁掉（不变形、不露底）
        scale = max(rect.width() / iw, rect.height() / ih)
        sw, sh = rect.width() / scale, rect.height() / scale
        sx, sy = (iw - sw) / 2.0, (ih - sh) / 2.0
        painter.drawPixmap(rect, self._pixmap, QRectF(sx, sy, sw, sh))


class SettingsDialog(QDialog):
    """参照 PyCharm 风格的设置对话框"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setObjectName("SettingsDialog")
        self.setWindowTitle("设置")
        self.setModal(True)
        self.resize(820, 560)
        self.setMinimumSize(720, 500)
        # AI「测试连接」的后台线程引用（不跑时为 None）
        self._ai_test_worker = None
        # 语音试听的后台线程引用
        self._voice_test_worker = None

        self.setup_ui()
        self.load_settings()
        self.apply_theme()

    # ------------------------------------------------------------------
    # UI 布局
    # ------------------------------------------------------------------
    def setup_ui(self):
        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        # ---------- 主体：左导航 + 右内容 ----------
        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        # 左侧导航
        self.nav_tree = QTreeWidget()
        self.nav_tree.setObjectName("SettingsNav")
        self.nav_tree.setHeaderHidden(True)
        self.nav_tree.setFixedWidth(200)
        # 16 而不是 14：分支列是箭头的位置，宽一点箭头才不至于贴着左边框。
        # 配合 QSS 里 item 的 padding 一起调，具体数值见那两条规则的注释。
        self.nav_tree.setIndentation(16)
        self.nav_tree.setRootIsDecorated(True)
        self.nav_tree.currentItemChanged.connect(self._on_nav_changed)

        # 右侧内容
        self.content_stack = QStackedWidget()
        self.content_stack.setObjectName("SettingsContent")

        idx = 0

        # ========== 分类 1：外观与行为 ==========
        appearance_root = QTreeWidgetItem(["外观与行为"])
        appearance_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(appearance_root)

        theme_item = QTreeWidgetItem(["主题"])
        theme_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        appearance_root.addChild(theme_item)
        # 2026-12-19：主题与壁纸合并为一页（主题在上、预设壁纸在下），不再单列「壁纸」项
        self._theme_page_idx = idx
        self.content_stack.addWidget(self._build_theme_page())
        idx += 1

        # ========== 分类 2：路径设置 ==========
        path_root = QTreeWidgetItem(["路径设置"])
        path_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(path_root)

        output_item = QTreeWidgetItem(["输出目录"])
        output_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        path_root.addChild(output_item)
        self.content_stack.addWidget(self._build_output_page())
        idx += 1

        # ========== 分类 3：快捷键 ==========
        shortcut_root = QTreeWidgetItem(["快捷键"])
        shortcut_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(shortcut_root)

        shortcut_item = QTreeWidgetItem(["快捷键设置"])
        shortcut_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        shortcut_root.addChild(shortcut_item)
        self.content_stack.addWidget(self._build_shortcuts_page())
        idx += 1

        # ========== 分类：AI 辅助 ==========
        ai_root = QTreeWidgetItem(["AI 辅助"])
        ai_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(ai_root)

        ai_item = QTreeWidgetItem(["AI 配置"])
        ai_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        ai_root.addChild(ai_item)
        self.content_stack.addWidget(self._build_ai_page())
        idx += 1

        # MCP 能力归属智能体协作，归到「AI 辅助」分类下（2026-12-19 用户要求）
        mcp_item = QTreeWidgetItem(["MCP 能力"])
        mcp_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        ai_root.addChild(mcp_item)
        self.content_stack.addWidget(self._build_mcp_page())
        self._mcp_page_idx = idx
        idx += 1

        # ========== 分类：语音播报 ==========
        voice_root = QTreeWidgetItem(["语音播报"])
        voice_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(voice_root)

        voice_item = QTreeWidgetItem(["语音设置"])
        voice_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        voice_root.addChild(voice_item)
        self.content_stack.addWidget(self._build_voice_page())
        idx += 1

        voice_verify_item = QTreeWidgetItem(["预期检证"])
        voice_verify_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        voice_root.addChild(voice_verify_item)
        self.content_stack.addWidget(self._build_voice_verify_page())
        idx += 1

        # ========== 分类 3：设备管理 ==========
        device_root = QTreeWidgetItem(["设备管理"])
        device_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(device_root)

        device_item = QTreeWidgetItem(["恢复输入法"])
        device_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        device_root.addChild(device_item)
        self.content_stack.addWidget(self._build_device_page())
        idx += 1

        interval_item = QTreeWidgetItem(["自动化步骤间隔"])
        interval_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        device_root.addChild(interval_item)
        self.content_stack.addWidget(self._build_step_interval_page())
        idx += 1

        # ========== 分类：数据维护 ==========
        data_root = QTreeWidgetItem(["数据维护"])
        data_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(data_root)

        data_item = QTreeWidgetItem(["清理缓存"])
        data_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        data_root.addChild(data_item)
        self.content_stack.addWidget(self._build_data_page())
        idx += 1

        pkg_item = QTreeWidgetItem(["数据包备份"])
        pkg_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        data_root.addChild(pkg_item)
        self.content_stack.addWidget(self._build_package_page())
        self._pkg_page_idx = idx
        idx += 1

        # ========== 分类：变量 ==========
        var_root = QTreeWidgetItem(["变量"])
        var_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(var_root)

        var_item = QTreeWidgetItem(["全局变量"])
        var_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        var_root.addChild(var_item)
        self.content_stack.addWidget(self._build_vars_page())
        idx += 1

        # ========== 分类：通知 ==========
        notify_root = QTreeWidgetItem(["通知"])
        notify_root.setFlags(Qt.ItemFlag.ItemIsEnabled)
        self.nav_tree.addTopLevelItem(notify_root)

        notify_item = QTreeWidgetItem(["通知与提示音"])
        notify_item.setData(0, Qt.ItemDataRole.UserRole, idx)
        notify_root.addChild(notify_item)
        self.content_stack.addWidget(self._build_notify_page())
        idx += 1


        # 展开状态持久化：默认全折叠，记住用户上次展开的分类（存 data/config.json）。
        # 导航项没有业务 id（只有子项带内容下标），用"从根到自己的文字路径"当 id
        self._nav_state = tree_state.bind_tree(
            self.nav_tree, "settings_nav", id_of=tree_state.item_text_path_id)
        self._nav_state.restore()

        body.addWidget(self.nav_tree)
        body.addWidget(self.content_stack, 1)
        root_layout.addLayout(body, 1)

        # ---------- 底部分隔线 ----------
        bottom_line = QFrame()
        bottom_line.setObjectName("SettingsBottomLine")
        bottom_line.setFrameShape(QFrame.Shape.HLine)
        bottom_line.setFixedHeight(1)
        root_layout.addWidget(bottom_line)

        # ---------- 底部按钮栏 ----------
        btn_bar = QHBoxLayout()
        btn_bar.setContentsMargins(24, 12, 24, 14)
        btn_bar.setSpacing(10)
        btn_bar.addStretch()

        self.apply_btn = QPushButton("应用")
        self.apply_btn.setObjectName("applyBtn")
        self.apply_btn.setFixedSize(90, 32)
        self.apply_btn.clicked.connect(self._on_apply)

        self.cancel_btn = QPushButton("取消")
        self.cancel_btn.setObjectName("cancelBtn")
        self.cancel_btn.setFixedSize(90, 32)
        self.cancel_btn.clicked.connect(self.reject)

        self.ok_btn = QPushButton("确定")
        self.ok_btn.setObjectName("okBtn")
        self.ok_btn.setFixedSize(90, 32)
        self.ok_btn.clicked.connect(self._on_ok)
        self.ok_btn.setDefault(True)

        btn_bar.addWidget(self.apply_btn)
        btn_bar.addWidget(self.cancel_btn)
        btn_bar.addWidget(self.ok_btn)
        root_layout.addLayout(btn_bar)

        # 默认选中"主题"
        if appearance_root.childCount() > 0:
            self.nav_tree.setCurrentItem(appearance_root.child(0))

    # ------------------------------------------------------------------
    # 主题页
    # ------------------------------------------------------------------
    def _build_theme_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("主题")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("选择界面的主题样式，切换后立即生效")
        subtitle.setObjectName("SettingsPageSubtitle")
        layout.addWidget(subtitle)

        # 主题卡片（2026-12-19 用户要求：去掉下拉框，改成缩略图卡片直选）
        # 名称仍沿用「高亮 / 暗夜」（2026-11-01 用户要求），不随这次改回「浅色 / 深色」
        # 排布参照下方预设壁纸网格：三列等分（stretch=1）+ 列距 18 + 卡片居中，
        # 右侧多留 10px 抵掉壁纸滚动区占用的滚动条 + 容器右距，两行卡片列对齐、间距一致。
        cards_grid = QGridLayout()
        cards_grid.setContentsMargins(0, 6, 10, 0)
        cards_grid.setHorizontalSpacing(18)
        self.theme_cards = {}
        self._theme_group = QButtonGroup(self)
        self._theme_group.setExclusive(True)
        for i, (key, label) in enumerate((("light", "高亮"), ("dark", "暗夜"), ("system", "跟随系统"))):
            card = _ThemePreviewCard(key, label)
            self._theme_group.addButton(card)
            self.theme_cards[key] = card
            cards_grid.addWidget(card, 0, i, Qt.AlignmentFlag.AlignHCenter)
        for c in range(3):
            cards_grid.setColumnStretch(c, 1)
        layout.addLayout(cards_grid)

        # ---- 预设壁纸（2026-12-19 与主题合并为一页：主题在上、预设壁纸在下）----
        # 原来的自定义壁纸路径 / 透明度滑条 / 移除按钮已去掉：
        # 只能用内置预设壁纸，透明度固定 100%。
        preset_label = QLabel("预设壁纸")
        preset_label.setObjectName("SettingsPageSubtitle")
        layout.addSpacing(4)
        layout.addWidget(preset_label)
        layout.addWidget(self._build_preset_wallpaper_grid(), 1)
        return page

    def _get_theme_choice(self) -> str:
        """当前选中的主题值（与 Settings 里的 system / light / dark 一致）"""
        for key, card in getattr(self, "theme_cards", {}).items():
            if card.isChecked():
                return key
        return THEME_MODE_SYSTEM

    def _set_theme_choice(self, value: str):
        card = getattr(self, "theme_cards", {}).get(value)
        if card is None:
            card = self.theme_cards.get(THEME_MODE_SYSTEM)
        if card is not None:
            card.setChecked(True)

    # 预设壁纸目录：图片放这里就会被自动扫出来（按文件名排序）
    # 开发环境在项目根 resources/ 下；打包后在 _internal/resources/ 下（整包随 spec datas 带上）
    PRESET_WALLPAPER_DIR_NAME = os.path.join("resources", "images", "wallpapers")
    # 缩略图统一裁成 16:9（144×81），保证每张宽高一致
    # 尺寸取小一点：3 列 + 间距要装进面板宽度（还要给纵向滚动条留位置），避免底部出现横向滚动条
    PRESET_THUMB_W = 144
    PRESET_THUMB_H = 81

    def _preset_wallpaper_dir(self):
        if getattr(sys, "frozen", False):
            # 打包后资源在 _internal/resources/ 下
            base = sys._MEIPASS
        else:
            # 开发环境：本文件在 views/dialogs/ 下，回溯两级到项目根
            base = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        return os.path.join(base, self.PRESET_WALLPAPER_DIR_NAME)

    def _list_preset_wallpapers(self):
        """扫描预设壁纸目录，返回按文件名排序的绝对路径列表"""
        d = self._preset_wallpaper_dir()
        if not os.path.isdir(d):
            return []
        exts = (".png", ".jpg", ".jpeg", ".bmp", ".gif", ".webp")
        files = [f for f in os.listdir(d) if f.lower().endswith(exts)]
        return [os.path.join(d, f) for f in sorted(files, key=str.lower)]

    def _build_preset_wallpaper_grid(self):
        """三列缩略图网格容器：缩略图改为后台懒加载（_ensure_wallpaper_thumbs），
        打开设置对话框时不再同步解码 25 张高清大图，避免卡顿"""
        container = QWidget()
        container.setObjectName("WallpaperGridContainer")
        self._wallpaper_grid = QGridLayout(container)
        self._wallpaper_grid.setContentsMargins(0, 4, 4, 4)
        self._wallpaper_grid.setHorizontalSpacing(18)
        self._wallpaper_grid.setVerticalSpacing(16)

        self._preset_buttons = {}  # path -> QToolButton（后台加载完成后填充）
        self._thumb_loader = None
        self._thumbs_loaded = False

        col_count = 3
        for c in range(col_count):
            self._wallpaper_grid.setColumnStretch(c, 1)
        self._wallpaper_grid.setRowStretch(0, 1)

        scroll = QScrollArea()
        scroll.setObjectName("WallpaperScroll")
        scroll.setWidget(container)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        # 只保留上下滚动；列宽已按面板宽度算好，横向滚动条一律不出现
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    def _ensure_wallpaper_thumbs(self):
        """启动后台线程加载缩略图（只做一次，失败不重试避免反复开销）"""
        if self._thumbs_loaded or self._thumb_loader is not None:
            return
        paths = self._list_preset_wallpapers()
        if not paths:
            self._thumbs_loaded = True
            return
        loader = WallpaperThumbLoader(
            paths, self.PRESET_THUMB_W, self.PRESET_THUMB_H, self)
        loader.thumbs_ready.connect(self._on_thumbs_ready)
        self._thumb_loader = loader
        loader.start()

    def _on_thumbs_ready(self, thumbs):
        """后台缩略图就绪：填充网格按钮并恢复当前壁纸的选中态"""
        self._thumb_loader = None
        self._thumbs_loaded = True
        col_count = 3
        # 与主题卡片同一套缩略图样式（2026-12-19 用户要求），不再用 QToolButton + QSS
        for i, (path, img) in enumerate(thumbs):
            name = os.path.splitext(os.path.basename(path))[0]
            btn = _WallpaperCard(name, QPixmap.fromImage(img))
            btn.set_ui_dark(Settings.get_theme_mode() == THEME_MODE_DARK)
            # 不设 autoExclusive：要允许「再点一次已选中的卡片 = 取消选择」，
            # 用它来当「移除壁纸」入口（2026-12-19 去掉移除按钮后用户要求）。
            # 单选互斥在 _on_preset_clicked 里手动做。
            btn.clicked.connect(lambda checked, p=path: self._on_preset_clicked(checked, p))
            self._preset_buttons[path] = btn
            row, col = i // col_count, i % col_count
            # 三列均分剩余宽度，按钮在各自单元格里居中 → 最右列贴住滚动条，不留大空隙
            self._wallpaper_grid.addWidget(
                btn, row, col,
                Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter)
        # 最后一行撑开，按钮整体靠上
        rows = (len(thumbs) + col_count - 1) // col_count
        self._wallpaper_grid.setRowStretch(rows, 1)
        # 若已保存的壁纸是预设图，恢复选中态
        wp = Settings.get_wallpaper_path()
        if wp:
            self._select_preset_by_path(wp)

    def _on_preset_clicked(self, checked, path):
        if checked:
            # 选中 = 设为壁纸；手动互斥：其它卡片全部取消勾选
            self._wallpaper_path = path
            for p, b in getattr(self, "_preset_buttons", {}).items():
                if p != path and b.isChecked():
                    b.setChecked(False)
        else:
            # 再点一次已选中的壁纸 = 取消选择（等于移除壁纸），应用后恢复无壁纸
            if getattr(self, "_wallpaper_path", "") == path:
                self._wallpaper_path = ""

    # ------------------------------------------------------------------
    # 输出目录页
    # ------------------------------------------------------------------
    def _build_output_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("输出目录")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("测试报告、截图等文件的默认保存位置")
        subtitle.setObjectName("SettingsPageSubtitle")
        layout.addWidget(subtitle)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.dir_edit = QLineEdit()
        self.dir_edit.setReadOnly(True)
        self.dir_edit.setMinimumHeight(32)

        browse_btn = QPushButton("浏览")
        browse_btn.setObjectName("browseBtn")
        browse_btn.setFixedSize(90, 32)
        browse_btn.clicked.connect(self.browse_output_dir)

        dir_layout = QHBoxLayout()
        dir_layout.setSpacing(10)
        dir_layout.addWidget(self.dir_edit, 1)
        dir_layout.addWidget(browse_btn, 0)
        form.addRow("输出目录:", dir_layout)

        layout.addLayout(form)
        layout.addStretch()
        return page

    def _build_ai_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("AI 辅助")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "开启后，失败日志面板的「AI 分析失败」按钮会亮起，"
            "由 AI 结合步骤、错误信息、截图给出失败归因"
        )
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.ai_enable_check = BorderedCheckBox("启用 AI 辅助")
        form.addRow("", self.ai_enable_check)

        self.ai_base_edit = QLineEdit()
        self.ai_base_edit.setPlaceholderText("https://api.openai.com/v1")
        form.addRow("API 端点:", self.ai_base_edit)

        self.ai_key_edit = QLineEdit()
        self.ai_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.ai_key_edit.setPlaceholderText("sk-...")
        form.addRow("API Key:", self.ai_key_edit)

        self.ai_model_edit = QLineEdit()
        self.ai_model_edit.setPlaceholderText("gpt-4o-mini")
        form.addRow("模型:", self.ai_model_edit)

        # 测试连接：用当前填写（不必先保存）的配置发一次最小请求
        test_row = QHBoxLayout()
        test_row.setSpacing(10)
        self.ai_test_btn = QPushButton("测试连接")
        self.ai_test_btn.setObjectName("aiTestBtn")
        self.ai_test_btn.setFixedHeight(30)
        self.ai_test_btn.clicked.connect(self._on_test_ai_connection)
        test_row.addWidget(self.ai_test_btn)

        self.ai_test_result = QLabel("")
        self.ai_test_result.setObjectName("SettingsPageSubtitle")
        self.ai_test_result.setWordWrap(True)
        test_row.addWidget(self.ai_test_result, 1)
        form.addRow("", test_row)

        layout.addLayout(form)

        hint = QLabel(
            "兼容 OpenAI 协议的服务均可使用（如 DeepSeek、通义、本地 Ollama）。"
            "API Key 只保存在本机 config.json，不会上传。"
        )
        hint.setObjectName("SettingsPageSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addStretch()
        return page

    # ------------------------------------------------------------------
    # 语音播报设置
    # ------------------------------------------------------------------
    def _build_voice_page(self):
        content = QWidget()
        content.setObjectName("VoicePage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("语音播报")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        form = QFormLayout()
        form.setSpacing(12)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # 车型模板：把「换车会变」的配置（唤醒词 + 回执验证的日志标签/失败关键词）
        # 存成命名预设。选中即套用（本行是预设控件，立即生效，不需要再点保存）。
        self.car_profile_combo = QComboBox()
        self.car_profile_combo.setMinimumWidth(200)
        self.car_profile_combo.currentIndexChanged.connect(
            self._on_car_profile_selected)
        self.car_profile_save_btn = QPushButton("另存为")
        self.car_profile_save_btn.setFixedHeight(30)
        self.car_profile_save_btn.clicked.connect(self._on_save_car_profile)
        self.car_profile_del_btn = QPushButton("删除")
        self.car_profile_del_btn.setFixedHeight(30)
        self.car_profile_del_btn.setEnabled(False)
        self.car_profile_del_btn.clicked.connect(self._on_delete_car_profile)
        profile_row = QHBoxLayout()
        profile_row.setContentsMargins(0, 0, 0, 0)
        profile_row.setSpacing(8)
        profile_row.addWidget(self.car_profile_combo, 1)
        profile_row.addWidget(self.car_profile_save_btn)
        profile_row.addWidget(self.car_profile_del_btn)
        profile_holder = QWidget()
        profile_holder.setLayout(profile_row)
        form.addRow("车企:", profile_holder)

        self.voice_engine_combo = QComboBox()
        self.voice_engine_combo.setMinimumWidth(340)
        self.voice_engine_combo.currentIndexChanged.connect(
            self._on_voice_engine_changed)
        form.addRow("引擎:", self.voice_engine_combo)

        self.voice_tone_combo = QComboBox()
        self.voice_tone_combo.setMinimumWidth(340)
        form.addRow("输出音色:", self.voice_tone_combo)

        self.voice_device_combo = QComboBox()
        self.voice_device_combo.setMinimumWidth(340)
        form.addRow("输出设备:", self.voice_device_combo)

        # 执行语速 / 执行循环：原来在「语音播报」页的工具栏上，2026-11-01 移到设置页。
        # 这两个是「一次调好、长期不变」的配置，摆在每页都要扫一眼的工具栏上
        # 既碍事又挤（那一行还要放执行/全选），而语音页只剩「按顺序播」这一个动作。
        self.voice_rate_spin = QSpinBox()
        self.voice_rate_spin.setRange(-10, 10)
        form.addRow("执行语速:", self.voice_rate_spin)

        self.voice_loop_spin = QSpinBox()
        self.voice_loop_spin.setRange(1, 99)
        self.voice_loop_spin.setSuffix(" 轮")
        form.addRow("执行循环:", self.voice_loop_spin)

        # 唤醒词：语音页「唤醒词」按钮追加到用例末尾的那句。
        # 车机助手得先被叫醒才听得进后面的指令，所以这句往往是每条用例的第一句。
        # 「试听」紧跟在输入框右侧（2026-11-01 用户要求）：试听念的就是这一句，
        # 贴在旁边比单独占一行更直观，也省掉一行高度。
        self.wake_word_edit = QLineEdit()
        self.wake_word_edit.setMinimumWidth(340)
        self.wake_word_edit.setPlaceholderText("例如：你好虫师（多个用逗号分隔，唤醒失败依次尝试）")

        # 2026-12-19 用户要求：改为无边框的纯图标按钮（扬声器），高度与输入框一致
        self.voice_test_btn = QPushButton()
        self.voice_test_btn.setObjectName("voiceTestBtn")
        self.voice_test_btn.setFixedSize(30, 30)
        self.voice_test_btn.setIconSize(QSize(17, 17))
        self.voice_test_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.voice_test_btn.setAccessibleName("试听唤醒词")
        # 不加 setToolTip（2026-12-19 用户要求：不要鼠标悬浮提示），可访问名称已表达用途
        self._voice_testing = False
        self._voice_spin = qta.Spin(self.voice_test_btn, interval=40, step=14)
        self.voice_test_btn.clicked.connect(self._on_test_voice)

        wake_row = QHBoxLayout()
        wake_row.setContentsMargins(0, 0, 0, 0)
        wake_row.setSpacing(8)
        wake_row.addWidget(self.wake_word_edit, 1)
        wake_row.addWidget(self.voice_test_btn)
        wake_holder = QWidget()
        wake_holder.setLayout(wake_row)
        form.addRow("唤醒词:", wake_holder)

        layout.addLayout(form)

        layout.addStretch()

        # 和「预期检证」页一样套滚动区：两页的视口宽度一致，
        # 数字框/下拉框的右边界才能严格对齐。
        scroll = QScrollArea()
        scroll.setObjectName("VoiceScroll")
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    def _build_voice_verify_page(self):
        """预期检证：唤醒确认 + 预期结果（回执）验证。"""
        content = QWidget()
        content.setObjectName("VoiceVerifyPage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        # ---------------- 唤醒确认 ----------------
        wake_title = QLabel("唤醒确认")
        wake_title.setStyleSheet("font-weight: bold; margin-top: 8px;")
        layout.addWidget(wake_title)

        wake_form = QFormLayout()
        wake_form.setSpacing(10)
        wake_form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.wake_enabled_check = BorderedCheckBox("唤醒词播完后确认，失败自动重播")
        wake_form.addRow("开关:", self.wake_enabled_check)

        self.wake_retries_spin = QSpinBox()
        self.wake_retries_spin.setRange(0, 10)
        self.wake_retries_spin.setSuffix(" 次")
        self.wake_retries_spin.setValue(2)
        wake_form.addRow("重播:", self.wake_retries_spin)

        self.wake_settle_spin = QSpinBox()
        self.wake_settle_spin.setRange(200, 20000)
        self.wake_settle_spin.setSingleStep(100)
        self.wake_settle_spin.setSuffix(" ms")
        self.wake_settle_spin.setValue(2000)
        wake_form.addRow("唤醒等待:", self.wake_settle_spin)

        self.wake_success_edit = QLineEdit()
        self.wake_success_edit.setMinimumWidth(340)
        self.wake_success_edit.setPlaceholderText(
            "逗号分隔，如：Succeed to WakeUp, onWakeup() called")
        wake_form.addRow("成功关键词:", self.wake_success_edit)

        self.wake_fail_edit = QLineEdit()
        self.wake_fail_edit.setMinimumWidth(340)
        self.wake_fail_edit.setPlaceholderText("可留空：未命中成功词即判失败")
        wake_form.addRow("失败关键词:", self.wake_fail_edit)

        self.wake_tag_edit = QLineEdit()
        self.wake_tag_edit.setMinimumWidth(340)
        self.wake_tag_edit.setPlaceholderText("留空则复用下面的日志标签")
        wake_form.addRow("日志标签:", self.wake_tag_edit)

        self.wake_on_fail_combo = QComboBox()
        self.wake_on_fail_combo.addItem("继续播后续", "continue")
        self.wake_on_fail_combo.addItem("跳过本用例", "skip_case")
        wake_form.addRow("重试用尽:", self.wake_on_fail_combo)

        layout.addLayout(wake_form)

        # ---------------- 预期结果验证 ----------------
        verify_title = QLabel("预期结果验证")
        verify_title.setStyleSheet("font-weight: bold; margin-top: 8px;")
        layout.addWidget(verify_title)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        self.verify_enabled_check = BorderedCheckBox("启用预期结果验证")
        form.addRow("开关:", self.verify_enabled_check)

        self.verify_tag_edit = QLineEdit()
        self.verify_tag_edit.setMinimumWidth(340)
        self.verify_tag_edit.setPlaceholderText(
            "可填多个，空格或逗号分隔；留空抓全量日志")
        form.addRow("日志标签:", self.verify_tag_edit)

        self.verify_fail_edit = QLineEdit()
        self.verify_fail_edit.setMinimumWidth(340)
        self.verify_fail_edit.setPlaceholderText("逗号分隔，如：没听清,无法识别,抱歉")
        form.addRow("失败关键词:", self.verify_fail_edit)

        layout.addLayout(form)

        layout.addStretch()

        # 配置项比原来多了一组，560px 高的对话框放不下；套一层滚动区，
        # 小屏 / 高缩放下也能滚到底部。
        scroll = QScrollArea()
        scroll.setObjectName("VoiceVerifyScroll")
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    # ---------------- 车型模板 ----------------
    def _refresh_car_profiles(self):
        """把车型模板名灌进下拉框。blockSignals 防止刷新时误触发套用。"""
        from models.voice_model import VoiceModel

        vm = VoiceModel()
        names = vm.car_profile_names()
        cur = vm.current_car_profile
        self.car_profile_combo.blockSignals(True)
        self.car_profile_combo.clear()
        self.car_profile_combo.addItem("（不使用车企）", "")
        for n in names:
            self.car_profile_combo.addItem(n, n)
        idx = self.car_profile_combo.findData(cur)
        self.car_profile_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.car_profile_combo.blockSignals(False)
        self.car_profile_del_btn.setEnabled(bool(cur) and cur in names)

    def _wake_config_from_ui(self) -> dict:
        """当前界面的唤醒确认配置（保存与车型模板共用）。"""
        if not hasattr(self, "wake_enabled_check"):
            return {}
        return {
            "enabled": self.wake_enabled_check.isChecked(),
            "max_retries": int(self.wake_retries_spin.value()),
            "settle_ms": int(self.wake_settle_spin.value()),
            "success_keywords": self._split_keywords(self.wake_success_edit.text()),
            "fail_keywords": self._split_keywords(self.wake_fail_edit.text()),
            "log_tag": (self.wake_tag_edit.text() or "").strip(),
            "on_fail": self.wake_on_fail_combo.currentData() or "continue",
        }

    def _fill_wake_config(self, wake: dict) -> None:
        """把唤醒配置回填到控件（只覆盖模板里出现过/读到的键）。"""
        if not isinstance(wake, dict) or not hasattr(self, "wake_enabled_check"):
            return
        if "enabled" in wake:
            self.wake_enabled_check.setChecked(bool(wake["enabled"]))
        if "max_retries" in wake:
            try:
                self.wake_retries_spin.setValue(max(0, min(10, int(wake["max_retries"]))))
            except (TypeError, ValueError):
                pass
        if "settle_ms" in wake:
            try:
                self.wake_settle_spin.setValue(
                    max(200, min(20000, int(wake["settle_ms"]))))
            except (TypeError, ValueError):
                pass
        if "success_keywords" in wake:
            self.wake_success_edit.setText(
                "，".join(wake.get("success_keywords") or []))
        if "fail_keywords" in wake:
            self.wake_fail_edit.setText(
                "，".join(wake.get("fail_keywords") or []))
        if "log_tag" in wake:
            self.wake_tag_edit.setText(str(wake.get("log_tag") or ""))
        if "on_fail" in wake:
            idx = self.wake_on_fail_combo.findData(str(wake.get("on_fail") or "continue"))
            self.wake_on_fail_combo.setCurrentIndex(idx if idx >= 0 else 0)

    def _car_profile_snapshot(self) -> dict:
        """从当前界面取一份模板内容（只含随车字段）。"""
        return {
            "wake_word": (self.wake_word_edit.text() or "").strip(),
            "verify": {
                "enabled": self.verify_enabled_check.isChecked(),
                "log_tag": (self.verify_tag_edit.text() or "").strip(),
                "fail_keywords": self._split_keywords(self.verify_fail_edit.text()),
                "wake": self._wake_config_from_ui(),
            },
        }

    def _fill_car_profile_fields(self, prof: dict):
        """把模板内容回填到界面（唤醒词在本页，日志标签/关键词在「预期检证」页）。"""
        if "wake_word" in prof:
            self.wake_word_edit.setText(str(prof.get("wake_word") or ""))
        verify = prof.get("verify") or {}
        if "enabled" in verify:
            self.verify_enabled_check.setChecked(bool(verify["enabled"]))
        if "log_tag" in verify:
            self.verify_tag_edit.setText(str(verify.get("log_tag") or ""))
        if "fail_keywords" in verify:
            self.verify_fail_edit.setText(
                "，".join(verify.get("fail_keywords") or []))
        self._fill_wake_config(verify.get("wake") or {})

    def _on_car_profile_selected(self, _index):
        """选中某个模板 → 只把内容回填到界面；点「应用 / 确定」才真正生效。

        与本页其它字段（音色 / 唤醒词）一致：避免用户选完又点「取消」时配置被悄悄改掉。
        """
        name = self.car_profile_combo.currentData() or ""
        self.car_profile_del_btn.setEnabled(bool(name))
        if not name:
            return
        from models.voice_model import VoiceModel

        prof = VoiceModel().get_car_profile(name)
        if not prof:
            return
        # 不再弹「已载入「XX」，点应用后生效」：下拉框里已经是选中的车企，
        # 选项本身就是反馈；而且这句提示会盖住页面底部的字段（2026-11-12 去掉）
        self._fill_car_profile_fields(prof)

    def _on_save_car_profile(self):
        """把当前界面的随车配置另存为一个车企。"""
        from models.voice_model import VoiceModel

        vm = VoiceModel()
        default = self.car_profile_combo.currentData() or ""
        name, ok = InputDialog.get_text(
            self, "另存为车企", "车企名称（如：某车企）:",
            default_text=default)
        name = (name or "").strip()
        if not ok or not name:
            return
        if name in vm.car_profile_names():
            if not QuestionDialog.ask(
                    self, "覆盖车企",
                    f"「{name}」已存在，要用当前配置覆盖吗？",
                    yes_text="覆盖", no_text="取消"):
                return
        if vm.save_car_profile(name, self._car_profile_snapshot()):
            self._refresh_car_profiles()
            show_toast(self, f"已保存车企「{name}」", duration=2000)

    def _on_delete_car_profile(self):
        name = self.car_profile_combo.currentData() or ""
        if not name:
            return
        if not ConfirmDeleteDialog.ask(
                self, "删除车企", "确定删除该车企预设吗？",
                detail="只删掉这组预设，不会改动当前的语音配置。"):
            return
        from models.voice_model import VoiceModel

        if VoiceModel().delete_car_profile(name):
            self._refresh_car_profiles()
            show_toast(self, f"已删除车企「{name}」", duration=2000)

    def _load_voice_config(self):
        """把引擎/音色/输出设备选项灌进下拉框，并回填已保存的选择"""
        from models.voice_model import DEFAULT_WAKE_WORD, VoiceModel
        from services.voice_service import VoiceError, get_voice_service

        service = get_voice_service()
        settings = VoiceModel().settings

        self.wake_word_edit.setText(
            (settings.get("wake_word") or "").strip() or DEFAULT_WAKE_WORD)

        # 语速 / 循环（从语音播报页移过来的）
        try:
            self.voice_rate_spin.setValue(int(settings.get("rate", 0) or 0))
        except (TypeError, ValueError):
            self.voice_rate_spin.setValue(0)
        try:
            self.voice_loop_spin.setValue(max(1, int(settings.get("loop", 1) or 1)))
        except (TypeError, ValueError):
            self.voice_loop_spin.setValue(1)

        # 语音回执验证规则
        verify = settings.get("verify") or {}
        self.verify_enabled_check.setChecked(bool(verify.get("enabled", False)))
        self.verify_tag_edit.setText(str(verify.get("log_tag") or ""))
        self.verify_fail_edit.setText("，".join(verify.get("fail_keywords") or []))
        self._fill_wake_config(verify.get("wake") or {})

        # 引擎下拉（blockSignals 避免 setCurrentIndex 触发 _on_voice_engine_changed 重复刷新）
        self.voice_engine_combo.blockSignals(True)
        self.voice_engine_combo.clear()
        for e in service.available_engines():
            label = e["label"] + ("" if e["available"] else "（不可用）")
            self.voice_engine_combo.addItem(label, e["key"])
        idx = self.voice_engine_combo.findData(settings.get("engine") or "")
        if idx >= 0:
            self.voice_engine_combo.setCurrentIndex(idx)
        self.voice_engine_combo.blockSignals(False)

        # 按当前引擎填音色
        self._load_voice_tones()

        self.voice_device_combo.clear()
        self.voice_device_combo.addItem("系统默认输出设备", "")
        if service.is_available():
            try:
                for item in service.list_output_devices():
                    self.voice_device_combo.addItem(item["label"], item["id"])
            except VoiceError:
                pass
        idx = self.voice_device_combo.findData(settings.get("device_id") or "")
        if idx >= 0:
            self.voice_device_combo.setCurrentIndex(idx)

        self._refresh_car_profiles()

    def _load_voice_tones(self):
        """按当前引擎 key 切引擎，并灌该引擎的音色列表。"""
        from models.voice_model import VoiceModel
        from services.voice_service import VoiceError, get_voice_service

        service = get_voice_service()
        engine_key = self.voice_engine_combo.currentData() or ""
        if engine_key:
            service.set_engine(engine_key)

        self.voice_tone_combo.clear()
        if service.is_available():
            try:
                for item in service.list_voices():
                    self.voice_tone_combo.addItem(item["label"], item["id"])
            except VoiceError:
                pass
        if self.voice_tone_combo.count() == 0:
            self.voice_tone_combo.addItem("（本机没有可用音色）", "")
        # 音色 id 是分引擎的：切引擎后旧 id 找不到，自然停在第一个（需重选）
        saved_voice = VoiceModel().settings.get("voice_id") or ""
        idx = self.voice_tone_combo.findData(saved_voice)
        if idx >= 0:
            self.voice_tone_combo.setCurrentIndex(idx)

    def _on_voice_engine_changed(self, _index):
        """用户切换引擎时刷新音色下拉。"""
        self._load_voice_tones()

    @staticmethod
    def _toast(message: str, duration: int = 2000):
        """底部居中的轻提示。试听的进度/失败都走这里，不占页面高度。"""
        from utils.toast import show_toast
        show_toast(message=message, duration=duration)

    def _apply_voice_selection(self):
        """把下拉里**当前**的选择套到引擎上，但不落盘。

        试听要听到的是刚选的音色/设备，所以得先套上去；而试听不该顺手
        把配置写进文件 —— 用户可能试完点「取消」。
        """
        from services.voice_service import VoiceError, get_voice_service

        service = get_voice_service()
        if not service.is_available():
            return
        try:
            cfg = service.get_cfg()
        except Exception:
            cfg = {}
        try:
            engine_key = self.voice_engine_combo.currentData() or ""
            if engine_key and engine_key != service.current_engine_key():
                service.set_engine(engine_key)
                cfg = service.get_cfg()
            voice_id = self.voice_tone_combo.currentData() or ""
            if (voice_id or None) != cfg.get("voice_id"):
                service.set_voice(voice_id)
            device_id = self.voice_device_combo.currentData() or ""
            if (device_id or None) != cfg.get("device_id"):
                service.set_output_device(device_id)
            # 语速只在变了的时候套：避免每次都清空 Edge 的预合成缓存
            if hasattr(self, "voice_rate_spin"):
                rate = int(self.voice_rate_spin.value())
                if rate != cfg.get("rate"):
                    service.set_rate(rate)
        except VoiceError as e:
            # 试听相关的问题一律 toast，不占页面高度（2026-11-01 用户要求）
            self._toast(str(e))
        except Exception as e:
            # 语音引擎是可选功能：初始化/COM 出问题不能把「应用」整条流程带崩
            print(f"[SettingsDialog] 应用语音配置失败: {e}")

    def _save_voice_config(self):
        """写回语音配置并立即套到引擎上：试听和用例里的语音步骤都用这套"""
        from models.voice_model import VoiceModel

        if not hasattr(self, "voice_tone_combo"):
            return
        vm = VoiceModel()
        verify = vm.settings.get("verify") or {}
        # 记住车型模板下拉里的选择（选「不使用模板」时存空串）
        if hasattr(self, "car_profile_combo"):
            vm.current_car_profile = self.car_profile_combo.currentData() or ""
        vm.set_settings(
            engine=self.voice_engine_combo.currentData() or "",
            voice_id=self.voice_tone_combo.currentData() or "",
            device_id=self.voice_device_combo.currentData() or "",
            # 语速 / 循环（2026-11-01 从语音播报页移到这一页）
            rate=int(self.voice_rate_spin.value()),
            loop=max(1, int(self.voice_loop_spin.value())),
            # 留空也存空串：语音页取空值时回落到 DEFAULT_WAKE_WORD
            wake_word=(self.wake_word_edit.text() or "").strip(),
            verify={
                "enabled": self.verify_enabled_check.isChecked(),
                "log_tag": (self.verify_tag_edit.text() or "").strip(),
                # 成功关键词已改到「语音播报页 → 反馈检测」按用例配置，
                # 这里原样保留旧值（兜底），不再在设置页编辑
                "success_keywords": verify.get("success_keywords") or [],
                "fail_keywords": self._split_keywords(self.verify_fail_edit.text()),
                "wake": self._wake_config_from_ui(),
            },
        )
        self._apply_voice_selection()

    @staticmethod
    def _split_keywords(text):
        """把逗号（中英文都认）分隔的关键词串拆成去空列表。"""
        import re
        return [w.strip() for w in re.split(r"[,，]", text or "") if w.strip()]

    def _refresh_voice_test_icon(self):
        """按主题与试听状态重建试听图标（qta 是位图，QSS 改不了颜色）。"""
        btn = getattr(self, "voice_test_btn", None)
        if btn is None:
            return
        dark = Settings.get_theme_mode() == THEME_MODE_DARK
        testing = getattr(self, "_voice_testing", False)
        kwargs = dict(
            color=("#AEB6C2" if dark else "#5A6472"),
            color_active=("#64B5F6" if dark else "#1976D2"),
            color_disabled=("#5F666F" if dark else "#B9C0CA"),
        )
        if testing:
            kwargs["animation"] = self._voice_spin
        btn.setIcon(qta.icon('fa6s.spinner' if testing else 'fa6s.volume-high', **kwargs))

    def _on_test_voice(self):
        if self._voice_test_worker is not None and self._voice_test_worker.isRunning():
            return
        self._apply_voice_selection()      # 先套上当前选择，否则听到的是旧的
        self.voice_test_btn.setEnabled(False)
        # 进度用图标表达：试听中换成旋转的转圈（2026-12-19 改图标按钮）
        self._voice_testing = True
        self._voice_spin.start()
        self._refresh_voice_test_icon()

        # 试听念的就是**唤醒词本身**：用户要确认的是"车机听不听得见这句话"，
        # 而用例里第一句正是它。留空时按同一套规则回落到默认唤醒词。
        from models.voice_model import DEFAULT_WAKE_WORD
        wake_word = (self.wake_word_edit.text() or "").strip() or DEFAULT_WAKE_WORD

        self._voice_test_worker = VoiceTestWorker(wake_word, self)
        self._voice_test_worker.done.connect(self._on_test_voice_done)
        self._voice_test_worker.start()

    def _on_test_voice_done(self, ok: bool, msg: str):
        self._voice_testing = False
        self._voice_spin.stop()
        self.voice_test_btn.setEnabled(True)
        self._refresh_voice_test_icon()
        if not ok:
            self._toast(f"试听失败：{msg}", duration=2600)

    # ------------------------------------------------------------------
    # AI 连接自测
    # ------------------------------------------------------------------
    def _collect_ai_config(self) -> dict:
        """取界面上当前填的值（不要求先保存），供「测试连接」使用"""
        return {
            "enabled": self.ai_enable_check.isChecked(),
            "base_url": self.ai_base_edit.text().strip() or "https://api.openai.com/v1",
            "api_key": self.ai_key_edit.text().strip(),
            "model": self.ai_model_edit.text().strip() or "gpt-4o-mini",
            "timeout": Settings.get_ai_config().get("timeout", 30),
        }

    def _on_test_ai_connection(self):
        if self._ai_test_worker is not None and self._ai_test_worker.isRunning():
            return
        self.ai_test_btn.setEnabled(False)
        self.ai_test_btn.setText("测试中…")
        self.ai_test_result.setStyleSheet("color: #888;")
        self.ai_test_result.setText("正在连接…")

        self._ai_test_worker = AIConnectTestWorker(self._collect_ai_config(), self)
        self._ai_test_worker.done.connect(self._on_test_ai_done)
        self._ai_test_worker.start()

    def _on_test_ai_done(self, ok: bool, msg: str):
        self.ai_test_btn.setEnabled(True)
        self.ai_test_btn.setText("测试连接")
        self.ai_test_result.setStyleSheet(
            "color: #27ae60;" if ok else "color: #e74c3c;")
        self.ai_test_result.setText(("✅ " if ok else "❌ ") + msg)

    def done(self, result):
        """accept / reject / Esc / 点 X 都会走到这里：
        后台线程还在跑的话先等它收尾，别让 QThread 带着运行中的线程被销毁"""
        for worker in (self._ai_test_worker, self._voice_test_worker):
            if worker is not None and worker.isRunning():
                worker.wait(5000)
        self._ai_test_worker = None
        self._voice_test_worker = None
        super().done(result)

    def _build_device_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("恢复输入法")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("设备无法输入文字时，把输入法一键恢复为系统默认")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        row = QHBoxLayout()
        row.setSpacing(10)

        self.restore_ime_btn = QPushButton("恢复输入法")
        self.restore_ime_btn.setObjectName("restoreImeBtn")
        self.restore_ime_btn.setIcon(qta.icon('fa6s.keyboard', color='white'))
        self.restore_ime_btn.setFixedSize(140, 32)
        self.restore_ime_btn.clicked.connect(self._on_restore_ime)
        row.addWidget(self.restore_ime_btn)
        row.addStretch()
        layout.addLayout(row)

        # 结果行：与「清理缓存」页一致，结论直接显示在页面里，不弹窗打断
        self.ime_result = QLabel("")
        self.ime_result.setObjectName("SettingsPageSubtitle")
        self.ime_result.setWordWrap(True)
        layout.addWidget(self.ime_result)

        layout.addStretch()
        return page

    def _build_step_interval_page(self):
        # 本页没有页标题：左侧导航已经写着「自动化步骤间隔」，再顶一行大字属于重复。
        content = QWidget()
        content.setObjectName("StepIntervalPage")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        subtitle = QLabel("每个操作执行完后，等多久再执行下一步。给界面留出跳转与动画时间；"
                          "调小跑得更快，车机这类响应慢的设备建议调大。")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        form = QFormLayout()
        form.setSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

        # 与「预期检证」页的数字框完全一致：同样的 QSpinBox 家族、不额外设高度，
        # 让它按平台默认的行高走，两页的数字框高宽才能对齐。
        self.step_interval_spin = QDoubleSpinBox()
        self.step_interval_spin.setRange(0.0, 5.0)
        self.step_interval_spin.setSingleStep(0.5)
        self.step_interval_spin.setDecimals(1)
        self.step_interval_spin.setSuffix(" 秒")
        self.step_interval_spin.setValue(Settings.get_step_interval())
        self.step_interval_spin.valueChanged.connect(self._on_step_interval_changed)
        form.addRow("步骤间隔:", self.step_interval_spin)
        layout.addLayout(form)

        hint = QLabel("下一步本身就是「等待 / 显式等待 / 语音播报」时，不再叠加这个间隔 —— "
                      "那一步自身就会等，叠上去等于同一段时间算两遍。")
        hint.setObjectName("SettingsPageSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        layout.addStretch()

        # 和「预期检证」页一样套滚动区：两页的视口宽度一致，
        # 数字框的左右边界才能严格对齐。
        scroll = QScrollArea()
        scroll.setObjectName("VoiceVerifyScroll")
        scroll.setWidget(content)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        return scroll

    def _on_step_interval_changed(self, value: float):
        """改完立刻生效，不用重启程序"""
        Settings.set_step_interval(value)
        main_win = self.parent()
        ds = getattr(main_win, 'device_service', None) if main_win else None
        if ds is not None:
            try:
                ds.set_step_interval(value)
            except Exception:
                pass

    def _on_restore_ime(self):
        main_win = self.parent()
        ds = getattr(main_win, 'device_service', None) if main_win else None
        if ds is None:
            self.ime_result.setText("暂时无法恢复，请稍后再试")
            return
        try:
            # 直接展示服务返回的结论：正常时是「当前输入法正常，无需恢复」，
            # 真恢复过则是「已恢复输入法：xxx」，比笼统的"成功"更有信息量
            self.ime_result.setText(ds.restore_ime())
        except Exception as e:
            if "设备未连接" in str(e):
                self.ime_result.setText("设备未连接，请先连接设备")
            else:
                logger.debug("恢复输入法失败", exc_info=True)
                self.ime_result.setText("恢复输入法失败，请稍后再试")

    # ------------------------------------------------------------------
    # 数据维护：清理缓存
    # ------------------------------------------------------------------
    # ------------------------------------------------------------------
    # 数据维护：数据包备份（导出 / 导入）
    # ------------------------------------------------------------------
    def _build_package_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("数据包备份")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("把用例、元素库、语音用例、接口配置与资源文件打成一个 zip，"
                          "用于换机器或留档备份。整包覆盖，不做合并。")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        row = QHBoxLayout()
        row.setSpacing(8)
        export_icon = qta.icon('fa6s.file-export', color='#FFFFFF')
        self.export_pkg_btn = QPushButton(" 导出数据包")
        self.export_pkg_btn.setObjectName("pkgPrimaryBtn")
        self.export_pkg_btn.setIcon(export_icon)
        self.export_pkg_btn.setMinimumHeight(32)
        self.export_pkg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.export_pkg_btn.clicked.connect(self._on_export_package)

        import_icon = qta.icon('fa6s.file-import', color='#185FA5')
        self.import_pkg_btn = QPushButton(" 导入数据包")
        self.import_pkg_btn.setObjectName("pkgSecondaryBtn")
        self.import_pkg_btn.setIcon(import_icon)
        self.import_pkg_btn.setMinimumHeight(32)
        self.import_pkg_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.import_pkg_btn.clicked.connect(self._on_import_package)

        # 禁用时要去掉图标：qtawesome 的图标颜色是画进位图的，QSS 改不了，
        # 于是白色图标压在灰底上会「浮」出来。清空图标 + 去掉前导空格，
        # 只留文字。元组 = (图标, 启用文案, 禁用文案)
        self._pkg_btn_meta = {
            self.export_pkg_btn: (export_icon, " 导出数据包", "导出数据包"),
            self.import_pkg_btn: (import_icon, " 导入数据包", "导入数据包"),
        }
        row.addWidget(self.export_pkg_btn)
        row.addWidget(self.import_pkg_btn)
        row.addStretch()
        layout.addLayout(row)

        # 按钮样式统一由 apply_theme 的 #pkgPrimaryBtn / #pkgSecondaryBtn 规则给（跟随明暗主题）

        self.pkg_status = QLabel("")
        self.pkg_status.setStyleSheet("font-size: 12px; color: #5F5E5A;")
        self.pkg_status.setWordWrap(True)
        layout.addWidget(self.pkg_status)

        hint = QLabel("不包含性能采样与日志；勾选历史改动时只带最近 10 次。"
                      "导入完成后需要重启虫师才会生效。")
        hint.setStyleSheet("font-size: 12px; color: #98A2B3;")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch()

        self._refresh_pkg_status()
        self._refresh_pkg_buttons()
        return page

    def _refresh_pkg_status(self):
        from utils.settings import Settings
        when, size = Settings.get_last_export()
        if when and size:
            self.pkg_status.setText(
                f"上次导出：{when} · {size / 1024:.0f} KB")
        else:
            self.pkg_status.setText("还没有导出过数据包。")
        self.pkg_status.setStyleSheet("font-size: 12px; color: #5F5E5A;")

    def _refresh_pkg_buttons(self):
        """按全局忙碌状态启用/禁用导出与导入。

        禁用比「点了再报错」更早拦住：执行中导出会打出不完整的包，导入会覆盖
        数据并重启，把正在跑的任务直接掐断。
        """
        from utils import busy

        reason = busy.busy_reason()
        blocked = bool(reason)
        # 直接访问 _pkg_btn_meta：它在 _build_package_page 里必建，
        # 静默跳过会导致「按钮看着能点、实际被拦」，不如让异常早点暴露
        for btn, (icon, text_on, text_off) in self._pkg_btn_meta.items():
            btn.setEnabled(not blocked)
            btn.setToolTip(f"{reason}，请先停止" if reason else "")
            # 置灰时只留文字：图标色是位图里画死的，跟灰底打架
            btn.setIcon(QIcon() if blocked else icon)
            btn.setText(text_off if blocked else text_on)

        # 状态行顺带说明原因 —— 只靠 tooltip 的话，用户看到灰按钮却不知道为什么
        if reason:
            if hasattr(self, "pkg_status"):
                self.pkg_status.setText(f"{reason}，暂不能导出或导入；停止后可操作。")
                self.pkg_status.setStyleSheet("font-size: 12px; color: #B26A00;")
        else:
            self._refresh_pkg_status()      # 恢复「上次导出…」并把颜色还原

    def _blocked_by_busy(self) -> bool:
        """点击时的二次检查：用户可能先开了设置页，再回去跑用例，又回来点。"""
        from utils import busy
        from utils.toast import show_toast

        reason = busy.busy_reason()
        if reason:
            show_toast(self, f"{reason}，请先停止再操作", duration=2000)
            return True
        return False

    def _on_export_package(self):
        if self._blocked_by_busy():
            return
        import os
        import time
        from PyQt6.QtWidgets import QFileDialog
        from services.data_package import export_package
        from utils.dialogs import QuestionDialog, WarningDialog
        from utils.settings import Settings
        from utils.toast import show_toast
        from views.dialogs.data_package_dialog import (
            ExportWorker, PackageProgressDialog)

        desktop = os.path.join(os.path.expanduser("~"), "Desktop")
        default = os.path.join(desktop, f"虫师数据包_{time.strftime('%Y%m%d_%H%M')}.zip")
        path, _ = QFileDialog.getSaveFileName(self, "导出数据包", default, "数据包 (*.zip)")
        if not path:
            return
        if not path.lower().endswith(".zip"):
            path += ".zip"

        include_hist = QuestionDialog.ask(
            self, title="导出数据包",
            message="是否包含最近 10 次历史改动？\n（体积增加约 450 KB）",
            yes_text="包含", no_text="不包含", default_yes=False)

        dlg = PackageProgressDialog("导出数据包", self)
        dlg.show()

        worker = ExportWorker(path, include_hist, self)
        self._pkg_worker = worker       # 保住引用，否则线程对象被回收

        def _on_progress(done, total, name):
            dlg.set_progress(f"正在打包…  {done}/{total} 个文件", done, total, name)

        def _on_ok(result):
            dlg.close()
            Settings.set_last_export(time.strftime("%Y-%m-%d %H:%M"),
                                     int(result.get("size", 0)))
            self._refresh_pkg_status()
            show_toast(self, f"已导出到 {os.path.basename(result['path'])}"
                             f"（{result['size'] / 1024:.0f} KB）", duration=3000)

        def _on_fail(msg):
            dlg.close()
            WarningDialog.show_warning(self, "导出失败", msg)

        worker.progress.connect(_on_progress)
        worker.finished_ok.connect(_on_ok)
        worker.failed.connect(_on_fail)
        worker.start()

    def _on_import_package(self):
        if self._blocked_by_busy():
            return
        import os
        import time
        from PyQt6.QtWidgets import QFileDialog
        from models.history_model import HistoryModel
        from services.data_package import (
            check_version_compatible, export_package, inspect_package)
        from utils.dialogs import WarningDialog
        from utils.settings import Settings
        from utils.toast import show_toast
        from views.dialogs.data_package_dialog import (
            ImportPreviewDialog, ImportWorker, PackageProgressDialog)

        path, _ = QFileDialog.getOpenFileName(self, "导入数据包", "", "数据包 (*.zip)")
        if not path:
            return

        try:
            info = inspect_package(path)
            check_version_compatible(info)
        except ValueError as e:
            WarningDialog.show_warning(self, "无法导入", str(e))
            return

        # 判断当前是否已有数据：决定「先备份」默认勾不勾
        has_existing = False
        try:
            from models.project_model import ProjectModel
            has_existing = bool(ProjectModel().get_all_cases())
        except Exception:
            has_existing = False

        preview = ImportPreviewDialog(info, has_existing, self)
        if preview.exec() != QDialog.DialogCode.Accepted:
            return
        backup_wanted = preview.backup_wanted()

        self._pkg_worker = None   # 占位，后面赋值给真正要启动的 worker

        dlg = PackageProgressDialog("导入数据包", self)
        dlg.show()

        state = {"backup_path": ""}

        # 备份与快照都在 worker 线程里执行（都是文件操作，不碰界面）
        def _backup():
            if not backup_wanted:
                return ""
            dest = os.path.join(os.path.expanduser("~"), "Desktop",
                                f"虫师数据包_导入前备份_{time.strftime('%Y%m%d_%H%M')}.zip")
            r = export_package(dest, False)
            state["backup_path"] = r.get("path", "")
            return state["backup_path"]

        def _snapshot(label):
            try:
                HistoryModel(self).take_snapshot("before_import", label=label)
            except Exception:
                pass

        def _on_progress(step, done, total, name):
            text = f"{step}…  {done}/{total}" if total > 1 else f"{step}…"
            dlg.set_progress(text, done, total, name)

        def _on_ok(result):
            dlg.close()
            counts = result.get("counts") or {}
            backup_path = result.get("backup_path") or ""
            lines = [f"已导入 {counts.get('cases', 0)} 条用例、"
                     f"{counts.get('elements', 0)} 个元素、"
                     f"{counts.get('voice_cases', 0)} 条语音用例。"]
            if backup_path:
                lines.append(f"当前数据已备份到：{os.path.basename(backup_path)}")
            lines.append("需要重启虫师才能加载新数据。")
            # 数据已落盘但内存里还是旧的模型：必须重启才生效。
            # 直接给「立即重启」比让用户自己去点开始菜单少一步，也避免他
            # 以为导入了没生效又导一遍。
            if QuestionDialog.ask(
                    self, title="导入完成",
                    message="\n".join(lines) + "\n\n现在重启吗？",
                    yes_text="立即重启", no_text="稍后", default_yes=True):
                _restart_app()

        def _on_fail(msg):
            dlg.close()
            WarningDialog.show_warning(self, "导入失败", msg)

        # 回调必须在构造时传入：worker.start() 之后 run() 立刻读取，事后赋值有竞态
        worker = ImportWorker(path,
                              snapshot_cb=_snapshot,
                              backup_cb=_backup if backup_wanted else None,
                              parent=self)
        self._pkg_worker = worker
        worker.progress.connect(_on_progress)
        worker.finished_ok.connect(_on_ok)
        worker.failed.connect(_on_fail)
        worker.start()

    # ------------------------------------------------------------------
    # 数据维护：MCP 能力（选择暴露给 AI 的工具组）
    # ------------------------------------------------------------------
    def _build_mcp_page(self):
        from mcp_server import tool_groups as tg

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(14)

        title = QLabel("MCP 能力")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel(
            "控制 AI 通过 MCP 能看到哪些工具。未勾选的能力对 AI 完全不可见 —— "
            "不是「没有权限」，而是它根本不知道这些工具存在。勾选后立即保存。")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        self.mcp_summary = QLabel("")
        self.mcp_summary.setObjectName("mcpSummary")
        self.mcp_summary.setWordWrap(True)
        layout.addWidget(self.mcp_summary)

        box = QFrame()
        box.setObjectName("mcpGroupBox")
        box_layout = QVBoxLayout(box)
        box_layout.setContentsMargins(16, 12, 16, 12)
        box_layout.setSpacing(6)

        counts = tg.group_tool_counts()
        self.mcp_checks = {}      # 叶子组 -> 复选框
        self.mcp_parents = {}     # 父组键 -> (父复选框, [叶子组...])
        self._mcp_loading = True

        for title_text, subgroups in tg.UI_TREE:
            if not subgroups:
                # 只有 2 个工具的组不再细分，直接当一个叶子项
                group = tg.API
                check = BorderedCheckBox(
                    f"{title_text}（{counts.get(group, 0)} 个工具）")
                check.setObjectName("mcpGroupCheck")
                check.toggled.connect(self._on_mcp_sub_toggled)
                box_layout.addWidget(check)
                self.mcp_checks[group] = check
                continue

            parent_total = sum(counts.get(g, 0) for g in subgroups)
            parent = BorderedCheckBox(
                f"{title_text}（{parent_total} 个工具）")
            parent.setObjectName("mcpGroupCheck")
            parent.setTristate(True)
            parent.clicked.connect(
                lambda _c=False, subs=subgroups: self._on_mcp_parent_toggled(subs))
            box_layout.addWidget(parent)
            self.mcp_parents[title_text] = (parent, subgroups)

            for group in subgroups:
                check = BorderedCheckBox(
                    f"{tg.GROUP_LABELS.get(group, group)}（{counts.get(group, 0)}）")
                check.setObjectName("mcpSubCheck")
                check.toggled.connect(self._on_mcp_sub_toggled)
                box_layout.addWidget(check)
                self.mcp_checks[group] = check

        # 15 个叶子组 + 5 个父项在矮窗口里会挤成一团：列表本身放进滚动区，
        # 标题、汇总、风险提示与结果行留在外面始终可见。
        self.mcp_scroll = QScrollArea()
        self.mcp_scroll.setObjectName("mcpScroll")
        self.mcp_scroll.setWidgetResizable(True)
        self.mcp_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.mcp_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.mcp_scroll.setWidget(box)
        self.mcp_scroll.setMinimumHeight(180)
        layout.addWidget(self.mcp_scroll, 1)

        self.mcp_warn = QLabel(
            "⚠ 设备运维包含卸载、清空数据、重启等高风险操作，"
            "且这些操作单发即可，通常人工点两下更快。")
        self.mcp_warn.setObjectName("mcpWarn")
        self.mcp_warn.setWordWrap(True)
        layout.addWidget(self.mcp_warn)

        self.mcp_result = QLabel("")
        self.mcp_result.setObjectName("mcpResult")
        self.mcp_result.setWordWrap(True)
        layout.addWidget(self.mcp_result)

        hint = QLabel("改动会在下次连接时生效：MCP 客户端只在建立连接时"
                      "读取一次工具清单，重启虫师并重连客户端后生效。")
        hint.setObjectName("mcpHint")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self._mcp_loading = False
        self._load_mcp_checks()
        return page

    def _load_mcp_checks(self):
        """按当前配置点亮勾选（不触发自动保存）。"""
        from mcp_server import tool_groups as tg

        selected = set(tg.read_selected_groups())
        self._mcp_loading = True
        try:
            for group, check in self.mcp_checks.items():
                check.blockSignals(True)
                check.setChecked(group in selected)
                check.blockSignals(False)
        finally:
            self._mcp_loading = False
        self._sync_mcp_parents()
        self._refresh_mcp_summary()
        self.mcp_result.setText("")

    def _checked_mcp_groups(self):
        return [g for g, c in self.mcp_checks.items() if c.isChecked()]

    def _sync_mcp_parents(self):
        """父项跟随子项：全勾 / 全不勾 / 部分。"""
        for _title, (parent, subs) in self.mcp_parents.items():
            checks = [self.mcp_checks[g] for g in subs]
            checked = sum(1 for c in checks if c.isChecked())
            parent.blockSignals(True)
            if checked == 0:
                parent.setCheckState(Qt.CheckState.Unchecked)
            elif checked == len(checks):
                parent.setCheckState(Qt.CheckState.Checked)
            else:
                parent.setCheckState(Qt.CheckState.PartiallyChecked)
            parent.blockSignals(False)

    def _on_mcp_parent_toggled(self, subgroups):
        """点父项：子项一起打开/关闭。"""
        checks = [self.mcp_checks[g] for g in subgroups]
        target = not all(c.isChecked() for c in checks)
        self._mcp_loading = True
        try:
            for check in checks:
                check.blockSignals(True)
                check.setChecked(target)
                check.blockSignals(False)
        finally:
            self._mcp_loading = False
        self._sync_mcp_parents()
        self._on_mcp_changed()

    def _on_mcp_sub_toggled(self, _checked=False):
        if self._mcp_loading:
            return
        self._sync_mcp_parents()
        self._on_mcp_changed()

    def _on_mcp_changed(self):
        """任何勾选变化都立即写盘，不再需要保存按钮。"""
        from mcp_server import tool_groups as tg

        groups = self._checked_mcp_groups()
        self._refresh_mcp_summary()
        if not groups:
            self.mcp_result.setText("一组都没勾选：已回退为推荐配置。")
            self.mcp_result.setStyleSheet("")
        elif tg.save_selected_groups(groups):
            self.mcp_result.setText("已保存，重启虫师并重连 MCP 客户端后生效。")
            self.mcp_result.setStyleSheet("")
        else:
            self.mcp_result.setText(
                "保存失败：无法写入 data/mcp_config.json，请检查目录权限。")
            self.mcp_result.setStyleSheet("font-size: 12px; color: #C62828;")

    def _refresh_mcp_summary(self):
        from mcp_server import tool_groups as tg

        groups = self._checked_mcp_groups()
        counts = tg.group_tool_counts()
        total = sum(counts.values())
        picked = sum(counts.get(g, 0) for g in groups)
        tokens = tg.estimate_tokens(groups)
        full_tokens = tg.estimate_tokens(tg.TOOL_GROUPS)
        saved = (100 - tokens * 100 // full_tokens) if full_tokens else 0
        if groups:
            self.mcp_summary.setText(
                f"当前将暴露 {picked} / {total} 个工具 · 约 {tokens} tokens"
                f"（全量约 {full_tokens}，省 {saved}%）")
        else:
            self.mcp_summary.setText(
                f"一组都没勾：下次连接会回退为推荐配置（{picked} / {total} 个工具）")
        need_warn = any(g.startswith("ops") for g in groups)
        self.mcp_warn.setVisible(need_warn)

    def _build_data_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)

        title = QLabel("清理缓存")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("清除历史遗留的冗余数据；性能历史会先归档完整 JSON，再清理超期会话")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        row = QHBoxLayout()
        row.setSpacing(10)

        self.cleanup_btn = QPushButton("清理缓存")
        self.cleanup_btn.setObjectName("cleanupDataBtn")
        self.cleanup_btn.setIcon(qta.icon('fa6s.broom', color='white'))
        self.cleanup_btn.setFixedSize(140, 32)
        self.cleanup_btn.clicked.connect(self._on_cleanup_data)
        row.addWidget(self.cleanup_btn)
        row.addStretch()
        layout.addLayout(row)

        # 状态行：进入页面显示「当前缓存 X」，清理后显示结果（不弹窗打断）
        self.cleanup_result = QLabel("")
        self.cleanup_result.setObjectName("SettingsPageSubtitle")
        self.cleanup_result.setWordWrap(True)
        layout.addWidget(self.cleanup_result)

        # ---------- 区块二：性能历史数据 ----------
        line = QFrame()
        # 用 QSS 上色，别用 QFrame 的 HLine/Sunken 默认描边：
        # 那套颜色不跟主题，深色主题下会亮得刺眼（2026-12-13 用户反馈）
        line.setObjectName("SettingsSectionLine")
        line.setFrameShape(QFrame.Shape.NoFrame)
        line.setFixedHeight(1)
        layout.addWidget(line)

        perf_title = QLabel("性能历史数据")
        perf_title.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(perf_title)

        perf_subtitle = QLabel(
            "只保留最近若干天的会话；更早的会先归档为完整 JSON，再从会话列表移除。"
        )
        perf_subtitle.setObjectName("SettingsPageSubtitle")
        perf_subtitle.setWordWrap(True)
        layout.addWidget(perf_subtitle)

        perf_form = QFormLayout()
        perf_form.setSpacing(12)
        self.perf_retention_combo = QComboBox()
        for label, days in (("7 天", 7), ("14 天", 14), ("30 天", 30), ("永久保留", 0)):
            self.perf_retention_combo.addItem(label, days)
        idx = self.perf_retention_combo.findData(Settings.get_perf_retention_days())
        if idx >= 0:
            self.perf_retention_combo.setCurrentIndex(idx)
        self.perf_retention_combo.currentIndexChanged.connect(
            self._on_perf_retention_changed)
        perf_form.addRow("保留天数:", self.perf_retention_combo)

        self.perf_auto_check = BorderedCheckBox("每轮采集结束后自动清理")
        self.perf_auto_check.setChecked(Settings.get_perf_auto_prune())
        self.perf_auto_check.stateChanged.connect(self._on_perf_auto_changed)
        perf_form.addRow("自动清理:", self.perf_auto_check)
        layout.addLayout(perf_form)

        self.perf_stats_label = QLabel("")
        self.perf_stats_label.setObjectName("SettingsPageSubtitle")
        self.perf_stats_label.setWordWrap(True)
        layout.addWidget(self.perf_stats_label)

        perf_row = QHBoxLayout()
        perf_row.setSpacing(10)
        self.perf_cleanup_btn = QPushButton("归档并清理")
        self.perf_cleanup_btn.setObjectName("cleanupDataBtn")
        self.perf_cleanup_btn.setIcon(qta.icon('fa6s.broom', color='white'))
        self.perf_cleanup_btn.setFixedSize(140, 32)
        self.perf_cleanup_btn.clicked.connect(self._on_cleanup_perf)
        perf_row.addWidget(self.perf_cleanup_btn)
        perf_row.addStretch()
        layout.addLayout(perf_row)

        self.perf_cleanup_result = QLabel("")
        self.perf_cleanup_result.setObjectName("SettingsPageSubtitle")
        self.perf_cleanup_result.setWordWrap(True)
        layout.addWidget(self.perf_cleanup_result)

        # 后台归档线程；关闭窗口时若还在跑，reject/closeEvent 会拦住
        self._perf_worker = None

        layout.addStretch()

        self._refresh_cache_size()
        self._refresh_perf_stats()
        return page

    def _refresh_cache_size(self):
        """进入页面时显示当前可清理的缓存大小（拿不到就留空，不打扰用户）。"""
        main_win = self.parent()
        handler = getattr(main_win, 'cache_size_handler', None) if main_win else None
        if not callable(handler):
            return
        try:
            size = handler()
        except Exception:
            size = None
        if size is None:
            self.cleanup_result.setText("")
        elif size <= 0:
            self.cleanup_result.setText("当前没有需要清理的缓存")
        else:
            self.cleanup_result.setText(f"当前缓存 {self._fmt_size(size)}")

    # ---------- 性能历史数据 ----------
    def _refresh_perf_stats(self):
        """刷新「当前 N 个会话 / X MB；N 天前 K 个」的状态行。"""
        main_win = self.parent()
        handler = getattr(main_win, 'perf_stats_handler', None) if main_win else None
        if not callable(handler):
            if hasattr(self, 'perf_stats_label'):
                self.perf_stats_label.setText("")
            return
        days = int(self.perf_retention_combo.currentData() or 0)
        try:
            stat = handler(days)
        except Exception:
            stat = None
        if not stat:
            self.perf_stats_label.setText("暂时无法读取性能历史数据")
            return
        total = int(stat.get('total') or 0)
        file_bytes = int(stat.get('file_bytes') or 0)
        if days <= 0:
            self.perf_stats_label.setText(
                f"当前 {total} 个会话 / {self._fmt_size(file_bytes)}（永久保留）")
            return
        cand = int(stat.get('candidates') or 0)
        cand_bytes = int(stat.get('candidate_bytes') or 0)
        archive_bytes = int(stat.get('archive_bytes') or 0)
        protected = int(stat.get('protected') or 0)
        # 清理后会改紧凑写，剩余部分大致是原来的 50%
        est_new = int(max(0, file_bytes - cand_bytes) * 0.5)
        text = (f"当前 {total} 个会话 / {self._fmt_size(file_bytes)}；"
                f"{days} 天前 {cand} 个（原约 {self._fmt_size(cand_bytes)}，"
                f"归档约 {self._fmt_size(archive_bytes)}，清理后约 {self._fmt_size(est_new)}）")
        if protected:
            text += f"；基线保护 {protected} 个"
        self.perf_stats_label.setText(text)

    def _on_perf_retention_changed(self, _index=None):
        days = int(self.perf_retention_combo.currentData() or 0)
        Settings.set_perf_retention_days(days)
        self._refresh_perf_stats()

    def _on_perf_auto_changed(self, state):
        Settings.set_perf_auto_prune(bool(state))

    def _on_cleanup_perf(self):
        main_win = self.parent()
        handler = getattr(main_win, 'perf_prune_handler', None) if main_win else None
        if not callable(handler):
            self.perf_cleanup_result.setText("暂时无法清理，请稍后再试")
            return
        days = int(self.perf_retention_combo.currentData() or 0)
        if days <= 0:
            self.perf_cleanup_result.setText("当前设置为永久保留，无需清理")
            return
        if self._perf_worker is not None and self._perf_worker.isRunning():
            return
        self.perf_cleanup_result.setText("")
        self._perf_worker = _PerfCleanupWorker(handler, days, self)
        self._perf_worker.done.connect(self._on_perf_cleanup_done)
        self._perf_worker.failed.connect(self._on_perf_cleanup_failed)
        self._perf_worker.finished.connect(
            lambda w=self._perf_worker: self._on_perf_worker_finished(w))
        self._perf_worker.start()

    def _on_perf_cleanup_done(self, stat):
        stat = stat or {}
        if stat.get('error'):
            self.perf_cleanup_result.setText(f"清理未完成：{stat['error']}")
        elif not stat.get('archived'):
            failed = int(stat.get('failed') or 0)
            if failed:
                self.perf_cleanup_result.setText(f"{failed} 个会话归档失败，已保留")
            else:
                self.perf_cleanup_result.setText("没有超过保留期的会话，无需清理")
        else:
            archived = int(stat.get('archived') or 0)
            failed = int(stat.get('failed') or 0)
            archive_bytes = int(stat.get('archive_bytes') or 0)
            freed = int(stat.get('freed_bytes') or 0)
            before = int(stat.get('file_bytes_before') or 0)
            after = int(stat.get('file_bytes') or 0)
            msg = (f"已归档并清理 {archived} 个会话"
                   f"（归档 {self._fmt_size(archive_bytes)}），"
                   f"perf_data.json {self._fmt_size(before)} → {self._fmt_size(after)}"
                   f"（释放 {self._fmt_size(freed)}）")
            if failed:
                msg += f"；{failed} 个归档失败，已保留"
            self.perf_cleanup_result.setText(msg)
        self._refresh_perf_stats()

    def _on_perf_cleanup_failed(self, message):
        self.perf_cleanup_result.setText(f"清理失败：{message}")

    def _on_perf_worker_finished(self, worker):
        if self._perf_worker is worker:
            self._perf_worker = None
        if worker is not None:
            worker.deleteLater()

    def reject(self):
        worker = getattr(self, "_perf_worker", None)
        if worker is not None and worker.isRunning():
            return
        super().reject()

    def closeEvent(self, event):
        worker = getattr(self, "_perf_worker", None)
        if worker is not None and worker.isRunning():
            event.ignore()
            return
        super().closeEvent(event)

    # ------------------------------------------------------------------
    # 全局变量页
    # ------------------------------------------------------------------
    def _build_vars_page(self):
        """全局变量表：步骤参数里用 ${变量} 引用（语法见 utils/vars.py）。

        交互约定：表格里改完就落盘（与设置里其它项"改完即生效"一致）。
        改名走模型层的 rename（值 / 说明保留），并会做合法性校验。
        """
        self.var_model = VarModel()
        self._var_loading = False          # 填表期间屏蔽 itemChanged，避免自我触发

        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("全局变量")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("在步骤参数、语音播报文案里写 ${变量名} 就会替换成这里的值 —— "
                          "换设备、换账号只改变量值，不用去改每一处参数。")
        subtitle.setObjectName("SettingsPageSubtitle")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        builtin = QLabel("内置变量（只读）：${serial} 设备序列号 · ${date} 年-月-日 · "
                         "${time} 时:分:秒 · ${timestamp} 20261017_113108")
        builtin.setObjectName("SettingsPageSubtitle")
        builtin.setWordWrap(True)
        layout.addWidget(builtin)

        hint = QLabel("未定义的变量会原样保留，执行时在「虫师日志」里提示；"
                      "想留兜底值可写 ${变量名:默认值}。改了名字之后，"
                      "步骤里引用旧名的地方需要自己改过来。")
        hint.setObjectName("SettingsPageSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        self.var_table = QTableWidget(0, 3)
        self.var_table.setObjectName("VarTable")
        self.var_table.setHorizontalHeaderLabels(["变量名", "值", "说明"])
        header = self.var_table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.var_table.setColumnWidth(0, 170)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.var_table.verticalHeader().setVisible(False)
        self.var_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.var_table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.var_table.itemChanged.connect(self._on_var_item_changed)
        layout.addWidget(self.var_table, 1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        add_btn = QPushButton("新增变量")
        add_btn.setObjectName("okBtn")
        add_btn.setMinimumWidth(110)
        add_btn.clicked.connect(self._on_add_var)
        btn_row.addWidget(add_btn)
        del_btn = QPushButton("删除选中")
        del_btn.setObjectName("dangerBtn")
        del_btn.setMinimumWidth(110)
        del_btn.clicked.connect(self._on_del_var)
        btn_row.addWidget(del_btn)
        btn_row.addStretch()
        layout.addLayout(btn_row)

        self._reload_var_table()
        return page

    def _reload_var_table(self):
        self._var_loading = True
        try:
            self.var_table.setRowCount(0)
            for v in self.var_model.get_all():
                self._append_var_row(v.name, v.value, v.note)
        finally:
            self._var_loading = False

    def _append_var_row(self, name: str, value: str, note: str):
        row = self.var_table.rowCount()
        self.var_table.insertRow(row)
        for col, text in enumerate((name, value, note)):
            item = QTableWidgetItem(text)
            if col == 0:
                # 记住"原来的名字"：改名时要用它去 match 模型（用当前 text 会找不到）
                item.setData(Qt.ItemDataRole.UserRole, name)
            self.var_table.setItem(row, col, item)

    def _on_add_var(self):
        existing = {v.name for v in self.var_model.get_all()}
        n = 1
        while f"var_{n}" in existing:
            n += 1
        name = f"var_{n}"
        self.var_model.upsert(name, "", "")
        self._reload_var_table()
        names = [v.name for v in self.var_model.get_all()]
        if name in names:
            row = names.index(name)
            self.var_table.setCurrentCell(row, 1)
            # 直接进编辑态，省一次双击
            self.var_table.editItem(self.var_table.item(row, 1))

    def _on_del_var(self):
        row = self.var_table.currentRow()
        if row < 0:
            return
        item = self.var_table.item(row, 0)
        name = item.data(Qt.ItemDataRole.UserRole) if item else ""
        if not name:
            return
        if not ConfirmDeleteDialog.ask(
                self, "删除变量", "确定删除该变量吗？",
                "步骤里引用该变量的地方会变成未定义（执行时日志会提示）。"):
            return
        self.var_model.remove(name)
        var_utils.invalidate_cache()
        self._reload_var_table()

    def _on_var_item_changed(self, item: QTableWidgetItem):
        """任一单元格改完就落盘；改名走 rename（值 / 说明保留）并做校验。"""
        if self._var_loading:
            return
        row = item.row()
        name_item = self.var_table.item(row, 0)
        if name_item is None:
            return
        value_item = self.var_table.item(row, 1)
        note_item = self.var_table.item(row, 2)
        old_name = str(name_item.data(Qt.ItemDataRole.UserRole) or "")
        new_name = name_item.text().strip()
        value = value_item.text() if value_item else ""
        note = note_item.text() if note_item else ""

        if item.column() == 0 and new_name != old_name:
            err = name_error(new_name)
            if err:
                WarningDialog.show_warning(self, "变量名不合法", err)
                self._revert_var_name(name_item, old_name)
                return
            if not self.var_model.rename(old_name, new_name):
                WarningDialog.show_warning(
                    self, "变量名重复", f"已经有一个叫「{new_name}」的变量了")
                self._revert_var_name(name_item, old_name)
                return
            name_item.setData(Qt.ItemDataRole.UserRole, new_name)
        else:
            self.var_model.upsert(old_name or new_name, value, note)
        var_utils.invalidate_cache()

    def _revert_var_name(self, name_item: QTableWidgetItem, old_name: str):
        """名字不合法 / 重名时退回原值，别在表格里留半截状态。"""
        self._var_loading = True
        name_item.setText(old_name)
        self._var_loading = False

    def _build_notify_page(self):
        """通知与提示音页：桌面通知（系统托盘）和声音提醒统一管理。"""
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("NotifyScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        outer_layout.addWidget(scroll, 1)

        page = QWidget()
        # 内层 widget 不命名的话会吃 QSS 默认白底，把对话框的深色底盖住
        # （与壁纸页 WallpaperGridContainer / 快捷键页 SettingsShortcutContainer 同一套做法）
        page.setObjectName("NotifyPage")
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("通知与提示音")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        def add_option(checkbox, desc):
            checkbox.setChecked(True)
            group = QVBoxLayout()
            group.setContentsMargins(0, 0, 0, 0)
            group.setSpacing(4)
            group.addWidget(checkbox)
            hint = QLabel(desc)
            hint.setObjectName("SettingsPageSubtitle")
            hint.setContentsMargins(20, 0, 0, 0)
            hint.setWordWrap(True)
            group.addWidget(hint)
            layout.addLayout(group)

        # ---------- 桌面通知 ----------
        desktop_title = QLabel("桌面通知")
        desktop_title.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(desktop_title)

        self.notify_tray_check = BorderedCheckBox("系统托盘通知")
        add_option(self.notify_tray_check, "设备断开、任务完成或执行失败时提醒")

        self.notify_tray_minimize_check = BorderedCheckBox("最小化到托盘")
        add_option(self.notify_tray_minimize_check, "关闭窗口后继续在后台运行")

        # ---------- 分隔线 ----------
        line = QFrame()
        line.setObjectName("SettingsSectionLine")
        line.setFrameShape(QFrame.Shape.NoFrame)
        line.setFixedHeight(1)
        layout.addWidget(line)

        # ---------- 声音提醒 ----------
        sound_title = QLabel("声音提醒")
        sound_title.setStyleSheet("font-size: 15px; font-weight: 600;")
        layout.addWidget(sound_title)

        self.notify_sound_check = BorderedCheckBox("提示音")
        add_option(self.notify_sound_check, "指令或性能检测自动完成时播放")

        layout.addStretch()
        return outer

    def _on_cleanup_data(self):
        main_win = self.parent()
        handler = getattr(main_win, 'data_cleanup_handler', None) if main_win else None
        if not callable(handler):
            self.cleanup_result.setText("暂时无法清理，请稍后再试")
            return
        try:
            stat = handler()
        except Exception:
            logger.debug("清理缓存失败", exc_info=True)
            self.cleanup_result.setText("清理失败，请稍后再试")
            return
        if not stat:
            self.cleanup_result.setText("数据尚未就绪，请稍后再试")
            return

        freed = stat.get('freed', 0)
        if not stat.get('steps') and not stat.get('keys') and not stat.get('suite_refs'):
            self.cleanup_result.setText("已经很干净了，没有需要清理的缓存")
            return

        self.cleanup_result.setText(
            f"清理完成，释放 {self._fmt_size(freed)}" if freed > 0 else "清理完成"
        )

    @staticmethod
    def _fmt_size(num_bytes) -> str:
        size = float(num_bytes or 0)
        for unit in ("B", "KB", "MB", "GB"):
            if size < 1024 or unit == "GB":
                return f"{size:.1f} {unit}" if unit != "B" else f"{int(size)} B"
            size /= 1024

    # ------------------------------------------------------------------
    # 导航切换
    # ------------------------------------------------------------------
    def _on_nav_changed(self, current, previous):
        if current is None:
            return
        idx = current.data(0, Qt.ItemDataRole.UserRole)
        if idx is not None and 0 <= idx < self.content_stack.count():
            self.content_stack.setCurrentIndex(idx)
        # 主题 / 预设壁纸同页：进入该页才后台加载壁纸缩略图，设置对话框打开本身不卡
        if idx == getattr(self, "_theme_page_idx", -1):
            self._ensure_wallpaper_thumbs()
        # 切到数据包页：按当前有没有任务在跑决定按钮可用性
        if idx == getattr(self, "_pkg_page_idx", -1):
            self._refresh_pkg_buttons()
        # 切到 MCP 能力页：重新按磁盘配置点亮，外部手改过也能看到
        if idx == getattr(self, "_mcp_page_idx", -1):
            self._load_mcp_checks()

    # ------------------------------------------------------------------
    # 数据加载 / 保存
    # ------------------------------------------------------------------
    def load_settings(self):
        self.dir_edit.setText(Settings.get_output_dir())
        wallpaper_path = Settings.get_wallpaper_path()
        self._wallpaper_path = wallpaper_path
        # 已保存的是预设壁纸时，点亮对应缩略图
        if hasattr(self, "_preset_buttons") and wallpaper_path:
            self._select_preset_by_path(wallpaper_path)

        theme_mode = Settings.get_raw_theme_mode()
        self._set_theme_choice(theme_mode)

        # AI 配置
        if hasattr(self, "ai_enable_check"):
            ai_cfg = Settings.get_ai_config()
            self.ai_enable_check.setChecked(ai_cfg["enabled"])
            self.ai_base_edit.setText(ai_cfg["base_url"])
            self.ai_key_edit.setText(ai_cfg["api_key"])
            self.ai_model_edit.setText(ai_cfg["model"])

        # 语音播报配置
        if hasattr(self, "voice_tone_combo"):
            self._load_voice_config()

        # 通知配置（系统托盘 + 提示音）
        if hasattr(self, "notify_tray_check"):
            cfg = Settings.get_notify_config()
            self.notify_tray_check.setChecked(cfg["tray_enabled"])
            self.notify_tray_minimize_check.setChecked(cfg["tray_minimize"])
        if hasattr(self, "notify_sound_check"):
            self.notify_sound_check.setChecked(
                Settings.get_notify_config().get("command_sound_enabled", True))

    def _save_settings(self):
        Settings.set_output_dir(self.dir_edit.text())
        Settings.set_wallpaper_path(getattr(self, "_wallpaper_path", ""))
        # 透明度固定 100%，顺手把旧配置里残留的 <100 值也改回 100
        Settings.set_wallpaper_opacity(100)

        Settings.set_theme_mode(self._get_theme_choice())

        # 保存快捷键（如果已构建）
        if hasattr(self, '_shortcut_edits'):
            self._save_shortcuts()

        # 保存 AI 配置
        if hasattr(self, "ai_enable_check"):
            Settings.set_ai_config(
                enabled=self.ai_enable_check.isChecked(),
                base_url=self.ai_base_edit.text().strip() or "https://api.openai.com/v1",
                api_key=self.ai_key_edit.text().strip(),
                model=self.ai_model_edit.text().strip() or "gpt-4o-mini",
            )

        # 保存语音播报配置
        self._save_voice_config()

        # 保存通知配置（系统托盘 + 提示音）
        if hasattr(self, "notify_tray_check"):
            notify_kwargs = dict(
                tray_enabled=self.notify_tray_check.isChecked(),
                tray_minimize=self.notify_tray_minimize_check.isChecked(),
            )
            if hasattr(self, "notify_sound_check"):
                notify_kwargs["command_sound_enabled"] = self.notify_sound_check.isChecked()
            Settings.set_notify_config(**notify_kwargs)

    # ------------------------------------------------------------------
    # 按钮行为
    # ------------------------------------------------------------------
    def _on_apply(self):
        try:
            self._save_settings()
        except Exception as e:
            # PyQt6 里槽函数抛未捕获异常会直接终止进程；保存失败只提示，不让窗口挂掉
            print(f"[SettingsDialog] 保存设置失败: {e}")
            self._toast("保存设置失败，详见日志")
            return
        # 设置页自己也要跟着换主题：只通知父窗口的话，弹窗会停留在旧主题
        try:
            self.apply_theme()
        except Exception as e:
            print(f"[SettingsDialog] 自身主题刷新失败: {e}")
        # 通知父窗口刷新壁纸和主题（顺序：先壁纸后主题）
        p = self.parent()
        if p is not None:
            if hasattr(p, 'load_wallpaper'):
                try:
                    p.load_wallpaper()
                except Exception as e:
                    print(f"[SettingsDialog] load_wallpaper 失败: {e}")
            if hasattr(p, 'apply_shortcuts'):
                try:
                    p.apply_shortcuts()
                except Exception as e:
                    print(f"[SettingsDialog] apply_shortcuts 失败: {e}")
            if hasattr(p, 'apply_theme'):
                try:
                    p.apply_theme()
                except Exception as e:
                    print(f"[SettingsDialog] apply_theme 失败: {e}")

    def _on_ok(self):
        try:
            self._save_settings()
        except Exception as e:
            print(f"[SettingsDialog] 保存设置失败: {e}")
            self._toast("保存设置失败，详见日志")
            return
        self.accept()

    # ------------------------------------------------------------------
    # 文件选择
    # ------------------------------------------------------------------
    def browse_output_dir(self):
        dir_path = QFileDialog.getExistingDirectory(
            self, "选择输出目录", self.dir_edit.text()
        )
        if dir_path:
            self.dir_edit.setText(dir_path)

    def _select_preset_by_path(self, path):
        """按路径点亮对应缩略图；找不到就不点亮（如自定义路径）"""
        for p, b in self._preset_buttons.items():
            b.setChecked(os.path.normpath(p) == os.path.normpath(path))

    # ------------------------------------------------------------------
    # 主题适配
    # ------------------------------------------------------------------
    def apply_theme(self):
        theme_mode = Settings.get_theme_mode()
        is_dark = (theme_mode == THEME_MODE_DARK)
        db = danger_btn(is_dark)

        # 主题卡片 / 壁纸卡片的外框、名称按对话框当前主题重绘
        for card in getattr(self, "theme_cards", {}).values():
            card.set_ui_dark(is_dark)
        for card in getattr(self, "_preset_buttons", {}).values():
            card.set_ui_dark(is_dark)
        self._refresh_voice_test_icon()

        # 原生标题栏也要跟着换：main.py 里给 QDialog.showEvent 打的补丁只在
        # 对话框「显示时」生效，而这里是对话框开着的时候切主题（点「应用」）
        try:
            from utils.win_dark_title import set_dark_title_bar
            # 补设按「当时」的主题取色：设置页里可能连着切好几次主题，
            # 旧定时器不该把最后状态写反
            set_dark_title_bar(self, is_dark,
                               dark_getter=lambda: Settings.get_theme_mode() == THEME_MODE_DARK)
        except Exception as e:
            print(f"[SettingsDialog] 标题栏主题适配失败: {e}")

        # 下拉面板的统一样式：本对话框是自己建样式、不走 Theme.apply_theme_to_widget，
        # 而它又是打开设置时才创建的（错过了启动时那次批量刷新），所以这里显式刷一次
        try:
            from utils import widget_helpers
            widget_helpers.set_combo_popup_theme(is_dark)
        except Exception as e:
            print(f"[SettingsDialog] 下拉面板样式刷新失败: {e}")



        if is_dark:
            content_bg = "#2b2d30"
            nav_bg = "#1e1f22"
            nav_border = "#393b40"
            nav_text = "#dddddd"
            # 必须是不透明色：半透明色会被 QTreeView 的「缩进列 / 内容列」两个单元格
            # 以不同次数叠加，导致同一行出现明显色差
            nav_hover_bg = "#2b2c2f"
            nav_sel_bg = "#1E3557"
            nav_sel_text = "#8BB8FF"
            title_color = "#ffffff"
            sub_color = "#999999"
            input_bg = "#3c3c3c"
            input_border = "#555555"
            input_text = "#eeeeee"
            # 方案 A「钴蓝中性」按钮令牌（2026-12-20 用户选定）
            accent = "#6EA8FF"
            accent_fg = "#0E1A2B"
            btn_primary_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4C8DFF, stop:1 #3B78F5)"
            btn_primary_fg = "#ffffff"
            btn_primary_hover = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #5C99FF, stop:1 #4A86FA)"
            btn_primary_pressed = "#2F6BE0"
            btn_primary_border = "#2F6BE0"
            btn_primary_border_hover = "#4C8DFF"
            btn_secondary_bg = "#2A3038"
            btn_secondary_fg = "#DDE3EC"
            btn_secondary_hover = "#343C46"
            btn_secondary_pressed = "#232930"
            btn_secondary_border = "#3C4552"
            danger_fg = "#F08A8A"
            danger_hover_bg = "#3A2426"
            danger_pressed_bg = "#4A2A2D"
            disabled_bg = "#22262C"
            disabled_fg = "#5C6572"
            disabled_border = "#30363F"
            # 分隔线：比背景(#2b2d30)略亮一档才能看见，但又不能像系统默认描边那样发白
            bottom_border = "#45494F"
            # MCP 能力页：风险提示用略亮的橙，深色下才看得清
            mcp_warn_fg = "#f0a03c"
            scroll_track = "rgba(58, 58, 58, 0.5)"
            scroll_handle = "#666666"
            scroll_handle_hover = "#888888"
        else:
            content_bg = "#ffffff"
            nav_bg = "#f7f8fa"
            nav_border = "#e0e0e0"
            nav_text = "#333333"
            # 同上，必须不透明（等价于 4% 黑叠在 nav_bg #f7f8fa 上）
            nav_hover_bg = "#edeef0"
            nav_sel_bg = "#EAF1FF"
            nav_sel_text = "#2563EB"
            title_color = "#1a1a1a"
            sub_color = "#999999"
            input_bg = "#ffffff"
            input_border = "#d0d0d0"
            input_text = "#333333"
            # 方案 A「钴蓝中性」按钮令牌（2026-12-20 用户选定）
            accent = "#2563EB"
            accent_fg = "#ffffff"
            btn_primary_bg = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #4989F8, stop:1 #2563EB)"
            btn_primary_fg = "#ffffff"
            btn_primary_hover = "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #5B96FA, stop:1 #2F6EEF)"
            btn_primary_pressed = "#1D4FD7"
            btn_primary_border = "#1D4FD7"
            btn_primary_border_hover = "#2563EB"
            btn_secondary_bg = "#FFFFFF"
            btn_secondary_fg = "#2B313B"
            btn_secondary_hover = "#F4F7FB"
            btn_secondary_pressed = "#E9EFF8"
            btn_secondary_border = "#D8DEE8"
            danger_fg = "#D14343"
            danger_hover_bg = "#FDECEC"
            danger_pressed_bg = "#F8DCDC"
            disabled_bg = "#EEF1F5"
            disabled_fg = "#9AA4B2"
            disabled_border = "#E3E7EE"
            bottom_border = "#e0e0e0"
            scroll_track = "#e0e0e0"
            scroll_handle = "#c0c0c0"
            scroll_handle_hover = "#a0a0a0"
            mcp_warn_fg = "#B45309"

        self.setStyleSheet(f"""
            #SettingsDialog {{
                background-color: {content_bg};
            }}

            /* ---------- 左侧导航 ---------- */
            #SettingsNav {{
                background-color: {nav_bg};
                border: none;
                border-right: 1px solid {nav_border};
                outline: none;
                /* 左边留 4px：箭头靠近对话框左边缘会显得挤，整列右移一点。
                   文字位置由下面 ::item 的 padding 拉回来，所以文字仍从 22px 起 */
                padding: 8px 0 8px 4px;
                font-size: 13px;
                /* 关键：让选中背景铺满整行（含 branch 缩进列） */
                show-decoration-selected: 1;
                /* 禁用 Qt 用 palette.Highlight 绘制，改用 QSS 控制 */
                selection-background-color: transparent;
                selection-color: transparent;
            }}
            #SettingsNav::item {{
                height: 28px;
                /* 6 而不是 10：箭头右缘到文字的间距从 14px 收到 7px。
                   文字起点 = 树左内边距(4) + indentation(16) + 这里(6) ≈ 22px，
                   与调整前(24px)基本一致，层级缩进也不会变 */
                padding: 0 6px;
                /* 注意：QTreeView 会把每行拆成 "缩进列 + 内容列" 两个单元格分别绘制背景，
                   若这里带水平 margin 或圆角，两段填充之间会露出底色形成缺口。
                   因此横向不留边距、不加圆角，让整行（含缩进列）连成一条完整高亮。 */
                border-radius: 0px;
                margin: 1px 0px;
                color: {nav_text};
            }}
            #SettingsNav::item:hover {{
                background: {nav_hover_bg};
            }}
            #SettingsNav::item:selected {{
                background-color: {nav_sel_bg};
                color: {nav_sel_text};
            }}
            /* 这里刻意不写任何 #SettingsNav::branch 规则：只要给 ::branch 指定属性
               （哪怕只是 background: transparent），Qt 就接管分支列的绘制，
               不再画展开/折叠箭头 —— 左导航的箭头就是这么丢的。
               选中行整行铺色由上面的 ::item:selected + selection-background-color:
               transparent 负责，缩进列会自动跟着 item 一起铺满，不需要 ::branch。 */

            /* ---------- 右侧内容 ---------- */
            #SettingsContent {{
                background-color: {content_bg};
            }}
            #SettingsPageTitle {{
                color: {title_color};
                font-size: 18px;
                font-weight: bold;
                background: transparent;
            }}
            #SettingsPageSubtitle {{
                color: {sub_color};
                font-size: 12px;
                background: transparent;
            }}

            /* ---------- 快捷键页滚动区（跟随主题，避免夜间模式白底） ---------- */
            #SettingsShortcutScroll {{
                background-color: {content_bg};
                border: none;
            }}
            #SettingsShortcutScroll > QWidget#qt_scrollarea_viewport {{
                background-color: {content_bg};
            }}
            #SettingsShortcutContainer {{
                background-color: {content_bg};
            }}
            #SettingsDialog QLabel#ShortcutGroupLabel {{
                color: {sub_color};
                font-size: 12px;
                font-weight: 600;
                background: transparent;
                padding: 6px 0 2px 0;
            }}

            /* ---------- 快捷键页滚动条（细条，对齐项目树 ProjectTreeView 样式） ---------- */
            #SettingsShortcutScroll QScrollBar:vertical {{
                width: 6px;
                background: {scroll_track};
                border-radius: 3px;
                margin: 0px;
            }}
            #SettingsShortcutScroll QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 20px;
            }}
            #SettingsShortcutScroll QScrollBar::handle:vertical:hover {{
                background: {scroll_handle_hover};
            }}
            #SettingsShortcutScroll QScrollBar::add-line:vertical,
            #SettingsShortcutScroll QScrollBar::sub-line:vertical {{
                height: 0px;
                width: 0px;
                background: transparent;
                border: none;
            }}
            #SettingsShortcutScroll QScrollBar::add-page:vertical,
            #SettingsShortcutScroll QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            #SettingsShortcutScroll QScrollBar::up-arrow:vertical,
            #SettingsShortcutScroll QScrollBar::down-arrow:vertical {{
                background: transparent;
                border: none;
                width: 0px;
                height: 0px;
            }}



            /* ---------- 表单控件 ---------- */
            #SettingsDialog QLabel {{
                color: {input_text};
                background: transparent;
                font-size: 13px;
            }}
            #SettingsDialog QLineEdit {{
                background-color: {input_bg};
                color: {input_text};
                border: 1px solid {input_border};
                border-radius: 4px;
                padding: 5px 10px;
                font-size: 13px;
                min-height: 20px;
            }}
            /* 数字输入框：不写这段时会退回原生 palette 的深色底，
               和旁边的下拉框/文本框明显不是一个颜色，文字也发灰。
               QDoubleSpinBox 必须一起写：漏掉时小数框会按原生样式绘制，
               高度、边框、底色都跟整数框对不上。 */
            #SettingsDialog QSpinBox,
            #SettingsDialog QDoubleSpinBox {{
                background-color: {input_bg};
                color: {input_text};
                border: 1px solid {input_border};
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 13px;
                min-height: 22px;
            }}
            /* 小数框的 sizeHint 天生比整数框高 4px（同样是 min-height:22 + padding 4，
               它算出来是 36 而不是 32），单独压一下内容区，两页数字框高度才真的对得上。 */
            #SettingsDialog QDoubleSpinBox {{
                max-height: 22px;
            }}
            #SettingsDialog QComboBox {{
                background-color: {input_bg};
                color: {input_text};
                border: 1px solid {input_border};
                border-radius: 4px;
                padding: 4px 8px;
                font-size: 13px;
                min-height: 22px;
            }}
            #SettingsDialog QComboBox QAbstractItemView {{
                background-color: {input_bg};
                color: {input_text};
                border: 1px solid {input_border};
                border-radius: 6px;
                selection-background-color: {accent};
                selection-color: {accent_fg};
                outline: none;
                padding: 4px;
            }}
            #SettingsDialog QComboBox QAbstractItemView::item {{
                background-color: {input_bg};
                color: {input_text};
                min-height: 24px;
                padding: 4px 10px;
                margin: 1px 2px;
                border-radius: 4px;
            }}
            #SettingsDialog QComboBox QAbstractItemView::item:hover {{
                background-color: {nav_sel_bg};
                color: {nav_sel_text};
            }}
            #SettingsDialog QComboBox QAbstractItemView::item:selected {{
                background-color: {accent};
                color: {accent_fg};
            }}

            /* ---------- 滑条 ---------- */
            #SettingsDialog QSlider::groove:horizontal {{
                background: {input_border};
                height: 6px;
                border-radius: 3px;
            }}
            #SettingsDialog QSlider::handle:horizontal {{
                background: {accent};
                width: 14px;
                margin: -5px 0;
                border-radius: 7px;
            }}
            #SettingsDialog QSlider::sub-page:horizontal {{
                background: {accent};
                border-radius: 3px;
            }}

            /* ---------- 次要按钮（方案 A：白底/深灰底 + 细描边） ---------- */
            #SettingsDialog QPushButton {{
                background-color: {btn_secondary_bg};
                color: {btn_secondary_fg};
                border: 1px solid {btn_secondary_border};
                border-radius: 6px;
                padding: 5px 12px;
                font-size: 13px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton:hover {{
                background-color: {btn_secondary_hover};
            }}
            #SettingsDialog QPushButton:pressed {{
                background-color: {btn_secondary_pressed};
            }}
            #SettingsDialog QPushButton:disabled {{
                background-color: {disabled_bg};
                color: {disabled_fg};
                border-color: {disabled_border};
            }}

            /* ---------- 「试听」纯图标按钮（无边框，悬停淡主色底） ---------- */
            #SettingsDialog QPushButton#voiceTestBtn {{
                background: transparent;
                border: none;
                border-radius: 6px;
                padding: 0px;
            }}
            #SettingsDialog QPushButton#voiceTestBtn:hover {{
                background-color: {nav_sel_bg};
            }}
            #SettingsDialog QPushButton#voiceTestBtn:pressed {{
                background-color: {btn_secondary_pressed};
            }}
            #SettingsDialog QPushButton#voiceTestBtn:disabled {{
                background: transparent;
            }}

            /* ---------- 恢复输入法页的动作按钮 ---------- */
            #SettingsDialog QPushButton#restoreImeBtn {{
                background: {btn_primary_bg};
                color: {btn_primary_fg};
                border: 1px solid {btn_primary_border};
                border-radius: 6px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#restoreImeBtn:hover {{
                background: {btn_primary_hover};
                border-color: {btn_primary_border_hover};
            }}
            #SettingsDialog QPushButton#restoreImeBtn:pressed {{
                background: {btn_primary_pressed};
                border-color: {btn_primary_pressed};
            }}

            /* ---------- 数据维护：清理缓存 ----------
               取值与上面「恢复输入法」#restoreImeBtn 完全一致，
               改一处记得同步另一处，保证两个页面的动作按钮观感相同 */
            #SettingsDialog QPushButton#cleanupDataBtn {{
                background: {btn_primary_bg};
                color: {btn_primary_fg};
                border: 1px solid {btn_primary_border};
                border-radius: 6px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#cleanupDataBtn:hover {{
                background: {btn_primary_hover};
                border-color: {btn_primary_border_hover};
            }}
            #SettingsDialog QPushButton#cleanupDataBtn:pressed {{
                background: {btn_primary_pressed};
                border-color: {btn_primary_pressed};
            }}

            /* ---------- 数据维护：MCP 能力 ---------- */
            #SettingsDialog QLabel#mcpSummary {{
                color: {title_color};
                font-size: 13px;
                font-weight: 600;
            }}
            #SettingsDialog QLabel#mcpHint {{
                color: {sub_color};
                font-size: 12px;
            }}
            #SettingsDialog QLabel#mcpWarn {{
                color: {mcp_warn_fg};
                font-size: 12px;
            }}
            #SettingsDialog QLabel#mcpResult {{
                color: {sub_color};
                font-size: 12px;
            }}
            /* 子项缩进：父项加粗，子项往里收一格 */
            #SettingsDialog QCheckBox#mcpSubCheck {{
                margin-left: 20px;
                font-size: 13px;
                padding: 3px 0px;
            }}
            #SettingsDialog QCheckBox#mcpGroupCheck {{
                font-size: 13px;
                font-weight: 600;
                padding: 4px 0px;
            }}
            /* 分组列表滚动区：透明底，细滚动条，避免套一层白框 */
            #SettingsDialog QScrollArea#mcpScroll {{
                background: transparent;
                border: none;
            }}
            #SettingsDialog QScrollArea#mcpScroll > QWidget > QWidget {{
                background: transparent;
            }}
            #SettingsDialog QScrollArea#mcpScroll QScrollBar:vertical {{
                background: transparent;
                width: 6px;
                margin: 0px;
            }}
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 24px;
            }}
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::handle:vertical:hover {{
                background: {scroll_handle_hover};
            }}
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::add-line:vertical,
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::sub-line:vertical,
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::add-page:vertical,
            #SettingsDialog QScrollArea#mcpScroll QScrollBar::sub-page:vertical {{
                background: none;
                height: 0px;
            }}
            #SettingsDialog QFrame#mcpGroupBox {{
                border: 1px solid {nav_border};
                border-radius: 6px;
            }}

            /* ---------- 危险操作按钮（红色渐变实心，与钴蓝主按钮同一套立体感） ---------- */
            #SettingsDialog QPushButton#dangerBtn {{
                background: {db['bg']};
                color: #ffffff;
                border: 1px solid {db['border']};
                border-radius: 6px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#dangerBtn:hover {{
                background: {db['hover']};
            }}
            #SettingsDialog QPushButton#dangerBtn:pressed {{
                background: {db['pressed']};
            }}
            #SettingsDialog QPushButton#dangerBtn:disabled {{
                background-color: {db['disabled_bg']};
                color: {db['disabled_fg']};
                border-color: {db['disabled_border']};
            }}

            /* ---------- 壁纸预设区：背景与页面一致 ---------- */
            #SettingsDialog QScrollArea#WallpaperScroll,
            #SettingsDialog QScrollArea#WallpaperScroll > QWidget#qt_scrollarea_viewport,
            #SettingsDialog QWidget#WallpaperGridContainer {{
                background-color: {content_bg};
                border: none;
            }}

            /* ---------- 壁纸预设滚动条（对齐项目树 ProjectTreeView / 快捷键页样式） ---------- */
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar:vertical {{
                width: 6px;
                background: {scroll_track};
                border-radius: 3px;
                margin: 0px;
            }}
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 20px;
            }}
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::handle:vertical:hover {{
                background: {scroll_handle_hover};
            }}
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::add-line:vertical,
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::sub-line:vertical {{
                height: 0px;
                width: 0px;
                background: transparent;
                border: none;
            }}
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::add-page:vertical,
            #SettingsDialog QScrollArea#WallpaperScroll QScrollBar::sub-page:vertical {{
                background: transparent;
            }}

            /* ---------- 设置框内全局细滚动条（覆盖所有未单独定制的滚动条） ---------- */
            #SettingsDialog QScrollBar:vertical {{
                width: 6px;
                background: {scroll_track};
                border-radius: 3px;
                margin: 0px;
            }}
            #SettingsDialog QScrollBar::handle:vertical {{
                background: {scroll_handle};
                border-radius: 3px;
                min-height: 20px;
            }}
            #SettingsDialog QScrollBar::handle:vertical:hover {{
                background: {scroll_handle_hover};
            }}
            #SettingsDialog QScrollBar::add-line:vertical,
            #SettingsDialog QScrollBar::sub-line:vertical,
            #SettingsDialog QScrollBar::up-arrow:vertical,
            #SettingsDialog QScrollBar::down-arrow:vertical {{
                width: 0px;
                height: 0px;
                background: transparent;
                border: none;
            }}
            #SettingsDialog QScrollBar::add-page:vertical,
            #SettingsDialog QScrollBar::sub-page:vertical {{
                background: transparent;
            }}
            #SettingsDialog QScrollBar:horizontal {{
                height: 6px;
                background: {scroll_track};
                border-radius: 3px;
                margin: 0px;
            }}
            #SettingsDialog QScrollBar::handle:horizontal {{
                background: {scroll_handle};
                border-radius: 3px;
                min-width: 20px;
            }}
            #SettingsDialog QScrollBar::handle:horizontal:hover {{
                background: {scroll_handle_hover};
            }}

            /* ---------- 通知页滚动区（跟随主题背景） ---------- */
            #NotifyScroll,
            #NotifyScroll > QWidget#qt_scrollarea_viewport,
            #NotifyPage {{
                background-color: {content_bg};
                border: none;
            }}

            /* ---------- 预期检证 / 语音设置页滚动区（跟随主题背景） ---------- */
            #VoiceScroll,
            #VoiceScroll > QWidget#qt_scrollarea_viewport,
            #VoicePage,
            #VoiceVerifyScroll,
            #VoiceVerifyScroll > QWidget#qt_scrollarea_viewport,
            #VoiceVerifyPage,
            #StepIntervalPage {{
                background-color: {content_bg};
                border: none;
            }}

            /* ---------- 主按钮（仅「确定」）：方案 A 钴蓝微渐变 ----------
               「应用」降为普通次按钮（落在通用 QPushButton 规则），一屏只留一个主操作 */
            #SettingsDialog QPushButton#okBtn {{
                background: {btn_primary_bg};
                color: {btn_primary_fg};
                border: 1px solid {btn_primary_border};
                border-radius: 6px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#okBtn:hover {{
                background: {btn_primary_hover};
                border-color: {btn_primary_border_hover};
            }}
            #SettingsDialog QPushButton#okBtn:pressed {{
                background: {btn_primary_pressed};
                border-color: {btn_primary_pressed};
            }}
            #SettingsDialog QPushButton#okBtn:disabled {{
                background: {disabled_bg};
                color: {disabled_fg};
                border-color: {disabled_border};
            }}

            /* ---------- 数据维护：数据包主/次按钮（从页面内联 QSS 收进主题） ---------- */
            #SettingsDialog QPushButton#pkgPrimaryBtn {{
                background: {btn_primary_bg};
                color: {btn_primary_fg};
                border: 1px solid {btn_primary_border};
                border-radius: 6px;
                padding: 5px 14px;
                font-size: 13px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#pkgPrimaryBtn:hover {{
                background: {btn_primary_hover};
                border-color: {btn_primary_border_hover};
            }}
            #SettingsDialog QPushButton#pkgPrimaryBtn:pressed {{
                background: {btn_primary_pressed};
                border-color: {btn_primary_pressed};
            }}
            #SettingsDialog QPushButton#pkgSecondaryBtn {{
                background-color: {btn_secondary_bg};
                color: {btn_secondary_fg};
                border: 1px solid {btn_secondary_border};
                border-radius: 6px;
                padding: 5px 14px;
                font-size: 13px;
                font-weight: 500;
            }}
            #SettingsDialog QPushButton#pkgSecondaryBtn:hover {{
                background-color: {btn_secondary_hover};
            }}
            #SettingsDialog QPushButton#pkgPrimaryBtn:disabled,
            #SettingsDialog QPushButton#pkgSecondaryBtn:disabled {{
                background-color: {disabled_bg};
                color: {disabled_fg};
                border-color: {disabled_border};
            }}

            /* ---------- 底部分隔线 ---------- */
            #SettingsBottomLine {{
                background-color: {bottom_border};
                border: none;
            }}

            /* ---------- 区块之间的细分隔线 ---------- */
            #SettingsSectionLine {{
                background-color: {bottom_border};
                border: none;
            }}

            /* ---------- 变量表（设置 → 变量） ---------- */
            #SettingsDialog QTableWidget#VarTable {{
                background-color: {input_bg};
                alternate-background-color: {content_bg};
                color: {input_text};
                border: 1px solid {input_border};
                border-radius: 6px;
                gridline-color: {input_border};
                font-size: 13px;
            }}
            #SettingsDialog QTableWidget#VarTable::item {{
                padding: 4px 8px;
            }}
            #SettingsDialog QTableWidget#VarTable::item:selected {{
                background-color: {nav_sel_bg};
                color: {nav_sel_text};
            }}
            #SettingsDialog QTableWidget#VarTable QHeaderView::section {{
                background-color: {nav_bg};
                color: {sub_color};
                border: none;
                border-bottom: 1px solid {input_border};
                padding: 6px 8px;
                font-size: 12px;
            }}
        """)
        # 从 palette 层把 Highlight 设为透明，彻底干掉左侧 branch 区域的蓝色方块
        try:
            from PyQt6.QtGui import QPalette, QColor
            pal = self.nav_tree.palette()
            pal.setColor(QPalette.ColorRole.Highlight, QColor(0, 0, 0, 0))
            pal.setColor(QPalette.ColorRole.HighlightedText, QColor(0, 0, 0, 0))
            self.nav_tree.setPalette(pal)
            vp = self.nav_tree.viewport()
            if vp is not None:
                vp.setPalette(pal)
        except Exception as e:
            print(f"[SettingsDialog] 导航 palette 设置失败: {e}")

    def _build_shortcuts_page(self):
        """快捷键设置页面"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(12)

        title = QLabel("快捷键")
        title.setObjectName("SettingsPageTitle")
        layout.addWidget(title)

        subtitle = QLabel("自定义全局与各功能页的快捷键；留空表示禁用该快捷键")
        subtitle.setObjectName("SettingsPageSubtitle")
        layout.addWidget(subtitle)

        # 提示框
        hint = QLabel(
            "💡 页内快捷键只在对应页面生效（如 Ctrl+F 在自动化编辑页聚焦步骤搜索，"
            "在 ADB 工具箱页聚焦指令搜索）"
        )
        hint.setObjectName("SettingsPageSubtitle")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        # 滚动区
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setObjectName("SettingsShortcutScroll")

        container = QWidget()
        container.setObjectName("SettingsShortcutContainer")
        form = QFormLayout(container)
        form.setSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self._shortcut_edits = {}
        # 分类展示
        groups = [
            ("—— 全局 ——", ["help_center", "knowledge_base", "open_settings",
                          "refresh_devices", "toggle_log_panel", "restore_ime"]),
            ("—— 自动化编辑 ——", ["toggle_record",
                                 "focus_step_search", "import_cases", "export_cases"]),
            ("—— 自动化执行 ——", ["execute_cases", "toggle_select_all",
                                 "save_suite", "delete_suite", "generate_report"]),
            ("—— ADB 工具箱 ——", ["adb_search", "adb_add_command", "adb_edit_command",
                                 "adb_delete_command", "adb_import_commands",
                                 "adb_export_commands", "adb_execute_selected"]),
            ("—— ADB 快捷功能 ——", ["adb_wireless", "adb_scrcpy", "adb_install",
                                   "adb_push", "adb_device_info",
                                   "adb_hprof", "adb_monkey", "adb_crash",
                                   "adb_anr", "adb_md5", "adb_weak_network"]),
            ("—— 性能检测 ——", ["perf_toggle_monitor",
                               "perf_export_csv", "perf_save_baseline"]),
            ("—— 应用元素库 ——", ["elem_add", "elem_edit", "elem_delete", "elem_verify"]),
        ]
        labels = _SHORTCUT_LABELS

        for group_title, keys in groups:
            sep = QLabel(group_title)
            sep.setObjectName("ShortcutGroupLabel")
            form.addRow(sep)
            for key in keys:
                edit = QKeySequenceEdit()
                edit.setMaximumWidth(240)
                self._shortcut_edits[key] = edit
                if key not in labels:
                    # groups 与 _SHORTCUT_LABELS 是两份清单，加新快捷键时容易只改一处；
                    # 漏了界面上就会直接显示英文 key（如 adb_device_info），留个提示便于发现
                    print(f"[settings] 快捷键 {key} 缺少中文名，请补进 _SHORTCUT_LABELS")
                form.addRow(f"{labels.get(key, key)}:", edit)

        scroll.setWidget(container)
        layout.addWidget(scroll, 1)

        # 按钮：恢复默认
        btn_row = QHBoxLayout()
        btn_row.addStretch()
        reset_btn = QPushButton("恢复默认快捷键")
        reset_btn.setObjectName("browseBtn")
        reset_btn.setFixedSize(160, 32)
        reset_btn.clicked.connect(self._on_reset_shortcuts)
        btn_row.addWidget(reset_btn)
        layout.addLayout(btn_row)

        # 加载当前配置
        self._load_shortcuts()
        return page

    def _load_shortcuts(self):
        shortcuts = Settings.get_shortcuts()
        for key, edit in self._shortcut_edits.items():
            ks = shortcuts.get(key, "")
            if ks:
                edit.setKeySequence(QKeySequence(ks))
            else:
                edit.clear()

    def _on_reset_shortcuts(self):
        from utils.dialogs import ConfirmDeleteDialog
        if not ConfirmDeleteDialog.ask(
            self, "恢复默认", "确定恢复所有快捷键为默认值吗？"
        ):
            return
        Settings.reset_shortcuts()
        self._load_shortcuts()

    def _save_shortcuts(self):
        new = {}
        conflicts = {}
        for key, edit in self._shortcut_edits.items():
            ks = edit.keySequence().toString()
            if ks:
                new[key] = ks
                conflicts.setdefault(ks, []).append(key)
        # 只警告，不阻止（因为页内同名是允许的）
        # 但全局快捷键之间以及全局与页内之间应警告
        # 这里简单跳过，用户自己负责
        settings = Settings.load()
        settings["shortcuts"] = new
        Settings.save(settings)