# models/voice_model.py
"""语音播报的数据模型：独立的「语音用例」库 + 引擎设置。

持久化到 data/voice_data.json，结构：
    {
      "settings": {...},
      "groups": [{"id", "name"}],                       # 分组（对应项目树里的"功能模块"）
      "cases":  [{"id", "name", "group_id", "steps": [...]}]
    }

steps 是统一的步骤列表，每个元素带 kind 区分类型：
    {"kind": "phrase", "text", "delay"}               # 播报步骤：念给车机听的文案
    {"kind": "verify", "keywords": [...]}             # 检测步骤：预期结果（回执验证）

播报后面紧跟的检测步骤，就是对那句播报的预期结果 ——
执行时播完先等 delay，再抓车机日志按检测步骤的关键词判定。
这个结构与「自动化编辑」里"步骤 + 断言"的心智一致，方便后续导出/导入按步骤编排。

两个关键约定：
  1. **语音用例和「自动化编辑」里的用例是两套东西，不共用。**
     那边是 App 操作序列（点击/输入/断言…），这里是纯播报脚本
     （一条条要念给车机听的文案），互不影响。
     （自动化编辑页里那个 `voice` 步骤类型仍然保留，用于把一句播报
     插进 App 操作用例，那是另一条路径。）
  2. 引擎设置（音色/语速/输出设备/唤醒词）由「设置 → 语音播报」维护，
     语音页与自动化用例里的语音步骤共用同一套。
"""
import itertools
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import List, Optional

from utils.app_paths import data_path

# 唤醒词：语音页那个「唤醒词」按钮追加到用例末尾的文案。
# 没配置（清空过）时回落到这个值，保证按钮任何时候点下去都有内容可插。
DEFAULT_WAKE_WORD = "你好虫师"

# 性能检测「模式」下拉里语音套件的展示前缀。
# 放模型层而不是 perf_view：控制器也要用它判断"这条是语音套件还是自动化套件"，
# 控制器不该 import 视图。
VOICE_SUITE_PREFIX = "语音 · "

DEFAULT_SETTINGS = {
    "engine": "windows_sapi",
    "voice_id": "",
    "rate": 0,          # SAPI -10..10
    "loop": 1,          # 「执行选中」循环轮数 1..99
    "device_id": "",    # 空 = 系统默认输出设备
    "wake_word": DEFAULT_WAKE_WORD,
    # 没有 volume：响度直接用电脑的系统音量，界面上不提供音量调节
    # 语音回执验证：播报后从车机 logcat 抓反馈文案判定。enabled 默认关，
    # 因为抓取规则依赖具体车机的 log 格式，没适配好前开着会把正常播报误判成失败。
    # enabled 只是总闸：真正决定「验不验」的是该条播报后面有没有检测步骤。
    # success_keywords 按用例配在检测步骤里（语音播报页的「添加检测」），
    # 这里的默认值已无消费方，仅为兼容旧数据文件保留，不在设置页里编辑。
    "verify": {
        "enabled": False,
        # 默认取自某车机实测：车机回应/TTS 业务层都打在这两个 tag 上
        "log_tag": "TtsBusinessManager TestManager",
        "success_keywords": ["识别成功", "已为您", "导航到"],
        "fail_keywords": ["没听清", "无法识别", "未识别", "抱歉"],
        # 唤醒词确认与自动重试（独立于上面的回执验证开关）。
        # 默认关键词/tag 来自 2026-11-03 某车机（讯飞语音客户端）实测日志：
        #   唤醒成功：issmvw_log  ****Succeed to WakeUp****
        #             MvwManagerAdapter  onWakeup() called
        # 换车型后按实际日志改这里，或通过「车型模板」随车切换。
        "wake": {
            "enabled": False,
            "max_retries": 2,       # 失败后最多重播几次（总尝试 = 1 + 该值）
            "settle_ms": 2000,      # 播完唤醒词后等车机响应的时长
            "success_keywords": ["Succeed to WakeUp", "onWakeup() called"],
            "fail_keywords": [],    # 留空 = 未命中成功词即判失败
            "log_tag": "issmvw_log MvwManagerAdapter",
            "on_fail": "continue",  # continue=继续播后续 / skip_case=跳过本用例
        },
    },
}

def _merge_settings_dict(base) -> dict:
    """把磁盘上的 settings 合并到默认值上，verify.wake 再多深一层。

    只做浅合并时，旧数据文件里的 verify 没有 wake 段（或只有其中几个键），
    整个默认 wake 会被覆盖掉，新加的关键词/tag 就读不到了。
    """
    merged = dict(DEFAULT_SETTINGS)
    for key, value in (base or {}).items():
        if key not in DEFAULT_SETTINGS:
            continue
        default_value = DEFAULT_SETTINGS[key]
        if isinstance(default_value, dict) and isinstance(value, dict):
            inner = {**default_value, **value}
            default_wake = default_value.get("wake")
            user_wake = value.get("wake")
            if isinstance(default_wake, dict) and isinstance(user_wake, dict):
                inner["wake"] = {**default_wake, **user_wake}
            merged[key] = inner
        else:
            merged[key] = value
    return merged


# 首次使用（还没有数据文件时）给一个示例分组 + 用例，直接演示「唤醒 + 指令」
SEED_GROUP_NAME = "示例分组"
SEED_CASE_NAME = "唤醒后打开地图"
SEED_PHRASES = [
    {"text": "你好，小爱同学", "delay": 2.0},
    {"text": "打开地图", "delay": 2.0},
]

