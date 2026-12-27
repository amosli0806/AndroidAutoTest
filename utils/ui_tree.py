# utils/ui_tree.py
"""uiautomator dump 出来的 UI 层级树的解析与「按坐标命中控件」判定。

同一份规则被两处共用：
    录制反查 —— controllers/step_controller.py，点完设备后把点击点还原成控件
    元素拾取 —— views/dialogs/element_pick_dialog.py，在截图面板上点控件取定位

规则（与录制端历史行为保持一致，改这里两边一起变）：
    1. 收集所有 bounds 覆盖该坐标的节点，祖先与后代都算
    2. 排序档位：可点击 > 有文案(text/desc) > 仅资源 ID，同档取面积最小
       —— 用户点的多半是可点击控件；只按「面积最小」会把分隔线、图标选出来
    3. 命中带 resource-id 时，统计**同一窗口内**同 ID 的节点数与序号，
       解决「列表项共用一个 ID」时回放点错行的问题
    4. 全都没有属性时（自绘界面：游戏 / Flutter），仍按档位兜底返回一个节点，
       由调用方决定是否退化成坐标
"""
from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from typing import List, Optional, Tuple

BOUNDS_RE = re.compile(r"\[(-?\d+),(-?\d+)\]\[(-?\d+),(-?\d+)\]")

# 文本定位值的长度上限：超长文案当定位值既难维护又容易撞，
# 录制端一直用 60 字，拾取器保持一致。
TEXT_LOCATOR_MAX = 60

Candidate = Tuple[int, dict, bool, object]   # (area, info, has_attr, window_root)


def parse_bounds(text) -> Optional[Tuple[int, int, int, int]]:
    """把 `[l,t][r,b]` 解析成 (left, top, right, bottom)，失败返回 None。"""
    if not text:
        return None
    m = BOUNDS_RE.search(text)
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)))


def parse_xml(xml_str) -> Optional[ET.Element]:
    """解析 dump 出来的 XML；空串或坏 XML 返回 None（调用方按「dump 失败」处理）。"""
    if not xml_str:
        return None
    try:
        return ET.fromstring(xml_str)
    except Exception:
        return None


def collect_candidates(node, x: int, y: int,
                       out: Optional[list] = None, window=None) -> List[Candidate]:
    """递归收集所有 bounds 覆盖 (x, y) 的节点。

    `<hierarchy>` 的直接子节点是各个窗口，逐个带上「所属窗口」身份再往下走 ——
    计算同类元素序号时要限定在同一窗口内（不同包可能复用同一个 resource-id）。
    """
    if out is None:
        out = []

    if window is None and node.tag == "hierarchy":
        for child in node:
            collect_candidates(child, x, y, out, window=child)
        return out
    if window is None:
        window = node

    bounds = parse_bounds(node.get("bounds"))
    if bounds:
        left, top, right, bottom = bounds
        if left <= x <= right and top <= y <= bottom:
            area = max(0, right - left) * max(0, bottom - top)
            rid = (node.get("resource-id") or "").strip()
            text = (node.get("text") or "").strip()
            desc = (node.get("content-desc") or "").strip()
            info = {
                "resourceId": rid,
                "text": text,
                "description": desc,
                "className": node.get("class"),
                "package": node.get("package") or "",
                "clickable": node.get("clickable") == "true",
                "enabled": node.get("enabled") != "false",   # 缺省视为可用
                "bounds": bounds,
            }
            out.append((area, info, bool(rid or text or desc), window))

    for child in node:
        collect_candidates(child, x, y, out, window=window)
    return out


def _sort_key(c: Candidate):
    """(档位, 面积)：0 = 可点击，1 = 有文案，2 = 仅资源 ID / 无文案。"""
    area, info, _, _ = c
    if info.get("clickable"):
        tier = 0
    elif info.get("text") or info.get("description"):
        tier = 1
    else:
        tier = 2
    return (tier, area)


def compute_instance(window_root, target_rid: str,
                     target_bounds) -> Tuple[int, int]:
    """统计同一窗口内 resource-id == target_rid 的节点数，并算出目标节点的序号。

    序号按 (top, left) 排序，从 0 起；target_bounds 为空时序号给 0。
    """
    if not target_rid:
        return 1, 0

    siblings = []
    for node in window_root.iter():
        rid = (node.get("resource-id") or "").strip()
        if rid != target_rid:
            continue
        b = parse_bounds(node.get("bounds"))
        if b:
            siblings.append((b[1], b[0], b))       # (top, left, bounds)

    count = len(siblings)
    if count == 0 or target_bounds is None:
        return count, 0

    siblings.sort(key=lambda item: (item[0], item[1]))
    for idx, (_, _, b) in enumerate(siblings):
        if b == tuple(target_bounds):
            return count, idx
    return count, 0


