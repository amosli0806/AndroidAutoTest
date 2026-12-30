# main.py
import sys

# MCP stdio 入口必须抢在 PyQt6 / views 等重 import 之前：
# 否则 --mcp 还没解析，GUI 模块已经全部加载，stdout 也可能被污染。
if __name__ == "__main__" and "--mcp" in sys.argv:
    from mcp_server.server import main as _mcp_main
    _mcp_main()
    raise SystemExit(0)

import os
import time
import threading
from PyQt6.QtWidgets import (
    QApplication, QMessageBox, QWidget, QLabel,
    QVBoxLayout, QHBoxLayout, QPushButton, QProxyStyle, QStyle
)
from PyQt6.QtGui import QPalette, QColor, QIcon, QFont
from PyQt6.QtCore import QTimer, Qt, QThread, QObject, pyqtSignal, pyqtSlot, QProcess

from utils.adb_path import get_adb_path, adb_installed
from utils.dialogs import ErrorDialog
from views.main_window import MainWindow
from models.project_model import ProjectModel
from models.step_model import StepModel
from models.execution_model import ExecutionModel
from models.element_model import ElementModel
from models.knowledge_model import KnowledgeModel
from models.suite_model import SuiteModel
from models.task_model import TaskModel
from models.history_model import HistoryModel
from views.project_tree_view import ProjectTreeView
from views.step_list_view import StepListView
from views.action_card_view import ActionCardView
from views.execute_view import ExecuteView
from views.logs_view import LogsView
from views.element_manager_view import ElementManagerView
from views.task_view import TaskView
from views.help_view import HelpView
from views.knowledge_view import KnowledgeView
from controllers.project_controller import ProjectController
from controllers.step_controller import StepController
from controllers.execution_controller import ExecutionController
from controllers.element_controller import ElementController
from services.device_service import DeviceService
from services.update_service import (
    check_for_update, is_enabled as update_check_enabled,
    pending_staged, cleanup_staging, updater_exe_in,
)
from utils.toast import show_toast
from utils.app_paths import migrate_legacy_data_files, get_app_dir
from utils.gui_presence import GuiPresence
from utils import log_colors
from utils import busy
from utils.settings import Settings, THEME_MODE_SYSTEM, THEME_MODE_DARK
from utils.theme import Theme, ThemeMode
import logging
from models.perf_model import PerfModel
from views.perf_view import PerfView
from controllers.perf_controller import PerfController
from models.api_model import ApiModel
from views.api_view import ApiView
from controllers.api_controller import ApiController


_IS_FROZEN = getattr(sys, "frozen", False)

if _IS_FROZEN:
    # 发布版不落任何调试日志：不创建 app_debug.log，logging 全部静默。
    # 源码运行仍保留 DEBUG 日志，方便排查。
    logging.disable(logging.CRITICAL)
    logging.getLogger().addHandler(logging.NullHandler())
else:
    logging.basicConfig(
        filename='app_debug.log',
        level=logging.DEBUG,
        format='%(asctime)s - %(name)s - %(levelname)s - %(message)s'
    )
logger = logging.getLogger(__name__)

# 全局验证线程
_verify_thread = None
_verify_lock = threading.Lock()


# ---------- 启动封面 ----------
# 只有一层：views/splash_window.py 的自绘 SplashWindow —— 进度条 + 分阶段文案 +
# 版本号 + 淡出过渡都在里面。QApplication 建好后由 splash_show() 接管。
# 不再有 PyInstaller 的 Tcl/Tk Splash（2026-10-07 起从 main.spec 彻底移除，
# 之前「两层并存」会让打包版先后出现新旧两个封面）。
#   _splash_win 为 None 时（没建起来 / 没打到封面图）所有调用都是安全空操作。
_splash_win = None
# 正在淡出/关闭中的封面：splash_close 会把 _splash_win 置空，但 finish() 的
# 定时器、淡出动画还挂在这个对象上。没有强引用时 Python 会回收 wrapper，
# 连带销毁 C++ 窗口和定时器 —— 表现就是「封面停一帧后消失、主窗口不显示」。
_splash_closing = None
# 由 __main__ 入口提前建好的 QApplication（见文件末尾）。提前建的原因：
# 顶层 import 在开发环境要 1 秒多，而 main() 是 import 之后才跑的 ——
# 把 QApplication + 启动封面提到 import 之后、但 main() 重活之前，尽量早见到封面。
_APP = None


def splash_show(image_path: str) -> None:
    """在 QApplication 建好之后接管启动封面（自绘版）。失败则静默降级。"""
    global _splash_win
    if _splash_win is not None:
        return
    try:
        from views.splash_window import SplashWindow
        _splash_win = SplashWindow(image_path)
        _splash_win.show()
    except Exception as e:
        logger.warning("自绘启动封面创建失败（%s: %s），继续无封面启动", type(e).__name__, e)
        _splash_win = None


def splash_update(text: str, progress: float | None = None) -> None:
    """更新启动封面的阶段文案/进度；封面没建起来时是空操作。"""
    if _splash_win is not None:
        try:
            _splash_win.set_stage(text, progress)
        except Exception:
            pass


def _flush_splash() -> None:
    """让启动封面立刻绘制一帧。

    窗口 show() 只是把它排进事件循环；后面若同步跑一长串初始化（模型加载、
    构建主窗口），封面会「已创建但还没画」地僵在那儿，看起来像没弹出来。
    这里主动把事件循环抽一下，确保封面先落到屏幕上。
    """
    try:
        from PyQt6.QtWidgets import QApplication
        QApplication.processEvents()
    except Exception:
        pass


def splash_close(on_done=None, on_reveal=None) -> None:
    """收尾启动封面：把进度补满、走完、再淡出关掉（幂等）。

    走 win.finish()：直接跳到「即将就绪…」+ 满进度，停一小段后先回调
    on_reveal（显示主窗口）再淡出。on_done 在封面真正关闭后回调。
    """
    global _splash_win, _splash_closing
    win = _splash_win
    if win is None:
        # 已经在关闭流程中：保留对象直到淡出结束，不重复 finish
        if _splash_closing is not None:
            if on_reveal:
                on_reveal()
            if on_done:
                on_done()
            return
        if on_reveal:
            on_reveal()
        if on_done:
            on_done()
        return
    _splash_win = None
    _splash_closing = win       # 强引用，保证 finish/淡出期间对象不被回收

    def _done():
        global _splash_closing
        if _splash_closing is win:
            _splash_closing = None
        if on_done:
            on_done()

    try:
        # 无论进度到没到，都走 finish()（它内部会补满 + 等走完 + 淡出）
        win.finish(_done, on_reveal)
    except Exception:
        if _splash_closing is win:
            _splash_closing = None
        try:
            win.close()
        except Exception:
            pass
        if on_reveal:
            on_reveal()
        if on_done:
            on_done()


def ensure_adb_server(timeout: float = 20.0) -> bool:
    """确保 adb server 可用，返回是否成功。

    为什么必须有这一步：强杀过 adb（任务管理器结束进程 / 安全软件拦截 / 崩溃）
    之后，第一次 adb 调用可能要十几秒才能把 server 重新拉起来，而
    DeviceService.get_devices() 的 timeout=5 到点会把子进程**杀掉**，留下一个
    半启动的 server；此后 track-devices 每轮都撞在这个坏状态上秒退，表现就是
    消息面板里「已恢复 / 已中断」成对刷。启动时先显式 start-server 把它拉稳。
    """
    import subprocess
    creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
    try:
        r = subprocess.run(
            [get_adb_path(), 'start-server'],
            capture_output=True, text=True, timeout=timeout,
            encoding='utf-8', errors='replace', creationflags=creationflags,
        )
        out = f"{r.stdout or ''}{r.stderr or ''}".strip().splitlines()
        ok = r.returncode == 0
        logger.info("adb start-server %s%s", "成功" if ok else f"失败(退出码={r.returncode})",
                    f": {out[-1][:160]}" if out else "")
        return ok
    except Exception as e:
        logger.warning("adb start-server 异常: %s: %s", type(e).__name__, e)
        return False


class _UiSlot(QObject):
    """把后台线程的信号投递回 GUI 线程执行。

    `signal.connect(普通函数)` 在 PyQt 里是在**发信号的线程**里同步调用的，
    不能留在 watcher 线程里直接碰界面（update_device_list），应回到 GUI 线程执行；
    设备探测与 u2 连接本身则由 refresh_devices 丢到后台线程完成。
    """

    def __init__(self, handler, parent=None):
        super().__init__(parent)
        self._handler = handler

    @pyqtSlot()
    def run(self):
        try:
            self._handler()
        except Exception as e:
            logger.warning("设备刷新失败: %s: %s", type(e).__name__, e)


class _DeviceScanSignal(QObject):
    """启动时后台预扫设备的结果投递点。

    预扫必须在后台线程里做（原因见 main() 里 _start_device_link 的注释），但结果
    得回到 GUI 线程才能碰界面；跨线程 emit 走 Qt 的队列投递，和 _UiSlot 同一套机制。
    """

    devices_ready = pyqtSignal(list)


class _UpdateCheckSignal(QObject):
    """检查更新的结果投递点（后台线程 -> GUI 线程），与 _DeviceScanSignal 同一套机制。"""

    checked = pyqtSignal(object)


class DeviceWatcher(QThread):
    """监听 adb 设备变化。

    2026-09-25 起从「adb track-devices 长连接」改为「低频轮询 adb devices」。
    为什么弃用长连接：adb 37.x 的 track-devices 在 Windows 上会自己 spawn 一个
    隐藏控制台（conhost.exe），即使 Popen 带了 CREATE_NO_WINDOW 也拦不住 ——
    设备插拔/重连时反复起停 track-devices 就反复弹黑窗（用户实测反馈，psutil
    抓进程树确认 conhost 的父正是 track-devices 的 adb.exe）。改成轮询后，
    普通 `adb devices` 不产生任何控制台，弹窗从根上消失。
    代价：设备变化发现延迟从「即时」变成「最多一个轮询周期（2 秒）」，对自动化
    工具完全可接受（本来也有 5 秒兜底轮询）。
    """
    devices_changed = pyqtSignal()
    watcher_status = pyqtSignal(bool)   # True=正常连接，False=断开重连中
    link_error = pyqtSignal(str)        # 失败原因：只写日志，不进消息中心免得刷屏

    POLL_INTERVAL = 2.0                 # 轮询周期（秒）

    def __init__(self, adb_path, parent=None):
        super().__init__(parent)
        self.adb_path = adb_path
        self._stop = False

    def _list_devices(self):
        """跑一次 adb devices，返回 (ok, devices_list)。失败返回 (False, [])。"""
        import subprocess
        creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == 'win32' else 0
        try:
            r = subprocess.run(
                [self.adb_path, 'devices'],
                capture_output=True, text=True, timeout=5,
                encoding='utf-8', errors='replace',
                creationflags=creationflags,
            )
            if r.returncode != 0:
                return False, []
            devices = []
            for line in r.stdout.strip().split('\n')[1:]:
                if line.strip() and 'device' in line and 'offline' not in line:
                    devices.append(line.split()[0])
            return True, devices
        except Exception as e:
            self.link_error.emit(f"{type(e).__name__}: {e}")
            return False, []

    def run(self):
        last_devices = None
        last_ok = None
        while not self._stop:
            ok, devices = self._list_devices()

            # 状态翻转才 emit（下游 on_adb_watcher_status 只对翻转留痕）
            if ok != last_ok:
                self.watcher_status.emit(ok)
                last_ok = ok
            # 设备列表变化才 emit（下游 refresh_devices 据此刷新界面）
            if ok and devices != last_devices:
                self.devices_changed.emit()
                last_devices = devices

            # 分片等待，便于快速响应 stop
            for _ in range(int(self.POLL_INTERVAL * 10)):
                if self._stop:
                    return
                time.sleep(0.1)

    def stop(self):
        self._stop = True

