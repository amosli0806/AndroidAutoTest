"""警示（橙）/ 危险（红）实心按钮的渐变令牌。

与方案 A 钴蓝主按钮同一套做法：竖向微渐变 + 更深一档的 1px 描边 +
悬停/按下各一档明暗，视觉上有轻微的立体感，而不是一块平涂色。
"""


def warning_btn(is_dark: bool) -> dict:
    if is_dark:
        return {
            "bg": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F2A94A, stop:1 #D27C0E)",
            "border": "#A9660D",
            "hover": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F7B65F, stop:1 #DF8A1B)",
            "pressed": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #CE8417, stop:1 #AF6B08)",
            "disabled_bg": "#22262C",
            "disabled_fg": "#5C6572",
            "disabled_border": "#30363F",
        }
    return {
        "bg": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F5A130, stop:1 #DC7500)",
        "border": "#BD6400",
        "hover": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F7AC42, stop:1 #E07D0B)",
        "pressed": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #D9820B, stop:1 #BF6700)",
        "disabled_bg": "#EEF1F5",
        "disabled_fg": "#9AA4B2",
        "disabled_border": "#E3E7EE",
    }


def danger_btn(is_dark: bool) -> dict:
    if is_dark:
        return {
            "bg": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #E66F6F, stop:1 #C54444)",
            "border": "#9F3333",
            "hover": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EF7E7E, stop:1 #D15454)",
            "pressed": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #BA3D3D, stop:1 #9F3131)",
            "disabled_bg": "#22262C",
            "disabled_fg": "#5C6572",
            "disabled_border": "#30363F",
        }
    return {
        "bg": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #EB6C6C, stop:1 #CC3E3E)",
        "border": "#AC3030",
        "hover": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #F07A7A, stop:1 #D64A4A)",
        "pressed": "qlineargradient(x1:0,y1:0,x2:0,y2:1, stop:0 #C43A3A, stop:1 #A93030)",
        "disabled_bg": "#EEF1F5",
        "disabled_fg": "#9AA4B2",
        "disabled_border": "#E3E7EE",
    }
