# views/knowledge_view.py
"""个人知识库页面：左侧「项目 → 分类 → 条目」树，右侧 Markdown 编辑 / 预览。

界面结构（为什么这么分）：

    顶部   [全库搜索] [新建项目] [新建条目] [导入] [导出]
    左栏   项目 / 分类 / 条目 三级树（分类固定四类，见 knowledge_model.CATEGORIES）
    右栏   ① 速查卡片带（当前项目置顶，点卡片直接跳）
           ② 标题 / 分类 / 标签
           ③ Markdown 工具条 + 「编辑 / 预览」两个页签
    搜索时 右栏整体切成「搜索结果」页，点结果回到编辑页

几个刻意的取舍：

  * **点项目 / 分类 = 打开它的第一条条目**，而不是再做一个「概览」页。
    右栏因此永远只有「编辑器」和「搜索结果」两种形态，用户不用记"我现在在哪种视图里"。
  * **自动保存**（停顿 500ms 落盘，切换条目前强制落盘）。
    记笔记最怕"写了半天没保存"，所以不做保存按钮 —— 没有需要点的东西，就不会忘。
  * **图片粘贴 / 拖入自动落盘**，正文里只留 `assets/xxx.png` 相对路径，
    应用内预览与导出后的 Markdown 用同一条路径，导出无需改写链接。
"""
import os
import re

import qtawesome as qta
from PyQt6.QtCore import QBuffer, QSize, Qt, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (QColor, QFont, QImage, QKeySequence, QShortcut, QTextBlockFormat,
                         QTextCharFormat, QTextCursor, QTextFormat, QTextImageFormat,
                         QTextListFormat)