class VerifyWorker(QThread):
    """后台验证线程，避免阻塞 UI"""
    result_ready = pyqtSignal(str)

    def __init__(self, device, elem, parent, device_service):
        super().__init__(parent)
        self.device = device
        self.elem = elem
        self.device_service = device_service
        self._cancel = False

    def run(self):
        if not self.device_service.check_device_online():
            self.result_ready.emit("⚠️ 未检测到设备")
            return

        try:
            loc_type = self.elem.loc_type
            loc_value = self.elem.loc_value
            exists = False

            if self._cancel:
                return

            timeout = 0.1
            if loc_type == '资源ID':
                exists = self.device(resourceId=loc_value).exists(timeout=timeout)
            elif loc_type == '文本':
                exists = self.device(text=loc_value).exists(timeout=timeout)
            elif loc_type == '描述':
                exists = self.device(description=loc_value).exists(timeout=timeout)
            elif loc_type == 'XPath':
                xpath_obj = self.device.xpath(loc_value)
                if hasattr(xpath_obj, 'exists'):
                    if callable(xpath_obj.exists):
                        exists = xpath_obj.exists(timeout=timeout)
                    else:
                        exists = xpath_obj.exists
                else:
                    exists = False
            elif loc_type == '坐标':
                self.result_ready.emit("⚠️ 坐标定位无法直接验证")
                return
            else:
                self.result_ready.emit("⚠️ 不支持的定位方式")
                return

            if self._cancel:
                return

            if exists:
                self.result_ready.emit("✅ 元素存在")
            else:
                self.result_ready.emit("❌ 元素不存在")
        except Exception as e:
            error_msg = str(e).lower()
            if "connection" in error_msg or "device" in error_msg or "offline" in error_msg:
                self.result_ready.emit("⚠️ 未检测到设备")
            else:
                self.result_ready.emit("⚠️ 验证出错")

    def cancel(self):
        self._cancel = True


# 回收统计的零值（没跑到清理时用它兜底）
EMPTY_CLEANUP_STAT = {'keys': 0, 'steps': 0, 'freed': 0, 'suite_refs': 0}


def cleanup_unused_data(project_model, step_model, suite_model):
    """回收无用步骤数据 + 套件里的失效引用，返回统计；**当前不能清理时返回 None**。

    steps_data.json 只增不减：删除项目/功能模块（旧代码，见 project_controller 的注释）
    和导入用例都会留下没人引用的步骤对象。实测一份用了几个月的文件里 8265 个步骤只有
    63 个还有人引用，占 1.39 MB 的 99%；而这份文件**每改一个步骤就整个重写一遍**，
    残留越多编辑越慢（实测单次 save 12.8 ms -> 0.1 ms）。

    用例清单为空时一律返回 None、什么都不删 —— 清理的依据就是"哪些用例还存在"，
    project_data.json 一旦读失败，拿空清单去清会把 steps_data.json 全删光。
    """
    if not project_model.root_nodes:
        return None
    valid_case_ids = {case.id for case in project_model.get_all_cases()}
    stat = step_model.gc_orphan_steps(valid_case_ids)
    stat['suite_refs'] = suite_model.remove_missing_cases(valid_case_ids)
    return stat


def unused_data_size(project_model, step_model, suite_model):
    """估算「清理缓存」能回收多少字节；用例数据未就绪时返回 None。

    纯只读估算（与 cleanup_unused_data 同一口径），供设置页在清理前显示缓存大小。
    """
    try:
        if not project_model.root_nodes:
            return None
        valid_case_ids = {case.id for case in project_model.get_all_cases()}
        return step_model.orphan_bytes(valid_case_ids)
    except Exception:
        logger.debug("估算可清理缓存大小失败", exc_info=True)
        return None


def _apply_dpi_rounding_policy():
    """把高 DPI 舍入策略定为 PassThrough（**必须在 QApplication 创建前**调用）。

    Windows 上 125% / 150% 这类非整数缩放，默认会被舍入到相邻档位，
    导致界面忽大忽小；PassThrough 按系统真实比例换算，与设计稿一致。
    幂等，重复调用无副作用。
    """
    try:
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QGuiApplication
        QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
            Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    except Exception as e:                 # noqa: BLE001 - 设不上也要能启动
        logger.warning("设置高 DPI 舍入策略失败：%s", e)


class _ComboPopupStyle(QProxyStyle):
    """让所有下拉面板统一在输入框**下方**展开（2026-12-12 用户反馈）。

    为什么需要：Fusion 风格的 SH_ComboBox_Popup 返回 1，非可编辑的 QComboBox
    因此采用「弹层覆盖输入框、当前选中项对齐控件」的定位 —— 用户看到的就是
    「面板没在输入框下方、往上飘」。这里把这个 hint 压成 0，回到常规的
    「从输入框左下角向下展开」。其余 styleHint 原样透传给 Fusion，绘制不受影响。
    """

    def styleHint(self, hint, option=None, widget=None, returnData=None):
        if hint == QStyle.StyleHint.SH_ComboBox_Popup:
            return 0
        return super().styleHint(hint, option, widget, returnData)

    # ---------- 全局复选框统一自绘（2026-12-20） ----------
    # 以前每个页面各自给 QCheckBox 叠边框（BorderedCheckBox 副本 7 份），
    # 而树里的 checkbox 走原生 PE_IndicatorItemViewItemCheck —— 尺寸/边框
    # 深浅/勾号粗细各不相同。这里统一接管复选框指示器：14×14、1px 清晰方框，
    # 勾号/半选横线跟随文字色（浅色主题深边框，深色主题浅边框），全应用一致。
    def drawPrimitive(self, element, option, painter, widget=None):
        if element in (QStyle.PrimitiveElement.PE_IndicatorCheckBox,
                       QStyle.PrimitiveElement.PE_IndicatorItemViewItemCheck):
            self._draw_check_indicator(option, painter)
            return
        # QSpinBox / QDoubleSpinBox 一旦被 QSS 设了 border/background，QStyleSheetStyle
        # 就接管子控件，底层箭头指示器退化/消失（只剩按钮框线）。这里统一自绘按钮区 +
        # 三角箭头，底色/文字色取自 QSS 同步到控件调色板的 Base / WindowText。
        if (element in (QStyle.PrimitiveElement.PE_IndicatorSpinUp,
                        QStyle.PrimitiveElement.PE_IndicatorSpinDown)
                and widget is not None):
            self._draw_spin_indicator(element, option, painter, widget)
            return
        super().drawPrimitive(element, option, painter, widget)

    @staticmethod
    def _draw_check_indicator(option, painter):
        from PyQt6.QtCore import QRectF
        from PyQt6.QtGui import QPainter, QPainterPath, QPen
        rect = option.rect
        if rect.width() <= 0 or rect.height() <= 0 or painter is None:
            return
        state = option.state
        disabled = not bool(state & QStyle.StateFlag.State_Enabled)
        checked = bool(state & QStyle.StateFlag.State_On)
        partial = bool(state & QStyle.StateFlag.State_NoChange)
        pal = option.palette
        # QSS 的 color 会落到 WindowText；用文字亮度判断深浅主题，
        # 不依赖全局调色板（自绘深色弹窗的 Base/Window 可能还是浅色）。
        text_color = pal.color(QPalette.ColorGroup.Active,
                               QPalette.ColorRole.WindowText)
        is_dark = text_color.lightness() > 150
        if disabled:
            border = QColor("#5c6572" if is_dark else "#9aa4b2")
            glyph = border
        else:
            border = QColor("#b8b8b8" if is_dark else "#5a5a5a")
            glyph = text_color

        box = 14.0
        left = rect.x() + (rect.width() - box) / 2.0
        top = rect.y() + (rect.height() - box) / 2.0
        # 非整数缩放（125% / 150% / 175%）：1 逻辑像素会变成 1.5 个物理像素，
        # 非抗锯齿 1px 描边在各边的取整结果不同 —— 同一条边框会出现三边 2px、
        # 一边 1px（2026-12-21 用户反馈「有的边粗有的边细」）。
        # 这类缩放下改用 cosmetic 笔（width=0，不随缩放变形），始终只画 1 个物理像素，
        # 四边粗细一致且纤细；整数缩放（100% / 200%）仍按 1 逻辑像素绘制，观感不变。
        try:
            _dt = painter.deviceTransform()
            _scale = max(abs(_dt.m11()), abs(_dt.m22()))
        except Exception:
            _scale = 1.0
        if _scale <= 0:
            _scale = 1.0
        _frac_scale = abs(_scale - round(_scale)) > 1e-3
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(border, 0 if _frac_scale else 1))
        painter.drawRect(QRectF(left + 0.5, top + 0.5, box - 1, box - 1))
        if checked:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(glyph, 1.7)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
            painter.setPen(pen)
            path = QPainterPath()
            path.moveTo(left + 3.7, top + 6.8)
            path.lineTo(left + 6.1, top + 9.4)
            path.lineTo(left + 10.6, top + 4.0)
            painter.drawPath(path)
        elif partial:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            pen = QPen(glyph, 1.6)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            painter.setPen(pen)
            # 以方框几何中心（left+7, top+7）为中点对称画，避免 int() 截断偏左半像素
            cx = left + box / 2.0
            cy = top + box / 2.0
            from PyQt6.QtCore import QPointF
            painter.drawLine(QPointF(cx - 3.0, cy), QPointF(cx + 3.0, cy))
        painter.restore()

    @staticmethod
    def _draw_spin_indicator(element, option, painter, widget):
        """QSS 接管后自绘 SpinBox 上下按钮：盖掉残留框线，画统一三角箭头。"""
        from PyQt6.QtCore import QPointF
        from PyQt6.QtGui import QPainter, QPolygonF
        from PyQt6.QtWidgets import QStyleOptionSpinBox
        if painter is None:
            return
        up = (element == QStyle.PrimitiveElement.PE_IndicatorSpinUp)
        btn = None
        try:
            opt = QStyleOptionSpinBox()
            widget.initStyleOption(opt)
            sc = (QStyle.SubControl.SC_SpinBoxUp if up
                  else QStyle.SubControl.SC_SpinBoxDown)
            btn = widget.style().subControlRect(
                QStyle.ComplexControl.CC_SpinBox, opt, sc, widget)
        except Exception:
            btn = None
        if btn is None or not btn.isValid():
            btn = option.rect
        bg_prop = widget.property("spinArrowBg")
        fg_prop = widget.property("spinArrowFg")
        bg_color = (QColor(bg_prop) if bg_prop
                    else option.palette.color(QPalette.ColorRole.Base))
        col = QColor(fg_prop if fg_prop
                     else option.palette.color(QPalette.ColorRole.WindowText))
        enabled = bool(option.state & QStyle.StateFlag.State_Enabled)
        if not enabled:
            # 禁用态淡化，不用每个面板再单独配一份 disabled 色
            col.setAlphaF(0.35)
        painter.save()
        # 盖掉 QStyleSheetStyle 画在按钮区里的残留框线；右边不外扩，避免盖住圆角边框
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(btn.adjusted(-2, -1, 0, 1), bg_color)
        # 宽 8 / 高 5 的实心三角，观感接近原生 Fusion 箭头
        cx = btn.center().x() + 0.5
        cy = btn.center().y() + 0.5
        hw, hh = 4.0, 2.5
        if up:
            pts = (QPointF(cx, cy - hh), QPointF(cx + hw, cy + hh),
                   QPointF(cx - hw, cy + hh))
        else:
            pts = (QPointF(cx - hw, cy - hh), QPointF(cx + hw, cy - hh),
                   QPointF(cx, cy + hh))
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(col)
        painter.drawPolygon(QPolygonF(pts))
        painter.restore()


