"""MCP 工具分组与按需暴露（默认 assist）。

体验结论（见扩展方向第三章）：AI 真正能替人省时间的只有「自动化 / 语音 / 知识库」，
ADB 运维与性能采集单发即可、人工更快，且风险高，因此默认不再暴露。

每个大类在设置页都是「三态父项 + 可单独勾选的子项」，配置里存的是**叶子组列表**。

叶子组（也是 `groups` 配置的可选值）：

* device       设备与控件：设备列表、截图、UI 查找/层级、点击/输入/滑动/按键/启动/等待/断言
* case         用例执行：列用例、执行用例（含状态/停止）、执行套件
* edit         用例编辑：探索草稿、存为新用例、步骤增删改排、用例复制/改名/删除
* asset        套件与元素：套件增删列、元素库增列
* report       报告与分析：报告列表/读取、失败 AI 分析
* voice_use    用例与播报：语音用例列表、播报、回执验证
* voice_cfg    语音设置：读取/更新引擎、音色、语速、唤醒词
* kb_read      浏览与读取：列出、读取笔记
* kb_write     新建与删除：新建/更新、删除笔记
* api          接口自动化：列出 / 执行（默认关）
* ops_info     设备信息与文件：硬件信息、logcat 快照、推拉文件
* ops_log      日志与录屏：实时 logcat、录屏
* ops_perf     性能采集与基线：采集、报告、基线与对比
* ops_stress   压测与网络：Monkey、抓包、弱网
* ops_app      应用与系统：安装/卸载/清数据、堆转储、重启

预设：

* assist   = device + case + edit + asset + report + voice_use + voice_cfg + kb_read + kb_write（44 个，默认）
* auto     = 5 个自动化子组
* full     = 全部 15 组
* core     = auto（兼容别名）
* standard = auto + kb（兼容别名）

父组名 auto / voice / kb / ops 仍可在 `--tools=` 或配置里使用，展开成对应子组；
旧组名 gen / content 也仍识别。未在映射表里的新增工具默认归入默认档。
"""
from __future__ import annotations

import json
import os
from typing import Iterable, Optional

from utils.app_paths import data_path

DEVICE = "device"
CASE = "case"
EDIT = "edit"
ASSET = "asset"
REPORT = "report"
VOICE_USE = "voice_use"
VOICE_CFG = "voice_cfg"
KB_READ = "kb_read"
KB_WRITE = "kb_write"
API = "api"
OPS_INFO = "ops_info"
OPS_LOG = "ops_log"
OPS_PERF = "ops_perf"
OPS_STRESS = "ops_stress"
OPS_APP = "ops_app"

TOOL_GROUPS = {
    DEVICE: frozenset({
        "device_list", "screenshot", "ui_find", "ui_dump",
        "tap", "input_text", "swipe", "press_key", "launch_app",
        "wait_until", "assert",
    }),
    CASE: frozenset({
        "list_cases", "run_case", "run_case_status", "run_case_stop",
        "run_suite",
    }),
    EDIT: frozenset({
        "explore_and_draft", "draft_status", "save_case",
        "step_list", "step_edit", "step_loop", "step_update", "step_move",
        "case_copy", "case_rename", "case_delete",
    }),
    ASSET: frozenset({
        "suite_list", "suite_save", "suite_delete",
        "element_list", "element_upsert",
    }),
    REPORT: frozenset({
        "report_list", "report_read", "ai_analyze_failure",
    }),
    VOICE_USE: frozenset({
        "voice_list_cases", "voice_speak", "voice_verify",
    }),
    VOICE_CFG: frozenset({
        "voice_settings_get", "voice_settings_update",
    }),
    KB_READ: frozenset({
        "knowledge_list", "knowledge_read",
    }),
    KB_WRITE: frozenset({
        "knowledge_upsert_note", "knowledge_delete_note",
    }),
    API: frozenset({
        "api_list", "api_run",
    }),
    OPS_INFO: frozenset({
        "adb_device_info", "adb_logcat_snapshot", "adb_pull", "adb_push",
    }),
    OPS_LOG: frozenset({
        "logcat_start", "logcat_read", "logcat_stop",
        "screenrecord_start", "screenrecord_stop",
    }),
    OPS_PERF: frozenset({
        "perf_start", "perf_status", "perf_stop", "perf_sessions",
        "perf_report", "perf_compare", "perf_baseline_save",
        "perf_baseline_delete", "perf_baselines",
    }),
    OPS_STRESS: frozenset({
        "monkey_start", "monkey_status", "monkey_stop",
        "tcpdump_start", "tcpdump_stop",
        "weak_net_apply", "weak_net_clear",
    }),
    OPS_APP: frozenset({
        "app_install", "app_uninstall", "app_clear_data",
        "hprof_dump", "device_reboot",
    }),
}