from PyQt6.QtWidgets import (
    QComboBox, QCompleter, QDialog, QFileDialog, QFrame, QHBoxLayout, QLabel, QLineEdit,
    QListWidget, QListWidgetItem, QMenu, QPlainTextEdit, QPushButton, QSplitter,
    QStackedWidget, QTabWidget, QTextEdit, QToolButton, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from models.knowledge_model import CATEGORIES
from utils import tree_state
from utils.icons import (menu_icon, MENU_PRIMARY, MENU_CONFIG,
                         MENU_DANGER)
from utils.dialogs import ConfirmDeleteDialog, InputDialog, QuestionDialog, WarningDialog
from views.dialogs.kb_import_dialog import KbImportDialog
from utils.flow_layout import FlowLayout
from utils.settings import Settings, THEME_MODE_DARK
from utils.theme import ThemeMode
from utils.toast import show_toast

# 树节点的类型标记（存在 UserRole+1 里）
KIND_PROJECT = "project"
KIND_CATEGORY = "category"
KIND_NOTE = "note"

# 允许当作图片粘贴 / 拖入的扩展名
IMAGE_EXTS = ('.png', '.jpg', '.jpeg', '.bmp', '.gif', '.webp')

# 自动保存的停顿时间（毫秒）：太短会在连续输入时反复写盘，太长丢字风险变大
AUTOSAVE_DELAY = 500


# ----------------------------------------------------------------------
# 富文本 → Markdown
# ----------------------------------------------------------------------
# 为什么自己写而不用 QTextDocument.toMarkdown()：**实测 Qt 自带的那个会丢掉粗体与
# 斜体**（`**粗体**` 用 setMarkdown 读进去，再 toMarkdown 出来就是普通文字；
# Qt 6 的已知缺陷），而这恰好是工具栏最常用的两个按钮。
# 读入端（setMarkdown）是完整的 —— 粗体 / 斜体 / 等宽 / 标题 / 列表 / 引用 /
# 链接 / 图片都能正确识别，所以这里只补写出端，行为可预期、可测。
_MONO_FAMILY = "monospace"

# 需要转义的字符：不转义的话用户正文里的字面 `*`、`[` 会被当成标记
_ESCAPE_CHARS = "\\`*["


# 双链：`[[笔记标题]]`。Markdown 里原样保留（可读、可导出），
# 富文本里用 anchor 挂在 `[[标题]]` 这串文字上，点击即可跳转。
WIKI_HREF_PREFIX = "kb:"
WIKI_LINK_RE = re.compile(r"\[\[([^\[\]\n]{1,80})\]\]")


def _escape_markdown(text: str) -> str:
    return "".join(("\\" + ch) if ch in _ESCAPE_CHARS else ch for ch in text)


def _escape_keep_wiki(text: str) -> str:
    """转义 Markdown 特殊字符，但 `[[双链]]` 原样保留。

    不保留的话方括号会被转义，`[[环境信息]]` 存成带反斜杠的样子，回读时对不上，
    双链一存一读就断了。
    """
    if "[[" not in text:
        return _escape_markdown(text)
    out = []
    pos = 0
    for m in WIKI_LINK_RE.finditer(text):
        out.append(_escape_markdown(text[pos:m.start()]))
        out.append(m.group(0))
        pos = m.end()
    out.append(_escape_markdown(text[pos:]))
    return "".join(out)


def _iter_fragments(block):
    """遍历一个文本块里的片段（片段是"格式相同的一段连续文字"）"""
    it = block.begin()
    while not it.atEnd():
        frag = it.fragment()
        if frag.isValid():
            yield frag
        it += 1


def _fragment_to_markdown(frag, suppress_bold: bool = False) -> str:
    """单个片段 → Markdown。图片 → `![图片](路径)`，链接 / 等宽 / 粗斜体依次处理。

    suppress_bold=True 用在标题块里：setMarkdown 会把整条标题的字体设成粗体，
    再补一层 `**` 就变成 `## **标题**`（冗余且难看）。
    """
    char_format = frag.charFormat()
    if char_format.isImageFormat():
        name = char_format.toImageFormat().name()
        return f"![图片]({name})" if name else ""
    text = frag.text()
    if not text:
        return ""
    anchor = char_format.anchorHref()
    if anchor:
        if anchor.startswith(WIKI_HREF_PREFIX):
            # 双链：按 href 里的标题重建 [[标题]]。
            # 不能直接用 text —— 它本身已经带着方括号，拼一遍就成 [[[[标题]]]] 了
            return f"[[{anchor[len(WIKI_HREF_PREFIX):]}]]"
        return f"[{text}]({anchor})"
    if _MONO_FAMILY in (char_format.fontFamilies() or []):
        return f"`{text}`"
    escaped = _escape_keep_wiki(text)
    bold = char_format.fontWeight() >= QFont.Weight.Bold and not suppress_bold
    italic = char_format.fontItalic()
    if bold and italic:
        return f"***{escaped}***"
    if bold:
        return f"**{escaped}**"
    if italic:
        return f"*{escaped}*"
    return escaped


def _block_is_code(block) -> bool:
    """整块都是等宽字体、且不在列表/标题/引用里 → 按围栏代码块输出。

    判据只能是"整块等宽"：setMarkdown 把 ``` 代码块解析成普通块 + 等宽字体，
    跟行内代码在文档结构上没区别，只有"整块还是局部"能区分。

    含图片的块直接排除：图片片段的字体属性是空的，不排除的话
    「只有一张图」的块会被当成"整块等宽"而输出成代码块。
    """
    if not block.text().strip():
        return False
    block_format = block.blockFormat()
    if block_format.headingLevel() or block.textList() is not None:
        return False
    if block_format.property(int(QTextFormat.Property.BlockQuoteLevel)):
        return False
    for frag in _iter_fragments(block):
        if frag.charFormat().isImageFormat():
            return False
        if _MONO_FAMILY not in (frag.charFormat().fontFamilies() or []):
            return False
    return True


def document_to_markdown(document) -> str:
    """把富文本文档整份转成 Markdown 文本。"""
    parts = []          # [(是否列表项, 文本)]
    code_lines = []

    def flush_code():
        if code_lines:
            parts.append((False, "```\n" + "\n".join(code_lines) + "\n```"))
            code_lines.clear()

    block = document.begin()
    while block.isValid():
        if _block_is_code(block):
            code_lines.append(block.text())
            block = block.next()
            continue
        flush_code()

        block_format = block.blockFormat()
        heading = block_format.headingLevel()
        quote = block_format.property(int(QTextFormat.Property.BlockQuoteLevel)) or 0
        text_list = block.textList()

        content = "".join(
            _fragment_to_markdown(f, suppress_bold=bool(heading))
            for f in _iter_fragments(block))

        prefix = ""
        is_list = False
        if heading:
            prefix = "#" * min(int(heading), 6) + " "
        elif text_list is not None:
            is_list = True
            style = text_list.format().style()
            prefix = "1. " if style == QTextListFormat.Style.ListDecimal else "- "
            depth = max(1, int(text_list.format().indent() or 1))
            prefix = "  " * (depth - 1) + prefix
        if quote:
            prefix = "> " * int(quote) + prefix

        # 空块直接跳过：块之间本来就用空行分隔，多输出只会积出连续空行
        if content.strip() or prefix.strip():
            parts.append((is_list, prefix + content))
        block = block.next()
    flush_code()

    out = []
    prev_is_list = False
    for is_list, text in parts:
        if out:
            # 相邻的列表项之间只换行（紧凑列表），其余用空行分段
            out.append("\n" if (is_list and prev_is_list) else "\n\n")
        out.append(text)
        prev_is_list = is_list
    return "".join(out)


class MarkdownEditor(QTextEdit):
    """**所见即所得**的 Markdown 编辑器。

    内部是富文本（QTextEdit 富文本模式），只有落库那一刻才用 document_to_markdown
    转成 Markdown 文本。这样点「加粗」看到的就是真的粗体，而不是往正文里插一对 `**`
    —— 纯文本 Markdown 编辑器做不到（用户 2026-10-12 反馈「只是加了 **」）。

    图片仍然拦下来交给视图落盘：编辑器不认识模型，只负责把图片原样抛出去。
    """

    # 参数是 QImage（粘贴位图）或 str（拖入的图片文件路径）
    image_source_ready = pyqtSignal(object)
    # 点击 [[双链]] 时抛出标题；由视图负责找笔记并跳转
    wiki_link_clicked = pyqtSignal(str)
    # 代码块里「复制 / 到 ADB」等动作，带原始命令文本
    code_action = pyqtSignal(str, str)      # action, text

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptRichText(True)
        self._is_dark = False

    # ---------------- Markdown 互转 ----------------
    def set_markdown(self, text: str):
        self.setMarkdown(text or "")
        # setMarkdown 把 [[标题]] 当普通文字，这里补一遍链接样式，
        # 否则打开笔记看不出哪些是可点的双链
        self.decorate_wiki_links()

    def to_markdown(self) -> str:
        return document_to_markdown(self.document())

    # ---------------- 双链 ----------------
    def decorate_wiki_links(self):
        """把正文里的 `[[标题]]` 标成可点击链接（只改格式，不改文字）。

        每次打开笔记跑一遍：笔记通常几百行，成本可以忽略；
        换来的是双链在任何时候打开都是可点的。
        """
        text = self.toPlainText()
        if "[[" not in text:
            return
        doc = self.document()
        color = QColor(self._wiki_color())
        for m in WIKI_LINK_RE.finditer(text):
            cursor = QTextCursor(doc)
            cursor.setPosition(m.start())
            cursor.setPosition(m.end(), QTextCursor.MoveMode.KeepAnchor)
            fmt = QTextCharFormat(cursor.charFormat())
            fmt.setAnchor(True)
            fmt.setAnchorHref(WIKI_HREF_PREFIX + m.group(1))
            fmt.setForeground(color)
            fmt.setFontUnderline(False)      # 下划线会和中文字重打架，用颜色区分就够
            cursor.mergeCharFormat(fmt)

    def set_dark_mode(self, dark: bool):
        """主题切换时由视图告知 —— 编辑器不自己去查全局主题。"""
        self._is_dark = bool(dark)

    def _wiki_color(self) -> str:
        """双链颜色跟随主题：浅色用主色蓝，深色用亮一档的蓝。"""
        return "#64B5F6" if getattr(self, "_is_dark", False) else "#1565C0"

    def insert_wiki_link(self, title: str):
        """插入一条双链：显示 `[[标题]]`，内部挂 anchor。"""
        if not title:
            return
        cursor = self.textCursor()
        fmt = QTextCharFormat()
        fmt.setAnchor(True)
        fmt.setAnchorHref(WIKI_HREF_PREFIX + title)
        fmt.setForeground(QColor(self._wiki_color()))
        cursor.insertText(f"[[{title}]]", fmt)
        self.setTextCursor(cursor)

    def wiki_link_at(self, cursor=None) -> str:
        """双链标题；不在双链上返回空串。

        cursor 传进来就用它 —— 右键菜单必须按**鼠标位置**判断，
        光标常常和右键点的地方不是一处。
        """
        cursor = cursor or self.textCursor()
        href = cursor.charFormat().anchorHref()
        if href.startswith(WIKI_HREF_PREFIX):
            return href[len(WIKI_HREF_PREFIX):]
        # 光标落在链接第一个字符之前时，charFormat 还是前一字符的格式，往后挪一格再看
        probe = QTextCursor(cursor)
        probe.movePosition(QTextCursor.MoveOperation.Right)
        href = probe.charFormat().anchorHref()
        if href.startswith(WIKI_HREF_PREFIX):
            return href[len(WIKI_HREF_PREFIX):]
        return ""

    # ---------------- 代码块 ----------------
    def toggle_code_block(self):
        """把选中的行整体切成代码块。

        「整块等宽」既是显示样式，也是导出判据（document_to_markdown 靠它识别围栏），
        所以这里只改格式、不插反引号 —— 存进库时自然变成 ``` 围栏。
        """
        cursor = self.textCursor()
        cursor.beginEditBlock()
        in_code = all(_block_is_code(b) for b in self._selected_blocks())
        mono = QTextCharFormat()
        mono.setFontFamilies([_MONO_FAMILY])
        for block in self._selected_blocks():
            block_cursor = QTextCursor(block)
            block_cursor.select(QTextCursor.SelectionType.BlockUnderCursor)
            if in_code:
                # 退出代码块：恢复正文字体
                fmt = QTextCharFormat()
                fmt.setFontFamilies([self.font().family()])
                block_cursor.mergeCharFormat(fmt)
                block_format = QTextBlockFormat(block.blockFormat())
                block_format.clearBackground()
                block_cursor.setBlockFormat(block_format)
            else:
                block_cursor.mergeCharFormat(mono)
                block_format = QTextBlockFormat(block.blockFormat())
                block_format.setBackground(QColor(self._code_bg()))
                block_format.setLeftMargin(8)
                block_format.setRightMargin(8)
                block_cursor.setBlockFormat(block_format)
        cursor.endEditBlock()

    def _code_bg(self) -> str:
        return "#20262E" if getattr(self, "_is_dark", False) else "#F4F6F9"

    def code_block_text(self, cursor=None) -> str:
        """代码块的完整文本；不在代码块内返回空串。cursor 传入时按它判断。"""
        block = (cursor or self.textCursor()).block()
        if not _block_is_code(block):
            return ""
        return block.text()

    # ---------------- 右键 / 点击 ----------------
    def contextMenuEvent(self, event):
        """自建中文菜单。

        不用 createStandardContextMenu()：那是 Qt 内置的英文菜单
        （Undo / Cut / Paste / Select All），和整个应用的中文界面、彩色图标
        完全不搭。自己搭一份，顺带把代码块 / 双链的专属动作放进去。
        """
        menu = self.build_context_menu(event.pos())
        menu.exec(event.globalPos())

    def build_context_menu(self, pos=None) -> QMenu:
        """构建中文右键菜单。

        拆出来是为了能单独测（exec 会阻塞）；pos 是鼠标位置 —— 判断「点在代码块
        还是双链上」得用它，用当前光标会错判成旁边那一处。
        """
        from utils.icons import menu_icon, MENU_PRIMARY, MENU_CONFIG, MENU_DANGER

        menu = QMenu(self)
        has_sel = self.textCursor().hasSelection()
        readonly = self.isReadOnly()

        act_undo = menu.addAction(menu_icon('fa6s.rotate-left', MENU_PRIMARY), "撤销")
        act_undo.setEnabled(self.document().isUndoAvailable() and not readonly)
        act_undo.triggered.connect(self.undo)
        act_redo = menu.addAction(menu_icon('fa6s.rotate-right', MENU_PRIMARY), "重做")
        act_redo.setEnabled(self.document().isRedoAvailable() and not readonly)
        act_redo.triggered.connect(self.redo)
        menu.addSeparator()

        act_cut = menu.addAction(menu_icon('fa6s.scissors', MENU_PRIMARY), "剪切")
        act_cut.setEnabled(has_sel and not readonly)
        act_cut.triggered.connect(self.cut)
        act_copy = menu.addAction(menu_icon('fa6s.copy', MENU_PRIMARY), "复制")
        act_copy.setEnabled(has_sel)
        act_copy.triggered.connect(self.copy)
        act_paste = menu.addAction(menu_icon('fa6s.paste', MENU_PRIMARY), "粘贴")
        act_paste.setEnabled(self.canPaste() and not readonly)
        act_paste.triggered.connect(self.paste)
        act_del = menu.addAction(menu_icon('fa6s.trash-can', MENU_DANGER), "删除")
        act_del.setEnabled(has_sel and not readonly)
        act_del.triggered.connect(self._delete_selection)
        menu.addSeparator()
        act_all = menu.addAction(menu_icon('fa6s.square-check', MENU_PRIMARY), "全选")
        act_all.triggered.connect(self.selectAll)

        # ---- 代码块 / 双链的专属动作 ----
        at = self.cursorForPosition(pos) if pos is not None else self.textCursor()
        code_text = self.code_block_text(at)
        link_title = self.wiki_link_at(at)
        if code_text or link_title:
            menu.addSeparator()
        if code_text:
            menu.addAction(menu_icon('fa6s.copy', MENU_PRIMARY),
                           "复制这条命令").triggered.connect(
                lambda: self.code_action.emit("copy", code_text))
            menu.addAction(menu_icon('fa6s.screwdriver-wrench', MENU_CONFIG),
                           "复制并打开 ADB 工具箱").triggered.connect(
                lambda: self.code_action.emit("adb", code_text))
        if link_title:
            menu.addAction(menu_icon('fa6s.share-nodes', MENU_CONFIG),
                           f"打开双链「{link_title}」").triggered.connect(
                lambda: self.wiki_link_clicked.emit(link_title))
        return menu

    def _delete_selection(self):
        cursor = self.textCursor()
        if cursor.hasSelection():
            cursor.beginEditBlock()
            cursor.removeSelectedText()
            cursor.endEditBlock()

    def mousePressEvent(self, event):
        # Ctrl + 点击 = 打开双链（普通点击仍用于定位光标）
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and event.button() == Qt.MouseButton.LeftButton):
            cursor = self.cursorForPosition(event.pos())
            href = cursor.charFormat().anchorHref()
            if href.startswith(WIKI_HREF_PREFIX):
                self.wiki_link_clicked.emit(href[len(WIKI_HREF_PREFIX):])
                return
        super().mousePressEvent(event)

    def set_base_dir(self, base_dir: str):
        """图片相对路径（assets/x.png）的解析基准 —— 不设的话编辑器里显示不出图"""
        self.document().setBaseUrl(QUrl.fromLocalFile(base_dir.rstrip("/\\") + os.sep))

    def insert_image(self, rel_path: str, width: int = 320):
        image_format = QTextImageFormat()
        image_format.setName(rel_path)
        image_format.setWidth(width)
        cursor = self.textCursor()
        cursor.insertImage(image_format)
        self.setTextCursor(cursor)

    # ---------------- 行内格式 ----------------
    def _current_char_format(self) -> QTextCharFormat:
        return self.textCursor().charFormat()

    def toggle_bold(self):
        fmt = QTextCharFormat()
        is_bold = self._current_char_format().fontWeight() >= QFont.Weight.Bold
        fmt.setFontWeight(QFont.Weight.Normal if is_bold else QFont.Weight.Bold)
        self.mergeCurrentCharFormat(fmt)

    def toggle_italic(self):
        fmt = QTextCharFormat()
        fmt.setFontItalic(not self._current_char_format().fontItalic())
        self.mergeCurrentCharFormat(fmt)

    def toggle_code(self):
        """行内代码 = 切成等宽字体（导出时再变回 `反引号`）"""
        fmt = QTextCharFormat()
        is_mono = _MONO_FAMILY in (self._current_char_format().fontFamilies() or [])
        if is_mono:
            # 取消时把字体设回编辑器默认，而不是清空属性 —— 清空在 merge 里不生效
            fmt.setFontFamilies([self.font().family()])
        else:
            fmt.setFontFamilies([_MONO_FAMILY])
        self.mergeCurrentCharFormat(fmt)

    # ---------------- 块级格式 ----------------
    def _selected_blocks(self):
        document = self.document()
        cursor = self.textCursor()
        first = document.findBlock(cursor.selectionStart())
        last = document.findBlock(cursor.selectionEnd())
        blocks = []
        block = first
        while block.isValid():
            blocks.append(block)
            if block == last:
                break
            block = block.next()
        return blocks or [document.findBlock(cursor.position())]

    def _apply_block_format(self, mutate):
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for block in self._selected_blocks():
            block_format = QTextBlockFormat(block.blockFormat())
            mutate(block_format)
            QTextCursor(block).setBlockFormat(block_format)
        cursor.endEditBlock()

    def toggle_heading(self, level: int = 2):
        def mutate(block_format):
            block_format.setHeadingLevel(0 if block_format.headingLevel() else level)
        self._apply_block_format(mutate)

    def toggle_quote(self):
        def mutate(block_format):
            current = block_format.property(int(QTextFormat.Property.BlockQuoteLevel)) or 0
            block_format.setProperty(int(QTextFormat.Property.BlockQuoteLevel),
                                     0 if current else 1)
        self._apply_block_format(mutate)

    def toggle_list(self, style):
        cursor = self.textCursor()
        cursor.beginEditBlock()
        for block in self._selected_blocks():
            text_list = block.textList()
            block_cursor = QTextCursor(block)
            if text_list is not None and text_list.format().style() == style:
                # 再点一次取消：脱离列表（Qt 里用 objectIndex(-1) 表示"不在任何列表"）
                block_format = QTextBlockFormat(block.blockFormat())
                block_format.setObjectIndex(-1)
                block_format.setIndent(0)
                block_cursor.setBlockFormat(block_format)
            else:
                block_cursor.createList(style)
        cursor.endEditBlock()

    def insert_link(self, text: str = "链接文字", href: str = "https://"):
        cursor = self.textCursor()
        selected = cursor.selectedText().replace("\u2029", "\n")
        char_format = QTextCharFormat()
        char_format.setAnchor(True)
        char_format.setAnchorHref(href)
        if selected:
            cursor.insertText(selected, char_format)
        else:
            cursor.insertText(text, char_format)
        self.setTextCursor(cursor)

    # ---------------- 图片粘贴 / 拖入 ----------------
    def insertFromMimeData(self, source):
        if self._try_emit_image(source):
            return
        super().insertFromMimeData(source)

    def canInsertFromMimeData(self, source):
        if source.hasImage() or source.hasUrls():
            return True
        return super().canInsertFromMimeData(source)

    def dropEvent(self, event):
        if self._try_emit_image(event.mimeData()):
            event.acceptProposedAction()
            return
        super().dropEvent(event)

    def _try_emit_image(self, mime) -> bool:
        """是图片就发信号并返回 True（已消费）；否则返回 False 交回默认处理。"""
        if mime.hasImage():
            image = mime.imageData()
            if isinstance(image, QImage) and not image.isNull():
                self.image_source_ready.emit(image)
                return True
        if mime.hasUrls():
            for url in mime.urls():
                if not url.isLocalFile():
                    continue
                path = url.toLocalFile()
                if path.lower().endswith(IMAGE_EXTS) and os.path.isfile(path):
                    self.image_source_ready.emit(path)
                    return True
        return False