def main():
    global _APP
    # ---------- 子进程无黑窗补丁（必须在任何 adb 调用之前）----------    # 虫师打包为无控制台 GUI 后，第三方库（adbutils/u2 等）内部 spawn 的控制台
    # 子进程（adb/…）没带 CREATE_NO_WINDOW，Windows 会给每个子进程新开一个黑色
    # 控制台窗 —— 设备插拔/重连时一次冒好几个（用户实测反馈）。
    # 统一兜底：调用方没显式传 creationflags 的一律补上。输出经管道捕获不受影响；
    # 自己传过 flags 的调用（DeviceWatcher 等）保持原样；GUI 子进程（scrcpy）不受影响。
    if sys.platform == 'win32':
        import subprocess as _subprocess
        _CREATE_NO_WINDOW = 0x08000000

        class _PopenNoConsole(_subprocess.Popen):
            """没显式传 creationflags 的子进程一律补 CREATE_NO_WINDOW（防黑窗）。

            必须包装成**类**而不是函数：asyncio.windows_utils 会执行
            `class Popen(subprocess.Popen)` 继承它，把 Popen 换成普通函数
            会让 import asyncio 直接崩（实测 1.1.8 后接 edge-tts 时爆出
            "argument 'code' must be code, not str"）。
            """
            def __init__(self, *args, **kwargs):
                if not kwargs.get('creationflags'):
                    kwargs['creationflags'] = _CREATE_NO_WINDOW
                super().__init__(*args, **kwargs)

        _subprocess.Popen = _PopenNoConsole

    # ---------- 统一 adb 二进制 ----------
    # uiautomator2 的设备操作最终都走 adbutils，而 adbutils 解析 adb 的优先级是：
    # ---------- adb：统一用系统 PATH 里的一份（2026-09-25 起不再内置）----------
    # tools/adb.exe 已移除。此前通过 ADBUTILS_ADB_PATH 把 uiautomator2/adbutils
    # 钉到内置 adb 的逻辑随之删除 —— 现在全系统只有一份 adb（PATH 里的），
    # u2/adbutils/DeviceWatcher/工具箱走的都是同一个，无版本一致性顾虑。
    # 没装 adb 的环境：启动预扫会检测并在消息中心提示，帮助中心有安装指引。
    if not adb_installed():
        logger.warning(
            "未检测到 adb（系统 PATH 里没有）。请安装 Android platform-tools 并加入 "
            "PATH，安装指引见帮助中心「环境准备」。")

    def global_exception_hook(exc_type, exc_value, exc_tb):
        logging.getLogger(__name__).critical(
            "Unhandled exception",
            exc_info=(exc_type, exc_value, exc_tb)
        )
        # 先把封面关掉再弹错误框：封面是 always_on_top，留着会把错误框压在下面
        splash_close()
        detail = "" if _IS_FROZEN else "\n\n详情请查看 app_debug.log"
        ErrorDialog.show_error(None, "程序错误",
                               f"发生未捕获异常：\n{exc_value}{detail}")

    sys.excepthook = global_exception_hook

    # 注：migrate_legacy_data_files() 本来在这里（读数据之前），但它会碰磁盘。
    # 为了让启动封面尽早在屏幕上出现，它被挪到封面显示之后再执行（见下方
    # 「数据迁移」一段）—— 它本身不依赖 QApplication，只是纯文件操作，放后面无副作用。


    # ---------- Windows：不要设置显式 AppUserModelID（实测结论，别再加回来）----------
    # 曾经在这里调用 SetCurrentProcessExplicitAppUserModelID("chongshi.autotest.desktop")，
    # 实测它在 Win11 上正是「任务栏显示通用图标」的直接原因：
    #   * 窗口一旦挂上显式 AUMID，任务栏按钮的图标就不再取窗口图标（WM_GETICON），
    #     也不取 exe 内嵌图标，而是按 AUMID 去找注册了该 ID 的快捷方式（.lnk）的图标；
    #   * 本应用是绿色免安装的，系统里永远不会有这样的快捷方式 -> 任务栏显示
    #     Windows 通用的「无图标窗口」占位图（白窗口+图片缩略图那种）。
    #   * 对照实验（同一窗口图标、仅切换 AUMID）：无 AUMID -> 任务栏回退显示 exe 图标；
    #     有 AUMID -> 通用图标。exe 已通过 main.spec 的 icon= 嵌入应用图标，
    #     去掉 AUMID 后任务栏/固定到任务栏/分组全部正常。
    # 若将来要做通知中心、跳转列表等真正依赖 AUMID 的功能，正确做法是随安装
    # 创建一个带 System.AppUserModel.ID 属性的快捷方式，而不是在进程里裸设 ID。

    # 高 DPI 舍入策略同样必须在 QApplication 之前定：PassThrough 让 125%/150%
    # 按真实比例换算，不会被舍成 100%/200%（否则界面忽大忽小）
    _apply_dpi_rounding_policy()

    app = _APP or QApplication(sys.argv)

    # 下拉框 / 输入框 / 数字框禁用原生右键菜单（撤销、复制、粘贴那一套），
    # 键盘快捷键不受影响；细节见 utils/no_context_menu.py
    from utils.no_context_menu import install as _install_no_ctx_menu
    _install_no_ctx_menu(app)

    # 全局平滑滚轮：所有带竖向滚动条的区域统一走 160ms 缓出动画，
    # 避免鼠标滚轮一格一跳（逐控件改造会漏掉后续新增的列表/文本区）
    from utils.smooth_scroll import install_smooth_wheel
    install_smooth_wheel(app)

    # 高 DPI / 小屏兜底：任何弹窗显示时超屏就自动收进屏幕（utils/dpi.py）
    from utils import dpi as _dpi
    _dpi.install_auto_fit(app)
    logger.info("屏幕信息：%s", _dpi.screen_info())

    # ---------- 启动封面：必须在做任何耗时的事之前 ----------
    # 自绘封面是启动时用户看到的第一个东西，得在 QApplication 一建好就出现 ——
    # 放到后面（模型初始化 / MainWindow 之后）会有肉眼可感的「点了没反应」。
    # 底图 + 版本号 + 进度条都在 views/splash_window.py 里自绘。
    _base_dir = (sys._MEIPASS if getattr(sys, "frozen", False)
                 else os.path.dirname(os.path.abspath(__file__)))
    splash_show(os.path.join(_base_dir, "resources", "images", "splash.png"))
    splash_update("正在加载数据…", 0.15)
    # 强制立刻绘制一帧：show() 只是把窗口排进事件循环，不 processEvents() 的话
    # 后面同步跑的模型初始化会把窗口「占住但白着」，看起来像没弹出来。
    _flush_splash()

    # ---------- 数据迁移（读任何数据之前） ----------
    migrate_legacy_data_files()
    splash_update("正在初始化界面…", 0.40)

    # ---------- 让所有 QDialog 的标题栏自动跟随主题 ----------
    from PyQt6.QtWidgets import QDialog
    from utils.win_dark_title import set_dark_title_bar
    from utils.settings import Settings, THEME_MODE_DARK

    def _install_dialog_dark_title_patcher():
        """给 QDialog.showEvent 打补丁：每次对话框显示时，
        根据当前生效主题（含'跟随系统'）自动设置 Windows 标题栏深浅。
        解决：夜间模式下部分使用原生标题栏的对话框标题栏仍为白色。"""
        _orig_show = QDialog.showEvent

        def _patched_show(self, event):
            _orig_show(self, event)
            try:
                is_dark = (Settings.get_theme_mode() == THEME_MODE_DARK)
                # 传 getter：补设按「触发那一刻」的真实主题取色，避免对话框开着
                # 切主题时旧定时器把颜色写反（与主窗口同一套约定）
                set_dark_title_bar(
                    self, is_dark,
                    dark_getter=lambda: Settings.get_theme_mode() == THEME_MODE_DARK)
            except Exception as e:
                print(f"[dark_title] 对话框标题栏适配失败: {e}")

        QDialog.showEvent = _patched_show

    _install_dialog_dark_title_patcher()
    # ---------- 设置应用程序图标 ----------
    # 打包后资源在 sys._MEIPASS 下（onedir 时就是 _internal/），开发环境在项目根目录；
    # 与 help_view 取图片用的是同一套判断。**别再退回 os.path.dirname(__file__)**：
    # 开发环境 __file__ 可能是相对路径（'main.py'），拼出来的路径依赖当前工作目录，
    # 换个目录启动就静默找不到图标（任务栏/标题栏变成通用图标）。
    # 注：_base_dir 已在启动封面那段算好并复用。
    icon_path = os.path.join(_base_dir, "resources", "icons", "app_icon.ico")
    if os.path.exists(icon_path):
        app_icon = QIcon(icon_path)
        app.setWindowIcon(app_icon)
    else:
        # 记进 app_debug.log：打包漏了 resources 时，这里就是唯一线索
        logger.warning("未找到图标文件: %s（任务栏/标题栏会显示成通用图标）", icon_path)

    # ---------- 设置全局外观（仅保留基础调色板，不设置全局样式表） ----------
    app.setStyle(_ComboPopupStyle("Fusion"))
    palette = QPalette()
    palette.setColor(QPalette.ColorRole.Window, QColor(245, 246, 250))
    palette.setColor(QPalette.ColorRole.WindowText, QColor(0, 0, 0))
    palette.setColor(QPalette.ColorRole.Base, QColor(255, 255, 255))
    palette.setColor(QPalette.ColorRole.AlternateBase, QColor(235, 238, 242))
    palette.setColor(QPalette.ColorRole.Text, QColor(0, 0, 0))
    palette.setColor(QPalette.ColorRole.Button, QColor(240, 240, 240))
    palette.setColor(QPalette.ColorRole.ButtonText, QColor(0, 0, 0))
    palette.setColor(QPalette.ColorRole.BrightText, QColor(255, 0, 0))
    palette.setColor(QPalette.ColorRole.Highlight, QColor(25, 118, 210))
    palette.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    app.setPalette(palette)

    # ---------- 移除全局样式表，由主题系统控制 ----------
    # QToolTip 的底色/文字色显式绑定到调色板（palette(tooltip-base/text)），
    # Theme.apply_app_palette 在切主题时已设置 ToolTipBase / ToolTipText，
    # 这里引用它即可跟随主题。不写 background/color 时，部分 Qt 6 版本会把
    # tooltip 渲染成深色块（浅色主题下黑底黑字看不清，2026-11-01 用户反馈）。
    # 不要在切主题时改这份全局样式表：app.setStyleSheet() 会 re-polish 整棵
    # 控件树，实测一次约 4s，是日夜切换卡顿的主因。
    app.setStyleSheet("""
        QToolTip {
            padding: 4px;
            font-size: 11px;
            background-color: palette(tooltip-base);
            color: palette(tooltip-text);
        }
    """)

    # ---------- 初始化所有模型 ----------
    splash_update("正在准备主界面…", 0.65)
    project_model = ProjectModel()
    step_model = StepModel()
    exec_model = ExecutionModel()
    element_model = ElementModel()
    suite_model = SuiteModel()
    task_model = TaskModel()
    knowledge_model = KnowledgeModel()

    # ---------- 存量数据自愈：节点 id 撞车 ----------
    # 老版本的项目树节点 id 用 id(name)（字符串的内存地址）生成，地址会被回收复用，
    # 于是两个节点能撞成同一个 id。症状是"重命名 A，B 被改了""复制 X 出来叫 Y 副本"
    # —— 因为 get_node_by_id 只认遍历里第一个命中的节点（详见 new_node_id 的注释）。
    # 生成逻辑已改成唯一 id，这里把**已经写进文件**的重复 id 一并修掉；没有重复时是空操作。
    _dup_id_fixes = project_model.repair_duplicate_ids()
    for _old_id, _new_id in _dup_id_fixes:
        # 修复前这些节点共用同一份步骤，复制一份过去，界面看起来和修复前一致
        step_model.copy_steps_for_case(_old_id, _new_id)
    if _dup_id_fixes:
        logger.warning("发现 %d 个重复 id 的节点，已自动修复: %s",
                       len(_dup_id_fixes), _dup_id_fixes)

    # ---------- 存量数据自愈 2：回收无用步骤 / 失效套件引用 ----------
    # 启动时清一次；之后各删除/导入路径也会自己清（见 StepModel.gc_orphan_steps）
    _gc_stat = cleanup_unused_data(project_model, step_model, suite_model) or EMPTY_CLEANUP_STAT
    if _gc_stat['steps'] or _gc_stat['keys'] or _gc_stat['suite_refs']:
        logger.warning(
            "启动自愈：回收无用步骤 %d 个 / 失效用例映射 %d 条 / 失效套件引用 %d 条，"
            "steps_data.json 省下 %.1f KB",
            _gc_stat['steps'], _gc_stat['keys'], _gc_stat['suite_refs'],
            _gc_stat['freed'] / 1024)

    # ---------- 主窗口 ----------
    main_window = MainWindow()
    if os.path.exists(icon_path):
        main_window.setWindowIcon(QIcon(icon_path))
    main_window.set_models(project_model, step_model)
    # 设置页「数据维护 → 清理缓存」的入口，与启动自愈同一套逻辑
    main_window.set_data_cleanup_handler(
        lambda: cleanup_unused_data(project_model, step_model, suite_model))
    main_window.set_cache_size_handler(
        lambda: unused_data_size(project_model, step_model, suite_model))

    # ---------- 装配期：批量模式 ----------
    # 下面会连着 set_edit_views / set_element_manager_view / set_help_view /
    # set_adb_toolbox_view / set_perf_view / set_api_view / set_voice_view …
    # 十来个视图，每个尾部都会调一次 main_window.apply_theme()。全量主题刷新会遍历
    # 重排所有控件（实测单次 0.3~1.5s、随控件数增长），十几次叠加就是十几秒的启动卡顿。
    # 装配期先跳过，全部装完后由 end_batch_assembly() 统一刷一次。
    main_window.begin_batch_assembly()

    # ---------- 视图 ----------
    project_tree = ProjectTreeView()
    step_list = StepListView()
    action_card = ActionCardView()
    execute_view = ExecuteView()
    logs_view = LogsView()
    element_manager = ElementManagerView(element_model)
    help_view = HelpView()
    knowledge_view = KnowledgeView(knowledge_model)

    # ---------- 设置套件模型 ----------
    execute_view.set_suite_model(suite_model)

    # ---------- 控制器 ----------
    step_controller = StepController(step_model, step_list, action_card)
    project_controller = ProjectController(project_model, project_tree, step_controller, execute_view, main_window)
    element_controller = ElementController(element_model, step_model, project_model)

    # ---------- 数据历史（快照 / 回滚） ----------
    # 后台每 5 秒比对一次 data/ 下被跟踪文件的 mtime，静置 10 秒写一份快照。
    # 为什么不用 Git、为什么排除 perf_data，见 models/history_model.py 的模块注释。
    history_model = HistoryModel(main_window)
    main_window.set_history_model(history_model)

    # ---------- 资产路径迁移：绝对路径 → data/assets/ 相对路径 ----------
    # 分两阶段：后台线程只扫描 + 复制文件（IO 密集）；主线程才改内存数据并落盘
    # （后台线程改模型会让 GUI 读到写了一半的数据）。
    # 判据是「还有没有绝对路径」而不是一次性标记 —— 历史回滚会把数据退回迁移前
    # 的快照（旧绝对路径），只看标记就再也不会迁移。细节见 services/asset_migrator.py。
    def _migrate_assets_on_start():
        try:
            from services.asset_migrator import (
                apply_plan, has_absolute_assets, plan_assets)
            tpl = getattr(step_controller, "template_model", None)
            models = (project_model, step_model, element_model, tpl)
            if not has_absolute_assets(*models):
                return

            try:
                history_model.take_snapshot("before_migrate_assets",
                                            label="资源路径迁移前")
            except Exception:
                logger.warning("迁移前快照失败", exc_info=True)

            box = {}

            def _worker():
                # 后台线程：只读模型字段 + 往 assets/ 复制文件，不改任何模型
                try:
                    box["plan"], box["report"] = plan_assets(*models)
                except Exception:
                    logger.warning("资源路径扫描失败", exc_info=True)

            def _poll():
                th = box.get("thread")
                if th is not None and th.is_alive():
                    QTimer.singleShot(200, _poll)
                    return
                plan = box.get("plan")
                report = box.get("report") or {}
                if plan:
                    try:
                        changed = apply_plan(plan, *models)
                        total = report.get("copied", 0)
                        if changed:
                            logger.info("资源路径迁移：%d 个文件收拢到 data/assets/",
                                        total)
                            try:
                                main_window.statusBar().showMessage(
                                    f"已把 {total} 个资源文件收拢到 data/assets/", 3000)
                            except Exception:
                                pass
                            try:
                                project_controller.view.refresh()
                            except Exception:
                                pass
                    except Exception:
                        logger.warning("资源路径改写失败", exc_info=True)
                for line in (report.get("missing") or [])[:50]:
                    logger.warning("资源缺失（未迁移）：%s", line)

            th = threading.Thread(target=_worker, daemon=True)
            box["thread"] = th
            th.start()
            # 主线程轮询等工作线程结束，再在主线程应用改写
            QTimer.singleShot(200, _poll)
        except Exception:
            logger.warning("资源路径迁移失败", exc_info=True)

    # 等首屏画完再跑：迁移要读文件、写 json，别和启动抢 IO
    QTimer.singleShot(1500, _migrate_assets_on_start)

    def _reload_after_restore():
        """恢复历史后让内存里的模型重新读盘，再把项目树与步骤列表刷一遍。

        不重载的话界面还显示旧数据，用户会以为恢复没生效。重载不换实例，
        只换内容 —— 各 controller 手里的引用仍然有效。
        """
        for _m in (project_model, step_model, element_model, suite_model,
                   task_model, knowledge_model):
            try:
                _m.load()
            except Exception:
                logger.warning("恢复后重载模型失败: %s", type(_m).__name__, exc_info=True)
        try:
            project_controller.view.refresh()
        except Exception:
            logger.warning("恢复后刷新项目树失败", exc_info=True)
        try:
            step_controller.refresh_steps()
        except Exception:
            logger.warning("恢复后刷新步骤列表失败", exc_info=True)
        # 元素库 / 知识库 / 任务列表也要刷，否则界面还挂着旧数据：
        # 实测恢复后元素库里被删的元素不会自己回来，得手动检索一次才刷新
        targets = [(element_manager, "refresh"),
                   (knowledge_view, "refresh_tree"),
                   (task_view, "refresh_list")]
        try:
            # api_view 在 1238 行才创建，比这里晚得多；恢复发生在启动之后，
            # 那时它一定存在，但留个 NameError 兜底免得 depend 关系变了就炸
            targets.append((api_view, "refresh_all"))
        except NameError:
            pass
        for _v, _fn in targets:
            try:
                _f = getattr(_v, _fn, None)
                if callable(_f):
                    _f()
            except Exception:
                logger.warning("恢复后刷新 %s 失败", type(_v).__name__, exc_info=True)

    main_window.set_history_hook(_reload_after_restore)
    history_model.start()
    app.aboutToQuit.connect(history_model.stop)
    project_controller.set_suite_model(suite_model)

    step_controller.set_element_controller(element_controller)
    action_card.set_element_controller(element_controller)
    step_list.set_element_controller(element_controller)
    element_manager.element_changed.connect(step_list.on_element_changed)
    # 动作卡片拾取时「同时存入元素库」→ 元素库页面按当前筛选重读一遍，
    # 不然切过去看到的是旧数据，得手动搜一下才刷新（2026-11-10 反馈）
    action_card.element_library_changed.connect(element_manager.filter_table)

    main_window.set_project_controller(project_controller)
    main_window.set_step_controller(step_controller)
    main_window.set_element_controller(element_controller)

    # ---------- 设备服务 ----------
    device_svc = DeviceService()
    device_svc.set_element_controller(element_controller)
    device_svc.set_step_interval(Settings.get_step_interval())
    device_svc.set_verify_click_effect(Settings.get_verify_click_effect())
    step_controller.set_device_service(device_svc)
    # 动作卡的「截屏取图」（图像定位）需要设备；必须放在 device_svc 创建之后
    action_card.set_device_service(device_svc)

    # ---------- 执行控制器 ----------
    exec_controller = ExecutionController(
        exec_model, project_model, step_model,
        execute_view, logs_view, device_svc
    )
    execute_view.generate_report_signal.connect(exec_controller.generate_report)

    # ---------- 定时任务 ----------
    task_view = TaskView(task_model, suite_model)
    task_view.set_project_model(project_model)
    task_view.set_device_service(device_svc)
    task_view.set_execution_controller(exec_controller)
    task_view.set_logs_view(logs_view)

    from controllers.task_controller import TaskController
    task_controller = TaskController(
        task_model=task_model,
        task_view=task_view,
        suite_model=suite_model,
        project_model=project_model,
        step_model=step_model,
        device_service=device_svc,
        exec_controller=exec_controller,
        logs_view=logs_view
    )
    execute_view.set_task_view(task_view)
    task_view.start_scheduler()

    # ---------- 设置主窗口各视图 ----------
    # 1. 自动化编辑
    main_window.set_edit_views(project_tree, step_list, action_card)

    # 2. 自动化执行（传入日志视图）
    main_window.set_execute_view_with_logs(execute_view, logs_view)
    # 点「执行」时如果底部面板收着，自动展开执行日志面板（否则看不到任何进度）
    execute_view.execute_selected.connect(
        lambda _ids: main_window.open_execute_log_if_hidden())

    # 3. 应用元素库
    main_window.set_element_manager_view(element_manager)
    element_manager.set_device_service(device_svc)  # 抓取界面功能用

    # 元素库快捷键注入
    def _elem_add():
        element_manager._on_add()
    def _elem_edit():
        element_manager._on_edit()
    def _elem_delete():
        element_manager._on_delete()
    def _elem_verify():
        ids = element_manager._get_selected_element_ids()
        if len(ids) == 1:
            element_manager.verify_element_signal.emit(ids[0])

    main_window._elem_shortcut_handlers = {
        "elem_add": _elem_add,
        "elem_edit": _elem_edit,
        "elem_delete": _elem_delete,
        "elem_verify": _elem_verify,
    }

    # 4. 应用可视化（整页，index 2）：自研页面，点画面取定位值。
    #    旧版 weditor 浮窗及其后端已移除，不再创建 Dock。
    from controllers.visual_controller import VisualController
    from views.visual_view import VisualView

    visual_controller = VisualController(device_svc)
    visual_view = VisualView(visual_controller)
    # 存入元素库要写 ElementModel；存完让元素库页立刻刷新（否则要手动搜一下）
    visual_view.set_element_model(element_model)
    visual_view.element_saved.connect(element_manager.filter_table)
    main_window.set_visualize_page(visual_view)
    # 动作卡片右键「在应用可视化中打开」→ 切页并挂回填目标
    action_card.visual_pick_requested.connect(main_window.open_visual_for_card)

    # 5. 帮助中心
    main_window.set_help_view(help_view)

    # 5.5 个人知识库（按项目记录差异点与踩坑，独立于帮助中心）
    main_window.set_knowledge_view(knowledge_view)

    # 6. ADB工具箱
    from views.adb_toolbox_view import AdbToolboxView
    from controllers.adb_toolbox_controller import AdbToolboxController

    adb_toolbox_view = AdbToolboxView()
    adb_toolbox_controller = AdbToolboxController(
        view=adb_toolbox_view,
        device_service=device_svc,
    )
    main_window.set_adb_toolbox_view(adb_toolbox_view)
    main_window.set_adb_toolbox_controller(adb_toolbox_controller)
    main_window.register_sub_view(adb_toolbox_view)

    # 执行状态 → 捕虫师风险管控
    exec_controller.execution_state_changed.connect(
        adb_toolbox_controller.set_main_running
    )
    # 执行状态 → 全局忙碌登记（数据包导出/导入据此判断能不能动）
    # 定时任务也走这个信号（task_controller 直接 emit），所以不用单独接
    exec_controller.execution_state_changed.connect(
        lambda running: (busy.set_busy(busy.KEY_EXECUTION, "自动化执行中")
                         if running else busy.clear_busy(busy.KEY_EXECUTION))
    )

    # ADB 工具箱日志 → 底部日志面板
    # 日志颜色是写死在 HTML 行内样式里的，切换主题后需要按新配色重新渲染，
    # 所以这里额外保留一份原始条目。面板已不限行数，这份缓存同步保留全量
    # （清理只发生在用户点「清空」时，见 MainWindow.clear_bottom_log）。
    main_window._bottom_log_entries = []

    def append_bottom_log(text: str):
        if hasattr(main_window, "_bottom_log_text") and main_window._bottom_log_text:
            # 行首统一加时间戳：缓存里也存带时间戳的版本，切主题重渲染后不丢。
            # 只在此处加（ADB / 语音 / 性能事件都汇到这一个入口），避免多层重复。
            text = log_colors.stamp(text)
            main_window._bottom_log_entries.append(text)
            # 当前若在底部面板看 Crash / ANR，只缓存日志，不打断当前内容
            if main_window._bottom_panel_kind != "log":
                return
            main_window._bottom_log_text.append(log_colors.recolor(text))
            # 滚到底，让最新一行可见
            sb = main_window._bottom_log_text.verticalScrollBar()
            sb.setValue(sb.maximum())

    adb_toolbox_controller.log_emitted.connect(append_bottom_log)

    # 语音播报日志（播报成功/失败 + 回执验证结果）→ 底部日志面板
    # 与 ADB 工具箱日志共用同一条 append_bottom_log 落盘/渲染通道；
    # 语音日志桥在后台线程 emit，Qt 用 queued connection 投递回主线程。
    from utils import voice_log as _voice_log
    _voice_log.bus().message.connect(append_bottom_log)

    # Crash / ANR / 硬件信息 内容 → 底部日志区（内联展示，不再弹对话框）
    adb_toolbox_controller.crash_log_ready.connect(
        lambda text: main_window.set_bottom_panel_content("crash", text))
    adb_toolbox_controller.anr_log_ready.connect(
        lambda text: main_window.set_bottom_panel_content("anr", text))
    adb_toolbox_controller.device_info_ready.connect(
        lambda text: main_window.set_bottom_panel_content("device_info", text))

    # 7. 底部捕虫师日志面板
    from PyQt6.QtWidgets import (QWidget as _QW, QVBoxLayout as _QVL,
                                 QHBoxLayout as _QHL, QTextEdit as _QTE,
                                 QLabel as _QL, QPushButton as _QPB)
    from PyQt6.QtGui import QFont as _QFont

    bottom_log_widget = _QW()
    bottom_log_widget.setObjectName("BottomLogPanel")
    bl_layout = _QVL(bottom_log_widget)
    bl_layout.setContentsMargins(10, 6, 10, 10)
    bl_layout.setSpacing(4)

    # 标题行：标题 + 右侧「清空」按钮（只在虫师日志模式下显示，见 show_bottom_panel）
    bl_title_row = _QHL()
    bl_title_row.setContentsMargins(0, 0, 0, 0)
    bl_title_row.setSpacing(6)

    bl_title = _QL("🐞 虫师日志")
    bl_title.setObjectName("BottomLogTitle")
    bl_title_row.addWidget(bl_title)
    bl_title_row.addStretch()

    bl_clear_btn = _QPB("清空")
    bl_clear_btn.setObjectName("BottomLogClearBtn")
    # 不要给按钮写死高度：它一旦高过标题文字，整行就被撑高，日志区跟着矮一截
    # （迷你模式下底部面板本来就只有 ~180px，实测写死 22px 会吃掉 9px）。
    # 高度交给样式表按 11px 字号自然算，正好与 13px 的标题同高。
    bl_clear_btn.setToolTip("清空虫师日志")
    bl_clear_btn.clicked.connect(main_window.clear_bottom_log)
    bl_title_row.addWidget(bl_clear_btn)

    # 标题行包一层 widget：执行日志自带筛选/搜索/统计栏，不需要再挂一行标题，
    # 整行（含与内容区之间的间距）都要能一起隐藏
    bl_title_row_widget = _QW()
    bl_title_row_widget.setLayout(bl_title_row)
    bl_layout.addWidget(bl_title_row_widget)

    bottom_log_text = _QTE()
    bottom_log_text.setObjectName("BottomLogText")
    bottom_log_text.setReadOnly(True)
    bottom_log_text.setFont(_QFont("Consolas", 10))
    bottom_log_text.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    # 不限行数：多条用例连跑时要能回看整轮，中途的行不能被吞掉。
    # 想清理用标题行右侧的「清空」按钮。
    bottom_log_text.document().setMaximumBlockCount(0)

    # 内容容器：0 = 文本区（日志 / 硬件信息 / Crash / ANR），1 = 消息中心。
    # 之所以要换成堆叠容器而不是继续共用这个 QTextEdit：消息列表需要每行的
    # 动态动作按钮与右键菜单，纯文本控件做不到。
    from PyQt6.QtWidgets import QStackedWidget as _QSW
    from services.notification_service import NotificationService
    from views.notification_center_view import NotificationCenterView

    notification_service = NotificationService(main_window)
    notification_view = NotificationCenterView(notification_service, main_window)

    bottom_stack = _QSW()
    bottom_stack.setObjectName("BottomPanelStack")
    bottom_stack.addWidget(bottom_log_text)
    bottom_stack.addWidget(notification_view)
    bl_layout.addWidget(bottom_stack, 1)

    # 保存引用供后续使用
    main_window._bottom_log_text = bottom_log_text
    main_window._bottom_log_title = bl_title
    main_window._bottom_log_title_row = bl_title_row_widget
    main_window._bottom_log_clear_btn = bl_clear_btn
    main_window.set_bottom_log_placeholder(bottom_log_widget)
    main_window.set_bottom_panel_stack(bottom_stack, notification_view)
    main_window.set_notification_service(notification_service)

    # ---------- 系统托盘 + 最小化到托盘 ----------
    # 托盘图标/菜单/气泡 + 点 × 最小化到托盘（closeEvent 拦截）。
    # 托盘不可用时控制器退化为空操作，closeEvent 走正常退出。
    from views.tray_controller import TrayController
    tray_controller = TrayController(main_window, notification_service)
    main_window.set_tray_controller(tray_controller)
    # app.quit()（更新器接管 / 其他退出路径）先触发 aboutToQuit，这里设标志，
    # closeEvent 据此放行真正退出、不拦截（否则更新流程会关不掉窗口卡死）。
    app.aboutToQuit.connect(lambda: setattr(main_window, "_allow_quit", True))
    # 退出前把所有在跑的 ADB 指令收掉：池子是 QThreadPool，析构会等 runnable 结束；
    # 流式指令（logcat / 录屏）不主动停就永远不结束，会让整个进程卡在收尾退不掉
    # —— 进程不退出，安装目录里的 虫师.exe 就一直被锁，自动更新必然失败。
    app.aboutToQuit.connect(adb_toolbox_controller.pool.stop_all)

    # ---------- 消息中心接线 ----------
    # 纯新增：上方所有既有信号、弹窗与 toast 行为一律不动，消息中心只做留痕
    from controllers.notification_controller import NotificationController

    notification_controller = NotificationController(
        service=notification_service,
        main_window=main_window,
    )
    notification_view.action_triggered.connect(notification_controller.route)

    # 用例执行完成（用户手动触发；定时任务的收尾走 TaskController，不会重复）
    exec_controller.execution_finished.connect(
        notification_controller.on_execution_finished)
    # 定时任务执行结果 / 未能执行
    task_controller.task_finished.connect(notification_controller.on_task_finished)
    task_controller.task_skipped.connect(notification_controller.on_task_skipped)
    # ADB 长命令失败
    adb_toolbox_controller.pool.command_finished.connect(
        notification_controller.on_adb_command_finished)

    # ---------- 设备刷新 ----------
    last_devices = []
    # 首次刷新只建立基线，不产生「设备已连接」消息（否则每次启动都会冒一条）
    _device_baseline_ready = False
    # 后台刷新调度状态：同一时间只跑一个探测/连接任务，期间的新请求合并成一次重跑。
    # 设备探测与 u2.connect 可能要几秒，绝不能放在 GUI 线程里（切换页面会明显卡顿）。
    refresh_lock = threading.Lock()
    refresh_state = {"inflight": False, "pending": False}
    # 启动预扫与手动/轮询刷新共用同一把设备 IO 锁，避免并发 connect / adb 操作撞车
    device_io_lock = threading.Lock()
    refresh_signal = _DeviceScanSignal(main_window)

    def apply_device_list(devices):
        """设备列表到手之后更新界面与任务状态（**必须在 GUI 线程**）。

        设备探测与 u2.connect 已经在后台线程做完，这里只做轻量 UI 更新。
        """
        nonlocal last_devices, _device_baseline_ready
        if devices == last_devices:
            if not _device_baseline_ready:
                _device_baseline_ready = True
            return

        previous = last_devices
        main_window.update_device_list(devices)
        if devices:
            try:
                if not previous:
                    task_controller.reset_offline_tasks()
            except Exception:
                pass
        else:
            task_controller.mark_tasks_offline()
            # 通知工具箱清理残留任务
            try:
                adb_toolbox_controller.set_main_running(False)
            except Exception:
                pass
        last_devices = devices
        # 消息中心：设备增删留痕（纯新增，首次刷新只建基线）
        if _device_baseline_ready:
            notification_controller.on_devices_changed(previous, devices)
        else:
            _device_baseline_ready = True

    def _refresh_devices_worker():
        """后台线程：查设备列表并连第一台设备；只碰设备服务，不碰界面。"""
        while True:
            try:
                with device_io_lock:
                    devices = device_svc.get_devices()
                    if devices:
                        try:
                            device_svc.connect(devices[0])
                        except Exception as e:
                            logger.warning("刷新设备连接失败: %s: %s", type(e).__name__, e)
                    else:
                        try:
                            device_svc.disconnect()
                        except Exception:
                            pass
            except Exception as e:
                logger.warning("刷新设备失败: %s: %s", type(e).__name__, e)
                devices = []
            # 跨线程 emit 走队列投递，回到 GUI 线程再更新下拉框/状态栏
            refresh_signal.devices_ready.emit(devices)
            with refresh_lock:
                if refresh_state["pending"]:
                    refresh_state["pending"] = False
                    continue
                refresh_state["inflight"] = False
                return

    def refresh_devices():
        """异步刷新设备列表并重连（刷新按钮 / 设备变化通知都走这里）。

        原来的实现是在 GUI 线程同步跑 get_devices() + connect()（connect 里要推
        u2.jar、拉起 uiautomator，耗时一两秒甚至更久），期间切页面整个窗口都会卡住。
        现在把设备探测和连接丢到后台线程，GUI 只负责接收结果刷新界面。
        """
        with refresh_lock:
            if refresh_state["inflight"]:
                refresh_state["pending"] = True
                return
            refresh_state["inflight"] = True
        threading.Thread(
            target=_refresh_devices_worker,
            name="device-refresh",
            daemon=True,
        ).start()

    def _on_refresh_result(devices):
        try:
            apply_device_list(devices)
        except Exception as e:
            logger.warning("设备刷新结果处理失败: %s: %s", type(e).__name__, e)

    refresh_signal.devices_ready.connect(
        _on_refresh_result, Qt.ConnectionType.QueuedConnection)
    main_window.refresh_devices_signal.connect(refresh_devices)
    # ---------- 设备链路初始化：延后到主界面显示之后 + 放到后台线程 ----------
    # 这一段（adb start-server / 查设备 / u2 connect）全是同步阻塞调用：
    #   ensure_adb_server()  —— adb server 被强杀过时要把 daemon 重新拉起来，实测最长十几秒
    #   get_devices()+connect() —— 正常也要 ~2s（推 u2.jar、ping、拉起 uiautomator server）
    # 原来它们堵在 showMaximized() 之前，用户就得多等这么久才看到主界面 ——
    # 实测一次「adb 需冷启动」的启动：全程 13.7s，其中这一段占了 8.5s。
    #
    # 两个「为什么」：
    # 1. 为什么挪到界面显示之后：主界面先出来，设备下拉框晚一两秒填上。主窗口的初始
    #    状态本来就是「未检测到设备 / ○ 未连接设备」，与 update_device_list([]) 完全
    #    一致，所以这段空窗期没有任何视觉倒退。
    # 2. 为什么必须在后台线程：adb server 冷启动那十几秒若堵在 GUI 线程上，刚显示出来
    #    的主窗口会假死，Windows 超过 5 秒就会把它标成「无响应」并置灰，比多等一会儿
    #    还难看。结果一律通过信号投递回 GUI 线程再碰界面。
    #
    # 顺序与延后之前保持一致：start-server 拉稳 -> 查设备 -> 连 u2 -> 最后才挂长连接
    # （server 正在重建时 track-devices 会秒退，见 DeviceWatcher 注释）。
    # ensure_adb_server 那条「先拉稳 server 再查设备」的不变量也保住了：get_devices()
    # 仍排在它后面，只是换了个线程。
    scan_signal = _DeviceScanSignal(main_window)

    # 事件驱动：监听 adb 设备变化（track-devices 长连接）
    device_watcher = DeviceWatcher(get_adb_path())
    # devices_changed 的处理会碰界面，必须回到 GUI 线程；
    # 直接 connect(普通函数) 会在 watcher 线程里同步执行（详见 _UiSlot 注释）
    refresh_bridge = _UiSlot(refresh_devices, main_window)
    device_watcher.devices_changed.connect(refresh_bridge.run)
    # 长连接状态 -> 消息中心留痕。要连在 start() 之前，
    # 否则会漏掉启动后第一次 watcher_status
    device_watcher.watcher_status.connect(
        notification_controller.on_adb_watcher_status)
    # 失败原因（退出码 / stderr）写进 app_debug.log
    device_watcher.link_error.connect(
        lambda msg: logger.warning("track-devices: %s", msg))
    main_window._device_watcher = device_watcher      # 保引用防 GC
    main_window._device_refresh_bridge = refresh_bridge
    # 退出时停掉 watcher：它是 QThread，正式退出路径原先从没停过（只有截图脚本停了），
    # 线程一直活着会让退出收尾多一份卡住的风险
    def _stop_device_watcher():
        try:
            device_watcher.stop()
            device_watcher.wait(2000)
        except Exception:
            pass

    app.aboutToQuit.connect(_stop_device_watcher)

    # 兜底轮询：常开，不要依赖长连接"断开"来触发。
    #
    # 原实现只在 track-devices 长连接断开时才启用轮询，但「连接没断、只是 adb
    # 没推送变化」这条路径是漏的 —— 表现就是设备已经拔掉，下拉框和状态栏还停在
    # 旧设备 ID 上，一直不更新。所以改成无条件低频轮询：每次只是一次
    # `adb devices` 子进程（几十毫秒，get_devices 内部带 5 秒超时），
    # 换来几秒内 UI 状态一定收敛。长连接仍然是快路径。
    # 注：DeviceWatcher 已改为 2 秒轮询（见类注释），原 5 秒 fallback_timer 与它
    # 职责重叠，已移除 —— 设备变化由 watcher 轮询统一驱动。

    def _on_startup_scan(devices):
        """后台预扫结果落到界面（GUI 线程），随后才挂上设备变化监听。"""
        # 设备已经在后台线程里连好了，这里只更新界面
        apply_device_list(devices)
        # 设备变化监听（轮询 adb devices）排在这里启动：预扫完成后再监听，
        # 避免和预扫同时跑 adb devices 造成无谓的重复
        device_watcher.start()

    # 显式声明排队投递：预扫在后台线程里 emit，这里必须回到 GUI 线程再碰界面
    scan_signal.devices_ready.connect(_on_startup_scan, Qt.ConnectionType.QueuedConnection)

    def _start_device_link():
        """在后台线程里完成 adb server / 设备列表 / u2 连接（主界面显示后由定时器触发）。

        注意：这里不再刷启动封面进度。设备连接发生在主界面已经显示之后，
        而封面此刻已补满 100% 并在淡出，再去改它只会造成「进度条回退」的错觉
        （splash_update 对已关闭的封面是空操作，这里干脆不调）。
        """
        def _scan():
            try:
                # 与手动刷新串行，避免两边同时 get_devices/connect 互相干扰
                with device_io_lock:
                    # 先把 adb server 拉稳再查设备：强杀过 adb 之后第一次调用可能要十几秒，
                    # get_devices() 的 timeout=5 会把半启动的 server 子进程杀掉、留下坏状态，
                    # 此后 track-devices 每轮都撞上去秒退（详见 ensure_adb_server 的注释）
                    ensure_adb_server()
                    try:
                        devices = device_svc.get_devices()
                    except Exception as e:
                        logger.warning("启动预扫设备失败: %s: %s", type(e).__name__, e)
                        devices = []
                    if devices:
                        try:
                            device_svc.connect(devices[0])
                        except Exception as e:
                            logger.warning("启动预连设备失败: %s: %s", type(e).__name__, e)
                scan_signal.devices_ready.emit(devices)
            except Exception as e:
                logger.warning("启动预扫异常: %s: %s", type(e).__name__, e)
                scan_signal.devices_ready.emit([])

        threading.Thread(
            target=_scan, name="device-link-init", daemon=True).start()

    main_window.set_device_service(device_svc)

    # ---------- 元素验证功能 ----------
    def handle_verify_result(message):
        show_toast(main_window, message, duration=2000)

    def verify_element(elem_id):
        global _verify_thread, _verify_lock

        if not device_svc:
            show_toast(main_window, "⚠️ 设备服务未初始化", duration=2000)
            return

        elem = element_controller.get_element_by_id(elem_id)
        if not elem:
            show_toast(main_window, "⚠️ 元素不存在", duration=2000)
            return

        show_toast(main_window, "正在验证...", duration=1500)

        with _verify_lock:
            if _verify_thread is not None and _verify_thread.isRunning():
                _verify_thread.cancel()
                _verify_thread.quit()
                _verify_thread.wait()
            worker = VerifyWorker(device_svc.device, elem, None, device_svc)
            _verify_thread = worker

            def _on_verify_finished():
                global _verify_thread
                # 结束即释放：清全局引用（避免下次点到已删对象）+ 调度销毁
                if _verify_thread is worker:
                    _verify_thread = None
                worker.deleteLater()

            worker.result_ready.connect(handle_verify_result)
            worker.finished.connect(_on_verify_finished)
            worker.start()

    element_manager.verify_element_signal.connect(verify_element)

    def check_element_refs():
        """元素库「检查引用」：列出步骤里指向已删除元素的死引用，逐条修。

        只读 steps_data / elements_data，不需要设备；修完刷新表格。
        """
        rows = element_controller.find_broken_references()
        if not rows:
            show_toast(main_window, "没有发现失效的元素引用", duration=2000)
            return
        from views.dialogs.element_ref_check_dialog import ElementRefCheckDialog
        dlg = ElementRefCheckDialog(rows, element_controller, device_svc, main_window)
        dlg.exec()
        element_manager.filter_table()

    element_manager.check_refs_requested.connect(check_element_refs)

    # ---------- 应用主题（确保所有视图已注册） ----------
    # 等待主窗口所有视图设置完成后，应用当前主题
    QTimer.singleShot(100, lambda: main_window.apply_theme())
    perf_model = PerfModel()
    perf_view = PerfView()
    perf_controller = PerfController(
        perf_model=perf_model,
        perf_view=perf_view,
        device_service=device_svc,
        project_model=project_model,
        step_model=step_model,
        suite_model=suite_model,
        logs_view=logs_view,
    )
    perf_view.set_suite_model(suite_model)
    perf_view.set_project_model(project_model)
    # 设置页「清理缓存 → 性能历史数据」：统计与归档清理入口
    main_window.set_perf_stats_handler(
        lambda days: perf_model.prune_preview(days, Settings.get_output_dir()))
    main_window.set_perf_prune_handler(
        lambda days: perf_controller.prune_sessions(days))
    # ADB 工具箱执行 root/remount 成功后，性能页重探抓包能力
    adb_toolbox_controller.root_state_changed.connect(
        perf_controller.refresh_capture_capability)
    # 性能检测：退出时中断在录的录屏、停止抓包与旁路探针，避免 adb 子进程滞留
    app.aboutToQuit.connect(perf_controller.shutdown)
    # 自动化执行页增删套件后，即时同步到性能检测页的「场景化测试」套件下拉。
    # 两个页面共用一个 suite_model，但下拉框不会自动重读 —— 不接这条线就得重启虫师
    # 才能看到新套件（2026-10-10 用户反馈）。
    execute_view.suites_changed.connect(perf_view.refresh_suite_combo)

    # 挂到主窗口 index 8（替换原占位）
    main_window.set_perf_view(perf_view)
    main_window.register_sub_view(perf_view)

    # 性能工具卡片：堆转储 / 抓包（入口在性能检测页，能力已下沉到性能控制器，
    # 不再依赖 ADB 工具箱控制器）

    # ---------- 接口自动化 ----------
    # 与设备无关的纯 HTTP 模块：不依赖 device_service，独立数据文件 api_data.json
    api_model = ApiModel()
    api_view = ApiView(api_model)
    api_controller = ApiController(view=api_view, api_model=api_model,
                                   parent=main_window)

    # 挂到主窗口 index 7（替换原「功能开发中」占位页）
    main_window.set_api_view(api_view)
    main_window.register_sub_view(api_view)

    # ---------- 快捷键：等所有视图装配完，再注册一次 ----------
    # MainWindow.__init__ 里已经注册过一次，但那时 ADB 工具箱控制器 / 元素库回调 /
    # 性能检测视图都还没装配（分别在本文件 599 / 576 / 931 行才 set），apply_shortcuts
    # 里对应的 `if self._xxx:` 分支会整块跳过 —— 结果这三组共 15 条快捷键要等用户
    # 进一次设置并点「确定」才生效。这里补一次，让它们开箱即用。
    main_window.apply_shortcuts()


    # 消息中心：性能采集完成 / 阈值异常（纯新增）
    perf_controller.perf_finished.connect(notification_controller.on_perf_finished)
    perf_controller.perf_alert.connect(notification_controller.on_perf_alert)

    # 性能检测的启动测试结果 -> 底部「虫师日志」（不进自动化执行日志区）
    perf_controller.log_emitted.connect(append_bottom_log)

    # ---------- 语音播报 ----------
    from models.voice_model import VoiceModel
    from services.voice_service import get_voice_service
    from views.voice_view import VoiceView

    voice_model = VoiceModel()
    voice_service = get_voice_service()
    # 性能检测的「语音场景」（边播语音边采性能）也要用这份模型。
    # 控制器在前面已经建好了，这里补挂引用 —— 语音模型不依赖其它视图，早建晚挂都一样。
    perf_controller.voice_model = voice_model
    # 把持久化的播报配置（音色/语速/音量/输出设备）套到引擎上：
    # 用例里的「语音播报」步骤要用用户调好的这套配置，
    # 不能因为没打开过语音页就退回系统默认音色和扬声器。
    if voice_service.is_available():
        try:
            voice_service.apply_cfg(voice_model.settings)
        except Exception as e:
            print(f"[voice] 套用播报配置失败: {e}")

    # 语音页用的是独立的「语音用例」（voice_data.json），
    # 与自动化编辑页的用例互不影响，所以这里只给它模型和语音服务；
    # device_service 用于播报后抓车机 logcat 回执验证（不连设备就跳过）
    voice_view = VoiceView(model=voice_model, service=voice_service,
                           device_service=device_svc)
    main_window.set_voice_view(voice_view)

    def _refresh_automation_after_convert():
        """语音用例转成自动化用例后，让项目树与执行页立刻看到新节点。"""
        try:
            project_controller.view.refresh()
        except Exception:
            logger.warning("转换后刷新项目树失败", exc_info=True)
        try:
            if hasattr(execute_view, "refresh"):
                execute_view.refresh()
        except Exception:
            logger.warning("转换后刷新执行页失败", exc_info=True)

    voice_view.set_automation_models(project_model, step_model,
                                     _refresh_automation_after_convert)
    # 语音页保存/删除「语音套件」后，即时同步到性能检测页的「模式」下拉。
    # 那边只做展示（语音套件不能做场景化，见 perf_view._on_mode_changed）。
    voice_view.suites_changed.connect(perf_view.refresh_suite_combo)

    # ---------- 装配完成：统一刷一次主题 ----------
    # 到这里所有视图都装好了，把装配期跳过的那些 apply_theme 合并成这一次。
    # 这一步是启动里最重的收尾（遍历整棵控件树，约 0.9s），单独给一句文案。
    splash_update("正在整理界面…", 0.85)
    main_window.end_batch_assembly()

    # ---------- 检查更新（启动后台探测 + 菜单手动触发） ----------
    # 三条硬约束：
    # 1. 绝不拖慢启动：延后 4 秒、且在后台 daemon 线程里跑（启动路径刚从 13.7s 优化到 6.3s，
    #    不能再往里面塞同步网络请求）；
    # 2. 失败静默：公司网络访问不到 GitHub 是常态，只在 app_debug.log 里留痕，
    #    不弹框、不打断用户（手动点的时候才给反馈）；
    # 3. 碰界面的动作一律在 GUI 线程做（结果用信号排队投递回来）。
    update_signal = _UpdateCheckSignal(main_window)

    def _check_update(manual=False):
        if not update_check_enabled():
            if manual:
                # 手动点时必须给出可操作的答案，而不是"点了没反应"
                QMessageBox.information(
                    main_window, "检查更新",
                    "还没有配置更新仓库。\n\n"
                    "请把 services/update_service.py 里的 UPDATE_REPO 填成 "
                    "\"owner/repo\"，然后重新打包。")
            return
        if manual:
            show_toast(main_window, "正在检查更新…", duration=1500)
            main_window.set_update_action_enabled(False)

        def _work():
            result = check_for_update()
            update_signal.checked.emit((result, manual))

        threading.Thread(target=_work, name="update-check", daemon=True).start()

    # 托盘菜单「检查更新」入口：把手动检查挂到主窗口上，供 TrayController 调用
    main_window._check_update_manual = lambda: _check_update(manual=True)

    def _on_update_checked(payload):
        result, manual = payload
        main_window.set_update_action_enabled(True)
        if result.status == "update_available":
            # 有新版本就亮红点（不做"忽略此版本"那套 —— 已按需求去掉）
            main_window.set_update_available(True)
            if manual:
                from views.dialogs.update_dialog import (
                    UpdateAvailableDialog, ACTION_DOWNLOAD, ACTION_APPLY)
                action = UpdateAvailableDialog.ask(
                    result.info, main_window,
                    can_install=_can_auto_install,
                    already_staged=bool(_staged_now()))
                if action == ACTION_DOWNLOAD:
                    _download_and_install(result.info)
                elif action == ACTION_APPLY:
                    _apply_staged()
        elif manual:
            if result.status == "up_to_date":
                show_toast(main_window, f"已是最新版本 V{result.current_version}",
                           duration=2500)
            else:
                # 网络类错误本身就是完整提示（「网络异常，请稍后重试」），
                # 其余错误（限流 / HTTP 状态码）仍加前缀说明是哪一步出的问题
                err = result.error or "未知错误"
                if err.startswith("网络异常"):
                    show_toast(main_window, err, duration=3000)
                else:
                    show_toast(main_window, f"检查更新失败，{err}", duration=3000)

    # ---------- 自动更新：下载 -> 确认 -> 交给独立更新器 ----------
    # 更新器是安装目录外的一个独立进程（updater.exe，随更新包分发），
    # 因为 Windows 下正在运行的 exe 和已映射的 DLL 既不能删也不能覆盖 —— 只能由
    # "另一个进程"在我们退出后动手。它会把 _internal 与 exe 换掉、保留 data/，失败能回滚。
    _can_auto_install = bool(getattr(sys, "frozen", False))   # 开发模式没有"安装目录"，不提供

    def _staged_now() -> str:
        """上次已下载解压好、但用户点了「稍后」的更新包。"""
        try:
            return pending_staged()
        except Exception as e:
            logger.warning("检查暂存更新失败: %s: %s", type(e).__name__, e)
            return ""

    def _launch_updater_and_quit(staging: str) -> bool:
        updater = updater_exe_in(staging)
        if not os.path.isfile(updater):
            ErrorDialog.show_error(main_window, "更新失败",
                                   f"更新器不存在：\n{updater}")
            return False
        install_dir = get_app_dir()
        args = ["--src", staging, "--dst", install_dir, "--pid", str(os.getpid())]
        logger.info("启动更新器：%s %s", updater, args)
        if not QProcess.startDetached(updater, args, install_dir):
            ErrorDialog.show_error(main_window, "更新失败",
                                   f"无法启动更新器：\n{updater}")
            return False
        # 退出自己：更新器会等这个进程真正结束再动文件
        QTimer.singleShot(300, app.quit)
        return True

    def _confirm_and_apply(staging: str, version: str) -> None:
        from views.dialogs.update_dialog import UpdateReadyDialog
        if not UpdateReadyDialog.ask(version, main_window):
            show_toast(main_window,
                       "更新包已保留，下次点「检查更新」可直接重启生效",
                       duration=4000)
            return
        _launch_updater_and_quit(staging)

    def _apply_staged() -> None:
        staging = _staged_now()
        if not staging:
            show_toast(main_window, "没有已下载好的更新包", duration=2500)
            return
        version = os.path.basename(staging)
        _confirm_and_apply(staging, version)

    def _download_and_install(info) -> None:
        from views.dialogs.update_progress_dialog import UpdateProgressDialog
        dlg = UpdateProgressDialog(info, main_window)
        if not dlg.exec_and_prepare():
            if dlg.error:
                ErrorDialog.show_error(
                    main_window, "更新失败",
                    f"{dlg.error}\n\n你也可以点「打开 Release 页面」手动下载。")
            return
        _confirm_and_apply(dlg.staging, info.version)

    # 显式排队投递：检查在后台线程里 emit，这里必须回到 GUI 线程再碰界面
    update_signal.checked.connect(_on_update_checked, Qt.ConnectionType.QueuedConnection)
    main_window.check_update_requested.connect(lambda: _check_update(manual=True))

    # ---------- 启动 ----------
    # 最后一步：把进度补到 100%，等进度条真正走完（见 SplashWindow.finish），
    # 再让封面淡出。之前是「更新到 62% 就 showMaximized + 立刻淡出」，
    # 用户看到的是「进度条没到头，首页已经打开」——所以这里必须走 finish()。
    splash_update("即将就绪…", 1.0)
    # 主窗口等封面**完全关闭后**再显示（on_done）：启动时把主窗口提前露在
    # 封面四周，Windows 会先按「最大化前的普通几何」挂一次任务栏，底部
    # 状态栏被任务栏压住；等封面关闭后再 showMaximized，窗口已完成布局，
    # 底部栏直接就在任务栏上方。
    # 显示前把几何预设成屏幕可用区：Windows 上 showMaximized() 偶尔会先闪一帧
    # 普通尺寸，几何已经是全屏就看不出来「先变小再全屏」。
    _screen = main_window.screen() or QApplication.primaryScreen()
    if _screen is not None:
        main_window.setGeometry(_screen.availableGeometry())
    splash_close(on_done=main_window.showMaximized)
    # 设备链路（adb server / 设备列表 / u2 连接）等界面显示后再在后台线程里做，
    # 别让它堵在进入主界面的路上 —— 详见 _start_device_link 上方的注释
    QTimer.singleShot(60, _start_device_link)
    # 检查更新排在最晚：既不阻塞启动，也不跟设备初始化抢网络/CPU
    QTimer.singleShot(4000, lambda: _check_update(manual=False))
    # 清掉上次更新留下的暂存残留（正在等重启生效的那一份要保留）；
    # 删目录是纯 IO，放后台线程，别在 GUI 线程里等
    QTimer.singleShot(7000, lambda: threading.Thread(
        target=lambda: cleanup_staging(_staged_now()),
        name="update-staging-cleanup", daemon=True).start())
    _startup_notes = []
    if _dup_id_fixes:
        _startup_notes.append(f"修复 {len(_dup_id_fixes)} 个 id 重复的节点")
    if _gc_stat['steps'] or _gc_stat['keys'] or _gc_stat['suite_refs']:
        _freed = _gc_stat['freed']
        _freed_text = (f"{_freed / 1024 / 1024:.1f} MB" if _freed >= 1024 * 1024
                       else f"{_freed / 1024:.0f} KB")
        _startup_notes.append(f"回收 {_gc_stat['steps']} 个无用步骤（省下 {_freed_text}）")
    if _startup_notes:
        suffix = "" if _IS_FROZEN else "（详见 app_debug.log）"
        show_toast(
            main_window,
            "启动自愈：" + "；".join(_startup_notes) + suffix,
            duration=5000,
        )
    sys.exit(app.exec())


