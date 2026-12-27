# views/element_manager_view.py
import qtawesome as qta
from PyQt6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QTableWidget, QToolButton,
                             QTableWidgetItem, QPushButton, QLineEdit, QComboBox,
                             QHeaderView, QAbstractItemView, QMessageBox,
                             QFileDialog, QDialog, QFormLayout, QDialogButtonBox,
                             QGridLayout, QLabel, QMenu, QFrame, QGraphicsDropShadowEffect)
from PyQt6.QtCore import Qt, pyqtSignal, QSize, QThread
from PyQt6.QtGui import QIcon, QFont, QAction, QColor
from models.element_model import ElementModel, Element, LOC_TYPES
from utils import element_table
from utils.icons import (menu_icon, MENU_PRIMARY,
                         MENU_CONFIG, MENU_DANGER)
from utils.android_packages import SYSTEM_UI_PACKAGES
from utils.toast import show_toast
from utils.dialogs import ConfirmDeleteDialog, ErrorDialog, WarningDialog, make_separator
from utils.theme import Theme, ThemeMode
from utils.btn_gradients import danger_btn
from utils.settings import Settings, THEME_MODE_DARK
from views.dialogs.image_crop_dialog import ImageCropDialog
from utils.ui_tree import suggest_element_name, parse_xml, locator_exists


class _ElementImportWorker(QThread):
    """后台导入元素表格：读 xlsx / 解析 / 批量 upsert 不占界面线程。"""
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(dict)
    failed = pyqtSignal(str)

    def __init__(self, model, file_path, parent=None):
        super().__init__(parent)
        self._model = model
        self._file_path = file_path

    def run(self):
        try:
            from services.element_import import import_elements_file
            result = import_elements_file(
                self._model, self._file_path,
                progress=lambda d, t, text: self.progress.emit(d, t, text))
            self.finished_ok.emit(result)
        except Exception as e:
            self.failed.emit(str(e) or type(e).__name__)