KIND_PHRASE = "phrase"    # 播报步骤
KIND_VERIFY = "verify"    # 检测步骤（预期结果：回执验证关键词）
# 唤醒步骤：文案**不写进用例**，执行时才从设置里取。
# 这是「唤醒词多套管理」的地基 —— 原先点「唤醒」按钮会把当时的词固化成
# phrase 文本，之后改设置不会同步，862 个用例要逐个改（2026-11-21）。
KIND_WAKE = "wake"
# 界面断言行：播完这句后去查界面（元素存在/不存在/文本等于/图像匹配）。
# 与「预期检测」（kind=verify，抓 logcat）分开：前者证明车机听懂了，
# 后者证明界面真的变了 —— 出问题时才知道该查语音链路还是查 UI。
KIND_ASSERT = "assert"

# 唤醒步骤的默认播后等待：比普通播报长一点，车机从识别到进入聆听态有延迟
WAKE_DELAY = 3.8

# 「播后等待」的默认值（秒）—— 语义是**播完之后的纯缓冲**，不是「播报 + 缓冲」。
# 取 services.voice_service.ESTIMATE_POST_DELAY_BASE（估算公式的基准，空文案的返回值）。
DEFAULT_DELAY = 3.0
# 没有归到任何分组的用例，在树上挂在这个虚拟节点下
UNGROUPED_ID = ""
UNGROUPED_NAME = "未分组"


_id_seq = itertools.count()


def _new_id(prefix: str) -> str:
    """毫秒时间戳 + 自增序号。

    只靠毫秒的话，同一毫秒内连续建多个（复制分组会一次建一批用例）会撞 id，
    序号部分保证同毫秒也不重复。
    """
    return f"{prefix}_{int(time.time() * 1000)}_{next(_id_seq) % 1000}"


def _unique_name(base: str, taken) -> str:
    """在 taken 里挑一个没被占用的名字：base 被占了就退化成 base1 / base2 …

    与「项目管理」树复制节点时的命名一致（那边是 "xxx 副本" / "xxx 副本1"）。
    """
    if base not in taken:
        return base
    index = 1
    while f"{base}{index}" in taken:
        index += 1
    return f"{base}{index}"


@dataclass
class VoiceStep:
    """用例里的一步。kind 区分两种类型：

    - KIND_PHRASE 播报步骤：text 是要念的文案，delay 是播后总等待（播报+缓冲）
    - KIND_VERIFY 检测步骤：keywords 是预期结果关键词（模糊包含，命中任一即通过）。
      紧跟在播报后面，执行时播完抓车机日志判定 —— 相当于"这句话的预期结果"。
    """
    kind: str = KIND_PHRASE
    text: str = ""
    delay: float = DEFAULT_DELAY
    keywords: List[str] = field(default_factory=list)
    # 仅 assert 用：与自动化断言的参数完全一致（assert_type / locationType /
    # locationValue / expected_value / timeout），执行时原样交给 _perform_assert
    params: dict = field(default_factory=dict)

    def to_dict(self):
        if self.kind == KIND_VERIFY:
            return {"kind": KIND_VERIFY, "keywords": list(self.keywords)}
        if self.kind == KIND_WAKE:
            return {"kind": KIND_WAKE, "delay": self.delay}
        if self.kind == KIND_ASSERT:
            return {"kind": KIND_ASSERT, "params": dict(self.params)}
        return {"kind": KIND_PHRASE, "text": self.text, "delay": self.delay}

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        kind = str(data.get("kind") or KIND_PHRASE)
        if kind == KIND_VERIFY:
            return cls(kind=KIND_VERIFY, keywords=_clean_keywords(
                data.get("keywords") or []))
        if kind == KIND_WAKE:
            return cls(kind=KIND_WAKE,
                       delay=float(data.get("delay", WAKE_DELAY) or WAKE_DELAY))
        if kind == KIND_ASSERT:
            return cls(kind=KIND_ASSERT, params=dict(data.get("params") or {}))
        return cls(kind=KIND_PHRASE,
                   text=str(data.get("text", "")),
                   delay=float(data.get("delay", DEFAULT_DELAY) or 0))


def _clean_keywords(keywords) -> List[str]:
    """关键词去空、去重、保序 —— 各处入口（编辑/导入/迁移）共用这一套清洗。"""
    seen = set()
    clean = []
    for k in (keywords or []):
        k = str(k).strip()
        if k and k not in seen:
            seen.add(k)
            clean.append(k)
    return clean


@dataclass
class PlayItem:
    """一条播报（展开后的执行单位）—— build_play_items 的产出。

    以前这里是 7 元组，被四处按下标解包，其中 voice_player 是**严格解包**
    （多一个字段就 ValueError）。改成字段具名后加字段不再有连锁风险。

    text 是**渲染后**的文案（`${date}` 已替换成实际值），raw_text 保留原文，
    未定义变量收在 missing 里 —— 给调用方按用例汇总成一行告警，而不是每步刷屏。
    """
    case_id: str
    step_index: int          # 播报步骤在 case.steps 里的下标
    text: str                # 渲染后，拿去念的就是这个
    delay: float             # 播完等多久
    verifies: List[tuple]    # [(步骤下标, [回执关键词])]
    case_name: str
    asserts: List[tuple]     # [(步骤下标, params)]
    raw_text: str = ""       # 渲染前原文（复盘用）
    missing: List[str] = field(default_factory=list)        # 文案里的未定义变量
    assert_missing: List[str] = field(default_factory=list)  # 断言参数里的未定义变量