# 速查卡里的「键：值」行。键限 12 字内、不含空白，避免把普通句子误判成键值对
_QUICK_KV_RE = re.compile(r"^\s*([^：:\s]{1,12})\s*[：:]\s*(.+?)\s*$")


class QuickCard(QFrame):
    """速查卡片：项目置顶展示的速查条目。

    原来是「标题 + 正文第一行」，点一下跳到笔记 —— 但速查的全部价值就在
    「包名、Activity、账号」这几个值上，让人点进去再复制等于绕路。
    现在直接解析正文里的 `键：值` 行钉在卡片上，每个值配一个复制按钮；
    点卡片其它地方仍然是跳到笔记。
    """

    clicked = pyqtSignal(str)          # note_id
    copy_requested = pyqtSignal(str)   # 要复制的文本

    def __init__(self, note, parent=None):
        super().__init__(parent)
        self.setObjectName("KbQuickCard")
        self._note_id = note.id
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip(note.title)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 6, 8, 7)
        layout.setSpacing(3)

        title = QLabel(note.title)
        title.setObjectName("KbQuickCardTitle")
        layout.addWidget(title)

        rows = self._kv_rows(note.body)
        if rows:
            for key, value in rows[:3]:
                layout.addLayout(self._kv_row(key, value))
        else:
            first_line = next(
                (ln.strip() for ln in (note.body or "").splitlines() if ln.strip()), "")
            detail = QLabel(first_line or "（空）")
            detail.setObjectName("KbQuickCardBody")
            detail.setWordWrap(True)
            layout.addWidget(detail)
        self.setFixedWidth(208)

    @staticmethod
    def _kv_rows(body) -> list:
        """正文里的 `键：值` 行（最多取前 3 条）。"""
        rows = []
        for line in (body or "").splitlines():
            m = _QUICK_KV_RE.match(line)
            if not m:
                continue
            key, value = m.group(1).strip(), m.group(2).strip()
            if key and value and not value.startswith("[["):
                rows.append((key, value))
            if len(rows) >= 3:
                break
        return rows

    def _kv_row(self, key: str, value: str):
        row = QHBoxLayout()
        row.setSpacing(4)
        k = QLabel(key)
        k.setObjectName("KbQuickKey")
        k.setFixedWidth(48)
        row.addWidget(k)

        v = QLabel(value)
        v.setObjectName("KbQuickValue")
        v.setToolTip(value)
        # 包名动辄二三十字符，卡片只有 200px：自己按字符截断，靠 tooltip 看全
        metrics = v.fontMetrics()
        elided = metrics.elidedText(value, Qt.TextElideMode.ElideMiddle, 110)
        v.setText(elided)
        row.addWidget(v, 1)

        btn = QToolButton()
        btn.setObjectName("KbQuickCopy")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        btn.setToolTip(f"复制「{value}」")
        btn.setIcon(qta.icon('fa6s.copy', color='#8A9099'))
        btn.setIconSize(QSize(11, 11))
        btn.setFixedSize(18, 18)
        btn.clicked.connect(lambda _=False, t=value: self.copy_requested.emit(t))
        row.addWidget(btn)
        return row

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._note_id)
        super().mousePressEvent(event)