def choose_best(candidates: List[Candidate]) -> Optional[dict]:
    """从候选里挑一个，并补上 resourceIdCount / instance。"""
    if not candidates:
        return None

    # 优先：有属性（资源 ID / 文案 / 描述）的节点
    with_attr = [c for c in candidates if c[2]]
    pool = with_attr if with_attr else candidates
    pool.sort(key=_sort_key)

    _, info, _, window_root = pool[0]
    info = dict(info)                              # 别污染候选里的原字典
    if info.get("resourceId"):
        count, instance = compute_instance(
            window_root, info["resourceId"], info.get("bounds"))
        info["resourceIdCount"] = count
        info["instance"] = instance
    else:
        info["resourceIdCount"] = 1
        info["instance"] = 0
    return info


def find_node_at(root, x: int, y: int) -> Optional[dict]:
    """按坐标命中控件的对外入口。root 是 `<hierarchy>` 元素。"""
    if root is None:
        return None
    try:
        return choose_best(collect_candidates(root, int(x), int(y)))
    except Exception:
        return None


def locator_for(info: dict, x: Optional[int] = None,
                y: Optional[int] = None,
                preferred: Optional[str] = None) -> Tuple[str, str]:
    """由命中节点生成「定位方式 + 定位值」，优先级：资源 ID > 文本 > 描述 > 坐标。

    preferred：调用方当前选中的定位方式（如动作卡片里已经选了「坐标」）。
        - 「坐标」：只要给了点击点就直接返回该点坐标（不依赖控件）；
          自绘界面/游戏里层级往往只有全屏根节点，按默认优先级会永远给出
          根节点的资源 ID，用户选坐标就是为了点哪取哪。
        - 「资源ID / 文本 / 描述」：该控件支持这一项时优先用它；不支持再按
          默认优先级回退，避免拿到空值。
        XPath 需要层级根才能生成，由调用方（拾取面板）自行处理。
    返回的定位方式与卡片里的下拉选项完全一致（资源ID / 文本 / 描述 / 坐标）。
    """
    info = info or {}
    rid = (info.get("resourceId") or "").strip()
    text = (info.get("text") or "").strip()
    desc = (info.get("description") or "").strip()

    pref = (preferred or "").strip()
    if pref == "坐标" and x is not None and y is not None:
        return "坐标", f"{int(x)},{int(y)}"
    if pref == "资源ID" and rid:
        return "资源ID", rid
    if pref == "文本" and text and len(text) <= TEXT_LOCATOR_MAX:
        return "文本", text
    if pref == "描述" and desc:
        return "描述", desc

    if rid:
        return "资源ID", rid
    if text and len(text) <= TEXT_LOCATOR_MAX:
        return "文本", text
    if desc:
        return "描述", desc

    if x is None or y is None:
        b = info.get("bounds")
        if b:
            x = (b[0] + b[2]) // 2
            y = (b[1] + b[3]) // 2
    if x is None or y is None:
        return "坐标", ""
    return "坐标", f"{int(x)},{int(y)}"


def suggest_element_name(info: Optional[dict]) -> str:
    """给命中控件猜一个元素名：资源 ID 末段 > 文本 > 描述 > 「元素」。

    拾取后存进元素库、或元素库对话框拾取后填名称时用，省得手打。
    """
    if not info:
        return "元素"
    rid = (info.get("resourceId") or "").strip()
    if rid:
        return rid.rsplit("/", 1)[-1]
    text = (info.get("text") or "").strip()
    if text:
        return text[:20]
    desc = (info.get("description") or "").strip()
    if desc:
        return desc[:20]
    return "元素"


def locator_exists(root, loc_type: str, value: str) -> Optional[bool]:
    """在已解析的层级里判断一个定位值是否还在（批量校验元素用）。

    为什么不用 uiautomator2 的 exists()：它每次调用都要 dump 一次，车机单次
    8~12 秒，校验 20 个元素就是好几分钟。这里复用「一次 dump + 本地匹配」，
    20 个元素仍然只有一次 dump 的开销。

    返回 True / False；无法在本地判定时返回 None（调用方显示「未校验」）：
        XPath —— ElementTree 只支持很窄的语法，交给调用方另判
        坐标 / 图像 —— 本来就没有语义可查
    """
    if root is None:
        return None
    v = (value or "").strip()
    if not v:
        return None
    try:
        nodes = list(root.iter("node"))
    except Exception:
        return None

    if loc_type == "资源ID":
        return any((n.get("resource-id") or "").strip() == v for n in nodes)
    if loc_type == "文本":
        return any((n.get("text") or "").strip() == v for n in nodes)
    if loc_type == "描述":
        return any((n.get("content-desc") or "").strip() == v for n in nodes)
    return None


