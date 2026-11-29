# models/step_model.py
import copy
import json
import os
from dataclasses import dataclass, field
from typing import List, Dict, Any, Optional
from utils.app_paths import data_path


# 条件类型：满足才执行，否则跳过（不算失败）
COND_EXISTS = "exists"              # 元素存在
COND_NOT_EXISTS = "not_exists"      # 元素不存在
COND_TEXT_CONTAINS = "text_contains"
COND_TEXT_EQUALS = "text_equals"
CONDITIONS = (COND_EXISTS, COND_NOT_EXISTS, COND_TEXT_CONTAINS, COND_TEXT_EQUALS)


@dataclass
class Step:
    id: int
    type: str
    name: str
    params: Dict[str, Any] = field(default_factory=dict)
    # 执行条件：None = 无条件。结构见 models/step_model.CONDITIONS
    # {"kind":"exists", "locationType":"资源ID", "locationValue":"...", "timeout":2}
    condition: Optional[Dict[str, Any]] = None

    def to_dict(self):
        data = {
            'id': self.id,
            'type': self.type,
            'name': self.name,
            'params': self.params
        }
        # 只在有值时才写：老文件里没有这个键，保持不写可以让 diff 干净
        if self.condition:
            data['condition'] = self.condition
        return data

    @classmethod
    def from_dict(cls, data):
        cond = data.get('condition')
        return cls(id=data['id'], type=data['type'], name=data['name'],
                   params=data.get('params', {}),
                   condition=cond if isinstance(cond, dict) and cond else None)


# 循环块的 kind 标记。case_steps 里一个元素可以是：
#   int              —— 普通步骤 id
#   {"kind":"loop",  —— 循环块，count 次重复 children 里的步骤
#    "count": 3, "children": [12, 13]}
LOOP_KIND = "loop"
LOOP_MAX_COUNT = 999
# 展开后的总步数上限：手滑把 999 × 999 写下去会卡死执行器
EXPAND_MAX_STEPS = 5000


@dataclass
class LoopBlock:
    """一个循环块。count 次重复 children（都是步骤 id）。"""
    count: int = 2
    children: List[int] = field(default_factory=list)

    def to_dict(self):
        return {"kind": LOOP_KIND, "count": int(self.count),
                "children": [int(c) for c in self.children]}

    @classmethod
    def from_dict(cls, data):
        return cls(
            count=max(1, min(LOOP_MAX_COUNT, int(data.get("count") or 1))),
            children=[int(c) for c in (data.get("children") or [])])


@dataclass
class StepRef:
    """展开后的「一步」：代理 Step 的属性，额外带轮次信息。

    为什么不能直接返回 Step：循环体里的同一步骤会展开成 N 份，但它们指向
    同一个 Step 对象（步骤池里 id 唯一），`enumerate` 只能给出扁平序号，
    拿不到「第几轮」。用一层薄包装挂住轮次，调用方原有的
    `step.type` / `step.params` / `step.id` 全部照旧可用。
    """
    step: Step
    round_index: int = 0        # 1 起的轮次；0 = 不在循环里
    round_total: int = 0        # 总轮数；0 = 不在循环里
    source_id: int = 0          # 原始步骤 id（= step.id，显式存一份便于报告）

    def __post_init__(self):
        if not self.source_id:
            self.source_id = self.step.id

    def __getattr__(self, name):
        # 只在正常属性找不到时触发，self.step 是 dataclass 字段，能正常访问
        return getattr(self.step, name)

    @property
    def in_loop(self) -> bool:
        return self.round_total > 0

    def to_dict(self):
        return self.step.to_dict()


def describe_condition(cond) -> str:
    """把条件转成一句人话，给日志与步骤卡片用。"""
    if not isinstance(cond, dict) or not cond:
        return ""
    kind = str(cond.get("kind") or COND_EXISTS)
    loc = str(cond.get("locationValue") or "").strip() or "（未设定位值）"
    expect = str(cond.get("expect") or "")
    if kind == COND_EXISTS:
        return f"{loc} 存在"
    if kind == COND_NOT_EXISTS:
        return f"{loc} 不存在"
    if kind == COND_TEXT_CONTAINS:
        return f"{loc} 含「{expect}」"
    if kind == COND_TEXT_EQUALS:
        return f"{loc} 等于「{expect}」"
    return loc