# ---------- 单实例保护 ----------
# 同一台机器只允许开一个虫师。1.4.0 加了「点 × 最小化到托盘」之后，很容易出现
# 「托盘里藏着一个 + 又开一个」——两个实例都会锁安装目录里的 虫师.exe，自动更新
# 必然失败（2026-10-10 实测：连续失败三次，全是这个原因）。
# 互斥体句柄必须活到进程结束，所以存在模块级全局里（句柄一关锁就没了）。
_SINGLE_INSTANCE_MUTEX = None

# 单实例诊断日志：发布版不写 app_debug.log，这个文件落在 %TEMP%，出问题时让用户发回来。
_SINGLE_INSTANCE_LOG = os.path.join(
    os.environ.get("TEMP") or os.environ.get("TMP") or os.path.expanduser("~"),
    "chongshi_single_instance.log")


def _list_chongshi_processes():
    """当前会话里所有「虫师.exe」的 pid:名称（诊断互斥体被谁占着）。"""
    if sys.platform != "win32":
        return []
    try:
        import ctypes
        from ctypes import wintypes

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k32.Process32FirstW.argtypes = [wintypes.HANDLE,
                                        ctypes.POINTER(PROCESSENTRY32W)]
        k32.Process32NextW.argtypes = [wintypes.HANDLE,
                                       ctypes.POINTER(PROCESSENTRY32W)]
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)      # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return []
        out = []
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        try:
            ok = k32.Process32FirstW(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.lower() in ("虫师.exe", "虫师"):
                    out.append(f"{entry.th32ProcessID}:{entry.szExeFile}")
                ok = k32.Process32NextW(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
        return out
    except Exception:
        return []


def _log_single_instance(message: str):
    """把单实例判定结果追加到 %TEMP%\\chongshi_single_instance.log（失败静默）。"""
    try:
        from datetime import datetime
        path = _SINGLE_INSTANCE_LOG
        try:
            if os.path.getsize(path) > 512 * 1024:
                os.replace(path, path + ".1")
        except OSError:
            pass
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} pid={os.getpid()} "
                    f"exe={os.path.basename(sys.executable)} {message} "
                    f"chongshi_procs={_list_chongshi_processes()}\n")
    except Exception:
        pass