# 设置页的层级结构：(父项标题, 子组元组)。子组为空表示该项直接对应一个叶子组。
UI_TREE = (
    ("自动化", (DEVICE, CASE, EDIT, ASSET, REPORT)),
    ("语音播报", (VOICE_USE, VOICE_CFG)),
    ("知识库", (KB_READ, KB_WRITE)),
    ("接口自动化", ()),          # 只有 2 个工具，不再细分
    ("设备运维", (OPS_INFO, OPS_LOG, OPS_PERF, OPS_STRESS, OPS_APP)),
)

AUTO_SUBGROUPS = (DEVICE, CASE, EDIT, ASSET, REPORT)
VOICE_SUBGROUPS = (VOICE_USE, VOICE_CFG)
KB_SUBGROUPS = (KB_READ, KB_WRITE)
OPS_SUBGROUPS = (OPS_INFO, OPS_LOG, OPS_PERF, OPS_STRESS, OPS_APP)

# 父组名（旧配置 / 命令行仍可用）-> 子组元组
PARENT_GROUPS = {
    "auto": AUTO_SUBGROUPS,
    "voice": VOICE_SUBGROUPS,
    "kb": KB_SUBGROUPS,
    "ops": OPS_SUBGROUPS,
}

# 旧分组名 -> 工具集合（老配置里写了 gen / content 时不至于失效）
_LEGACY_GROUPS = {
    "gen": frozenset({"explore_and_draft", "draft_status", "save_case"}),
    "content": frozenset().union(*(
        TOOL_GROUPS[g] for g in
        (DEVICE, CASE, EDIT, ASSET, REPORT, VOICE_USE, VOICE_CFG,
         KB_READ, KB_WRITE, API)
    )),
}

PROFILES = {
    "assist": (DEVICE, CASE, EDIT, ASSET, REPORT,
               VOICE_USE, VOICE_CFG, KB_READ, KB_WRITE),
    "auto": AUTO_SUBGROUPS,
    "full": tuple(TOOL_GROUPS),
    # 兼容别名：旧配置沿用时不至于回退成 full（那会暴露更多工具）
    "core": AUTO_SUBGROUPS,
    "standard": AUTO_SUBGROUPS + KB_SUBGROUPS,
}
DEFAULT_PROFILE = "assist"
CONFIG_FILE = "mcp_config.json"

# 设置页展示用：叶子组名称与一句话说明
GROUP_LABELS = {
    DEVICE: "设备与控件",
    CASE: "用例执行",
    EDIT: "用例编辑",
    ASSET: "套件与元素",
    REPORT: "报告与分析",
    VOICE_USE: "用例与播报",
    VOICE_CFG: "语音设置",
    KB_READ: "浏览与读取",
    KB_WRITE: "新建与删除",
    API: "接口自动化",
    OPS_INFO: "设备信息与文件",
    OPS_LOG: "日志与录屏",
    OPS_PERF: "性能采集与基线",
    OPS_STRESS: "压测与网络",
    OPS_APP: "应用与系统",
}
GROUP_DESCRIPTIONS = {
    DEVICE: "设备列表、截图、界面查询与交互",
    CASE: "运行用例与套件、查看状态和停止执行",
    EDIT: "AI 生成用例、编辑步骤、管理用例",
    ASSET: "查看和管理套件与元素库",
    REPORT: "查看报告、AI 分析失败原因",
    VOICE_USE: "语音用例列表、播报与回执验证",
    VOICE_CFG: "查看和修改引擎、音色、语速等设置",
    KB_READ: "浏览和读取知识库笔记",
    KB_WRITE: "新建、更新和删除知识库笔记",
    API: "列出并执行接口自动化用例",
    OPS_INFO: "设备信息、logcat 快照、文件推拉",
    OPS_LOG: "实时 logcat 与屏幕录制",
    OPS_PERF: "采集性能指标、报告、基线与对比",
    OPS_STRESS: "Monkey 压测、抓包与弱网模拟",
    OPS_APP: "安装卸载应用、清空数据、堆转储与重启",
}
DEFAULT_GROUPS = tuple(PROFILES[DEFAULT_PROFILE])

