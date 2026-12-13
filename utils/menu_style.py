"""小型下拉菜单（导入 / 导出这类两三项的菜单）的统一紧凑外观。

参数定于 2026-12-13 重做 ADB 工具箱「指令管理」菜单时：
4px 外留白、行高约 27、图标紧贴文字、悬停时图标与文字一起变主色。
项目里还有三处同类菜单（自动化用例 / 接口 / 语音），统一走这里，
避免各写一份、参数慢慢漂移。
"""

from PyQt6.QtCore import Qt


def menu_palette(is_dark: bool) -> dict:
    if is_dark:
        return {
            "bg": "#2b2d30", "border": "#3A3F45", "text": "#DFE3E8",
            "hover_bg": "#1E3350", "hover_text": "#64B5F6",
            "sep": "#3A3F45",
            "icon": "#9AA3AD", "icon_active": "#64B5F6",
            "danger": "#F08A8A", "danger_active": "#FF9B9B",
        }
    return {
        "bg": "#ffffff", "border": "#E4E7EC", "text": "#2B2F36",
        "hover_bg": "#E9F2FC", "hover_text": "#1976D2",
        "sep": "#E4E7EC",
        "icon": "#6B7280", "icon_active": "#1976D2",
        "danger": "#D14343", "danger_active": "#1976D2",
    }


def compact_menu_qss(menu_name: str, is_dark: bool) -> str:
    c = menu_palette(is_dark)
    return f"""
        QMenu#{menu_name} {{
            background-color: {c['bg']};
            border: 1px solid {c['border']};
            border-radius: 6px;
            padding: 4px;
        }}
        QMenu#{menu_name}::item {{
            background: transparent;
            /* 左内边距只留 8：图标列宽由 Qt 自己算，写大了会叠加、把文字推远 */
            padding: 6px 16px 6px 8px;
            margin: 1px 2px;
            border-radius: 4px;
            color: {c['text']};
            font-size: 13px;
        }}
        QMenu#{menu_name}::item:selected {{
            background-color: {c['hover_bg']};
            color: {c['hover_text']};
        }}
        QMenu#{menu_name}::separator {{
            height: 1px;
            background: {c['sep']};
            margin: 4px 6px;
        }}
        QMenu#{menu_name}::icon {{
            left: 8px;
        }}
    """


def apply_compact_menu(menu, is_dark: bool, icons: dict, danger_texts=()):
    """套用紧凑外观 + 按主题重建图标（悬停时图标跟着文字变色）。

    icons        {菜单项文案: qtawesome 图标名}
    danger_texts 需要红色图标的项（如「删除指令」）
    """
    import qtawesome as qta

    menu.setWindowFlags(
        Qt.WindowType.Popup
        | Qt.WindowType.FramelessWindowHint
        | Qt.WindowType.NoDropShadowWindowHint
    )
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
    menu.setStyleSheet(compact_menu_qss(menu.objectName(), is_dark))

    c = menu_palette(is_dark)
    for act in menu.actions():
        name = icons.get(act.text())
        if not name:
            continue
        danger = act.text() in danger_texts
        act.setIcon(qta.icon(
            name,
            color=(c["danger"] if danger else c["icon"]),
            color_active=(c["danger_active"] if danger else c["icon_active"]),
        ))