class KnowledgeView(QFrame):
    # 请求切到 ADB 工具箱页（代码块右键「复制并打开 ADB 工具箱」）
    toolbox_requested = pyqtSignal()
    """个人知识库页面。数据全部来自 KnowledgeModel，本视图不直接读写文件。"""

    def __init__(self, model, parent=None):
        super().__init__(parent)
        self.model = model
        self.setObjectName("KnowledgeView")
        self.setFrameStyle(QFrame.Shape.NoFrame)
        self.setAutoFillBackground(True)

        self._current_note_id = None
        self._item_by_note = {}      # note_id -> QTreeWidgetItem（改标题时就地更新）
        self._loading = False        # 载入内容期间不回写
        self._dirty = False
        self._is_dark = False
        self._tag_filter = ""        # 标签页当前筛的标签，空 = 全部
        # 需要跟随主题换色的图标按钮：[(QPushButton, 图标名, 用途)]
        self._icon_buttons = []

        # 自动保存：改动后停顿一下再落盘，连续输入只写一次
        self._save_timer = QTimer(self)
        self._save_timer.setSingleShot(True)
        self._save_timer.setInterval(AUTOSAVE_DELAY)
        self._save_timer.timeout.connect(self._flush_save)

        # 搜索防抖：边打边搜会让大库卡顿
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(200)
        self._search_timer.timeout.connect(self._run_search)

        self._tree_keeper = None
        self.setup_ui()
        self.refresh_tree()
        self.apply_theme()

    # ------------------------------------------------------------------
    # 主题
    # ------------------------------------------------------------------
    def _icon_color(self, role: str = 'button') -> str:
        """按当前主题给图标取色。

        为什么不能写死白色：页面工具栏这三个按钮没有页面级 QSS，白天模式下走的是
        平台默认的**浅色底**，白图标等于隐形（用户 2026-10-12 反馈「看不清图标」）。
        """
        dark = self._is_dark
        if role == 'primary':
            # 顶部四个动作按钮是蓝底（对齐主工具栏「刷新」），图标一律白
            return '#ffffff'
        if role == 'button':
            return '#e8eaed' if dark else '#3c4043'
        if role == 'menu':
            return '#dddddd' if dark else '#555555'
        if role == 'menu_danger':
            return '#ff8a80' if dark else '#e05555'
        # 编辑器工具条：中性灰，浅色/深色底上都看得清，不需要分主题
        return '#8a8f98'

    def _apply_icon_colors(self):
        """按当前主题刷新所有登记过的图标按钮"""
        for button, icon_name, role in self._icon_buttons:
            button.setIcon(qta.icon(icon_name, color=self._icon_color(role)))

    def apply_theme(self, theme_mode: ThemeMode = None):
        if theme_mode is None:
            theme_mode = (ThemeMode.DARK if Settings.get_theme_mode() == THEME_MODE_DARK
                          else ThemeMode.LIGHT)
        self._is_dark = (theme_mode == ThemeMode.DARK)
        # 编辑器里的双链颜色、代码块底色跟着主题走
        if hasattr(self, "body_edit"):
            self.body_edit.set_dark_mode(self._is_dark)

        has_wp = False
        try:
            wp_path = Settings.get_wallpaper_path()
            has_wp = bool(wp_path and os.path.exists(wp_path))
        except Exception:
            pass

        if theme_mode == ThemeMode.DARK:
            # 页面整张卡片：与「应用元素库 / 项目管理」同一套取值（那两页也是整页一张带框卡片）。
            # 有壁纸时底色透明让壁纸透出；注意写 rgba(...,0) 而不是关键字 transparent ——
            # 关键字会让 Qt 把该控件的调色板整份算成全黑，挂在它下面的原生弹窗会跟着变黑
            # （帮助中心踩过这个坑，见 help_view.py 的同名注释）。
            if has_wp:
                page_bg, page_border = "rgba(45, 45, 45, 0)", "rgba(85, 85, 85, 0.9)"
            else:
                page_bg, page_border = "#2d2d2d", "#555"
            container_bg = "transparent" if has_wp else "#2d2d2d"
            container_border = "rgba(85, 85, 85, 0.9)" if has_wp else "#555"
            text = "#eee"
            sub_text = "#9aa0a6"
            selected_bg = "#1e3a5f"
            hover_bg = "rgba(74, 74, 74, 0.6)"
            edit_bg = "#252525"
            card_bg = "#333333"
            card_hover = "#3d3d3d"
            sb_handle = "#666"
        else:
            if has_wp:
                page_bg, page_border = "rgba(255, 255, 255, 0)", "rgba(208, 208, 208, 0.9)"
            else:
                page_bg, page_border = "#ffffff", "#d0d0d0"
            container_bg = "transparent" if has_wp else "white"
            container_border = "rgba(208, 208, 208, 0.9)" if has_wp else "#d0d0d0"
            text = "#333"
            sub_text = "#888"
            selected_bg = "#d0e4f7"
            hover_bg = "#dfe2e6"
            edit_bg = "#ffffff"
            card_bg = "#f4f6f8"
            card_hover = "#e8edf2"
            sb_handle = "#c0c0c0"

        self.setStyleSheet(f"""
            #KnowledgeView {{
                background-color: {page_bg};
                border: 1px solid {page_border};
                border-radius: 8px;
            }}
            #KbTreeContainer, #KbEditorContainer {{
                background-color: {container_bg};
                border: 1px solid {container_border};
                border-radius: 8px;
            }}
            #KbTreeContainer QTreeWidget {{
                background-color: transparent;
                border: none;
                outline: none;
                color: {text};
                selection-background-color: transparent;
            }}
            #KbTreeContainer QTreeWidget::item {{
                height: 26px;
            }}
            /* 刻意不写 border-radius：选中/悬浮底色要铺满整行（带圆角会露出四个角，
               看着像一颗药丸，与帮助中心、执行页的树不一致） */
            #KbTreeContainer QTreeWidget::item:hover {{
                background-color: {hover_bg};
            }}
            #KbTreeContainer QTreeWidget::item:selected {{
                background-color: {selected_bg};
                color: {text};
            }}
            #KbQuickStrip {{
                background: transparent;
            }}
            #KbQuickCard {{
                background-color: {card_bg};
                border: 1px solid {container_border};
                border-radius: 6px;
            }}
            #KbQuickCard:hover {{
                background-color: {card_hover};
            }}
            #KbQuickCardTitle {{
                font-weight: 600;
                font-size: 12px;
                color: {text};
                background: transparent;
            }}
            #KbQuickCardBody {{
                font-size: 11px;
                color: {sub_text};
                background: transparent;
            }}
            #KbSectionLabel {{
                color: {sub_text};
                font-size: 12px;
                background: transparent;
            }}
            /* 编辑区右侧：大纲 / 被引用（一张浅色面板，与编辑器分开） */
            #KbSidePanel {{
                background-color: {card_bg};
                border: 1px solid {container_border};
                border-radius: 6px;
            }}
            #KbSideTabs::pane {{
                border: none;
                background: transparent;
            }}
            #KbSideTabs QTabBar::tab {{
                background: transparent;
                color: {sub_text};
                padding: 4px 8px;
                font-size: 11px;
                border: none;
                border-bottom: 2px solid transparent;
            }}
            #KbSideTabs QTabBar::tab:selected {{
                color: {text};
                border-bottom: 2px solid #1976D2;
            }}
            #KbOutlineList, #KbBacklinkList, #KbTagList {{
                background: transparent;
                border: none;
                outline: none;
                color: {text};
                font-size: 12px;
            }}
            #KbOutlineList::item, #KbBacklinkList::item, #KbTagList::item {{
                padding: 3px 5px;
                border-radius: 3px;
                font-size: 12px;
            }}
            #KbOutlineList::item:hover, #KbBacklinkList::item:hover,
            #KbTagList::item:hover {{
                background-color: {hover_bg};
            }}
            #KbOutlineList::item:selected, #KbBacklinkList::item:selected,
            #KbTagList::item:selected {{
                background-color: {selected_bg};
                color: {text};
            }}
            /* 速查卡的键值行：键弱、值强（要复制的是值），等宽让包名对齐 */
            #KbQuickKey {{
                font-size: 11px;
                color: {sub_text};
                background: transparent;
            }}
            #KbQuickValue {{
                font-size: 11px;
                color: {text};
                background: transparent;
                font-family: Consolas, "Courier New", monospace;
            }}
            #KbQuickCopy {{
                background: transparent;
                border: none;
                border-radius: 3px;
            }}
            #KbQuickCopy:hover {{
                background-color: {hover_bg};
            }}
            #KbLinkBtn {{
                background: transparent;
                border: none;
                color: {'#6EA8FF' if theme_mode == ThemeMode.DARK else '#2563EB'};
                font-size: 12px;
                padding: 2px 0;
            }}
            #KbLinkBtn:hover {{
                color: {'#8BB8FF' if theme_mode == ThemeMode.DARK else '#1D4FD7'};
            }}
            /* 标签胶囊：常用标签靠左靠前，选中态实心蓝 */
            #KbTagChip {{
                background-color: {edit_bg};
                border: 1px solid {container_border};
                border-radius: 11px;
                padding: 3px 10px;
                font-size: 12px;
                color: {text};
            }}
            #KbTagChip:hover {{
                background-color: {hover_bg};
            }}
            #KbTagChipActive {{
                background-color: {'#1E3557' if theme_mode == ThemeMode.DARK else '#EAF1FF'};
                border: 1px solid {'#2C4C7E' if theme_mode == ThemeMode.DARK else '#CFE0FF'};
                border-radius: 11px;
                padding: 3px 10px;
                font-size: 12px;
                color: {'#8BB8FF' if theme_mode == ThemeMode.DARK else '#2563EB'};
                font-weight: 600;
            }}
            #KbTitleEdit {{
                font-size: 15px;
                font-weight: 600;
                color: {text};
                background-color: {edit_bg};
                border: 1px solid {container_border};
                border-radius: 6px;
                padding: 6px 8px;
            }}
            #KbBodyEdit {{
                background-color: {edit_bg};
                color: {text};
                border: 1px solid {container_border};
                border-radius: 6px;
                padding: 6px;
                font-family: Consolas, "Microsoft YaHei", monospace;
                font-size: 13px;
            }}
            #KbSourceView {{
                background-color: {edit_bg};
                color: {text};
                border: 1px solid {container_border};
                border-radius: 6px;
                padding: 8px;
                font-family: Consolas, "Microsoft YaHei", monospace;
                font-size: 13px;
            }}
            /* 顶部四个动作按钮：对齐主工具栏的「刷新」按钮（蓝底白字 / 4px 圆角 / 26 高）。
               页面原来没有任何 QPushButton 规则，走平台默认灰按钮，深色主题下是深灰描边，
               和主界面完全两套观感（2026-11-06 反馈）。颜色写死、不跟主题变 —— 刷新按钮
               也是这么做的，两处一起变反而会不同步。 */
            #KbToolBtn {{
                background-color: {'#2A3038' if theme_mode == ThemeMode.DARK else '#FFFFFF'};
                color: {'#DDE3EC' if theme_mode == ThemeMode.DARK else '#2B313B'};
                border: 1px solid {'#3C4552' if theme_mode == ThemeMode.DARK else '#D8DEE8'};
                border-radius: 6px;
                padding: 0px 12px;
                font-weight: 500;
                min-height: 26px;
                max-height: 26px;
            }}
            #KbToolBtn:hover {{
                background-color: {'#343C46' if theme_mode == ThemeMode.DARK else '#F4F7FB'};
            }}
            #KbToolBtn:pressed {{
                background-color: {'#232930' if theme_mode == ThemeMode.DARK else '#E9EFF8'};
            }}
            #KbToolBtn:disabled {{
                background-color: {'#22262C' if theme_mode == ThemeMode.DARK else '#EEF1F5'};
                border-color: {'#30363F' if theme_mode == ThemeMode.DARK else '#E3E7EE'};
                color: {'#5C6572' if theme_mode == ThemeMode.DARK else '#9AA4B2'};
            }}
            #KbSearchInput, #KbTagsEdit {{
                background-color: {edit_bg};
                color: {text};
                border: 1px solid {container_border};
                border-radius: 6px;
                padding: 5px 8px;
            }}
            #KbSearchList {{
                background-color: transparent;
                border: none;
                outline: none;
                color: {text};
            }}
            #KbSearchList::item {{
                padding: 6px 8px;
                border-radius: 4px;
            }}
            #KbSearchList::item:hover {{
                background-color: {hover_bg};
            }}
            #KbSearchList::item:selected {{
                background-color: {selected_bg};
                color: {text};
            }}
            #KbTreeContainer QScrollBar:vertical, #KbSearchList QScrollBar:vertical {{
                background: transparent;
                width: 10px;
                margin: 0;
            }}
            #KbTreeContainer QScrollBar::handle:vertical, #KbSearchList QScrollBar::handle:vertical {{
                background: {sb_handle};
                border-radius: 5px;
                min-height: 30px;
            }}
            #KbTreeContainer QScrollBar::add-line:vertical, #KbTreeContainer QScrollBar::sub-line:vertical,
            #KbSearchList QScrollBar::add-line:vertical, #KbSearchList QScrollBar::sub-line:vertical {{
                height: 0;
            }}
        """)
        # 图标颜色跟着主题走（浅色底上白图标看不见）
        self._apply_icon_colors()

    # ------------------------------------------------------------------
    # UI 构建
    # ------------------------------------------------------------------
    def setup_ui(self):
        root = QVBoxLayout(self)
        root.setContentsMargins(10, 10, 10, 10)
        root.setSpacing(8)

        root.addLayout(self._build_toolbar())

        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.addWidget(self._build_tree_panel())
        self.splitter.addWidget(self._build_right_panel())
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setSizes([260, 760])
        self.splitter.setChildrenCollapsible(False)
        root.addWidget(self.splitter, 1)

        # 命令面板：Ctrl+Shift+P（Ctrl+P 已被「生成报告」占用）
        QShortcut(QKeySequence("Ctrl+Shift+P"), self).activated.connect(
            self._on_command_palette)
        # 双链：Ctrl+Shift+K（Ctrl+K 是普通链接）
        QShortcut(QKeySequence("Ctrl+Shift+K"), self).activated.connect(
            self._on_insert_wiki_link)

    def _build_toolbar(self):
        row = QHBoxLayout()
        row.setSpacing(8)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("KbSearchInput")
        self.search_input.setPlaceholderText("搜索全部项目（标题 / 正文 / 标签）…")
        self.search_input.setClearButtonEnabled(True)
        self.search_input.textChanged.connect(lambda _: self._search_timer.start())
        row.addWidget(self.search_input, 1)

        self.new_project_btn = QPushButton("新建项目")
        self.new_project_btn.setObjectName("KbToolBtn")
        self.new_project_btn.clicked.connect(self._on_new_project)
        row.addWidget(self.new_project_btn)
        self._icon_buttons.append((self.new_project_btn, 'fa6s.folder-plus', 'primary'))

        self.new_note_btn = QPushButton("新建条目")
        self.new_note_btn.setObjectName("KbToolBtn")
        self.new_note_btn.clicked.connect(self._on_new_note)
        row.addWidget(self.new_note_btn)
        self._icon_buttons.append((self.new_note_btn, 'fa6s.file-circle-plus', 'primary'))

        self.import_btn = QPushButton("导入")
        self.import_btn.setObjectName("KbToolBtn")
        self.import_btn.setToolTip("把已有的 .md / .txt 文档批量导入"
                                   "（语雀 / 飞书 / Obsidian 导出的目录也能直接选）")
        self.import_btn.clicked.connect(self._on_import)
        row.addWidget(self.import_btn)
        self._icon_buttons.append((self.import_btn, 'fa6s.file-import', 'primary'))

        self.export_btn = QPushButton("导出")
        self.export_btn.setObjectName("KbToolBtn")
        self.export_btn.setToolTip("把整个知识库导出为 Markdown 目录（含图片）")
        self.export_btn.clicked.connect(self._on_export)
        row.addWidget(self.export_btn)
        self._icon_buttons.append((self.export_btn, 'fa6s.file-export', 'primary'))

        # 标签聚合：跨项目看「同一类坑」，点一个标签筛出全部相关笔记
        self.tags_btn = QPushButton("标签")
        self.tags_btn.setObjectName("KbToolBtn")
        self.tags_btn.setToolTip("按标签跨项目查看（Ctrl+Shift+T）")
        self.tags_btn.clicked.connect(self._on_show_tags)
        row.addWidget(self.tags_btn)
        self._icon_buttons.append((self.tags_btn, 'fa6s.tags', 'primary'))

        # 四个按钮等宽：2 字（导入/导出）与 4 字（新建…）混排时右边缘参差不齐。
        # 96 比「新建项目 + 图标」的自然宽度再多 2px，其余按钮靠文字居中撑开
        for btn in (self.new_project_btn, self.new_note_btn,
                    self.import_btn, self.export_btn):
            btn.setFixedWidth(96)
        self.tags_btn.setFixedWidth(72)
        return row

    def _build_tree_panel(self):
        container = QFrame()
        container.setObjectName("KbTreeContainer")
        # 与帮助中心的容器保持一致：显式 NoFrame，边框完全交给样式表画，
        # 免得平台样式再叠一层自己的面板框
        container.setFrameStyle(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.tree.setColumnCount(1)
        self.tree.setIndentation(14)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        self.tree.currentItemChanged.connect(self._on_tree_selection)
        layout.addWidget(self.tree, 1)

        # 展开状态按节点 id 记住（默认全折叠，见 utils/tree_state.py）
        self._tree_keeper = tree_state.bind_tree(self.tree, "knowledge_tree")
        return container

    def _build_right_panel(self):
        container = QFrame()
        container.setObjectName("KbEditorContainer")
        container.setFrameStyle(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(container)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(8)

        self.right_stack = QStackedWidget()
        self.right_stack.addWidget(self._build_editor_page())
        self.right_stack.addWidget(self._build_search_page())
        self.tags_page = self._build_tags_page()
        self.right_stack.addWidget(self.tags_page)
        layout.addWidget(self.right_stack, 1)
        return container

    def _build_editor_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # ---- 速查卡片带（当前项目的「速查」条目，点一下跳过去）----
        # 直接放进布局、不套滚动区：FlowLayout 自己会换行，速查本就该短；
        # 套 QScrollArea 反而要处理 heightForWidth，得不偿失。
        self.quick_strip = QWidget()
        self.quick_strip.setObjectName("KbQuickStrip")
        self.quick_layout = FlowLayout(self.quick_strip, margin=0, spacing=8)
        layout.addWidget(self.quick_strip)

        # ---- 标题行：标题 + 分类 ----
        title_row = QHBoxLayout()
        title_row.setSpacing(8)
        self.title_edit = QLineEdit()
        self.title_edit.setObjectName("KbTitleEdit")
        self.title_edit.setPlaceholderText("条目标题")
        self.title_edit.textChanged.connect(self._on_content_changed)
        title_row.addWidget(self.title_edit, 1)

        self.category_combo = QComboBox()
        self.category_combo.addItems(CATEGORIES)
        self.category_combo.setFixedWidth(110)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        title_row.addWidget(self.category_combo)
        layout.addLayout(title_row)

        # ---- 标签行 ----
        tag_row = QHBoxLayout()
        tag_row.setSpacing(8)
        tag_label = QLabel("标签")
        tag_label.setObjectName("KbSectionLabel")
        tag_row.addWidget(tag_label)
        self.tags_edit = QLineEdit()
        self.tags_edit.setObjectName("KbTagsEdit")
        self.tags_edit.setPlaceholderText("多个标签用空格或逗号分隔，如：输入法 权限弹窗")
        self.tags_edit.textChanged.connect(self._on_content_changed)
        tag_row.addWidget(self.tags_edit, 1)
        layout.addLayout(tag_row)

        # ---- 编辑 / 源码 ----
        # 编辑器本身已是所见即所得，所以第二个页签不再是「预览」（那会和编辑长得一模一样），
        # 改成「源码」看实际存下来的 Markdown —— 导出前想核对格式时用得着。
        self.tabs = QTabWidget()
        self.body_edit = MarkdownEditor()
        self.body_edit.setObjectName("KbBodyEdit")
        self.body_edit.setPlaceholderText(
            "可直接粘贴或拖入截图，图片会自动保存。工具栏按钮即改即见效果。")
        self.body_edit.textChanged.connect(self._on_content_changed)
        self.body_edit.image_source_ready.connect(self._on_image_source)

        editor_side = QWidget()
        editor_layout = QVBoxLayout(editor_side)
        editor_layout.setContentsMargins(0, 0, 0, 0)
        editor_layout.setSpacing(6)
        editor_layout.addLayout(self._build_format_toolbar())
        editor_layout.addWidget(self.body_edit, 1)

        self.source_view = QPlainTextEdit()
        self.source_view.setObjectName("KbSourceView")
        self.source_view.setReadOnly(True)
        self.source_view.setPlaceholderText("（这条笔记的 Markdown 源码）")

        self.tabs.addTab(editor_side, "编辑")
        self.tabs.addTab(self.source_view, "源码")
        self.tabs.currentChanged.connect(self._on_tab_changed)

        # 编辑区右侧常驻「大纲 / 被引用」：长笔记要能一眼看到骨架，
        # 也要能看到「谁引用了我」。用固定宽度的侧栏而不是 splitter ——
        # 这两个列表宽度需求稳定，做成可拖拽反而容易拖坏。
        body_row = QHBoxLayout()
        body_row.setSpacing(8)
        body_row.addWidget(self.tabs, 1)
        body_row.addWidget(self._build_side_panel())
        layout.addLayout(body_row, 1)

        # ---- 状态行 ----
        status_row = QHBoxLayout()
        self.status_label = QLabel("")
        self.status_label.setObjectName("KbSectionLabel")
        status_row.addWidget(self.status_label)
        status_row.addStretch()
        self.hint_label = QLabel("")
        self.hint_label.setObjectName("KbSectionLabel")
        status_row.addWidget(self.hint_label)
        layout.addLayout(status_row)

        # 快捷键与工具条按钮同一套动作
        for seq, slot in (("Ctrl+B", self.body_edit.toggle_bold),
                          ("Ctrl+I", self.body_edit.toggle_italic),
                          ("Ctrl+K", self._on_insert_link)):
            QShortcut(QKeySequence(seq), self.body_edit).activated.connect(slot)

        self._editor_widgets = [self.title_edit, self.category_combo,
                                self.tags_edit, self.tabs]
        self._set_editor_enabled(False)

        # 双链点击 / 代码块右键动作
        self.body_edit.wiki_link_clicked.connect(self._on_wiki_link)
        self.body_edit.code_action.connect(self._on_code_action)
        # 大纲防抖：和自动保存用同一档停顿，避免两套节奏
        self._outline_timer = QTimer(self)
        self._outline_timer.setSingleShot(True)
        self._outline_timer.setInterval(300)
        self._outline_timer.timeout.connect(self._on_outline_timeout)
        return page

    def _on_outline_timeout(self):
        if self._current_note_id is None:
            return
        self._refresh_outline()
        # 标题可能刚改过，反链是按标题匹配的，得跟着重算
        self._refresh_backlinks(self._current_note_id)

    def _build_side_panel(self) -> QWidget:
        """编辑区右侧：大纲 / 被引用。

        两个列表都是「点一下就跳到那」的导航件，所以放在同一块窄栏里，
        用页签切换 —— 同时展开会把编辑器挤窄，而且两者很少同时看。
        """
        panel = QFrame()
        panel.setObjectName("KbSidePanel")
        panel.setFixedWidth(196)
        v = QVBoxLayout(panel)
        v.setContentsMargins(0, 0, 0, 0)
        v.setSpacing(0)

        self.side_tabs = QTabWidget()
        self.side_tabs.setObjectName("KbSideTabs")
        self.side_tabs.tabBar().setExpanding(True)

        # ---- 大纲 ----
        self.outline_list = QListWidget()
        self.outline_list.setObjectName("KbOutlineList")
        self.outline_list.setWordWrap(True)
        self.outline_list.itemClicked.connect(self._on_outline_clicked)
        self.side_tabs.addTab(self.outline_list, "大纲")

        # ---- 被引用 ----
        self.backlink_list = QListWidget()
        self.backlink_list.setObjectName("KbBacklinkList")
        self.backlink_list.setWordWrap(True)
        self.backlink_list.itemClicked.connect(self._on_backlink_clicked)
        self.side_tabs.addTab(self.backlink_list, "被引用")

        v.addWidget(self.side_tabs, 1)
        return panel

    # ---------------- 大纲 ----------------
    _HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*$", re.M)

    def _refresh_outline(self):
        """重建大纲。

        **不能扫正文文本找 `#`**：编辑器是富文本，标题存在 blockFormat.headingLevel 上，
        正文里根本没有井号（`toPlainText()` 拿到的是「现象」而不是「## 现象」）。
        """
        self.outline_list.clear()
        doc = self.body_edit.document()
        heads = []
        block = doc.begin()
        while block.isValid():
            level = int(block.blockFormat().headingLevel() or 0)
            title = block.text().strip()
            if level and title:
                heads.append((level, title, block.position()))
            block = block.next()
        if not heads:
            item = QListWidgetItem("（这条笔记没有标题）")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.outline_list.addItem(item)
            self.side_tabs.setTabText(0, "大纲")
            return
        for level, title, pos in heads:
            item = QListWidgetItem(title)
            item.setData(Qt.ItemDataRole.UserRole, pos)
            self.outline_list.addItem(item)
            self._apply_outline_indent(item, level)
        self.side_tabs.setTabText(0, f"大纲 {len(heads)}")

    @staticmethod
    def _apply_outline_indent(item: QListWidgetItem, level: int):
        font = item.font()
        font.setBold(level <= 2)
        item.setFont(font)
        item.setText(("    " * max(0, level - 1)) + item.text())

    def _on_outline_clicked(self, item):
        pos = item.data(Qt.ItemDataRole.UserRole)
        if pos is None:
            return
        cursor = self.body_edit.textCursor()
        cursor.setPosition(int(pos))
        self.body_edit.setTextCursor(cursor)
        self.body_edit.ensureCursorVisible()
        self.body_edit.setFocus()

    # ---------------- 被引用 ----------------
    def _refresh_backlinks(self, note_id: str):
        """扫全库，找出正文里写了 [[本笔记标题]] 的笔记。"""
        self.backlink_list.clear()
        note = self.model.get_note(note_id) if note_id else None
        if note is None or not note.title.strip():
            self.side_tabs.setTabText(1, "被引用")
            item = QListWidgetItem("（未打开笔记）")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.backlink_list.addItem(item)
            return
        title = note.title.strip()
        hits = []
        for other in self.model.get_notes():
            if other.id == note_id or not other.body:
                continue
            for m in WIKI_LINK_RE.finditer(other.body):
                if m.group(1).strip() == title:
                    hits.append((other, m.start()))
                    break
        if not hits:
            self.side_tabs.setTabText(1, "被引用")
            item = QListWidgetItem("还没有别的笔记引用它")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.backlink_list.addItem(item)
            return
        for other, _pos in hits:
            item = QListWidgetItem(other.title or "（无标题）")
            item.setData(Qt.ItemDataRole.UserRole, other.id)
            project = self.model.get_project(other.project_id)
            item.setToolTip((project.name + " · " if project else "") + other.category)
            self.backlink_list.addItem(item)
        self.side_tabs.setTabText(1, f"被引用 {len(hits)}")

    def _on_backlink_clicked(self, item):
        note_id = item.data(Qt.ItemDataRole.UserRole)
        if note_id:
            self._jump_to_note(note_id)

    # ---------------- 双链 / 代码块交互 ----------------
    def _on_wiki_link(self, title: str):
        """点双链：按标题在当前项目里找，找不到再找全库。"""
        title = (title or "").strip()
        if not title:
            return
        project_id = self._current_project_id()
        candidates = self.model.get_notes(project_id=project_id) if project_id else []
        for note in candidates:
            if note.title.strip() == title:
                self._jump_to_note(note.id)
                return
        for note in self.model.get_notes():
            if note.title.strip() == title:
                self._jump_to_note(note.id)
                return
        show_toast(self, f"没有找到叫「{title}」的笔记", duration=2000)

    def _on_insert_wiki_link(self):
        """选一条已有笔记插入双链（手打 [[ 也可以，这里只是省事）。"""
        notes = [n for n in self.model.get_notes() if n.title.strip()
                 and n.id != self._current_note_id]
        if not notes:
            show_toast(self, "还没有可引用的笔记", duration=2000)
            return
        from PyQt6.QtWidgets import QInputDialog
        titles = [n.title for n in notes]
        title, ok = QInputDialog.getItem(
            self, "插入双链", "引用哪条笔记：", titles, 0, False)
        if not ok or not title:
            return
        self.body_edit.insert_wiki_link(title)
        self.body_edit.setFocus()

    def _on_code_action(self, action: str, text: str):
        """代码块右键：复制，或复制后跳到 ADB 工具箱。"""
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        if action == "adb":
            # ADB 工具箱是「命令清单」制、没有自由输入框，所以只能把命令
            # 放进剪贴板并把人送过去；真正的执行仍由用户在那里点。
            self.toolbox_requested.emit()
            show_toast(self, "命令已复制，在 ADB 工具箱里粘贴或新建命令", duration=2500)
        else:
            show_toast(self, "命令已复制", duration=1500)

    def _build_tags_page(self) -> QWidget:
        """标签聚合页：跨项目按标签看笔记。

        两级导航用一个列表完成：先进「全部标签」，点一个标签就换成该标签的笔记，
        顶部给一条面包屑可以退回去。不并排放两个列表 —— 窄屏会挤成两列碎片。
        """
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.tag_summary = QLabel("")
        self.tag_summary.setObjectName("KbSectionLabel")
        layout.addWidget(self.tag_summary)

        # 标签用「胶囊流」而不是竖向列表：标签通常十几个到几十个，
        # 竖排一屏装不下还要滚，横排能一眼扫完，占的高度也稳定。
        self.tag_chip_area = QWidget()
        self.tag_chip_area.setObjectName("KbTagChipArea")
        self.tag_chip_layout = FlowLayout(self.tag_chip_area, margin=0, spacing=6)
        layout.addWidget(self.tag_chip_area)

        self.tag_note_list = QListWidget()
        self.tag_note_list.setObjectName("KbTagList")
        self.tag_note_list.itemClicked.connect(self._on_tag_item)
        layout.addWidget(self.tag_note_list, 1)
        return page

    def _on_show_tags(self):
        self._tag_filter = ""
        self._refresh_tags_page()
        self.right_stack.setCurrentWidget(self.tags_page)

    def _refresh_tags_page(self):
        self._clear_tag_chips()
        self.tag_note_list.clear()
        notes = self.model.get_notes()
        counts = {}
        for note in notes:
            for tag in note.tags:
                counts[tag] = counts.get(tag, 0) + 1

        if not counts:
            self.tag_summary.setText("还没有任何标签")
            item = QListWidgetItem("在笔记的「标签」行填几个词，就能在这里按标签聚合")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.tag_note_list.addItem(item)
            return

        # 「全部」+ 每个标签一个胶囊，按使用次数降序（常用的排前面）
        self._add_tag_chip("全部", len(notes), active=not self._tag_filter)
        for tag, cnt in sorted(counts.items(), key=lambda x: (-x[1], x[0])):
            self._add_tag_chip(tag, cnt, active=(tag == self._tag_filter))

        if self._tag_filter:
            matched = [n for n in notes if self._tag_filter in n.tags]
            self.tag_summary.setText(
                f"标签「{self._tag_filter}」· {len(matched)} 条笔记")
        else:
            matched = notes
            self.tag_summary.setText(
                f"共 {len(counts)} 个标签 · {len(notes)} 条笔记")

        if not matched:
            item = QListWidgetItem("这个标签下还没有笔记")
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.tag_note_list.addItem(item)
            return
        for note in matched:
            project = self.model.get_project(note.project_id)
            prefix = f"{project.name} · " if project else ""
            item = QListWidgetItem(f"{note.title or '（无标题）'}"
                                   f"    {prefix}{note.category}")
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            self.tag_note_list.addItem(item)

    def _clear_tag_chips(self):
        while self.tag_chip_layout.count():
            item = self.tag_chip_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _add_tag_chip(self, label: str, count: int, active: bool):
        btn = QPushButton(f"{label}  {count}")
        btn.setObjectName("KbTagChipActive" if active else "KbTagChip")
        btn.setCursor(Qt.CursorShape.PointingHandCursor)
        btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        tag = "" if label == "全部" else label
        btn.clicked.connect(lambda _=False, t=tag: self._on_tag_chip(t))
        self.tag_chip_layout.addWidget(btn)

    def _on_tag_chip(self, tag: str):
        self._tag_filter = tag
        self._refresh_tags_page()

    def _on_tag_item(self, item):
        note_id = item.data(Qt.ItemDataRole.UserRole)
        if note_id:
            self._jump_to_note(note_id)

    # ---------------- 命令面板 ----------------
    def _on_command_palette(self):
        from views.dialogs.kb_command_palette import KbCommandPalette
        dlg = KbCommandPalette(self.model, self._current_project_id() or "", self)
        dlg.command_triggered.connect(self._on_palette_command)
        dlg.note_opened.connect(self._jump_to_note)
        # 居中偏上（对齐 VS Code 的手感），而不是屏幕正中
        parent_geo = self.window().geometry()
        dlg.adjustSize()
        dlg.move(parent_geo.center().x() - dlg.width() // 2,
                 parent_geo.top() + 110)
        dlg.exec()

    def _on_palette_command(self, key: str):
        handlers = {
            "new-note": self._on_new_note,
            "new-project": self._on_new_project,
            "import": self._on_import,
            "export": self._on_export,
            "tags": self._on_show_tags,
        }
        handler = handlers.get(key)
        if handler:
            handler()

    def _build_format_toolbar(self):
        row = QHBoxLayout()
        row.setSpacing(4)

        def add(icon, tip, slot):
            btn = QPushButton()
            btn.setToolTip(tip)
            btn.setFixedSize(28, 26)
            btn.setFlat(True)
            btn.clicked.connect(slot)
            row.addWidget(btn)
            self._icon_buttons.append((btn, icon, 'flat'))

        add('fa6s.bold', "加粗 (Ctrl+B)", self.body_edit.toggle_bold)
        add('fa6s.italic', "斜体 (Ctrl+I)", self.body_edit.toggle_italic)
        add('fa6s.heading', "标题", self.body_edit.toggle_heading)
        add('fa6s.list-ul', "无序列表",
            lambda: self.body_edit.toggle_list(QTextListFormat.Style.ListDisc))
        add('fa6s.list-ol', "有序列表",
            lambda: self.body_edit.toggle_list(QTextListFormat.Style.ListDecimal))
        add('fa6s.quote-left', "引用", self.body_edit.toggle_quote)
        add('fa6s.code', "行内代码", self.body_edit.toggle_code)
        add('fa6s.file-code', "代码块（整段等宽，导出为围栏）",
            self.body_edit.toggle_code_block)
        add('fa6s.link', "插入链接 (Ctrl+K)", self._on_insert_link)
        add('fa6s.share-nodes', "插入双链 [[笔记]]（Ctrl+Shift+K）",
            self._on_insert_wiki_link)
        add('fa6s.image', "插入图片文件", self._on_insert_image_file)
        row.addStretch()
        return row

    def _build_search_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        self.search_summary = QLabel("")
        self.search_summary.setObjectName("KbSectionLabel")
        layout.addWidget(self.search_summary)

        self.search_list = QListWidget()
        self.search_list.setObjectName("KbSearchList")
        self.search_list.setWordWrap(True)
        self.search_list.itemClicked.connect(self._on_search_result)
        self.search_list.itemActivated.connect(self._on_search_result)
        layout.addWidget(self.search_list, 1)
        return page

    # ------------------------------------------------------------------
    # 树的构建与选择
    # ------------------------------------------------------------------
    def refresh_tree(self, select_note_id: str = None, select_project_id: str = None):
        """重建左树。

        选中还原的优先级：**有打开中的条目就优先还原它**，其次才看
        select_project_id —— 改标题/改分类这类"就地重建"不该把用户的上下文踢走。
        想强制选中某个项目（如新建项目后），调用方先自己把 _current_note_id 清掉。
        """
        if select_note_id is None:
            select_note_id = self._current_note_id
        self._tree_keeper.snapshot()
        with self._tree_keeper.pause():
            self.tree.blockSignals(True)
            self.tree.clear()
            self._item_by_note = {}
            for project in self.model.get_projects():
                pitem = QTreeWidgetItem(
                    [f"{project.name}（{self.model.count_notes(project.id)}）"])
                pitem.setData(0, Qt.ItemDataRole.UserRole, f"p:{project.id}")
                pitem.setData(0, Qt.ItemDataRole.UserRole + 1, (KIND_PROJECT, project.id))
                pitem.setIcon(0, qta.icon('fa6s.folder', color='#e0a24a'))
                self.tree.addTopLevelItem(pitem)

                for category in CATEGORIES:
                    notes = self.model.get_notes(project_id=project.id, category=category)
                    citem = QTreeWidgetItem([f"{category}（{len(notes)}）"])
                    citem.setData(0, Qt.ItemDataRole.UserRole,
                                  f"c:{project.id}:{category}")
                    citem.setData(0, Qt.ItemDataRole.UserRole + 1,
                                  (KIND_CATEGORY, (project.id, category)))
                    citem.setIcon(0, qta.icon('fa6s.tag', color='#7f8fa6'))
                    pitem.addChild(citem)
                    for note in notes:
                        nitem = QTreeWidgetItem([note.title])
                        nitem.setData(0, Qt.ItemDataRole.UserRole, f"n:{note.id}")
                        nitem.setData(0, Qt.ItemDataRole.UserRole + 1,
                                      (KIND_NOTE, note.id))
                        nitem.setToolTip(0, note.title)
                        citem.addChild(nitem)
                        self._item_by_note[note.id] = nitem
            self.tree.blockSignals(False)
        self._tree_keeper.restore()
        self._update_tag_completer()

        if select_note_id and select_note_id in self._item_by_note:
            self.tree.setCurrentItem(self._item_by_note[select_note_id])
        elif select_project_id:
            for i in range(self.tree.topLevelItemCount()):
                item = self.tree.topLevelItem(i)
                if item.data(0, Qt.ItemDataRole.UserRole) == f"p:{select_project_id}":
                    self.tree.setCurrentItem(item)
                    break

    def _update_tag_completer(self):
        completer = QCompleter(self.model.all_tags(), self)
        completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        completer.setFilterMode(Qt.MatchFlag.MatchContains)
        self.tags_edit.setCompleter(completer)

    def _on_tree_selection(self, current, _previous):
        if current is None:
            return
        payload = current.data(0, Qt.ItemDataRole.UserRole + 1)
        if not payload:
            return
        kind, value = payload
        if kind == KIND_NOTE:
            self._open_note(value)
        elif kind == KIND_CATEGORY:
            self._open_first_note(value[0], value[1])
        else:
            self._open_first_note(value, None)

    def _open_first_note(self, project_id: str, category: str = None):
        """点项目 / 分类时打开它的第一条条目 —— 右栏因此不必再做一个「概览」形态"""
        notes = self.model.get_notes(project_id=project_id, category=category)
        if not notes:
            self._show_empty_state()
            return
        self._open_note(notes[0].id)

    def _show_empty_state(self):
        self._flush_save()
        self._current_note_id = None
        self._loading = True
        self.title_edit.clear()
        self.tags_edit.clear()
        self.body_edit.clear()
        self.source_view.clear()
        self._loading = False
        self._dirty = False
        self._set_editor_enabled(False)
        self._clear_quick_cards()
        self.status_label.setText("")
        self.hint_label.setText("该项目还没有条目 · 点「新建条目」开始记录")

    # ------------------------------------------------------------------
    # 打开 / 编辑 / 保存
    # ------------------------------------------------------------------
    def _open_note(self, note_id: str):
        note = self.model.get_note(note_id)
        if note is None or note_id == self._current_note_id:
            return
        self._flush_save()          # 切走之前先把上一条的改动落盘
        self._current_note_id = note_id
        self._loading = True
        self.title_edit.setText(note.title)
        idx = self.category_combo.findText(note.category)
        self.category_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.tags_edit.setText(" ".join(note.tags))
        # 图片的相对路径（assets/x.png）要有个基准目录才解析得出来，否则编辑器里只显示占位
        self.body_edit.set_base_dir(self.model.note_base_dir(note.id))
        self.body_edit.set_markdown(note.body)
        self._loading = False
        self._dirty = False
        self._set_editor_enabled(True)
        self._refresh_quick_cards(note.project_id)
        self.right_stack.setCurrentIndex(0)
        if self.tabs.currentIndex() == 1:
            self._refresh_source_view()
        self.status_label.setText(f"已保存 · {note.updated}")
        self.hint_label.setText("")
        self._refresh_outline()
        self._refresh_backlinks(note.id)

    def _set_editor_enabled(self, enabled: bool):
        for widget in self._editor_widgets:
            widget.setEnabled(enabled)

    def _on_tab_changed(self, index: int):
        if index == 1:
            self._refresh_source_view()

    def _refresh_source_view(self):
        """「源码」页签：显示当前内容转出来的 Markdown（只读）"""
        self.source_view.setPlainText(self.body_edit.to_markdown())

    def _on_content_changed(self):
        if self._loading or self._current_note_id is None:
            return
        self._dirty = True
        self.status_label.setText("编辑中…")
        self._save_timer.start()
        # 大纲跟着正文走。这里也走防抖：每敲一个字重建一次列表会明显卡顿
        self._outline_timer.start()

    def _on_category_changed(self, _index):
        if self._loading or self._current_note_id is None:
            return
        # 分类决定条目挂在树上哪个节点，必须立刻落盘 + 重建树，不能等防抖
        self._save_timer.stop()
        self._dirty = True
        self._flush_save()

    @staticmethod
    def _parse_tags(text: str):
        return [t for t in re.split(r"[,，;；\s]+", text or "") if t]

    def _flush_save(self):
        if not self._dirty or self._current_note_id is None:
            return
        note_id = self._current_note_id
        note = self.model.get_note(note_id)
        if note is None:
            return
        self._dirty = False
        category = self.category_combo.currentText()
        category_moved = (category != note.category)
        self.model.update_note(
            note_id,
            title=self.title_edit.text().strip() or "未命名条目",
            body=self.body_edit.to_markdown(),
            tags=self._parse_tags(self.tags_edit.text()),
            category=category,
        )
        note = self.model.get_note(note_id)
        self.status_label.setText(f"已保存 · {note.updated}")
        if category_moved:
            # 换了分类 = 换了树节点，只能重建；重建后把选中还原回来
            self.refresh_tree(select_note_id=note_id)
            self._refresh_quick_cards(note.project_id)
        else:
            item = self._item_by_note.get(note_id)
            if item is not None:
                item.setText(0, note.title)
                item.setToolTip(0, note.title)

    # ------------------------------------------------------------------
    # 速查卡片
    # ------------------------------------------------------------------
    def _clear_quick_cards(self):
        while self.quick_layout.count():
            item = self.quick_layout.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        # 卡片清空后整条隐藏：空 FlowLayout 高度为 0 看不见，但仍占着布局位置，
        # 留着会让标题行上方多出一段说不清的空隙
        self.quick_strip.setVisible(False)

    def _refresh_quick_cards(self, project_id: str):
        self._clear_quick_cards()
        cards = self.model.quick_cards(project_id)
        self.quick_strip.setVisible(bool(cards))
        for note in cards:
            card = QuickCard(note)
            card.clicked.connect(self._jump_to_note)
            card.copy_requested.connect(self._on_quick_copy)
            self.quick_layout.addWidget(card)

    def _on_quick_copy(self, text: str):
        """速查卡上的复制按钮：直接进剪贴板，不打断手上的事。"""
        from PyQt6.QtWidgets import QApplication
        QApplication.clipboard().setText(text)
        show_toast(self, "已复制", duration=1200)

    def _jump_to_note(self, note_id: str):
        item = self._item_by_note.get(note_id)
        if item is not None:
            self.tree.setCurrentItem(item)
        # 必须显式打开：setCurrentItem 在"目标已是当前项"时**不发** currentItemChanged，
        # 光靠信号会出现"点了卡片但右栏没换"（_open_note 自己会对同一 id 去重，重复调无害）
        self._open_note(note_id)

    # ------------------------------------------------------------------
    # 新建 / 删除 / 排序
    # ------------------------------------------------------------------
    def _current_project_id(self):
        """当前上下文所属的项目：有打开条目就取它的，否则取树上选中的项目"""
        note = self.model.get_note(self._current_note_id) if self._current_note_id else None
        if note is not None:
            return note.project_id
        item = self.tree.currentItem()
        if item is not None:
            payload = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if payload:
                kind, value = payload
                if kind == KIND_PROJECT:
                    return value
                if kind == KIND_CATEGORY:
                    return value[0]
        return None

    def _on_new_project(self):
        text, ok = InputDialog.get_text(
            self, "新建项目", "项目名称（如「A 车型」）:", "", "给这个项目起个名字")
        if not ok or not text:
            return
        use_template = QuestionDialog.ask(
            self, "新建项目", f"要为「{text}」生成标准模板吗？",
            "模板会预建四条骨架：速查 / 差异点 / 踩坑 / 环境。",
            yes_text="用模板", no_text="空白项目")
        project = self.model.add_project(text, use_template=use_template)
        # 先清掉当前条目：refresh_tree 是「有打开条目就优先还原它」的语义，
        # 不清的话新项目根本选不上，选中还停在旧条目上
        self._current_note_id = None
        self.refresh_tree(select_project_id=project.id)
        if not use_template:
            self._show_empty_state()
        show_toast(parent=self, message=f"已创建项目「{project.name}」")

    def _on_new_note(self):
        project_id = self._current_project_id()
        if project_id is None:
            WarningDialog.show_warning(self, "提示", "请先新建一个项目。")
            return
        # 分类默认取树上选中的分类；否则用「差异点」——比「速查」更常用来随手记
        category = CATEGORIES[1]
        item = self.tree.currentItem()
        if item is not None:
            payload = item.data(0, Qt.ItemDataRole.UserRole + 1)
            if payload and payload[0] == KIND_CATEGORY and payload[1][0] == project_id:
                category = payload[1][1]
        note = self.model.add_note(project_id, category, title="未命名条目")
        self._current_note_id = None          # 置空，保证 _open_note 真正载入
        self.refresh_tree(select_note_id=note.id)
        self.tabs.setCurrentIndex(0)          # 新建 → 直接进编辑
        self._open_note(note.id)
        self.title_edit.setFocus()
        self.title_edit.selectAll()

    def _on_rename_project(self, project_id: str):
        project = self.model.get_project(project_id)
        if project is None:
            return
        text, ok = InputDialog.get_text(self, "重命名项目", "项目名称:", project.name)
        if ok and text and self.model.rename_project(project_id, text):
            self.refresh_tree(select_project_id=project_id)

    def _on_delete_project(self, project_id: str):
        project = self.model.get_project(project_id)
        if project is None:
            return
        count = self.model.count_notes(project_id)
        if not ConfirmDeleteDialog.ask(
                self, "删除项目", f"确定删除项目「{project.name}」吗？",
                f"该项目下的 {count} 条笔记与图片会一并删除，且不可恢复。"):
            return
        self._dirty = False
        self._save_timer.stop()
        self._current_note_id = None
        self.model.delete_project(project_id)
        self.refresh_tree()
        self._show_empty_state()
        show_toast(parent=self, message=f"已删除项目「{project.name}」")

    def _on_delete_note(self, note_id: str):
        note = self.model.get_note(note_id)
        if note is None:
            return
        if not ConfirmDeleteDialog.ask(
                self, "删除条目", f"确定删除「{note.title}」吗？",
                "该条目引用的图片会一并删除，且不可恢复。"):
            return
        project_id = note.project_id
        self._dirty = False                   # 别在删除之后又把改动写回去
        self._save_timer.stop()
        self._current_note_id = None
        self.model.delete_note(note_id)
        self.refresh_tree(select_project_id=project_id)

    def _on_move_project(self, project_id: str, delta: int):
        if self.model.move_project(project_id, delta):
            self.refresh_tree(select_project_id=project_id)

    def _on_tree_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        menu = QMenu()
        if item is None:
            menu.addAction(menu_icon('fa6s.folder-plus', MENU_PRIMARY), "新建项目",
                           self._on_new_project)
            menu.exec(self.tree.viewport().mapToGlobal(pos))
            return

        payload = item.data(0, Qt.ItemDataRole.UserRole + 1)
        if not payload:
            return
        kind, value = payload
        if kind == KIND_PROJECT:
            menu.addAction(menu_icon('fa6s.file-circle-plus', MENU_PRIMARY), "新建条目",
                           self._on_new_note)
            menu.addSeparator()
            menu.addAction(menu_icon('fa6s.pen', MENU_PRIMARY), "重命名项目",
                           lambda: self._on_rename_project(value))
            menu.addAction(menu_icon('fa6s.arrow-up', MENU_PRIMARY), "上移",
                           lambda: self._on_move_project(value, -1))
            menu.addAction(menu_icon('fa6s.arrow-down', MENU_PRIMARY), "下移",
                           lambda: self._on_move_project(value, 1))
            menu.addSeparator()
            menu.addAction(menu_icon('fa6s.trash-can', MENU_DANGER), "删除项目",
                           lambda: self._on_delete_project(value))
        elif kind == KIND_CATEGORY:
            menu.addAction(menu_icon('fa6s.file-circle-plus', MENU_PRIMARY),
                           "在此分类下新建条目", self._on_new_note)
        else:
            menu.addAction(menu_icon('fa6s.pen', MENU_PRIMARY), "打开",
                           lambda: self._open_note(value))
            menu.addSeparator()
            menu.addAction(menu_icon('fa6s.trash-can', MENU_DANGER), "删除条目",
                           lambda: self._on_delete_note(value))
        menu.exec(self.tree.viewport().mapToGlobal(pos))

    # ------------------------------------------------------------------
    # 搜索
    # ------------------------------------------------------------------
    def _run_search(self):
        keyword = self.search_input.text().strip()
        if not keyword:
            self.right_stack.setCurrentIndex(0)
            return
        hits = self.model.search(keyword)
        self.search_list.clear()
        for hit in hits:
            note = hit.note
            if hit.matched == 'title':
                second = f"{hit.project_name} · {note.category}"
            else:
                second = f"{hit.project_name} · {note.category} · {hit.snippet}"
            item = QListWidgetItem(f"{note.title}\n{second}")
            item.setData(Qt.ItemDataRole.UserRole, note.id)
            item.setIcon(qta.icon('fa6s.file-lines', color=self._icon_color('flat')))
            self.search_list.addItem(item)
        self.search_summary.setText(
            f"「{keyword}」命中 {len(hits)} 条" if hits
            else f"没有找到含「{keyword}」的内容")
        self.right_stack.setCurrentIndex(1)

    def _on_search_result(self, item):
        note_id = item.data(Qt.ItemDataRole.UserRole)
        if not note_id:
            return
        self.search_input.clear()             # 清空即回到编辑页，行为可预期
        self.right_stack.setCurrentIndex(0)
        self._jump_to_note(note_id)

    # ------------------------------------------------------------------
    # 插入图片 / 链接
    # ------------------------------------------------------------------
    def _on_image_source(self, source):
        """编辑器抛来的图片：QImage（粘贴的位图）或 str（图片文件路径）"""
        if self._current_note_id is None:
            show_toast(parent=self, message="请先选择或新建一个条目")
            return
        suffix = ".png"
        try:
            if isinstance(source, QImage):
                buffer = QBuffer()
                buffer.open(QBuffer.OpenModeFlag.WriteOnly)
                source.save(buffer, "PNG")
                data = bytes(buffer.data())
            else:
                suffix = os.path.splitext(source)[1] or ".png"
                with open(source, "rb") as f:
                    data = f.read()
        except Exception as e:
            WarningDialog.show_warning(self, "插入图片失败", str(e))
            return
        if not data:
            return
        rel = self.model.save_asset(self._current_note_id, data, suffix)
        self.body_edit.insert_image(rel)
        self._on_content_changed()

    def _on_insert_image_file(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择图片", "", "图片 (*.png *.jpg *.jpeg *.bmp *.gif *.webp)")
        if path:
            self._on_image_source(path)

    def _on_insert_link(self):
        self.body_edit.insert_link()

    # ------------------------------------------------------------------
    # 导入 / 导出
    # ------------------------------------------------------------------
    def _on_import(self):
        """从 .md / .txt 批量导入：对话框里先扫描预览，确认后才落库"""
        self.flush()          # 先把正在编辑的内容落盘，免得导入后被覆盖
        dlg = KbImportDialog(self.model, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        stats = dlg.stats
        self.refresh_tree()
        if not stats["notes"] and not stats["skipped"]:
            return
        detail = []
        if stats["skipped"]:
            detail.append(f"跳过 {stats['skipped']} 条同名条目")
        if stats["images"]:
            detail.append(f"图片 {stats['images']} 张已一并导入")
        if stats["missing_images"]:
            detail.append(f"{stats['missing_images']} 张图片在源目录里没找到，"
                          f"正文里的图片链接会显示不出来")
        WarningDialog.show_warning(
            self, "导入完成",
            f"已导入 {stats['notes']} 条笔记，新建 {stats['projects']} 个项目。",
            "；".join(detail) if detail else "")

    def _on_export(self):
        if not self.model.get_projects():
            WarningDialog.show_warning(self, "提示", "知识库还是空的，先记两条再导出。")
            return
        self.flush()
        dest = QFileDialog.getExistingDirectory(self, "选择导出目录")
        if not dest:
            return
        try:
            stats = self.model.export_markdown(dest)
        except Exception as e:
            WarningDialog.show_warning(self, "导出失败", str(e))
            return
        WarningDialog.show_warning(
            self, "导出完成",
            f"已导出 {stats['projects']} 个项目 / {stats['notes']} 条笔记。",
            f"图片 {stats['images']} 张已一并复制。\n目录：{dest}")

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def flush(self):
        """外部（切页 / 退出）想确保内容落盘时调一下"""
        self._save_timer.stop()
        self._flush_save()

    def hideEvent(self, event):
        self.flush()
        super().hideEvent(event)