def _unique(names) -> List[str]:
    """去重保序 —— 一句文案里同一个变量出现两次，告警里只提一次。"""
    seen = set()
    out = []
    for n in names:
        if n and n not in seen:
            seen.add(n)
            out.append(n)
    return out


def summarize_missing(items) -> List[str]:
    """按用例汇总「未定义变量」，返回可直接打日志的行。

    一条用例几十句播报，每句各记一条会刷屏；调用方在开始播这条用例前
    打一行就够：`用例「X」有未定义变量：${a}、${b}（按原文播放）`。
    """
    order: List[str] = []
    bucket = {}
    for item in items:
        names = list(item.missing or []) + list(item.assert_missing or [])
        if not names:
            continue
        if item.case_name not in bucket:
            bucket[item.case_name] = []
            order.append(item.case_name)
        for n in names:
            if n not in bucket[item.case_name]:
                bucket[item.case_name].append(n)
    return [f"用例「{name}」有未定义变量：{'、'.join('${%s}' % v for v in bucket[name])}（按原文播放）"
            for name in order]


@dataclass
class VoiceCase:
    """一个语音用例 = 一串按顺序执行的步骤（播报 + 检测预期结果）。

    steps 统一存两种步骤（VoiceStep），顺序即执行顺序；
    播报步骤后面紧跟的检测步骤，就是对那句播报的预期结果。
    """
    id: str = ""
    name: str = ""
    group_id: str = ""
    steps: List[VoiceStep] = field(default_factory=list)

    def to_dict(self):
        return {"id": self.id, "name": self.name, "group_id": self.group_id,
                "steps": [s.to_dict() for s in self.steps]}

    @classmethod
    def from_dict(cls, data):
        data = data or {}
        steps = [VoiceStep.from_dict(s) for s in (data.get("steps") or [])]
        if not steps:
            # 旧格式迁移：phrases 全部转成播报步骤；success_keywords（旧版
            # 按用例配的成功词）转成末尾一条检测步骤，语义不变（命中任一即过）
            for p in (data.get("phrases") or []):
                p = p or {}
                steps.append(VoiceStep(
                    kind=KIND_PHRASE,
                    text=str(p.get("text", "")),
                    delay=float(p.get("delay", DEFAULT_DELAY) or 0)))
            legacy_kw = _clean_keywords(data.get("success_keywords") or [])
            if legacy_kw:
                steps.append(VoiceStep(kind=KIND_VERIFY, keywords=legacy_kw))
        return cls(
            id=str(data.get("id", "")),
            name=str(data.get("name", "")),
            group_id=str(data.get("group_id", "") or ""),
            steps=steps,
        )

    @property
    def phrases(self) -> List[VoiceStep]:
        """播报步骤（kind=phrase），按原顺序。执行/勾选树只认播报步骤。"""
        return [s for s in self.steps if s.kind == KIND_PHRASE]


@dataclass
class VoiceGroup:
    """语音用例的分组（对应项目树里的功能模块）。"""
    id: str = ""
    name: str = ""

    def to_dict(self):
        return {"id": self.id, "name": self.name}

    @classmethod
    def from_dict(cls, data):
        return cls(id=str(data.get("id", "")), name=str(data.get("name", "")))


@dataclass
class VoiceSuite:
    """一组勾选好的语音用例，用来一键把右栏的勾选状态套回来。

    与自动化套件（models/suite_model.py）**完全独立**：
    那边存自动化用例 id，这边存语音用例 id，两套 id 空间不同，
    混进同一份数据会导致另一方「找不到用例」。
    """
    name: str
    case_ids: List[str] = field(default_factory=list)

    def to_dict(self):
        return {"name": self.name, "case_ids": list(self.case_ids)}

    @classmethod
    def from_dict(cls, data):
        return cls(name=str(data.get("name", "") or "").strip(),
                   case_ids=[str(x) for x in (data.get("case_ids") or [])])