class ElementManagerView(QWidget):
    element_changed = pyqtSignal()
    verify_element_signal = pyqtSignal(str)
    check_refs_requested = pyqtSignal()      # 顶部「检查引用」按钮
    _scrape_result = pyqtSignal(list, str, str)  # (elements, error, current_app)
    _verify_result = pyqtSignal(dict, str)       # (状态表, 错误)：批量校验回投 GUI

    def __init__(self, element_model: ElementModel, parent=None):
        super().__init__(parent)
        self.setObjectName("ElementManagerView")
        self.element_model = element_model
        self.device_service = None  # 由 main.py 注入，抓取界面用
        # 批量校验结果：key = 元素 id|定位方式|定位值（定位值一改，旧结果自动失效）
        self._verify_status = {}
        self._scrape_result.connect(self._on_scrape_result)
        self._verify_result.connect(self._on_verify_result)
        self.setup_ui()
        self.load_data()
        # 应用主题（由主窗口调用，但这里确保初始化时也应用）
        self.apply_theme()

    def set_device_service(self, service):
        """注入设备服务（抓取当前界面需要 uiautomator2 的 device）"""
        self.device_service = service

    def apply_theme(self, theme_mode: ThemeMode = None):
        """应用主题到视图"""
        import os as _os
        if theme_mode is None:
            theme_mode = ThemeMode.DARK if Settings.get_theme_mode() == THEME_MODE_DARK else ThemeMode.LIGHT
        is_dark = (theme_mode == ThemeMode.DARK)

        # 应用整体主题样式
        Theme.apply_theme_to_widget(self, theme_mode)
        # 顶部「删除」：危险红渐变实心按钮（与钴蓝主按钮同一套立体感，
        # 覆盖 ElementManagerView 通用 QPushButton 的蓝色模板）
        db = danger_btn(is_dark)
        self.delete_btn.setStyleSheet(f"""
            QPushButton {{
                background: {db['bg']};
                color: white;
                border: 1px solid {db['border']};
                border-radius: 6px;
                padding: 5px 12px;
                font-weight: 500;
                min-width: 64px;
            }}
            QPushButton:hover {{ background: {db['hover']}; }}
            QPushButton:pressed {{ background: {db['pressed']}; }}
            QPushButton:disabled {{
                background-color: {db['disabled_bg']};
                color: {db['disabled_fg']};
                border-color: {db['disabled_border']};
            }}
        """)
        from utils.empty_state import sync_empty_hint
        sync_empty_hint(self.placeholder_empty, theme_mode == ThemeMode.DARK)
        sync_empty_hint(self.placeholder_search_empty, theme_mode == ThemeMode.DARK)

        # 检查是否有壁纸（亮色和暗色都需要处理半透明）
        has_wp = False
        try:
            wp_path = Settings.get_wallpaper_path()
            has_wp = bool(wp_path and _os.path.exists(wp_path))
        except Exception:
            has_wp = False

        # 有壁纸：给表格单独套一层半透明 QSS（参考项目树的处理）
        if has_wp:
            if is_dark:
                table_bg = "rgba(50, 50, 50, 0.85)"  # #323232 的半透明
                grid_color = "#555"
                item_color = "#eee"
                sel_bg = "rgba(30, 58, 95, 0.9)"  # #1e3a5f 半透明
                sel_color = "#eee"
                corner_border = "#555"
            else:
                table_bg = "rgba(232, 234, 237, 0.85)"  # #e8eaed 的半透明
                grid_color = "#d0d0d0"
                item_color = "black"
                sel_bg = "rgba(227, 242, 253, 0.9)"  # #e3f2fd 半透明
                sel_color = "black"
                corner_border = "#d0d0d0"

            self.table.setStyleSheet(f"""
                QTableWidget {{
                    background-color: {table_bg};
                    gridline-color: {grid_color};
                    border: none;
                }}
                QTableWidget::item {{
                    background-color: {table_bg};
                    color: {item_color};
                    border: none;
                }}
                QTableWidget::item:selected {{
                    background-color: {sel_bg};
                    color: {sel_color};
                }}
                QTableCornerButton::section {{
                    background-color: {table_bg};
                    border: 1px solid {corner_border};
                }}
            """)
        else:
            # 清掉 table 的独立样式，让 Theme 里的 QSS 生效
            self.table.setStyleSheet("")

        # 根据主题设置表头样式（同时应用于水平和垂直表头）
        if is_dark:
            if has_wp:
                header_style = """
                    QHeaderView::section {
                        background-color: rgba(58, 58, 58, 0.85);
                        color: #eee;
                        border: 1px solid #555;
                        padding: 4px;
                        font-weight: bold;
                    }
                """
            else:
                header_style = """
                    QHeaderView::section {
                        background-color: #3a3a3a;
                        color: #eee;
                        border: 1px solid #555;
                        padding: 4px;
                        font-weight: bold;
                    }
                """
        else:
            if has_wp:
                header_style = """
                    QHeaderView::section {
                        background-color: rgba(232, 234, 237, 0.85);
                        color: #333333;
                        border: none;
                        border-bottom: 1px solid #d0d0d0;
                        border-right: 1px solid #d0d0d0;
                        padding: 4px;
                        font-weight: bold;
                    }
                """
            else:
                header_style = """
                    QHeaderView::section {
                        background-color: #e8eaed;
                        color: #333333;
                        border: none;
                        border-bottom: 1px solid #d0d0d0;
                        border-right: 1px solid #d0d0d0;
                        padding: 4px;
                        font-weight: bold;
                    }
                """
        self.table.horizontalHeader().setStyleSheet(header_style)
        self.table.verticalHeader().setStyleSheet(header_style)

    def _sync_more_actions(self):
        """弹出前同步可用性：导出要有选中行才亮。"""
        self.import_action.setEnabled(self.import_btn.isEnabled())
        self.export_action.setEnabled(self.export_btn.isEnabled())

    def setup_ui(self):
        main_layout = QVBoxLayout(self)

        toolbar_layout = QHBoxLayout()

        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("搜索元素名称...")
        self.search_input.setFocusPolicy(Qt.FocusPolicy.ClickFocus)
        self.search_input.textChanged.connect(self.filter_table)

        self.app_combo = QComboBox()
        from utils.widget_helpers import prepare_combo_view
        prepare_combo_view(self.app_combo)
        self.app_combo.addItem("全部应用")
        self.app_combo.currentTextChanged.connect(self.filter_table)
        # 禁用焦点，避免打开页面时自动聚焦到它
        self.app_combo.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        toolbar_layout.addWidget(self.search_input)
        toolbar_layout.addWidget(self.app_combo)

        # 抓取当前界面：一键 dump 设备 UI 树，勾选批量入库（省去手敲定位值）
        self.scrape_btn = QPushButton("抓取界面")
        self.scrape_btn.setIcon(qta.icon('fa6s.magnifying-glass-chart', color='white'))
        self.scrape_btn.setToolTip(
            "连接设备后，抓取当前屏幕的界面元素，勾选需要的批量入库，"
            "自动填好定位方式和定位值")
        self.scrape_btn.clicked.connect(self._on_scrape)
        toolbar_layout.addWidget(self.scrape_btn)

        self.add_btn = QPushButton("创建")
        self.add_btn.setIcon(qta.icon('fa6s.plus', color='white'))
        self.add_btn.clicked.connect(self._on_add)
        # 按钮样式由主题控制

        self.edit_btn = QPushButton("编辑")
        self.edit_btn.setIcon(QIcon())
        self.edit_btn.setEnabled(False)
        self.edit_btn.clicked.connect(self._on_edit)

        self.delete_btn = QPushButton("删除")
        self.delete_btn.setIcon(QIcon())
        self.delete_btn.setEnabled(False)
        self.delete_btn.clicked.connect(self._on_delete)

        self.import_btn = QPushButton("导入")
        self.import_btn.setIcon(qta.icon('fa6s.file-import', color='white'))
        self.import_btn.clicked.connect(self._on_import)

        self.export_btn = QPushButton("导出")
        self.export_btn.setIcon(QIcon())
        self.export_btn.setEnabled(False)
        self.export_btn.clicked.connect(self._on_export)

        # 导入 / 导出属低频操作，收进「更多」菜单。
        # 原来这一行平铺 8 个控件，最小宽度被顶到 997 —— 1366×768@150% 时
        # 页面可用宽只有 814，右侧按钮会被挤出屏幕。收进菜单后约 700。
        # 按钮对象本身保留（可用性由选中状态控制），只是不参与这一行的布局。
        self.import_btn.setParent(self)
        self.export_btn.setParent(self)
        self.import_btn.setVisible(False)
        self.export_btn.setVisible(False)

        # 与自动化执行页同一个 helper：文案带「▾」，点开在按钮下方弹出
        # 引用检查：扫出「步骤引用了已删除元素」的死引用。只读两个 JSON，不用连设备。
        # 这类步骤执行时会直接报「元素ID 已失效」，所以值得有个汇总入口。
        self.ref_check_btn = QPushButton("检查引用")
        self.ref_check_btn.setToolTip(
            "找出引用了已删除元素的步骤：可以逐条重新拾取定位，或直接解除引用")
        self.ref_check_btn.clicked.connect(self.check_refs_requested.emit)
        toolbar_layout.addWidget(self.ref_check_btn)

        from utils.more_button import make_more_button
        self.more_btn, self._more_menu = make_more_button(
            self, "导入元素 / 导出元素")
        self.import_action = self._more_menu.addAction(
            menu_icon('fa6s.file-import', MENU_PRIMARY), "导入元素")
        self.import_action.triggered.connect(self._on_import)
        self.export_action = self._more_menu.addAction(
            menu_icon('fa6s.file-export', MENU_PRIMARY), "导出元素")
        self.export_action.triggered.connect(self._on_export)
        # 弹层出现前同步可用性（导出要有选中行才亮）
        self._more_menu.aboutToShow.connect(self._sync_more_actions)

        # 工具栏按钮统一高度：带图标的「创建」比不带图标的「编辑/删除/更多」
        # 天然高 1px（图标把 sizeHint 撑高），并排看着不齐（2026-10-30 反馈）
        for _btn in (self.scrape_btn, self.add_btn, self.edit_btn,
                     self.delete_btn, self.ref_check_btn, self.more_btn):
            _btn.setFixedHeight(28)

        toolbar_layout.addStretch()
        toolbar_layout.addWidget(self.add_btn)
        toolbar_layout.addWidget(self.edit_btn)
        toolbar_layout.addWidget(self.delete_btn)
        toolbar_layout.addWidget(self.more_btn)

        main_layout.addLayout(toolbar_layout)

        # table_container：无圆角，避免影响表格
        table_container = QWidget()
        table_container.setStyleSheet("background: transparent; border-radius: 0px;")
        table_layout = QGridLayout(table_container)
        table_layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget()
        self.table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.setColumnCount(6)      # 最后一列是「状态」：批量校验结果
        self.table.setHorizontalHeaderLabels(["所属应用", "所属模块", "名称", "定位方式", "定位值", "状态"])

        header_font = QFont()
        header_font.setBold(True)
        self.table.horizontalHeader().setFont(header_font)

        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Interactive)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.setColumnWidth(5, 88)

        self.table.setColumnWidth(0, 100)
        self.table.setColumnWidth(1, 100)
        self.table.setColumnWidth(2, 250)
        self.table.setColumnWidth(3, 80)

        vheader = self.table.verticalHeader()
        vheader.setDefaultAlignment(Qt.AlignmentFlag.AlignCenter)
        vheader.setMinimumWidth(40)
        vheader.setDefaultSectionSize(28)

        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._on_selection_changed)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_context_menu)

        table_layout.addWidget(self.table, 0, 0)

        # 文案跟着工具栏按钮走：按钮叫「创建」，提示里就别再说「新增」
        from utils.empty_state import make_empty_hint
        self.placeholder_empty = make_empty_hint("暂未添加元素，点击「创建」添加一条")
        table_layout.addWidget(self.placeholder_empty, 0, 0)

        self.placeholder_search_empty = make_empty_hint("未找到匹配的元素")
        table_layout.addWidget(self.placeholder_search_empty, 0, 0)

        main_layout.addWidget(table_container)

        self._update_app_combo()

    def _update_app_combo(self):
        apps = self.element_model.get_all_apps()
        current_text = self.app_combo.currentText()
        self.app_combo.clear()
        self.app_combo.addItem("全部应用")
        self.app_combo.addItems(apps)
        if current_text in apps:
            self.app_combo.setCurrentText(current_text)

    def load_data(self, filter_text="", filter_app=""):
        all_elements = self.element_model.get_elements()
        filtered_elements = all_elements
        if filter_text:
            filtered_elements = [e for e in filtered_elements if filter_text.lower() in e.name.lower()]
        if filter_app and filter_app != "全部应用":
            filtered_elements = [e for e in filtered_elements if e.app == filter_app]

        if not all_elements:
            self.placeholder_empty.show()
            self.placeholder_search_empty.hide()
            self.table.hide()
            self.export_btn.setEnabled(False)
            self.export_btn.setIcon(QIcon())
        elif not filtered_elements:
            self.placeholder_empty.hide()
            self.placeholder_search_empty.show()
            self.table.hide()
            self.export_btn.setEnabled(True)
            self.export_btn.setIcon(qta.icon('fa6s.file-export', color='white'))
        else:
            self.placeholder_empty.hide()
            self.placeholder_search_empty.hide()
            self.table.show()
            self.export_btn.setEnabled(True)
            self.export_btn.setIcon(qta.icon('fa6s.file-export', color='white'))

        self.table.setRowCount(len(filtered_elements))
        for row, elem in enumerate(filtered_elements):
            item0 = QTableWidgetItem(elem.app)
            item0.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 0, item0)

            item1 = QTableWidgetItem(elem.module)
            item1.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 1, item1)

            item2 = QTableWidgetItem(elem.name)
            item2.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, 2, item2)
            item2.setData(Qt.ItemDataRole.UserRole, elem.id)

            item3 = QTableWidgetItem(elem.loc_type)
            item3.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self.table.setItem(row, 3, item3)

            item4 = QTableWidgetItem(elem.loc_value)
            item4.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.table.setItem(row, 4, item4)

            status = self._verify_status.get(self._status_key(elem), "")
            item5 = QTableWidgetItem(status or "—")
            item5.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            if status.startswith("✅"):
                item5.setForeground(QColor("#27ae60"))
            elif status.startswith("❌"):
                item5.setForeground(QColor("#e74c3c"))
            else:
                item5.setForeground(QColor("#9a9a9a"))
            self.table.setItem(row, 5, item5)

        self.table.clearSelection()
        self._on_selection_changed()

    def filter_table(self):
        filter_text = self.search_input.text().strip()
        filter_app = self.app_combo.currentText()
        self.load_data(filter_text, filter_app)

    def _on_selection_changed(self):
        selected = len(self.table.selectedItems()) > 0
        self.edit_btn.setEnabled(selected)
        self.delete_btn.setEnabled(selected)
        if selected:
            self.edit_btn.setIcon(qta.icon('fa6s.pen', color='white'))
            self.delete_btn.setIcon(qta.icon('fa6s.trash-can', color='white'))
        else:
            self.edit_btn.setIcon(QIcon())
            self.delete_btn.setIcon(QIcon())

    def _get_selected_element_ids(self):
        rows = set()
        for item in self.table.selectedItems():
            rows.add(item.row())
        ids = []
        for row in rows:
            item = self.table.item(row, 2)
            if item:
                ids.append(item.data(Qt.ItemDataRole.UserRole))
        return ids

    def _show_context_menu(self, pos):
        selected_ids = self._get_selected_element_ids()
        if not selected_ids:
            return
        menu = QMenu()
        if len(selected_ids) == 1:
            verify_action = QAction(menu_icon('fa6s.circle-check', MENU_CONFIG),
                                    "验证元素")
            verify_action.triggered.connect(lambda: self.verify_element_signal.emit(selected_ids[0]))
            menu.addAction(verify_action)
            repick_action = QAction(menu_icon('fa6s.crosshairs', MENU_CONFIG),
                                    "重新拾取定位")
            repick_action.triggered.connect(
                lambda: self._on_repick(selected_ids[0]))
            menu.addAction(repick_action)
            menu.addSeparator()
        else:
            # 多选：一次读屏把所有选中元素都判完（每个元素单独 exists 会 dump N 次）
            batch_action = QAction(menu_icon('fa6s.circle-check', MENU_CONFIG),
                                   "验证选中")
            batch_action.triggered.connect(
                lambda: self._verify_selected(selected_ids))
            menu.addAction(batch_action)
            menu.addSeparator()
        delete_text = "删除选中" if len(selected_ids) > 1 else "删除元素"
        delete_action = QAction(menu_icon('fa6s.trash-can', MENU_DANGER),
                                delete_text)
        delete_action.triggered.connect(lambda: self._batch_delete_elements(selected_ids))
        menu.addAction(delete_action)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # 元素校验：状态列 / 批量一次读屏 / 重新拾取
    # ------------------------------------------------------------------
    @staticmethod
    def _status_key(elem):
        """状态缓存键：定位值一改，旧结果自然失效（不用手动清缓存）。"""
        return f"{elem.id}|{elem.loc_type}|{elem.loc_value}"

    def _on_repick(self, elem_id):
        """在设备画面上重新点一次该控件，只更新定位方式与值。

        id / 名称 / 应用 / 模块都不动 —— 步骤里的 element_id 引用依然有效，
        执行时 resolve_element() 会取到新的定位。
        """
        elem = self.element_model.get_element_by_id(elem_id)
        if elem is None:
            return
        if not self.device_service or not getattr(self.device_service, "device", None):
            WarningDialog.show_warning(self, "无法拾取", "请先在顶部工具栏连接设备")
            return

        from views.dialogs.element_pick_dialog import ElementPickDialog
        try:
            # 重拾沿用该元素原来的定位方式（原来是坐标 → 点哪取哪）
            dlg = ElementPickDialog(self.device_service, self,
                                    preferred_loc_type=elem.loc_type)
        except Exception as e:
            WarningDialog.show_warning(self, "打不开拾取面板", str(e))
            return
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result:
            return

        res = dlg.result
        if self.element_model.update_element(elem_id, loc_type=res["loc_type"],
                                             loc_value=res["loc_value"]):
            self._verify_status.pop(self._status_key(elem), None)
            self.filter_table()
            self.element_changed.emit()
            show_toast(parent=self, message="定位已更新")

    def _verify_selected(self, elem_ids):
        """一次读屏校验多个元素（本地匹配），结果写回「状态」列。

        为什么不用逐个 exists()：u2 的 exists 每次都要 dump，车机单次 8~12 秒，
        20 个元素就是好几分钟；这里一次 dump + ui_tree 本地匹配，仍是 1 次开销。
        """
        if not self.device_service or not getattr(self.device_service, "device", None):
            show_toast(parent=self, message="未检测到设备")
            return
        elems = [e for e in (self.element_model.get_element_by_id(i) for i in elem_ids) if e]
        if not elems:
            return
        show_toast(parent=self, message=f"正在读取当前界面（{len(elems)} 个元素）…", duration=2000)

        import threading

        def worker():
            try:
                root = parse_xml(self.device_service.dump_ui_xml())
                if root is None:
                    self._verify_result.emit({}, "读不到界面层级")
                    return
                result = {}
                for e in elems:
                    ok = locator_exists(root, e.loc_type, e.loc_value)
                    if ok is True:
                        result[self._status_key(e)] = "✅ 存在"
                    elif ok is False:
                        result[self._status_key(e)] = "❌ 不存在"
                    else:
                        result[self._status_key(e)] = "— 未校验"
                self._verify_result.emit(result, "")
            except Exception as ex:
                self._verify_result.emit({}, str(ex))

        threading.Thread(target=worker, daemon=True).start()

    def _on_verify_result(self, result, error):
        if error:
            show_toast(parent=self, message=f"校验失败：{error}", duration=2500)
            return
        self._verify_status.update(result)
        self.filter_table()
        vals = list(result.values())
        ok = vals.count("✅ 存在")
        no = vals.count("❌ 不存在")
        skip = vals.count("— 未校验")
        show_toast(parent=self, message=f"校验完成：{ok} 存在 / {no} 不存在 / {skip} 未校验",
                   duration=2500)

    def _batch_delete_elements(self, elem_ids):
        if not elem_ids:
            return
        names = []
        for eid in elem_ids:
            elem = self.element_model.get_element_by_id(eid)
            if elem:
                names.append(elem.name)
        if not names:
            return

        if not ConfirmDeleteDialog.ask(
                self,
                title="确认批量删除",
                message="确定删除选中的元素吗？",
                detail="删除后，引用它们的步骤会显示「已失效」，可用顶部「检查引用」统一修复。"
        ):
            return

        deleted = 0
        for eid in elem_ids:
            if self.element_model.delete_element(eid):
                deleted += 1
        self.refresh()
        self.element_changed.emit()
        show_toast(message=f"成功删除 {deleted} 个元素")

    def _on_add(self):
        dialog = ElementEditDialog(self, device_service=self.device_service)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_data()
            elem = Element(
                id=self.element_model._generate_id(),
                name=data['name'],
                app=data['app'],
                module=data['module'],
                loc_type=data['loc_type'],
                loc_value=data['loc_value'],
                remark=data['remark']
            )
            self.element_model.add_element(elem)
            self.refresh()
            self.element_changed.emit()

    def _on_edit(self):
        elem_ids = self._get_selected_element_ids()
        if not elem_ids:
            return
        elem = self.element_model.get_element_by_id(elem_ids[0])
        if not elem:
            return
        dialog = ElementEditDialog(self, elem, device_service=self.device_service)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            data = dialog.get_data()
            self.element_model.update_element(
                elem.id,
                name=data['name'],
                app=data['app'],
                module=data['module'],
                loc_type=data['loc_type'],
                loc_value=data['loc_value'],
                remark=data['remark']
            )
            self.refresh()
            self.element_changed.emit()

    def _on_delete(self):
        elem_ids = self._get_selected_element_ids()
        if not elem_ids:
            return
        if len(elem_ids) > 1:
            self._batch_delete_elements(elem_ids)
            return
        elem = self.element_model.get_element_by_id(elem_ids[0])
        if not elem:
            return

        if not ConfirmDeleteDialog.ask(
                self,
                title="确认删除",
                message="确定删除该元素吗？",
                detail="删除后，引用它的步骤会显示「已失效」，可用顶部「检查引用」统一修复。"
        ):
            return

        self.element_model.delete_element(elem.id)
        self.refresh()
        self.element_changed.emit()

    def _on_import(self):
        """导入元素表格：**一个工作表 = 一个所属应用**（表名即应用名）。

        大表格在后台线程读取/解析/写入并显示进度条；组内按「所属模块 + 名称」
        匹配：同名的覆盖并保留原 id，没有的新增（不删除）。
        """
        file_path, _ = QFileDialog.getOpenFileName(
            self, "导入元素表格", "", "Excel 表格 (*.xlsx)"
        )
        if not file_path:
            return
        worker = getattr(self, "_element_import_worker", None)
        if worker is not None and worker.isRunning():
            show_toast(parent=self, message="正在导入，请稍候")
            return

        from views.dialogs.data_package_dialog import PackageProgressDialog
        from PyQt6.QtWidgets import QApplication
        dlg = PackageProgressDialog("导入元素", self)
        dlg.show()
        QApplication.processEvents()   # 先把进度框画出来再启动后台导入

        worker = _ElementImportWorker(self.element_model, file_path, self)
        self._element_import_worker = worker

        def _on_progress(done, total, text):
            dlg.set_progress(text, done, total)

        def _finish():
            try:
                dlg.finish()
            except Exception:
                pass
            self._element_import_worker = None

        def _on_ok(result):
            _finish()
            self._finish_element_import(result)

        def _on_fail(msg):
            _finish()
            ErrorDialog.show_error(self, "导入失败",
                                   f"读取或导入表格失败：\n{msg}")

        worker.progress.connect(_on_progress)
        worker.finished_ok.connect(_on_ok)
        worker.failed.connect(_on_fail)
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _finish_element_import(self, result):
        """导入线程完成后在界面线程刷新并提示结果/警告。"""
        created = int(result.get("created", 0))
        overwritten = int(result.get("overwritten", 0))
        warnings = list(result.get("warnings") or [])
        self.refresh()
        self.element_changed.emit()
        show_toast(parent=self, message="导入成功")
        if warnings:
            shown = warnings[:8]
            if len(warnings) > len(shown):
                shown.append(f"……另有 {len(warnings) - len(shown)} 处")
            WarningDialog.show_warning(
                self, "导入完成，有几处需要留意", "\n".join(shown))

    def _on_export(self):
        """导出元素表格：一个所属应用一张工作表，表名即应用名。"""
        elements = self.element_model.get_elements()
        if not elements:
            show_toast(parent=self, message="还没有元素可导出")
            return
        file_path, _ = QFileDialog.getSaveFileName(
            self, "导出元素表格", "元素库.xlsx", "Excel 表格 (*.xlsx)"
        )
        if not file_path:
            return
        if not file_path.lower().endswith(".xlsx"):
            file_path += ".xlsx"
        sheets = [(app, element_table.app_to_sheet_rows(group))
                  for app, group in element_table.group_by_app(elements)]
        try:
            count = element_table.write_xlsx(file_path, sheets)
        except Exception as e:
            ErrorDialog.show_error(self, "导出失败", f"导出元素表格时出错：\n{str(e)}")
            return
        show_toast(parent=self, message=f"已导出 {len(elements)} 个元素 / {count} 张应用表")

    def refresh(self):
        self._update_app_combo()
        self.filter_table()

    # ------------------------------------------------------------------
    # 抓取当前界面（方案 A 可用版）
    # ------------------------------------------------------------------
    def _on_scrape(self):
        """抓取当前屏幕 UI 树 → 解析出可定位元素 → 勾选批量入库"""
        if not self.device_service or not self.device_service.device:
            show_toast(parent=self, message="未检测到设备")
            return
        show_toast(parent=self, message="正在抓取界面…", duration=2000)
        device = self.device_service.device

        import threading

        def worker():
            try:
                xml = device.dump_hierarchy()
                # 先取当前前台应用包名：既用于预填「所属应用」，也用于把 dump 里
                # 混进来的其它窗口（状态栏 / 空调面板 / 桌面 / 小组件…）过滤掉。
                # 车机是多窗口合成的，不按包名过滤会抓到一大半与页面无关的元素。
                current_app = ''
                try:
                    current_app = (device.app_current() or {}).get('package', '')
                except Exception:
                    current_app = ''
                # 屏幕尺寸：用来丢掉完全跑到屏幕外的节点（取不到就只做零尺寸过滤）
                try:
                    screen = device.window_size()
                except Exception:
                    screen = None
                elements = parse_hierarchy(xml, current_app, screen)
                self._scrape_result.emit(elements, "", current_app)
            except Exception as e:
                self._scrape_result.emit([], str(e), "")

        threading.Thread(target=worker, daemon=True).start()

    def _on_scrape_result(self, elements, error, current_app=""):
        if error:
            ErrorDialog.show_error(
                self, "抓取失败",
                f"无法抓取当前界面：\n{error}\n\n请确认设备已连接且屏幕处于要测试的界面。")
            return
        if not elements:
            show_toast(parent=self, message="当前界面没有可定位的元素")
            return
        dialog = ScrapeImportDialog(elements, self, current_app=current_app)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            imported = dialog.selected_elements()
            if not imported:
                return
            # 重复检测：以「应用+模块+定位方式+定位值」为唯一键，跳过已存在的
            existing = self.element_model.get_elements()
            seen = {(e.app, e.module, e.loc_type, e.loc_value) for e in existing}
            added, skipped = 0, 0
            for it in imported:
                key = (it['app'], it['module'], it['loc_type'], it['loc_value'])
                if key in seen:
                    skipped += 1
                    continue
                elem = Element(
                    id=self.element_model._generate_id(),
                    name=it['name'],
                    app=it['app'],
                    module=it['module'],
                    loc_type=it['loc_type'],
                    loc_value=it['loc_value'],
                    remark=it.get('remark', ''),
                )
                self.element_model.add_element(elem)
                seen.add(key)
                added += 1
            self.refresh()
            self.element_changed.emit()
            if skipped:
                show_toast(
                    parent=self,
                    message=f"已导入 {added} 个元素，跳过 {skipped} 个重复项")
            else:
                show_toast(parent=self, message=f"已导入 {added} 个元素")