def _find_existing_chongshi_window() -> bool:
    """检测是否已有「虫师」主窗口（含没有单实例锁的旧版本）。

    为什么还需要这一步：老版本可能没有互斥体保护；此时新实例会正常启动，
    启动封面就叠在旧实例的主窗口上，看起来像「启动画面和主界面同时出现」。

    只认**进程本身也是虫师**的窗口：资源管理器打开安装目录时，窗口标题是
    「虫师 - 文件资源管理器」，光看标题会把 Explorer 误判成虫师（2026-11-09
    实测：用户双击 exe 时资源管理器正停在安装目录，反复弹「已在运行」）。
    所以先排除 Explorer 的窗口类，再校验窗口所属进程的 exe 名。
    任何异常一律返回 False（不能反过来挡住启动）。
    """
    if sys.platform != "win32":
        return False
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL,
                                         wintypes.DWORD]
        kernel32.QueryFullProcessImageNameW.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
            ctypes.POINTER(wintypes.DWORD)]
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR,
                                        ctypes.c_int]

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        # 资源管理器的文件窗口类：即使 exe 查不到也先靠它排掉
        EXPLORER_CLASSES = {"CabinetWClass", "ExploreWClass"}
        # 只认当前程序的 exe（打包=虫师.exe，开发=python.exe）和打包名
        own_exe = os.path.basename(sys.executable).lower()
        accepted_exes = {own_exe, "虫师.exe"}

        found = []
        WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND,
                                         wintypes.LPARAM)
        own_pid = os.getpid()

        def _class_name(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, buf, 256)
            return buf.value or ""

        def _owner_exe(pid_value):
            handle = kernel32.OpenProcess(
                PROCESS_QUERY_LIMITED_INFORMATION, False, pid_value)
            if not handle:
                return ""
            try:
                size = wintypes.DWORD(1024)
                buf = ctypes.create_unicode_buffer(size.value)
                if kernel32.QueryFullProcessImageNameW(
                        handle, 0, buf, ctypes.byref(size)):
                    return os.path.basename(buf.value).lower()
                return ""
            finally:
                kernel32.CloseHandle(handle)

        def _cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            title = (buf.value or "").strip()
            if not (title == "虫师" or title.startswith("虫师 -")):
                return True
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            if pid.value == own_pid:
                return True

            cls = _class_name(hwnd)
            exe = _owner_exe(pid.value)
            # Explorer 打开安装目录时标题就是「虫师 - 文件资源管理器」，
            # 不能把它当成虫师实例；查不到进程时也保守跳过（宁可放行）。
            if cls in EXPLORER_CLASSES or not exe or exe not in accepted_exes:
                _log_single_instance(
                    f"window_ignored pid={pid.value} exe={exe or '?'} "
                    f"class={cls} title={title!r}")
                return True
            found.append((hwnd, pid.value, title, exe))
            return False

        user32.EnumWindows(WNDENUMPROC(_cb), 0)
        if found:
            _hwnd, _pid, _title, _exe = found[0]
            _log_single_instance(
                f"window_found pid={_pid} exe={_exe} title={_title!r}")
        return bool(found)
    except Exception:
        return False