class VoiceModel:
    DATA_FILE = data_path("voice_data.json")

    def __init__(self):
        self.settings = dict(DEFAULT_SETTINGS)
        # 本实例显式改过的 settings 键。save() 做字段级合并时只让这些键以内存为准，
        # 其余键重新从磁盘取 —— 语音页持有的是启动时的长生命周期实例，见 _merge_settings_for_save。
        self._dirty_settings = set()
        self.groups: List[VoiceGroup] = []
        self.cases: List[VoiceCase] = []
        # 车型模板：名称 -> {"wake_word": str,
        #                    "verify": {enabled, log_tag, fail_keywords, wake{...}}}
        # 只存「换车会变」的配置；引擎 / 音色 / 输出设备跟测试机有关、不随车变，不进模板。
        self.car_profiles: dict = {}
        self.current_car_profile = ""      # 最近套用/保存的模板名，供设置页下拉回显
        # 语音套件：勾选组合的命名快照（与自动化套件互不影响，见 VoiceSuite 注释）
        self.suites: List[VoiceSuite] = []
        self.load()

    # ---------------- 读写 ----------------
    def load(self):
        if os.path.exists(self.DATA_FILE):
            try:
                with open(self.DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                merged = _merge_settings_dict(data.get("settings") or {})
                self.settings = merged
                self._dirty_settings = set()
                self.groups = [VoiceGroup.from_dict(g)
                               for g in (data.get("groups") or [])]
                self.cases = [VoiceCase.from_dict(c)
                              for c in (data.get("cases") or [])]
                self.car_profiles = dict(data.get("car_profiles") or {})
                self.current_car_profile = str(data.get("current_car_profile") or "")
                self.suites = [VoiceSuite.from_dict(x)
                               for x in (data.get("suites") or [])
                               if str(x.get("name", "") or "").strip()]
                return
            except Exception:
                pass
        # 文件不存在 / 读坏了：给一份空状态。
        # 空状态下用户需要先右键建分组，再在分组里建用例 ——
        # 与「自动化编辑」页"先建项目/模块，再建用例"的路径一致。
        self.settings = dict(DEFAULT_SETTINGS)
        self._dirty_settings = set()
        self.groups = []
        self.cases = []
        self.car_profiles = {}
        self.current_car_profile = ""
        self.suites = []
        self.save()

    def _merge_settings_for_save(self) -> dict:
        """算出本次要落盘的 settings：本实例没显式改过的键，以磁盘上的为准。

        为什么需要：语音管理页在 main.py 启动时 new 了一个 VoiceModel 并一直持有，
        它的 self.settings 是启动那一刻的快照。设置页改了配置（比如清空日志标签）
        之后，用户只要回语音页动一下语速、加一条步骤，这个旧实例的 save() 就会把
        整份旧 settings 写回去，设置页的改动被无声覆盖 —— 现象就是"清掉的日志标签
        又回来了"。改成字段级合并：只有本实例 set_settings 过的键以内存为准。
        """
        base = {}
        try:
            with open(self.DATA_FILE, encoding="utf-8") as f:
                base = json.load(f).get("settings") or {}
        except Exception:
            base = {}
        merged = _merge_settings_dict(base)
        for key in self._dirty_settings:
            if key in self.settings:
                merged[key] = self.settings[key]
        return merged

    def save(self):
        try:
            os.makedirs(os.path.dirname(self.DATA_FILE), exist_ok=True)
            self.settings = self._merge_settings_for_save()
            with open(self.DATA_FILE, "w", encoding="utf-8") as f:
                json.dump({
                    "settings": self.settings,
                    "groups": [g.to_dict() for g in self.groups],
                    "cases": [c.to_dict() for c in self.cases],
                    "car_profiles": self.car_profiles,
                    "current_car_profile": self.current_car_profile,
                    "suites": [x.to_dict() for x in self.suites],
                }, f, ensure_ascii=False, indent=2)
        except Exception as e:
            print(f"[voice_model] 保存失败 {self.DATA_FILE}: {e}")

    # ---------------- 设置 ----------------
    def set_settings(self, **kwargs):
        for key, value in kwargs.items():
            if key in DEFAULT_SETTINGS:
                self.settings[key] = value
                self._dirty_settings.add(key)
        self.save()

    # ---------------- 车型模板 ----------------
    # 换车时要改的就这几样：唤醒词（"你好小车"…）、回执验证的日志标签、失败关键词。
    # 做成命名预设后一键套用，不用每次手改；成功关键词按用例配在检测步骤里，不进模板。
    def car_profile_names(self) -> List[str]:
        """已保存的车型模板名（按保存顺序）。"""
        return list(self.car_profiles.keys())

    def get_car_profile(self, name: str) -> dict:
        """取某个模板的内容（副本，改它不影响库）。"""
        return dict(self.car_profiles.get(name) or {})

    def save_car_profile(self, name: str, snapshot: dict) -> bool:
        """新增或覆盖一个车型模板，并记为当前模板。"""
        name = (name or "").strip()
        if not name or not isinstance(snapshot, dict):
            return False
        self.car_profiles[name] = snapshot
        self.current_car_profile = name
        self.save()
        return True

    def delete_car_profile(self, name: str) -> bool:
        if name not in self.car_profiles:
            return False
        del self.car_profiles[name]
        if self.current_car_profile == name:
            self.current_car_profile = ""
        self.save()
        return True

    # ---------------- 语音套件 ----------------
    def suite_names(self) -> List[str]:
        """已保存的语音套件名（按保存顺序）。"""
        return [s.name for s in self.suites]

    def get_suite(self, name: str) -> Optional[VoiceSuite]:
        for s in self.suites:
            if s.name == name:
                return s
        return None

    def save_suite(self, name: str, case_ids) -> VoiceSuite:
        """保存/覆盖一个语音套件（同名即更新勾选内容）。"""
        ids = [str(x) for x in (case_ids or [])]
        suite = self.get_suite(name)
        if suite is None:
            suite = VoiceSuite(name=name, case_ids=ids)
            self.suites.append(suite)
        else:
            suite.case_ids = ids
        self.save()
        return suite

    def build_play_items(self, case_ids, serial: str = "") -> List[PlayItem]:
        """把若干语音用例展开成播报组（PlayItem 列表）。

        传进来的 case_ids 顺序即播放顺序；不存在的 id 自动跳过。

        **文案在这里渲染**（`${date}` → 实际值）：库内仍存原文，编辑与预览看到的
        还是占位符。放在这一步而不是播放时，是因为 voice_player 会拿「下一条」
        提前合成音频（在线合成 2~3 秒），播放时才渲染会让预取拿到未渲染原文，
        缓存 key 对不上、等于白预取。

        唤醒步骤的文案不渲染：它来自设置，是环境配置，万一里面恰好有 `$` 会被吃掉。
        """
        from utils.vars import current_values, resolve_params, resolve_text

        values = current_values(serial)
        items: List[PlayItem] = []
        for case_id in case_ids:
            case = self.get_case(case_id)
            if case is None:
                continue
            for idx, step in enumerate(case.steps):
                missing: List[str] = []
                assert_missing: List[str] = []
                if step.kind == KIND_WAKE:
                    # 唤醒步骤的文案在**这里**才解析：改设置 / 切车型模板后，
                    # 所有用例下一次执行自动用新唤醒词，不用逐条改用例
                    raw = (get_wake_word() or "").strip()
                    text = raw
                    delay = float(step.delay or WAKE_DELAY)
                elif step.kind == KIND_PHRASE:
                    raw = (step.text or "").strip()
                    text, miss = resolve_text(raw, values)
                    text = (text or "").strip()
                    missing.extend(miss)
                    delay = float(step.delay or 0)
                else:
                    continue
                if not text:
                    continue
                # 收集紧跟其后的连续检查项（预期检测 / 界面断言），
                # 碰到下一个播报步骤即止 —— 它们都属于「这句播报之后的期望」
                verifies = []
                asserts = []
                k = idx + 1
                while k < len(case.steps) and case.steps[k].kind in (KIND_VERIFY, KIND_ASSERT):
                    st = case.steps[k]
                    if st.kind == KIND_VERIFY:
                        kw = []
                        for x in st.keywords:
                            if not x:
                                continue
                            rendered, miss = resolve_text(str(x), values)
                            missing.extend(miss)
                            kw.append(rendered)
                        if kw:
                            verifies.append((k, kw))
                    elif st.params:
                        rendered, miss = resolve_params(st.params, values)
                        assert_missing.extend(miss)
                        asserts.append((k, dict(rendered)))
                    k += 1
                items.append(PlayItem(
                    case_id=case_id, step_index=idx, text=text, delay=delay,
                    verifies=verifies, case_name=case.name, asserts=asserts,
                    raw_text=raw,
                    missing=_unique(missing),
                    assert_missing=_unique(assert_missing),
                ))
        return items

    def delete_suite(self, name: str) -> bool:
        suite = self.get_suite(name)
        if suite is None:
            return False
        self.suites.remove(suite)
        self.save()
        return True

    # ---------------- 分组 ----------------
    def get_group(self, group_id: str) -> Optional[VoiceGroup]:
        for group in self.groups:
            if group.id == group_id:
                return group
        return None

    def add_group(self, name: str = "", save: bool = True) -> VoiceGroup:
        if not name:
            existing = {g.name for g in self.groups}
            index = len(self.groups) + 1
            while f"分组 {index}" in existing:
                index += 1
            name = f"分组 {index}"
        group = VoiceGroup(id=_new_id("vgroup"), name=name)
        self.groups.append(group)
        if save:
            self.save()
        return group

    def copy_group(self, group_id: str) -> Optional[VoiceGroup]:
        """复制一个分组：连组内所有语音用例（含文案）一起复制。

        与「项目管理」树复制功能模块的行为对齐 —— 那边也是递归复制子节点，
        而不是只复制一个空壳。
        """
        src = self.get_group(group_id)
        if src is None:
            return None
        new_group = VoiceGroup(
            id=_new_id("vgroup"),
            name=_unique_name(f"{src.name} 副本",
                              {g.name for g in self.groups}),
        )
        self.groups.append(new_group)
        for case in self.cases_of_group(group_id):
            self.cases.append(VoiceCase(
                id=_new_id("vcase"),
                name=case.name,
                group_id=new_group.id,
                steps=[VoiceStep(kind=s.kind, text=s.text, delay=s.delay,
                                 keywords=list(s.keywords))
                       for s in case.steps],
            ))
        self.save()
        return new_group

    def rename_group(self, group_id: str, name: str) -> bool:
        group = self.get_group(group_id)
        if group is None or not (name or "").strip():
            return False
        group.name = name.strip()
        self.save()
        return True

    def remove_group(self, group_id: str, with_cases: bool = True) -> int:
        """删除分组。with_cases=True 时连组内用例一起删，返回删掉的用例数。"""
        group = self.get_group(group_id)
        if group is None:
            return 0
        removed = 0
        if with_cases:
            keep = []
            for case in self.cases:
                if case.group_id == group_id:
                    removed += 1
                else:
                    keep.append(case)
            self.cases = keep
        else:
            # 只删分组，组内用例落到「未分组」
            for case in self.cases:
                if case.group_id == group_id:
                    case.group_id = UNGROUPED_ID
        self.groups.remove(group)
        self.save()
        return removed

    def remove_groups(self, group_ids, with_cases: bool = True) -> int:
        """批量删除分组，**只落盘一次**。

        逐个调 remove_group 会每次都重写整份 JSON：删 20 个分组就是 20 次全量
        写入（用户数据大时明显卡顿）。返回连带给删掉的用例数。
        """
        ids = {str(g) for g in (group_ids or [])}
        if not ids:
            return 0
        removed = 0
        if with_cases:
            keep = []
            for case in self.cases:
                if case.group_id in ids:
                    removed += 1
                else:
                    keep.append(case)
            self.cases = keep
        else:
            for case in self.cases:
                if case.group_id in ids:
                    case.group_id = UNGROUPED_ID
        self.groups = [g for g in self.groups if g.id not in ids]
        self.save()
        return removed

    def remove_cases(self, case_ids) -> int:
        """批量删除用例，只落盘一次。返回实际删掉的条数。"""
        ids = {str(c) for c in (case_ids or [])}
        if not ids:
            return 0
        before = len(self.cases)
        self.cases = [c for c in self.cases if c.id not in ids]
        removed = before - len(self.cases)
        if removed:
            self.save()
        return removed

    def cases_of_group(self, group_id: str) -> List[VoiceCase]:
        return [c for c in self.cases if c.group_id == group_id]

    # ---------------- 语音用例 ----------------
    def get_case(self, case_id: str) -> Optional[VoiceCase]:
        for case in self.cases:
            if case.id == case_id:
                return case
        return None

    def add_case(self, name: str = "", group_id: str = "",
                 save: bool = True) -> VoiceCase:
        # 用例必须归属某个分组：没有分组时由 UI 层拦住，这里兜底抛异常，
        # 避免再产生"无主用例"（历史上它们挂在"未分组"虚拟节点下）
        if not group_id or self.get_group(group_id) is None:
            raise ValueError("必须先选择或创建分组，才能新建语音用例")
        if not name:
            existing = {c.name for c in self.cases}
            index = len(self.cases) + 1
            while f"语音用例 {index}" in existing:
                index += 1
            name = f"语音用例 {index}"
        case = VoiceCase(id=_new_id("vcase"), name=name, group_id=group_id)
        self.cases.append(case)
        if save:
            self.save()
        return case

    def copy_case(self, case_id: str) -> Optional[VoiceCase]:
        """复制一个语音用例（连文案一起），落在同一个分组里。

        名字按「xxx 副本 / xxx 副本1 / 副本2…」去重，与「项目管理」树复制节点的命名一致。
        """
        src = self.get_case(case_id)
        if src is None:
            return None
        taken = {c.name for c in self.cases if c.group_id == src.group_id}
        new_case = VoiceCase(
            id=_new_id("vcase"),
            name=_unique_name(f"{src.name} 副本", taken),
            group_id=src.group_id,
            steps=[VoiceStep(kind=s.kind, text=s.text, delay=s.delay,
                             keywords=list(s.keywords))
                   for s in src.steps],
        )
        self.cases.append(new_case)
        self.save()
        return new_case

    def rename_case(self, case_id: str, name: str) -> bool:
        case = self.get_case(case_id)
        if case is None or not (name or "").strip():
            return False
        case.name = name.strip()
        self.save()
        return True

    def remove_case(self, case_id: str) -> bool:
        case = self.get_case(case_id)
        if case is None:
            return False
        self.cases.remove(case)
        self.save()
        return True

    def set_case_success_keywords(self, case_id: str, keywords) -> bool:
        """（旧接口，兼容保留）把一组成功关键词写成用例末尾的一条检测步骤。

        新代码请直接用 add_verify / update_step —— 关键词已经是步骤列表里的
        独立步骤，不再挂在用例属性上。
        """
        case = self.get_case(case_id)
        if case is None:
            return False
        clean = _clean_keywords(keywords)
        # 末尾已经是检测步骤就就地覆盖；否则追加一条（清空=删掉末尾那条）
        if case.steps and case.steps[-1].kind == KIND_VERIFY:
            if clean:
                case.steps[-1].keywords = clean
            else:
                case.steps.pop()
        elif clean:
            case.steps.append(VoiceStep(kind=KIND_VERIFY, keywords=clean))
        self.save()
        return True

    def move_case_to_group(self, case_id: str, group_id: str) -> bool:
        case = self.get_case(case_id)
        if case is None:
            return False
        case.group_id = group_id or UNGROUPED_ID
        self.save()
        return True

    # ---------------- 步骤（播报 / 检测） ----------------
    def add_phrase(self, case_id: str, text: str = "",
                   delay: float = DEFAULT_DELAY) -> Optional[VoiceStep]:
        """追加一条播报步骤。"""
        case = self.get_case(case_id)
        if case is None:
            return None
        step = VoiceStep(kind=KIND_PHRASE, text=text, delay=delay)
        case.steps.append(step)
        self.save()
        return step

    def add_verify(self, case_id: str, keywords) -> Optional[VoiceStep]:
        """追加一条检测步骤（预期结果）。keywords 传入前先做去空去重。"""
        case = self.get_case(case_id)
        if case is None:
            return None
        step = VoiceStep(kind=KIND_VERIFY, keywords=_clean_keywords(keywords))
        case.steps.append(step)
        self.save()
        return step

    def add_assert(self, case_id: str, params: dict) -> Optional[VoiceStep]:
        """追加一条界面断言步骤（参数与自动化断言一致）。"""
        case = self.get_case(case_id)
        if case is None or not params:
            return None
        step = VoiceStep(kind=KIND_ASSERT, params=dict(params))
        case.steps.append(step)
        self.save()
        return step

    def add_wake(self, case_id: str, delay: float = WAKE_DELAY) -> Optional[VoiceStep]:
        """追加一条唤醒步骤（引用设置里的唤醒词，不在用例里存文本）。"""
        case = self.get_case(case_id)
        if case is None:
            return None
        step = VoiceStep(kind=KIND_WAKE, delay=delay)
        case.steps.append(step)
        self.save()
        return step

    def update_step(self, case_id: str, index: int, **kwargs) -> bool:
        """按下标改一步的属性（text / delay / keywords）。"""
        case = self.get_case(case_id)
        if case is None or not (0 <= index < len(case.steps)):
            return False
        step = case.steps[index]
        for key, value in kwargs.items():
            if key == "keywords":
                step.keywords = _clean_keywords(value)
            elif hasattr(step, key):
                setattr(step, key, value)
        self.save()
        return True

    # 下面三个按下标操作的老接口保留原名（视图层沿用），但操作的是统一步骤列表
    def update_phrase(self, case_id: str, index: int, **kwargs) -> bool:
        return self.update_step(case_id, index, **kwargs)

    def remove_step(self, case_id: str, index: int) -> bool:
        case = self.get_case(case_id)
        if case is None or not (0 <= index < len(case.steps)):
            return False
        del case.steps[index]
        self.save()
        return True

    def remove_phrase(self, case_id: str, index: int) -> bool:
        return self.remove_step(case_id, index)

    def copy_step(self, case_id: str, index: int) -> bool:
        """复制第 index 步，副本追加到整个步骤列表的末尾。"""
        case = self.get_case(case_id)
        if case is None or not (0 <= index < len(case.steps)):
            return False
        src = case.steps[index]
        case.steps.append(VoiceStep(kind=src.kind, text=src.text,
                                    delay=src.delay, keywords=list(src.keywords)))
        self.save()
        return True

    def copy_phrase(self, case_id: str, index: int) -> bool:
        return self.copy_step(case_id, index)

    # ---------------- 导入 / 导出 ----------------
    def set_case_steps(self, case_id: str, steps, save: bool = True) -> bool:
        """整段替换某个用例的步骤（表格导入时按同名用例覆盖用）。

        save=False 供批量导入调用：整批改完只落盘一次，避免上千个用例
        每建一个就重写整份 JSON。
        """
        case = self.get_case(case_id)
        if case is None:
            return False
        case.steps = list(steps)
        if save:
            self.save()
        return True

    def export_case(self, case_id: str) -> Optional[dict]:
        case = self.get_case(case_id)
        if case is None:
            return None
        return {"name": case.name,
                "steps": [s.to_dict() for s in case.steps]}

    def export_all(self) -> dict:
        """全量导出：分组 -> 用例 -> 步骤（播报+检测），整棵树打包成一个 dict。

        与 export_case（单用例步骤包）不同，这个格式包含分组与用例结构，
        配合 import_all 可以在换机器/换项目时完整还原整棵语音用例树。
        """
        cases_by_group = {}
        for c in self.cases:
            cases_by_group.setdefault(c.group_id, []).append(c)
        groups = []
        for g in self.groups:
            groups.append({
                "name": g.name,
                "cases": [
                    {"name": c.name,
                     "steps": [s.to_dict() for s in c.steps]}
                    for c in cases_by_group.get(g.id, [])
                ],
            })
        return {"format": "voice-cases-all", "version": 2, "groups": groups}

    def import_all(self, data) -> dict:
        """全量导入：按 export_all 的格式重建分组/用例/文案（追加式）。

        合并规则（都是追加，不覆盖已有数据）：
        - 同名分组已存在 -> 复用现有分组（不新建、不改名）
        - 该分组内同名用例已存在 -> 跳过该用例（避免文案重复）
        - 其余分组/用例新建，文案（含 delay）原样带入
        返回统计 {"groups": 新建分组数, "cases": 新建用例数,
                  "skipped": 同名跳过的用例数, "phrases": 导入文案数}
        """
        if not isinstance(data, dict) or data.get("format") != "voice-cases-all":
            raise ValueError("不是全量语音用例文件（缺少 format 标记），"
                             "请选择「导出全部语音用例」生成的 JSON")
        stats = {"groups": 0, "cases": 0, "skipped": 0, "phrases": 0}
        for gdata in (data.get("groups") or []):
            gname = str(gdata.get("name", "")).strip() or "导入分组"
            group = next((g for g in self.groups if g.name == gname), None)
            if group is None:
                group = self.add_group(gname)
                stats["groups"] += 1
            existing_names = {c.name for c in self.cases
                              if c.group_id == group.id}
            for cdata in (gdata.get("cases") or []):
                cname = str(cdata.get("name", "")).strip() or "导入用例"
                if cname in existing_names:
                    stats["skipped"] += 1
                    continue
                case = self.add_case(cname, group.id)
                stats["cases"] += 1
                # 步骤按导出顺序原样带入；旧格式文件（phrases + success_keywords）
                # 由 VoiceCase.from_dict 的迁移逻辑统一转换，这里直接借它解析
                legacy_case = VoiceCase.from_dict(cdata)
                for step in legacy_case.steps:
                    case.steps.append(VoiceStep(
                        kind=step.kind, text=step.text,
                        delay=step.delay, keywords=list(step.keywords)))
                    stats["phrases"] += 1
        self.save()
        return stats

    def import_phrases(self, case_id: str, phrases) -> int:
        """把外部文案追加到指定用例；phrases 支持 dict / 字符串两种元素"""
        case = self.get_case(case_id)
        if case is None or not isinstance(phrases, list):
            return 0
        added = 0
        for entry in phrases:
            if isinstance(entry, dict):
                text = str(entry.get("text", ""))
                delay = float(entry.get("delay", DEFAULT_DELAY) or 0)
            else:
                text, delay = str(entry), DEFAULT_DELAY
            case.steps.append(VoiceStep(kind=KIND_PHRASE, text=text, delay=delay))
            added += 1
        if added:
            self.save()
        return added


def get_wake_words() -> List[str]:
    """当前配置的全部唤醒词（逗号 / 顿号分隔，去空去重保序）。

    支持多套是为了应对车机对某些词的识别率差异：唤醒失败时依次换下一条，
    比同一句重复念三遍更容易成功。配置仍存在 settings.wake_word 这一个字段里，
    不新增结构 —— 老数据和车型模板都不用迁移。

    只读 settings 段，不构造 VoiceModel（理由同 get_rate）。
    """
    try:
        with open(VoiceModel.DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        raw = ((data.get("settings") or {}).get("wake_word") or "").strip()
    except Exception:
        raw = ""
    parts = [p.strip() for p in re.split(r"[,，、]", raw) if p.strip()]
    seen, out = set(), []
    for p in parts:
        if p not in seen:
            seen.add(p)
            out.append(p)
    return out or [DEFAULT_WAKE_WORD]


def get_wake_word() -> str:
    """当前配置的**首个**唤醒词。

    兼容原有调用点（动作卡片默认文案、唤醒判定、界面展示等）——
    它们只需要一个词，多候选的轮播由播放器内部处理。
    """
    return get_wake_words()[0]


def get_rate() -> int:
    """当前配置的语速（SAPI -10..10）。只读 settings 段，不构造 VoiceModel。

    给「按语速估算播后等待」用：估算按钮在动作卡片等轻量场景里也要拿到语速，
    没必要为读一个 int 把上千条语音用例读进内存。
    """
    try:
        with open(VoiceModel.DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return int((data.get("settings") or {}).get("rate", 0) or 0)
    except Exception:
        return 0


def get_loop() -> int:
    """当前配置的循环轮数（1..99）。只读 settings 段，不构造 VoiceModel。

    与 get_rate 同理：语音播报页点「执行选中」时只需要一个 int，没必要把
    上千条语音用例读进内存。语速与循环都放在设置页，所以这里读的是**磁盘**上
    的最新值 —— 语音页持有的 model.settings 是启动时的快照，设置页改完不会回写它。
    """
    try:
        with open(VoiceModel.DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        loop = int((data.get("settings") or {}).get("loop", 1) or 1)
    except Exception:
        return 1
    return max(1, min(loop, 99))


def get_all_voice_suites() -> List[dict]:
    """读出全部语音套件（只读 settings 同级段，不构造 VoiceModel）。

    性能检测页要把语音套件列进「模式」下拉框，它只需要名字 ——
    没必要为几个字符串把上千条语音用例读进内存。
    """
    try:
        with open(VoiceModel.DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        out = []
        for item in (data.get("suites") or []):
            name = str(item.get("name", "") or "").strip()
            if not name:
                continue
            out.append({"name": name,
                        "case_ids": [str(x) for x in (item.get("case_ids") or [])]})
        return out
    except Exception:
        return []


def get_verify_config() -> dict:
    """当前配置的语音回执验证规则。只读 settings 段，不构造 VoiceModel。

    返回 {enabled, log_tag, success_keywords, fail_keywords, wake}，都带安全的默认值。
    wake 是唤醒词确认/重试的独立配置（见 DEFAULT_SETTINGS["verify"]["wake"]）：
    它不看上面的 enabled，只要 wake.enabled 打开就生效。
    供语音页 worker 在执行线程里读取，避免构造 VoiceModel。
    其中 success_keywords 已无消费方（成功关键词按用例配在检测步骤里），
    保留只是为了不破坏旧数据文件。
    """
    wake_defaults = DEFAULT_SETTINGS["verify"]["wake"]
    cfg = {
        "enabled": False,
        "log_tag": DEFAULT_SETTINGS["verify"]["log_tag"],
        "success_keywords": DEFAULT_SETTINGS["verify"]["success_keywords"],
        "fail_keywords": DEFAULT_SETTINGS["verify"]["fail_keywords"],
        "wake": {
            **wake_defaults,
            "success_keywords": list(wake_defaults["success_keywords"]),
            "fail_keywords": list(wake_defaults["fail_keywords"]),
        },
    }
    try:
        with open(VoiceModel.DATA_FILE, encoding="utf-8") as f:
            data = json.load(f)
        v = ((data.get("settings") or {}).get("verify") or {})
        cfg["enabled"] = bool(v.get("enabled", False))
        if "log_tag" in v:
            cfg["log_tag"] = str(v.get("log_tag") or "").strip()
        if v.get("success_keywords"):
            cfg["success_keywords"] = [str(x) for x in v["success_keywords"] if str(x).strip()]
        if v.get("fail_keywords"):
            cfg["fail_keywords"] = [str(x) for x in v["fail_keywords"] if str(x).strip()]

        w = v.get("wake")
        if isinstance(w, dict):
            wake = cfg["wake"]
            if "enabled" in w:
                wake["enabled"] = bool(w.get("enabled"))
            if "max_retries" in w:
                try:
                    wake["max_retries"] = max(0, min(10, int(w.get("max_retries"))))
                except (TypeError, ValueError):
                    pass
            if "settle_ms" in w:
                try:
                    wake["settle_ms"] = max(200, min(20000, int(w.get("settle_ms"))))
                except (TypeError, ValueError):
                    pass
            # 显式写空列表 = 用户清空了关键词，要尊重；不能回落到默认值
            if "success_keywords" in w:
                wake["success_keywords"] = [
                    str(x).strip() for x in (w.get("success_keywords") or [])
                    if str(x).strip()]
            if "fail_keywords" in w:
                wake["fail_keywords"] = [
                    str(x).strip() for x in (w.get("fail_keywords") or [])
                    if str(x).strip()]
            if "log_tag" in w:
                wake["log_tag"] = str(w.get("log_tag") or "").strip()
            if "on_fail" in w:
                wake["on_fail"] = ("skip_case"
                                   if str(w.get("on_fail")) == "skip_case"
                                   else "continue")
    except Exception:
        pass
    return cfg