class ElementEditDialog(QDialog):
    """美观的创建/编辑元素对话框"""

    def __init__(self, parent=None, element: Element = None, device_service=None):
        super().__init__(parent)
        self.setObjectName("ElementEditDialog")
        self.element = element
        self.device_service = device_service
        self.setWindowTitle("编辑元素" if element else "创建元素")
        self.setModal(True)
        self.setFixedSize(480, 420)
        self.setWindowFlags(Qt.WindowType.FramelessWindowHint | Qt.WindowType.Dialog)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setup_ui()
        if element:
            self._load_data(element)
        # 应用主题
        self.apply_theme()

    def apply_theme(self, theme_mode: ThemeMode = None):
        if theme_mode is None:
            theme_mode = ThemeMode.DARK if Settings.get_theme_mode() == THEME_MODE_DARK else ThemeMode.LIGHT

        # 应用整体主题样式
        Theme.apply_theme_to_widget(self, theme_mode)

        # 表头样式由 theme.py 统一控制，不再单独设置
        # 如果希望保留主题切换时的额外控制，可以保留，但建议删除

    def setup_ui(self):
        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(10, 10, 10, 10)
        main_layout.setSpacing(0)

        container = QFrame()
        container.setObjectName("container")
        shadow = QGraphicsDropShadowEffect()
        shadow.setBlurRadius(20)
        shadow.setOffset(0, 0)
        shadow.setColor(QColor(0, 0, 0, 80))
        container.setGraphicsEffect(shadow)

        container_layout = QVBoxLayout(container)
        container_layout.setContentsMargins(24, 20, 24, 20)
        container_layout.setSpacing(16)

        # 标题
        title_label = QLabel(self.windowTitle())
        title_label.setStyleSheet("font-size: 16px; font-weight: bold;")
        container_layout.addWidget(title_label)

        # 分隔线：1px 半透明灰，深浅主题都不刺眼（与通用弹窗同款）
        container_layout.addWidget(make_separator())

        # 表单
        form_layout = QFormLayout()
        form_layout.setSpacing(14)
        form_layout.setLabelAlignment(Qt.AlignmentFlag.AlignRight)

        self.app_edit = QLineEdit()
        self.app_edit.setPlaceholderText("例如：地图")

        self.module_edit = QLineEdit()
        self.module_edit.setPlaceholderText("例如：首页")

        self.name_edit = QLineEdit()
        self.name_edit.setPlaceholderText("例如：GPS图标")

        self.loc_type_combo = QComboBox()
        from utils.widget_helpers import prepare_combo_view
        prepare_combo_view(self.loc_type_combo)
        self.loc_type_combo.addItems(LOC_TYPES)
        self.loc_type_combo.setObjectName("locTypeCombo")
        self.loc_type_combo.currentTextChanged.connect(self._on_loc_type_changed)

        self.loc_value_edit = QLineEdit()
        self.loc_value_edit.setPlaceholderText("例如：com.example.app:id/btn")

        # 定位值旁的辅助按钮，与动作卡片里那个是同一套交互：
        #   图像   → 相机（截屏框选，产生模板图）
        #   其余   → 准星（从设备画面拾取，产生资源 ID / 文本 / 描述 / 坐标）
        self.loc_btn = QToolButton()
        self.loc_btn.setObjectName("ElementLocBtn")
        self.loc_btn.setFixedSize(26, 26)
        self.loc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self.loc_btn.setStyleSheet("border: none; background: transparent;")
        self.loc_btn.setToolTip("")
        self.loc_btn.clicked.connect(self._on_loc_btn_clicked)
        # 初始就要把图标画出来：以前只在定位方式 changed 时设置，而默认项本来就是
        # 「资源ID」，信号不触发 → 创建/编辑弹窗里准星按钮一直是空的（2026-12-20）
        self.loc_btn.setIconSize(QSize(16, 16))
        self._on_loc_type_changed(self.loc_type_combo.currentText())
        loc_row = QHBoxLayout()
        loc_row.setSpacing(8)
        loc_row.addWidget(self.loc_value_edit, 1)
        loc_row.addWidget(self.loc_btn)

        self.remark_edit = QLineEdit()
        self.remark_edit.setPlaceholderText("可选备注信息")

        form_layout.addRow("所属应用:", self.app_edit)
        form_layout.addRow("所属模块:", self.module_edit)
        form_layout.addRow("元素名称:", self.name_edit)
        form_layout.addRow("定位方式:", self.loc_type_combo)
        form_layout.addRow("定位值:", loc_row)
        form_layout.addRow("备注:", self.remark_edit)

        container_layout.addLayout(form_layout)

        # 按钮
        btn_layout = QHBoxLayout()
        btn_layout.setSpacing(12)

        cancel_btn = QPushButton("取消")
        cancel_btn.setObjectName("cancelBtn")
        cancel_btn.setFixedSize(100, 34)
        cancel_btn.clicked.connect(self.reject)

        ok_btn = QPushButton("确定")
        ok_btn.setObjectName("okBtn")
        ok_btn.setFixedSize(100, 34)
        ok_btn.clicked.connect(self.accept)

        btn_layout.addStretch()
        btn_layout.addWidget(ok_btn)
        btn_layout.addWidget(cancel_btn)
        btn_layout.addStretch()
        container_layout.addLayout(btn_layout)

        main_layout.addWidget(container)

        # 回车快捷键
        for widget in [self.app_edit, self.module_edit, self.name_edit,
                       self.loc_value_edit, self.remark_edit]:
            widget.returnPressed.connect(self.accept)

    def _load_data(self, element: Element):
        self.app_edit.setText(element.app)
        self.module_edit.setText(element.module)
        self.name_edit.setText(element.name)
        index = self.loc_type_combo.findText(element.loc_type)
        if index >= 0:
            self.loc_type_combo.setCurrentIndex(index)
        self.loc_value_edit.setText(element.loc_value)
        self.remark_edit.setText(element.remark)

    def _on_loc_type_changed(self, text):
        """图像 → 相机，其余 → 准星（图标颜色跟主题走）。"""
        color = "#bbbbbb" if Settings.get_theme_mode() == THEME_MODE_DARK else "#555555"
        icon = "fa6s.camera" if text == "图像" else "fa6s.crosshairs"
        self.loc_btn.setIcon(qta.icon(icon, color=color))

    def _on_loc_btn_clicked(self):
        if self.loc_type_combo.currentText() == "图像":
            self._on_capture_image()
        else:
            self._on_pick_element()

    def _on_pick_element(self):
        """从设备画面拾取：点控件 → 回填定位方式与定位值（名称空着就顺手补一个）。"""
        if not self.device_service or not getattr(self.device_service, "device", None):
            WarningDialog.show_warning(self, "无法拾取", "请先在顶部工具栏连接设备")
            return

        from views.dialogs.element_pick_dialog import ElementPickDialog
        try:
            # 不传 element_model：这里本来就在建元素，不需要「同时存入元素库」
            # 带上当前选的定位方式：选坐标时点哪取哪
            dlg = ElementPickDialog(
                self.device_service, self,
                preferred_loc_type=self.loc_type_combo.currentText())
        except Exception as e:
            WarningDialog.show_warning(self, "打不开拾取面板", str(e))
            return
        if dlg.exec() != QDialog.DialogCode.Accepted or not dlg.result:
            return

        res = dlg.result
        idx = self.loc_type_combo.findText(res["loc_type"])
        if idx >= 0:
            self.loc_type_combo.setCurrentIndex(idx)
        self.loc_value_edit.setText(res["loc_value"])
        if not self.name_edit.text().strip():
            self.name_edit.setText(suggest_element_name(res.get("info") or {}))

    def _on_capture_image(self):
        if not self.device_service or not self.device_service.device:
            WarningDialog.show_warning(self, "无法截屏", "请先在顶部工具栏连接设备")
            return
        try:
            dlg = ImageCropDialog(self.device_service, self)
        except Exception as e:
            WarningDialog.show_warning(self, "截屏失败", str(e))
            return
        if dlg.exec() == QDialog.DialogCode.Accepted and dlg.result_path:
            self.loc_value_edit.setText(dlg.result_path)

    def get_data(self):
        loc_type = self.loc_type_combo.currentText()
        loc_value = self.loc_value_edit.text().strip()
        # 图像定位：手填/粘贴的绝对路径也收口成 assets/ 相对路径（外部文件复制进来）
        if loc_type == '图像' and loc_value:
            from utils.app_paths import normalize_image_value
            loc_value = normalize_image_value(loc_value)
        return {
            'app': self.app_edit.text().strip(),
            'module': self.module_edit.text().strip(),
            'name': self.name_edit.text().strip(),
            'loc_type': loc_type,
            'loc_value': loc_value,
            'remark': self.remark_edit.text().strip()
        }