def describe_node(info: Optional[dict]) -> str:
    """一句话说明命中的是哪个控件，给拾取面板的预览条 / 日志用。"""
    if not info:
        return "未命中控件"

    b = info.get("bounds")
    size = f"{b[2] - b[0]}×{b[3] - b[1]}" if b else "?"
    parts = []
    rid = (info.get("resourceId") or "").strip()
    if rid:
        # 完整 ID 太长，预览条只留最后一段，完整的在定位值里
        parts.append(f"id={rid.rsplit('/', 1)[-1]}")
    text = (info.get("text") or "").strip()
    if text:
        parts.append(f"文本「{text[:16]}{'…' if len(text) > 16 else ''}」")
    desc = (info.get("description") or "").strip()
    if desc:
        parts.append(f"描述「{desc[:12]}{'…' if len(desc) > 12 else ''}」")
    cls = (info.get("className") or "").rsplit(".", 1)[-1]
    if cls:
        parts.append(cls)
    parts.append(f"{size}px")
    if not info.get("clickable"):
        parts.append("不可点击")
    if not info.get("enabled", True):
        parts.append("已禁用")

    dup = int(info.get("resourceIdCount") or 1)
    if dup > 1:
        parts.append(f"同 ID 共 {dup} 个（第 {int(info.get('instance') or 0) + 1} 个）")

    return " · ".join(parts) if parts else "命中控件"


# ---------------------------------------------------------------- 应用可视化页面
def _with_instance(info: dict, window_root) -> dict:
    """给候选节点补上「同 ID 共几个 / 第几个」，与 choose_best 同一套规则。"""
    info = dict(info)
    if info.get("resourceId"):
        count, instance = compute_instance(
            window_root, info["resourceId"], info.get("bounds"))
        info["resourceIdCount"] = count
        info["instance"] = instance
    else:
        info["resourceIdCount"] = 1
        info["instance"] = 0
    return info


def hit_chain(root, x: int, y: int) -> List[dict]:
    """按坐标命中的所有候选，**推荐的那个排第一**，其余由内到外。

    与 find_node_at 的区别：那个只给一个结论；这里给整条候选链，供
    「应用可视化」页面用 ↑↓ 在「按钮 → 按钮所在的布局 → 整个列表」之间
    上下切换。排序沿用同一套规则（可点击 > 有文案 > 仅 ID，同档面积小的
    优先），所以链首与 find_node_at 的结果一致。
    """
    if root is None:
        return []
    try:
        candidates = collect_candidates(root, int(x), int(y))
    except Exception:
        return []
    if not candidates:
        return []
    with_attr = [c for c in candidates if c[2]]
    pool = with_attr if with_attr else list(candidates)
    pool.sort(key=_sort_key)
    chain, seen = [], set()
    for _area, info, _has, window_root in pool:
        key = (tuple(info.get("bounds") or ()), info.get("resourceId"),
               info.get("text"), info.get("className"))
        if key in seen:
            continue
        seen.add(key)
        chain.append(_with_instance(info, window_root))
    return chain


def _xpath_attr(attr: str, value: str) -> str:
    """生成 `//*[@attr="value"]`；值里两种引号都出现时返回空串（页面显示「无」）。"""
    if '"' not in value:
        return f'//*[@{attr}="{value}"]'
    if "'" not in value:
        return f"//*[@{attr}='{value}']"
    return ""


def _node_path(node, info) -> str:
    """按「同 tag 兄弟序号」拼出节点路径，如 android.widget.FrameLayout[1]/…"""
    if node is None:
        return ""
    target_bounds = tuple(info.get("bounds") or ())
    target_class = info.get("className") or ""
    if not target_bounds:
        return ""

    def walk(parent, prefix):
        counts = {}
        for child in parent:
            tag = child.tag if isinstance(child.tag, str) else "node"
            counts[tag] = counts.get(tag, 0) + 1
            path = f"{prefix}/{tag}[{counts[tag]}]"
            if (tuple(parse_bounds(child.get("bounds")) or ()) == target_bounds
                    and (child.get("class") or "") == target_class):
                return path
            found = walk(child, path)
            if found:
                return found
        return ""

    return walk(node, "").lstrip("/")


def xpath_for(root, info: Optional[dict]) -> str:
    """由命中节点生成 u2 可用的 XPath（优先级同 locator_for）。

    优先属性式（短、可读、跨版本稳）：resource-id → text → content-desc；
    三样都空（自绘界面）才退化成「类名 + 同级序号」的路径式。
    返回空串表示生成不了 —— 页面里这一行显示「无」。
    """
    if not info:
        return ""
    rid = (info.get("resourceId") or "").strip()
    if rid:
        expr = _xpath_attr("resource-id", rid)
        if expr:
            return expr
    text = (info.get("text") or "").strip()
    if text and len(text) <= TEXT_LOCATOR_MAX:
        expr = _xpath_attr("text", text)
        if expr:
            return expr
    desc = (info.get("description") or "").strip()
    if desc:
        expr = _xpath_attr("content-desc", desc)
        if expr:
            return expr
    path = _node_path(root, info)
    return f"//{path}" if path else ""
