import os, sys, tempfile, shutil, traceback
sys.path.insert(0, '.')
tmp = tempfile.mkdtemp()
os.environ['CHONGSHI_APP_DIR'] = tmp
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
out = []
try:
    from PyQt6.QtWidgets import QApplication
    app = QApplication([])
    from utils.icons import (menu_icon, MENU_PRIMARY, MENU_CONFIG, MENU_DANGER)

    names = [('fa6s.rotate-left', MENU_PRIMARY), ('fa6s.rotate-right', MENU_PRIMARY),
             ('fa6s.scissors', MENU_PRIMARY), ('fa6s.copy', MENU_PRIMARY),
             ('fa6s.paste', MENU_PRIMARY), ('fa6s.trash-can', MENU_DANGER),
             ('fa6s.square-check', MENU_PRIMARY),
             ('fa6s.screwdriver-wrench', MENU_CONFIG), ('fa6s.share-nodes', MENU_CONFIG)]
    bad = [n for n, c in names if menu_icon(n, c).pixmap(16, 16).isNull()]
    out.append(f'中文菜单图标 {len(names)} 个，无效: {bad or "无"}')

    # 直接验证编辑器右键菜单构建（不 exec）
    from views.knowledge_view import MarkdownEditor
    e = MarkdownEditor()
    e.set_markdown('## 标题\n正文 [[环境信息]]\n\n```\nadb shell ls\n```')
    out.append('编辑器内容已设')

    # 模拟 contextMenuEvent 的构建部分：直接调私有逻辑不可行（会 exec），
    # 改为检查关键方法能跑
    out.append('code_block_text: ' + repr(e.code_block_text()))
    out.append('wiki_link_at: ' + repr(e.wiki_link_at()))
except Exception:
    out.append('EXC:\n' + traceback.format_exc())
finally:
    with open(os.path.join(os.environ['TEMP'], 'kb_cn.txt'), 'w', encoding='utf-8') as f:
        f.write('\n'.join(out))
    shutil.rmtree(tmp, ignore_errors=True)