# ==================================================================
# 抓取界面：UI 树解析 + 勾选导入对话框
# ==================================================================
# 系统窗口包名名单（状态栏、空调面板、系统组件）在 utils/android_packages.py，
# 录制反查那边也要用同一份，所以抽成了公共模块。


# 纯布局容器类名：不可点击又没有任何文案时，只是「碰巧带 resource-id」的空壳，
# 导入弹窗里默认不勾选（仍留在列表里，需要当锚点时手动勾）。
CONTAINER_CLASSES = frozenset({
    'FrameLayout', 'RelativeLayout', 'LinearLayout', 'LinearLayoutCompat',
    'ViewGroup', 'View', 'ConstraintLayout', 'GridLayout', 'TableLayout',
    'AbsoluteLayout', 'CoordinatorLayout', 'CardView',
    'ScrollView', 'NestedScrollView', 'RecyclerView', 'ViewPager',
})


def parse_hierarchy(xml: str, current_app: str = "", screen: tuple = None):
    """把 uiautomator2 的 dump 结果（XML）解析成可入库的元素列表。

    名称用屏幕文案（text/描述）优先，用户一眼能对上界面上的字；
    定位值按稳定性取（资源ID > 文本 > 描述）。过滤掉无定位信息的纯容器。

    current_app：当前前台应用包名。非空时**只保留该应用的节点** —— 车机是
    多窗口合成的，一次 dump 会把状态栏、空调面板、桌面、小组件等其它窗口
    一起带出来（实测某车机 171 个节点里被测应用只占 34 个），不过滤的话
    抓到的绝大多数不是被测页面的元素。传空串则退化为「只排除系统 UI」。

    screen：(宽, 高)，用于判断节点是否完全跑到屏幕外；传 None 则只做零尺寸过滤。
    """
    import re
    try:
        import xml.etree.ElementTree as ET
        root = ET.fromstring(xml)
    except Exception:
        return []

    sw, sh = screen if screen else (None, None)

    def usable(node) -> bool:
        """零/负尺寸、或完全在屏幕外的节点没有定位价值，丢掉。

        解析不出 bounds 的不拦 —— 宁可多留，也别误杀。
        """
        m = re.match(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]",
                     node.get('bounds') or '')
        if not m:
            return True
        x1, y1, x2, y2 = (int(v) for v in m.groups())
        if x2 - x1 <= 0 or y2 - y1 <= 0:
            return False
        if sw and sh and (x2 <= 0 or y2 <= 0 or x1 >= sw or y1 >= sh):
            return False
        return True

    def collect(app_only: bool):
        """app_only=True 只留 current_app；False 只排除系统 UI。"""
        out = []
        for node in root.iter('node'):
            pkg = node.get('package') or ''
            if app_only:
                if pkg != current_app:
                    continue
            elif pkg in SYSTEM_UI_PACKAGES:
                continue
            if not usable(node):
                continue

            rid = node.get('resource-id') or ''
            text = node.get('text') or ''
            desc = node.get('content-desc') or ''
            cls = node.get('class') or ''
            clickable = node.get('clickable') == 'true'

            # 过滤：完全没有可定位信息的（纯布局容器）
            if not rid and not text and not desc:
                continue

            # 名称：屏幕上能看到的文案优先（好分辨），其次描述，最后 resource-id 末尾段
            if text:
                name = text
            elif desc:
                name = desc
            elif rid:
                name = rid.split('/')[-1] or rid.split(':id/')[-1] or rid
            else:
                name = cls

            name = name.strip()[:50] or cls

            # 定位方式：资源ID 最稳定优先
            if rid:
                loc_type, loc_value = '资源ID', rid
            elif text:
                loc_type, loc_value = '文本', text
            else:
                loc_type, loc_value = '描述', desc

            # 备注：可点击标记 + 简短控件类型（去掉冗长包名）
            short_cls = cls.split('.')[-1] if cls else ''
            parts = []
            if clickable:
                parts.append('可点击')
            if short_cls:
                parts.append(short_cls)
            remark = ' · '.join(parts) if parts else '自动抓取'

            # 纯布局容器：不可点击、又没有任何文案，只是碰巧带 resource-id。
            # 仍入库（有时要拿来当锚点），但导入弹窗里默认不勾选。
            is_container = (
                not clickable and not text and not desc
                and short_cls in CONTAINER_CLASSES
            )

            out.append({
                'name': name,
                'app': '',
                'module': '',
                'loc_type': loc_type,
                'loc_value': loc_value,
                'remark': remark,
                'container': is_container,
            })
        return out

    # 前台本身就是系统 UI（比如弹着系统窗口）→ 当作「识别不出前台」处理
    app_only = bool(current_app) and current_app not in SYSTEM_UI_PACKAGES
    results = collect(app_only)
    if app_only and not results:
        # 前台应用识别不准（app_current 给的包在本次 dump 里压根不存在，
        # 车机多窗口下可能返回桌面）→ 退回到「只排除系统 UI」，避免空手而归。
        # 若该包确实存在、只是没有可定位元素，则如实返回空（界面会提示），
        # 不拿别的窗口的元素来凑数。
        if not any((n.get('package') or '') == current_app
                   for n in root.iter('node')):
            results = collect(False)

    # 去重（同定位值只留一条）
    seen = set()
    dedup = []
    for r in results:
        key = (r['loc_type'], r['loc_value'])
        if key not in seen:
            seen.add(key)
            dedup.append(r)
    return dedup