# 各组 schema 体积（2026-12-14 按真实 tools/list 实测，仅用于设置页估算）。
# 增删工具后需要重新测量，否则估算值会偏。
GROUP_CHARS = {
    DEVICE: 5450,
    CASE: 1919,
    EDIT: 4564,
    ASSET: 1411,
    REPORT: 912,
    VOICE_USE: 847,
    VOICE_CFG: 847,
    KB_READ: 507,
    KB_WRITE: 886,
    API: 707,
    OPS_INFO: 813,
    OPS_LOG: 1150,
    OPS_PERF: 2643,
    OPS_STRESS: 2616,
    OPS_APP: 1459,
}
CHARS_PER_TOKEN = 2.5


def estimate_tokens(groups: Iterable[str]) -> int:
    """按组粗估 token（只用于设置页展示，不参与任何功能判断）。"""
    chars = sum(GROUP_CHARS.get(g, 0) for g in groups)
    return int(round(chars / CHARS_PER_TOKEN)) if chars else 0


def all_grouped() -> set:
    names = set()
    for members in TOOL_GROUPS.values():
        names |= set(members)
    for members in _LEGACY_GROUPS.values():
        names |= set(members)
    return names


def _expand(token: str, grouped: set, known: set) -> Optional[set]:
    """把「叶子组 / 父组 / profile / 旧组名 / 单工具」展开成工具集合。"""
    if token in PROFILES:
        result = set()
        for group in PROFILES[token]:
            result |= set(TOOL_GROUPS[group])
        return result & known
    if token in TOOL_GROUPS:
        return set(TOOL_GROUPS[token]) & known
    if token in PARENT_GROUPS:
        result = set()
        for group in PARENT_GROUPS[token]:
            result |= set(TOOL_GROUPS[group])
        return result & known
    if token in _LEGACY_GROUPS:
        return set(_LEGACY_GROUPS[token]) & known
    if token in known:
        return {token}
    return None


def _members_for(profile: str, unassigned: set) -> set:
    result = set()
    for group in PROFILES.get(profile, PROFILES[DEFAULT_PROFILE]):
        result |= set(TOOL_GROUPS[group])
    # 未标注组的新工具默认进默认档
    result |= unassigned
    return result


def _apply_changes(base: set, add: Iterable[str], remove: Iterable[str],
                   grouped: set, known: set,
                   warnings: list) -> set:
    result = set(base)
    for token in add or []:
        expanded = _expand(str(token).strip(), grouped, known)
        if expanded is None:
            warnings.append(f"忽略未知的工具/组：{token}")
            continue
        result |= expanded
    for token in remove or []:
        expanded = _expand(str(token).strip(), grouped, known)
        if expanded is None:
            warnings.append(f"忽略未知的工具/组：{token}")
            continue
        result -= expanded
    return result


def parse_tools_arg(argv: Iterable[str]) -> Optional[str]:
    """从命令行找 `--tools=...` 或 `--tools ...`，返回值原样字符串。"""
    argv = list(argv)
    for i, item in enumerate(argv):
        if item.startswith("--tools="):
            return item.split("=", 1)[1]
        if item == "--tools" and i + 1 < len(argv):
            return argv[i + 1]
    return None


def read_config() -> dict:
    path = data_path(CONFIG_FILE)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        tools = data.get("tools")
        return tools if isinstance(tools, dict) else {}
    except Exception:
        return {}