def _acquire_single_instance(
        retry_seconds: float = 3.0,
        mutex_name: str = "Local\\ChongshiSingleInstance") -> bool:
    """拿到单实例锁返回 True；已有实例在跑返回 False。

    退出时窗口和托盘图标会先消失，但 ADB / 线程收尾还要几秒，互斥体在这段时间里
    仍然被占着。用户看到界面没了就立刻再点一次快捷方式，就会误判「已在运行」。
    所以拿到 ERROR_ALREADY_EXISTS 后先重试一段时间（默认 3 秒，与 ADB 池收尾
    上限一致），旧进程退干净就能正常启动，不用弹框。

    非 Windows、或任何异常一律放行 —— 这个检查只是体验优化，绝不能反过来
    挡住用户启动。
    """
    global _SINGLE_INSTANCE_MUTEX
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        from ctypes import wintypes
        ERROR_ALREADY_EXISTS = 183
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL,
                                          wintypes.LPCWSTR]
        deadline = time.monotonic() + max(0.0, float(retry_seconds))
        first = True
        while True:
            # Local\ 前缀：每个登录会话一把锁，多用户 / 远程桌面下互不干扰
            handle = kernel32.CreateMutexW(None, False, mutex_name)
            err = ctypes.get_last_error()
            if not handle:
                _log_single_instance("mutex=create_failed")
                return True
            if err != ERROR_ALREADY_EXISTS:
                _SINGLE_INSTANCE_MUTEX = handle    # 保引用，别让句柄被回收
                _log_single_instance("mutex=acquired")
                return True
            kernel32.CloseHandle(handle)
            if first:
                _log_single_instance(f"mutex=busy retry {retry_seconds:g}s")
                first = False
            if time.monotonic() >= deadline:
                _log_single_instance("mutex=busy timeout")
                return False
            time.sleep(0.2)
    except Exception:
        return True