def _normalize_step_params(params):
    """图像定位值统一成 assets/ 相对路径（手填绝对路径也收口）。

    只改「图像」定位且值像文件路径的那种；资源 ID / 坐标 / 文本原样不动。
    """
    if not isinstance(params, dict) or params.get('locationType') != '图像':
        return params
    value = params.get('locationValue')
    if not value:
        return params
    try:
        from utils.app_paths import normalize_image_value
        new_value = normalize_image_value(str(value))
    except Exception:
        return params
    if new_value == value:
        return params
    fixed = dict(params)
    fixed['locationValue'] = new_value
    return fixed


class StepModel:
    DATA_FILE = data_path("steps_data.json")

    def __init__(self):
        self._id_counter = 1
        self._steps: Dict[int, Step] = {}
        # 元素可以是 int（步骤 id）或循环块 dict，见 LOOP_KIND
        self.case_steps: Dict[str, List[Any]] = {}
        self.load()

    def load(self):
        if os.path.exists(self.DATA_FILE):
            try:
                with open(self.DATA_FILE, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    self._id_counter = data.get('id_counter', 1)
                    self.case_steps = data.get('case_steps', {})
                    steps_data = data.get('steps', [])
                    for s in steps_data:
                        step = Step.from_dict(s)
                        self._steps[step.id] = step
                return
            except:
                pass
        self._init_sample_data()
        self.save()

    def save(self):
        data = {
            'id_counter': self._id_counter,
            'case_steps': self.case_steps,
            'steps': [s.to_dict() for s in self._steps.values()]
        }
        with open(self.DATA_FILE, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)

    def _init_sample_data(self):
        # 示例步骤仅用于 case1
        sample_params = [
            {'locationType': '资源ID', 'locationValue': 'btn_map_open'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'input_search'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'input_search', 'text': '万达广场'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'btn_search'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'result_item'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'btn_start_nav'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'btn_route_switch'},
            {'duration': 4},
            {'locationType': '资源ID', 'locationValue': 'btn_nav_start'},
        ]
        types = ['click', 'wait', 'click', 'wait', 'input', 'wait', 'click', 'wait',
                 'click', 'wait', 'click', 'wait', 'click', 'wait', 'click']
        names = [
            '点击 - 打开地图', '等待 - 4秒', '点击 - 输入框', '等待 - 4秒',
            '输入文字 - 万达广场', '等待 - 4秒', '点击 - 搜索', '等待 - 4秒',
            '点击 - 万达广场(大洋总店)', '等待 - 4秒', '点击 - 开始导航(步行导航)', '等待 - 4秒',
            '点击 - 切换路线', '等待 - 4秒', '点击 - 开始导航'
        ]
        case1_steps = []
        for t, n, p in zip(types, names, sample_params):
            step = Step(id=self._id_counter, type=t, name=n, params=p)
            self._steps[step.id] = step
            case1_steps.append(step.id)
            self._id_counter += 1
        self.case_steps['case1'] = case1_steps

    # ---------------- 结构与展开 ----------------
    def get_step(self, step_id: int):
        """按 id 取步骤（界面渲染结构时按 id 查）。"""
        return self._steps.get(int(step_id))

    def get_structure(self, case_id: str) -> List[Any]:
        """用例的原始结构：`[int | LoopBlock]`，给界面渲染块用。

        界面要的是「这里有个循环块，里面两步」，不能拿展开后的扁平列表 ——
        那会把一个块画成 N 张重复卡片。
        """
        out: List[Any] = []
        for item in self.case_steps.get(case_id, []):
            if isinstance(item, dict) and item.get("kind") == LOOP_KIND:
                out.append(LoopBlock.from_dict(item))
            elif isinstance(item, int):
                out.append(item)
        return out

    def get_steps_for_case(self, case_id: str) -> List[StepRef]:
        """展开成扁平步骤列表（执行 / MCP / 计数都用这个）。

        循环块按 count 展开成 N 份，每份带 round_index（1 起）与 round_total。
        调用方照旧读 `step.type` / `step.params`，StepRef 会把属性转发给 Step。
        """
        refs: List[StepRef] = []
        for item in self.case_steps.get(case_id, []):
            if isinstance(item, int):
                step = self._steps.get(item)
                if step is not None:
                    refs.append(StepRef(step))
                continue
            if not isinstance(item, dict) or item.get("kind") != LOOP_KIND:
                continue
            block = LoopBlock.from_dict(item)
            if not block.children:
                continue
            for round_index in range(1, block.count + 1):
                for sid in block.children:
                    step = self._steps.get(int(sid))
                    if step is not None:
                        refs.append(StepRef(step, round_index=round_index,
                                            round_total=block.count))
        return refs

    def count_expanded_steps(self, case_id: str) -> int:
        """展开后的步数（执行前校验上限用，不构造 StepRef）。"""
        total = 0
        for item in self.case_steps.get(case_id, []):
            if isinstance(item, int):
                total += 1
            elif isinstance(item, dict) and item.get("kind") == LOOP_KIND:
                children = item.get("children") or []
                total += max(0, int(item.get("count") or 0)) * len(children)
        return total

    def all_step_ids(self, case_id: str) -> List[int]:
        """用例里所有步骤 id（含块内），按展开顺序 —— 删除 / 校验用。"""
        ids: List[int] = []
        for item in self.case_steps.get(case_id, []):
            if isinstance(item, int):
                ids.append(item)
            elif isinstance(item, dict) and item.get("kind") == LOOP_KIND:
                ids.extend(int(c) for c in (item.get("children") or []))
        return ids

    def find_step_location(self, case_id: str, step_id: int):
        """定位一个步骤在结构里的位置。

        返回 (容器列表, 下标, 所在块或 None)。容器可能是顶层列表，也可能是块的
        children —— 调用方拿它直接做增删。
        """
        seq = self.case_steps.get(case_id, [])
        try:
            return seq, seq.index(step_id), None
        except ValueError:
            pass
        for item in seq:
            if not isinstance(item, dict) or item.get("kind") != LOOP_KIND:
                continue
            children = item.get("children") or []
            if step_id in children:
                return children, children.index(step_id), item
        return None, -1, None

    def add_step_to_case(self, case_id: str, step: Step) -> int:
        step.params = _normalize_step_params(step.params)
        step.id = self._id_counter
        self._id_counter += 1
        self._steps[step.id] = step
        self.case_steps.setdefault(case_id, []).append(step.id)
        self.save()
        return step.id

    def _clone_steps(self, steps: List[Step]) -> List[int]:
        """把一批（模板）快照克隆成真实步骤并分配 id，返回新 id 列表。

        模板里存的是**快照**（没有 id），插入时必须重新分配，
        否则会跟已有步骤撞号（steps_data.json 的 steps 是全局池，id 唯一）。
        """
        new_ids: List[int] = []
        for src in steps or []:
            step = copy.deepcopy(src)
            # 模板快照里可能留着旧的绝对图像路径，插入时也收口一次
            step.params = _normalize_step_params(step.params)
            step.id = self._id_counter
            self._id_counter += 1
            self._steps[step.id] = step
            new_ids.append(step.id)
        return new_ids

    def insert_steps_at(self, case_id: str, index: int, steps: List[Step]) -> List[int]:
        """把一批步骤插到用例的第 index 位；index < 0 或超界则追加到末尾。"""
        if not steps:
            return []
        new_ids = self._clone_steps(steps)
        seq = self.case_steps.setdefault(case_id, [])
        pos = len(seq) if index < 0 or index > len(seq) else index
        seq[pos:pos] = new_ids
        self.save()
        return new_ids

    def insert_structure_at(self, case_id: str, index: int, steps: List[Step],
                            structure: List[Any] = None) -> List[int]:
        """按**结构**插入一批步骤：structure 里的循环块会被还原成块。

        structure 的元素是「steps 列表的下标」或
        {"kind": "loop", "count": N, "children": [下标...]}。
        模板里带块时走这里；没有结构（老模板 / 纯扁平）就退化成 insert_steps_at。

        返回新 id 列表（按 steps 顺序，调用方拿去高亮）。
        """
        if not steps:
            return []
        new_ids = self._clone_steps(steps)
        if not structure:
            seq = self.case_steps.setdefault(case_id, [])
            pos = len(seq) if index < 0 or index > len(seq) else index
            seq[pos:pos] = new_ids
            self.save()
            return new_ids

        nodes: List[Any] = []
        for item in structure:
            if isinstance(item, int):
                if 0 <= item < len(new_ids):
                    nodes.append(new_ids[item])
                continue
            if not (isinstance(item, dict) and item.get("kind") == LOOP_KIND):
                continue
            children = [new_ids[c] for c in (item.get("children") or [])
                        if isinstance(c, int) and 0 <= c < len(new_ids)]
            if not children:
                continue
            nodes.append({
                "kind": LOOP_KIND,
                "count": max(1, min(LOOP_MAX_COUNT, int(item.get("count") or 2))),
                "children": children,
            })
        if not nodes:
            nodes = list(new_ids)     # 结构对不上就按扁平插，别把步骤丢了

        seq = self.case_steps.setdefault(case_id, [])
        pos = len(seq) if index < 0 or index > len(seq) else index
        seq[pos:pos] = nodes
        self.save()
        return new_ids

    def collect_template_selection(self, case_id: str, wanted_ids):
        """挑出要被存成模板的步骤，并给出它们的**结构**。

        返回 (steps, structure)：
          steps     —— 按用例顺序、**去重**的 Step 列表（循环体只出现一次）
          structure —— 元素是 steps 的下标，或循环块 {kind, count, children: [下标]}

        必须按结构取，不能拿 get_steps_for_case 过滤：那个是展开后的列表，
        循环体里的步骤会出现 N 次，存模板就变成 N 份重复快照。
        只选中块里的一部分时**不保留块**（包成块会把没选的步骤也带进来，
        语义就变了），退化成普通步骤。
        """
        wanted = {int(x) for x in (wanted_ids or [])}
        steps: List[Step] = []
        structure: List[Any] = []
        for node in self.case_steps.get(case_id, []):
            if isinstance(node, int):
                if node in wanted and node in self._steps:
                    steps.append(self._steps[node])
                    structure.append(len(steps) - 1)
                continue
            if not (isinstance(node, dict) and node.get("kind") == LOOP_KIND):
                continue
            children = [int(c) for c in (node.get("children") or [])]
            picked = [c for c in children if c in wanted and c in self._steps]
            if not picked:
                continue
            if len(picked) == len(children):
                indices = []
                for c in children:
                    steps.append(self._steps[c])
                    indices.append(len(steps) - 1)
                structure.append({
                    "kind": LOOP_KIND,
                    "count": int(node.get("count") or 2),
                    "children": indices,
                })
            else:
                for c in picked:
                    steps.append(self._steps[c])
                    structure.append(len(steps) - 1)
        return steps, structure

    def remove_step(self, step_id: int, case_id: str = None):
        if step_id in self._steps:
            del self._steps[step_id]
        if case_id and case_id in self.case_steps:
            container, idx, _block = self.find_step_location(case_id, step_id)
            if container is not None:
                container.pop(idx)
                self._dissolve_empty_loops(case_id)
        self.save()

    def _dissolve_empty_loops(self, case_id: str):
        """块里没步骤了就整块移除。

        不做「空块不允许保存」的拦截：块空了本身就是废数据，留一个空壳在界面上
        既没法渲染也没法执行，还会在执行时被跳过得莫名其妙。
        """
        seq = self.case_steps.get(case_id)
        if not seq:
            return
        seq[:] = [item for item in seq
                  if not (isinstance(item, dict) and item.get("kind") == LOOP_KIND
                          and not (item.get("children") or []))]

    def update_step(self, step_id: int, name: str = None, params: dict = None,
                    condition: dict = None, clear_condition: bool = False):
        """改步骤。condition 传 dict 则覆盖；clear_condition=True 则清空。

        两者分开是因为「不改条件」与「把条件删掉」都得能表达 ——
        只用一个默认 None 无法区分。
        """
        if step_id in self._steps:
            step = self._steps[step_id]
            if name is not None:
                step.name = name
            if params is not None:
                step.params = _normalize_step_params(params)
            if clear_condition:
                step.condition = None
            elif condition is not None:
                step.condition = condition
            self.save()
            return True
        return False

    def move_step(self, case_id: str, from_index: int, to_index: int):
        """按**结构层下标**移动（顶层列表位置，块整体算一个）。"""
        if case_id in self.case_steps:
            steps = self.case_steps[case_id]
            if 0 <= from_index < len(steps) and 0 <= to_index < len(steps):
                steps.insert(to_index, steps.pop(from_index))
                self.save()
                return True
        return False

    def move_step_to(self, case_id: str, step_id: int, target_id: int,
                     after: bool = False) -> bool:
        """把 step_id 挪到 target_id 前 / 后，**只允许同层**。

        界面拖拽用这个，不用行号：过滤态下 UI 行号与数据层下标对不上，
        拿行号改数据会挪错位置（这个缺陷在没有循环块时就存在）。

        v1 不支持跨层移动（从块内拖到块外、或反过来）—— 跨层语义容易产生
        「拖出去之后块空了怎么办」这类连带问题，先不做。
        """
        if step_id == target_id:
            return False
        src, src_idx, src_block = self.find_step_location(case_id, step_id)
        dst, _dst_idx, dst_block = self.find_step_location(case_id, target_id)
        if src is None or dst is None:
            return False
        if (src_block is None) != (dst_block is None):
            return False          # 跨层：忽略
        item = src.pop(src_idx)
        dst_idx = dst.index(target_id)
        dst.insert(dst_idx + (1 if after else 0), item)
        self.save()
        return True

    # ---------------- 循环块 ----------------
    def make_loop(self, case_id: str, step_ids: List[int],
                  count: int = 2):
        """把顶层连续的一批步骤包成一个循环块。返回 (是否成功, 失败原因)。

        只接受顶层、连续的步骤：非连续会把中间那些步骤也卷进来，
        而块内顺序必须等于原顺序，否则用户按下的那一下会改变执行次序。

        失败原因要分得清 —— 用户拿「块内的步骤」去包块时，回一句「只能把连续
        的步骤包成循环块」完全对不上号（2026-11-29 用户反馈）。
        """
        ids = [int(x) for x in (step_ids or [])]
        if not ids:
            return False, "请先选中要包成循环的步骤"
        seq = self.case_steps.get(case_id)
        if not seq:
            return False, "这个用例还没有步骤"

        top_level = {item for item in seq if isinstance(item, int)}
        if any(sid not in top_level for sid in ids):
            # 已经在某个块里了。v1 不做嵌套块，所以这不是「选错了」而是「不支持」
            return False, "循环块里的步骤不能再包一层循环"

        positions = sorted(seq.index(sid) for sid in ids)
        if positions != list(range(positions[0], positions[0] + len(positions))):
            return False, "只能把连续的步骤包成一个循环块"

        block = LoopBlock(count=max(1, min(LOOP_MAX_COUNT, int(count))),
                          children=ids)
        seq[positions[0]:positions[-1] + 1] = [block.to_dict()]
        self.save()
        return True, ""

    def dissolve_loop(self, case_id: str, index: int) -> bool:
        """拆块：把 children 平铺回顶层（下标是结构层位置）。"""
        seq = self.case_steps.get(case_id)
        if not seq or not (0 <= index < len(seq)):
            return False
        item = seq[index]
        if not (isinstance(item, dict) and item.get("kind") == LOOP_KIND):
            return False
        seq[index:index + 1] = [int(c) for c in (item.get("children") or [])]
        self.save()
        return True

    def loop_index_of_step(self, case_id: str, step_id: int) -> int:
        """步骤所在循环块的结构下标；不在块里返回 -1。"""
        for i, node in enumerate(self.case_steps.get(case_id, [])):
            if not (isinstance(node, dict) and node.get("kind") == LOOP_KIND):
                continue
            if int(step_id) in [int(c) for c in (node.get("children") or [])]:
                return i
        return -1

    def duplicate_loop(self, case_id: str, index: int) -> bool:
        """整块复制：连次数一起复制一份，插在原块**后面**。

        复制成「平铺的 N 个步骤」会让用户以为块还在（明明复制前是循环 3 次的），
        所以次数必须一起带过去。
        """
        seq = self.case_steps.get(case_id)
        if not seq or not (0 <= index < len(seq)):
            return False
        node = seq[index]
        if not (isinstance(node, dict) and node.get("kind") == LOOP_KIND):
            return False
        children = []
        for cid in (node.get("children") or []):
            src = self._steps.get(int(cid))
            if src is None:
                continue
            clone = copy.deepcopy(src)
            clone.id = self._id_counter
            self._id_counter += 1
            self._steps[clone.id] = clone
            children.append(clone.id)
        if not children:
            return False
        seq.insert(index + 1, {
            "kind": LOOP_KIND,
            "count": int(node.get("count") or 2),
            "children": children,
        })
        self.save()
        return True

    def remove_loop(self, case_id: str, index: int) -> int:
        """整块删除：块与块内步骤一起删。返回删掉的步骤数（0 = 没删成）。"""
        seq = self.case_steps.get(case_id)
        if not seq or not (0 <= index < len(seq)):
            return 0
        node = seq[index]
        if not (isinstance(node, dict) and node.get("kind") == LOOP_KIND):
            return 0
        removed = 0
        for cid in list(node.get("children") or []):
            if self._steps.pop(int(cid), None) is not None:
                removed += 1
        seq.pop(index)
        self.save()
        return removed

    def set_loop_count(self, case_id: str, index: int, count: int) -> bool:
        seq = self.case_steps.get(case_id)
        if not seq or not (0 <= index < len(seq)):
            return False
        item = seq[index]
        if not (isinstance(item, dict) and item.get("kind") == LOOP_KIND):
            return False
        item["count"] = max(1, min(LOOP_MAX_COUNT, int(count)))
        self.save()
        return True

    def duplicate_step(self, step_id: int, case_id: str) -> Optional[Step]:
        if step_id in self._steps and case_id in self.case_steps:
            orig = self._steps[step_id]
            new_step = copy.deepcopy(orig)
            new_step.id = self._id_counter
            self._id_counter += 1
            # 如果原名称不为空才加" 副本"，否则保持空
            if orig.name:
                new_step.name = orig.name + " 副本"
            else:
                new_step.name = ""
            self._steps[new_step.id] = new_step
            # 插在原步骤后面（同层）：追加到末尾会跑到块外，语义说不清
            container, idx, _block = self.find_step_location(case_id, step_id)
            if container is not None:
                container.insert(idx + 1, new_step.id)
            else:
                self.case_steps[case_id].append(new_step.id)
            self.save()
            return new_step
        return None

    def copy_steps_for_case(self, src_case_id: str, dst_case_id: str):
        """复制一个用例的所有步骤到另一个用例"""
        if src_case_id not in self.case_steps:
            return False

        def clone(old_id: int) -> Optional[int]:
            orig = self._steps.get(int(old_id))
            if orig is None:
                return None
            new_step = copy.deepcopy(orig)
            new_step.id = self._id_counter
            self._id_counter += 1
            self._steps[new_step.id] = new_step
            return new_step.id

        dst_seq: List[Any] = []
        for item in self.case_steps[src_case_id]:
            if isinstance(item, int):
                nid = clone(item)
                if nid is not None:
                    dst_seq.append(nid)
                continue
            if isinstance(item, dict) and item.get("kind") == LOOP_KIND:
                children = [c for c in (clone(x) for x in
                                        (item.get("children") or [])) if c is not None]
                if children:
                    dst_seq.append({"kind": LOOP_KIND,
                                    "count": int(item.get("count") or 2),
                                    "children": children})
        self.case_steps[dst_case_id] = dst_seq
        self.save()
        return True

    # ------------------------------------------------------------------
    # 孤儿数据的回收与体积估算（设置页「清理缓存」）
    # ------------------------------------------------------------------
    def gc_orphan_steps(self, valid_case_ids) -> dict:
        """回收无用步骤，返回 {'keys': 删掉的失效映射数, 'steps': 删掉的步骤数, 'freed': 省下的字节数}。

        清两类东西：
          1. 指向「已经不存在的用例」的 case_steps 键（删项目/功能模块时留下的悬空键）
          2. 不被任何现存用例引用的 Step 对象（悬空键下面的步骤、导入用例时被跳过的
             用例的步骤，都会变成这种没人认领的孤儿）

        `_steps` 只增不减，而这个文件**每改一个步骤就整个重写一遍**，垃圾占的每 1 MB
        都是每次编辑要搬一次的成本（实测 8265 个步骤里只有 63 个有用，占 1.39 MB 的 99%）。

        为什么 valid_case_ids 必须由调用方传进来：不能自己读 project_data.json —— 两个
        模型各读一份容易不一致，更要紧的是**用例清单一旦拿不到（空集合）就会把所有步骤
        当垃圾删光**。可信性由调用方判断（见 main.py 的启动自愈、MainWindow._import_cases）。
        """
        valid = set(valid_case_ids or ())
        removed_keys = [key for key in self.case_steps if key not in valid]
        for key in removed_keys:
            del self.case_steps[key]

        referenced = set()
        for seq in self.case_steps.values():
            for item in seq:
                if isinstance(item, int):
                    referenced.add(item)
                elif isinstance(item, dict) and item.get("kind") == LOOP_KIND:
                    # 块内步骤也是被引用的。不展开这一层的话，「清理缓存」
                    # 会把所有循环体当成孤儿删掉。
                    referenced.update(int(c) for c in (item.get("children") or []))
        removed_ids = [sid for sid in self._steps if sid not in referenced]

        if not removed_keys and not removed_ids:
            return {'keys': 0, 'steps': 0, 'freed': 0}

        before = os.path.getsize(self.DATA_FILE) if os.path.exists(self.DATA_FILE) else 0
        for sid in removed_ids:
            del self._steps[sid]
        self.save()
        after = os.path.getsize(self.DATA_FILE) if os.path.exists(self.DATA_FILE) else 0
        return {
            'keys': len(removed_keys),
            'steps': len(removed_ids),
            'freed': max(0, before - after),
        }

    def orphan_bytes(self, valid_case_ids) -> int:
        """估算可回收的字节数（**只读，不修改任何数据**）。

        算法与 gc_orphan_steps 的 freed 完全一致：拿「当前文件大小」减去
        「清理后应有的文件大小」（把清理结果序列化一遍、不落盘）。这样设置页
        显示的「当前缓存 X」与清理后报告的释放量能对上，不会一个 1.9 KB
        一个 2.4 KB。
        """
        if not os.path.exists(self.DATA_FILE):
            return 0
        valid = set(valid_case_ids or ())
        kept_case_steps = {k: v for k, v in self.case_steps.items() if k in valid}
        referenced = {sid for ids in kept_case_steps.values() for sid in ids}
        kept_steps = [s.to_dict() for sid, s in self._steps.items() if sid in referenced]

        try:
            after_doc = {
                'id_counter': self._id_counter,
                'case_steps': kept_case_steps,
                'steps': kept_steps,
            }
            text = json.dumps(after_doc, ensure_ascii=False, indent=2)
            # save() 走文本模式 open()，Windows 上 \n 会被落成 \r\n。
            # 按现有文件实际的换行风格换算，估算值才能与清理后报告的释放量对齐。
            with open(self.DATA_FILE, 'rb') as f:
                nl = '\r\n' if b'\r\n' in f.read(8192) else '\n'
            after = len(text.replace('\n', nl).encode('utf-8'))
        except Exception:
            return 0
        return max(0, os.path.getsize(self.DATA_FILE) - after)