class ScrapeImportDialog(QDialog):
    """抓取结果勾选导入：表格展示可定位元素，勾选后统一填「所属应用/模块」批量入库。"""

    def __init__(self, elements, parent=None, current_app: str = ''):
        super().__init__(parent)
        self.setWindowTitle("导入界面元素")
        self.resize(760, 560)
        self._elements = elements

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        tip = QLabel(
            f"共抓取到 {len(elements)} 个可定位元素，勾选需要导入的。\n"
            "默认已勾选「可点击 / 有文案」的；纯布局容器默认不勾（需要时可手动勾上）。\n"
            "定位方式和定位值已自动填好，只需统一指定所属应用和模块。")
        tip.setWordWrap(True)
        layout.addWidget(tip)

        # 统一填 应用 / 模块（应用自动预填设备前台包名，一般不用改）
        form_row = QHBoxLayout()
        form_row.setSpacing(8)
        form_row.addWidget(QLabel("所属应用:"))
        self.app_edit = QLineEdit()
        self.app_edit.setPlaceholderText("如：百度地图")
        if current_app:
            self.app_edit.setText(current_app)
        form_row.addWidget(self.app_edit, 1)
        form_row.addWidget(QLabel("所属模块:"))
        self.module_edit = QLineEdit()
        self.module_edit.setPlaceholderText("如：底图")
        form_row.addWidget(self.module_edit, 1)
        layout.addLayout(form_row)

        # 过滤搜索：元素多时快速缩小范围（名称/定位值模糊匹配）
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText(
            "🔍 搜索过滤（匹配名称或定位值，如：按钮 / btn_）——全选/全不选只作用于过滤后的行")
        self.filter_input.setClearButtonEnabled(True)
        self.filter_input.textChanged.connect(lambda _: self._apply_filter())
        layout.addWidget(self.filter_input)

        # 元素表格
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["名称", "定位方式", "定位值", "备注"])
        self.table.verticalHeader().setVisible(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        hh = self.table.horizontalHeader()
        hh.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        hh.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        hh.setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table, 1)

        # 底部一行：左 全选/全不选 | 右 导入（取消用右上角 × 或 Esc）
        bottom = QHBoxLayout()
        self.select_all_btn = QPushButton("全选")
        self.select_all_btn.clicked.connect(lambda: self._set_all(True))
        self.select_none_btn = QPushButton("全不选")
        self.select_none_btn.clicked.connect(lambda: self._set_all(False))
        bottom.addWidget(self.select_all_btn)
        bottom.addWidget(self.select_none_btn)
        bottom.addStretch()

        self.import_btn = QPushButton("导入")
        self.import_btn.setDefault(True)
        self.import_btn.clicked.connect(self._on_accept)
        bottom.addWidget(self.import_btn)
        layout.addLayout(bottom)

        self._fill_table()

    def _fill_table(self):
        self.table.setRowCount(len(self._elements))
        for row, el in enumerate(self._elements):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            # 纯布局容器默认不勾（仍可手动勾上）
            check.setCheckState(Qt.CheckState.Unchecked if el.get('container')
                                else Qt.CheckState.Checked)
            self.table.setItem(row, 0, check)
            self.table.setItem(row, 1, QTableWidgetItem(el['loc_type']))
            self.table.setItem(row, 2, QTableWidgetItem(el['loc_value']))
            self.table.setItem(row, 3, QTableWidgetItem(el['remark']))
            # 名称也放第一列 check 旁边展示
            self.table.item(row, 0).setText(el['name'])

    def _apply_filter(self):
        """按名称/定位值过滤表格行（隐藏不匹配行）；全选/全不选只作用于可见行"""
        text = self.filter_input.text().strip().lower()
        for row in range(self.table.rowCount()):
            if not text:
                self.table.setRowHidden(row, False)
                continue
            name = self.table.item(row, 0).text().lower()
            loc = self.table.item(row, 2).text().lower()
            match = text in name or text in loc
            self.table.setRowHidden(row, not match)

    def _set_all(self, checked):
        """全选/全不选：只作用于过滤后可见的行（配合搜索精准批量勾选）"""
        state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
        for row in range(self.table.rowCount()):
            if self.table.isRowHidden(row):
                continue
            self.table.item(row, 0).setCheckState(state)

    def _on_accept(self):
        # 应用/模块都必填：为空的输入框标红，第一个空的获得焦点
        first_empty = None
        for edit, ph in ((self.app_edit, "请填写所属应用（必填）"),
                         (self.module_edit, "请填写所属模块（必填）")):
            if edit.text().strip():
                edit.setStyleSheet("")
            else:
                edit.setStyleSheet("QLineEdit { border: 1.5px solid #e74c3c; }")
                edit.setPlaceholderText(ph)
                if first_empty is None:
                    first_empty = edit
        if first_empty is not None:
            first_empty.setFocus()
            return
        self.app_edit.setStyleSheet("")
        self.module_edit.setStyleSheet("")
        self.accept()

    def selected_elements(self):
        """返回勾选的元素 dict 列表，补上用户填的应用/模块"""
        app = self.app_edit.text().strip()
        module = self.module_edit.text().strip()
        result = []
        for row, el in enumerate(self._elements):
            if self.table.item(row, 0).checkState() == Qt.CheckState.Checked:
                it = dict(el)
                it['app'] = app
                it['module'] = module
                it['name'] = it['name'] or self.table.item(row, 0).text()
                result.append(it)
        return result