def _warn_already_running():
    """第二个实例：用原生弹框提示（此时还没建 QApplication，也不该为这个去建）。"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(
            None,
            "虫师已在运行。\n\n"
            "请先看系统托盘；如果托盘里也没有，\n"
            "请在任务管理器结束「虫师.exe」后重新启动。",
            "虫师", 0x40)          # MB_ICONINFORMATION
    except Exception:
        pass


if __name__ == "__main__":
    # ---------- 单实例检查排在最前面：第二个实例直接退出，不加载任何重活 ----------
    # 互斥体先重试几秒：退出收尾期间窗口/托盘已消失、锁还没释放，立刻重启会误判。
    if not _acquire_single_instance():
        _log_single_instance("blocked_by_mutex")
        _warn_already_running()
        sys.exit(0)
    if _find_existing_chongshi_window():
        # 可能是上一个进程正在销毁的窗口（进程退出瞬间仍可被 EnumWindows 看到），
        # 等一拍再确认一次，避免把「正在关闭」误判成「已经在运行」。
        time.sleep(0.4)
        if _find_existing_chongshi_window():
            _log_single_instance("blocked_by_window")
            _warn_already_running()
            sys.exit(0)
        _log_single_instance("window_vanished_continue")

    # GUI presence lock：MCP 用它判断虫师界面是否在跑。
    # 拿不到锁不阻断启动（Windows 还有命名互斥量兜底），但 MCP 会按只读处理。
    if not GuiPresence.acquire():
        logger.warning("[gui_presence] 获取 data/gui.lock 失败，MCP 将依赖 Windows 互斥量兜底")

    # ---------- 先弹启动封面，再让后面那些重活开始 ----------
    # 说明：main.py 顶层的 import（PyQt6、uiautomator2、views.* …）在进入这个块
    # 之前就已经执行完了，所以这里做不到「封面早于顶层 import」。
    # 这里能做的是：QApplication 一建好就立刻把自绘封面画出来，让封面尽早出现；
    # 之后 main() 里的模型初始化 / 主窗口构建（几秒）由封面盖住。
    # main() 复用这里的 app（_APP），封面也靠 splash_show 的幂等保护不会重复建。
    try:
        from PyQt6.QtWidgets import QApplication as _QApplication
        _apply_dpi_rounding_policy()
        _APP = _QApplication(sys.argv)
        _boot_base = (sys._MEIPASS if getattr(sys, "frozen", False)
                      else os.path.dirname(os.path.abspath(__file__)))
        splash_show(os.path.join(_boot_base, "resources", "images", "splash.png"))
        splash_update("正在加载数据…", 0.15)
        _flush_splash()
    except Exception as _e:
        # 封面失败绝不能挡住应用启动，交给 main() 里的兜底逻辑正常往下走
        print(f"[splash] 提前创建启动封面失败：{type(_e).__name__}: {_e}")

    main()