def read_selected_groups() -> list:
    """设置页用：当前勾选的叶子组（按固定顺序）。

    配置里写了显式 `groups` 就用它（父组名会展开成子组）；
    只写了 `profile` 就按预设展开；都没写则用默认档。
    """
    cfg = read_config()
    raw = cfg.get("groups")
    picked = []
    if isinstance(raw, list) and raw:
        for name in raw:
            token = str(name).strip().lower()
            if token in TOOL_GROUPS:
                picked.append(token)
            elif token in PARENT_GROUPS:
                picked.extend(PARENT_GROUPS[token])
    else:
        profile = str(cfg.get("profile") or DEFAULT_PROFILE).strip().lower()
        if profile not in PROFILES:
            profile = DEFAULT_PROFILE
        picked = list(PROFILES[profile])
    seen = set(picked)
    return [g for g in TOOL_GROUPS if g in seen]


def save_selected_groups(groups: Iterable[str]) -> bool:
    """设置页用：把勾选的叶子组写成配置。

    全部取消勾选时退回默认档，避免把 AI 削成 0 个工具。
    """
    picked = [g for g in TOOL_GROUPS if g in set(groups or [])]
    if not picked:
        picked = list(DEFAULT_GROUPS)
    payload = {"tools": {"groups": picked}}
    try:
        path = data_path(CONFIG_FILE)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        return True
    except Exception:
        return False


def group_tool_counts(known_tools: Optional[Iterable[str]] = None) -> dict:
    """设置页用：每个叶子组的工具数。"""
    known = set(known_tools) if known_tools is not None else None
    out = {}
    for group, members in TOOL_GROUPS.items():
        out[group] = len(members & known) if known is not None else len(members)
    return out


def resolve(argv: Optional[Iterable[str]] = None,
            known_tools: Optional[Iterable[str]] = None):
    """返回 (启用的工具集合, 说明文本, warnings)。

    优先级：`--tools=` > `data/mcp_config.json` > 默认 assist。
    配置里 `groups` 优先于 `profile`（设置页写的就是 `groups`）。
    """
    known = set(known_tools or [])
    grouped = all_grouped() & known if known else all_grouped()
    unassigned = known - grouped if known else set()
    warnings: list = []
    spec = parse_tools_arg(argv or [])

    if spec is not None:
        tokens = [t.strip() for t in spec.split(",") if t.strip()]
        enabled = set()
        remove = []
        for token in tokens:
            if token.startswith("-"):
                remove.append(token[1:])
                continue
            expanded = _expand(token, grouped, known or grouped)
            if expanded is None:
                warnings.append(f"忽略未知的工具/组：{token}")
                continue
            enabled |= expanded
        if not enabled and not remove:
            warnings.append("--tools 未命中任何工具，回退为 full")
            enabled = set(known or grouped) | unassigned
        elif not enabled:
            # 只有排除项（--tools=-monkey_start）：从 full 开始减
            enabled = set(known or grouped) | unassigned
        enabled = _apply_changes(enabled, [], remove, grouped,
                                 known or grouped, warnings)
        source = f"命令行 --tools={spec}"
    else:
        cfg = read_config()
        raw_groups = cfg.get("groups")
        if isinstance(raw_groups, list) and raw_groups:
            enabled = set()
            valid = []
            for name in raw_groups:
                expanded = _expand(str(name).strip().lower(), grouped,
                                   known or grouped)
                if expanded is None:
                    warnings.append(f"配置里的分组不认识：{name}")
                    continue
                enabled |= expanded
                valid.append(str(name).strip().lower())
            enabled &= (known or grouped)
            source = "配置 groups=" + ",".join(valid)
            if not enabled:
                warnings.append("配置 groups 未命中任何工具，回退为默认档")
                enabled = _members_for(DEFAULT_PROFILE, unassigned)
                enabled &= (known or grouped)
        else:
            profile = str(cfg.get("profile") or DEFAULT_PROFILE).strip().lower()
            if profile not in PROFILES:
                warnings.append(
                    f"配置里的 profile 不认识：{profile}，回退为 {DEFAULT_PROFILE}")
                profile = DEFAULT_PROFILE
            enabled = _members_for(profile, unassigned)
            enabled &= (known or grouped)
            source = (f"配置 profile={profile}" if cfg
                      else f"默认 {DEFAULT_PROFILE}")
        enabled = _apply_changes(enabled, cfg.get("add") or [],
                                 cfg.get("remove") or [], grouped,
                                 known or grouped, warnings)

    # 未标注组的新工具永远进默认档，避免“忘记标注就消失”
    enabled |= unassigned
    return enabled, source, warnings
