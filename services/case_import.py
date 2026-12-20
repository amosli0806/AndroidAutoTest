"""自动化用例导入服务：解析导出 JSON，合并进项目树与步骤池。

抽出来是为了放进后台线程执行：大文件解析 + 几千条步骤/用例建对象
如果都在界面线程跑，窗口会长时间无响应（2026-12-20 用户反馈）。
本模块只操作纯 Python 模型对象，不碰 Qt 控件；进度通过回调上报。
"""
import json

from models.project_model import TreeNode, new_node_id
from models.step_model import Step, LOOP_KIND


def remap_case_structure(seq, id_map) -> list:
    """把导出文件里一条用例的结构，按 id 映射表换成新 id。

    case_steps 的元素不再是单纯的 int —— 循环块是
    {"kind": "loop", "count": N, "children": [id...]}。
    以前直接遍历当 int 处理，碰到 dict 会抛 TypeError 导致整份导入失败。
    """
    out = []
    for item in seq or []:
        if isinstance(item, int):
            if item in id_map:
                out.append(id_map[item])
            continue
        if not (isinstance(item, dict) and item.get("kind") == LOOP_KIND):
            continue
        children = [id_map[c] for c in (item.get("children") or [])
                    if c in id_map]
        if not children:
            continue          # 块里的步骤一个都没导进来，空块留着没意义
        out.append({
            "kind": LOOP_KIND,
            "count": int(item.get("count") or 2),
            "children": children,
        })
    return out


def _count_nodes(nodes) -> int:
    total = 0
    for node in nodes or []:
        total += 1
        total += _count_nodes(node.get("children") or [])
    return total


def import_cases_file(file_path, project_model, step_model, progress=None) -> dict:
    """把 ``file_path`` 的导出 JSON 增量导入模型。

    progress(done, total, text)：每完成约 1% 或阶段切换时回调一次。
    调用方负责把回调转发到界面线程（QThread 信号）。
    """
    def report(done, total, text):
        if progress is None:
            return
        try:
            progress(done, total, text)
        except Exception:
            pass

    report(0, 1, "正在读取文件…")
    with open(file_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if "project" not in data or "steps" not in data:
        raise ValueError("无效的文件格式")

    imported_projects = data.get("project") or []
    imported_steps_data = data.get("steps") or {}
    imported_case_steps = imported_steps_data.get("case_steps", {}) or {}
    steps_data = imported_steps_data.get("steps", []) or []

    total = max(1, len(steps_data) + _count_nodes(imported_projects) + 2)
    done = 0
    last_pct = -1

    def tick(text):
        nonlocal done, last_pct
        done += 1
        pct = int(done * 100 / total)
        if pct != last_pct or done >= total:
            last_pct = pct
            report(done, total, text)

    # ---- 步骤池：老 id -> 新 id ----
    old_to_new_id = {}
    max_id = step_model._id_counter
    n_steps = len(steps_data)
    for idx, step_dict in enumerate(steps_data, 1):
        new_id = max_id
        max_id += 1
        step = Step(
            id=new_id,
            type=step_dict["type"],
            name=step_dict["name"],
            params=step_dict.get("params", {}),
            # 条件也是步骤的一部分：不读回来就是「导出再导入，条件全没了」
            condition=step_dict.get("condition") or None,
        )
        step_model._steps[new_id] = step
        old_to_new_id[step_dict["id"]] = new_id
        tick(f"正在导入步骤 {idx}/{n_steps}")
    step_model._id_counter = max_id

    imported_case_count = 0
    skipped_case_count = 0

    def find_child(parent, name, node_type):
        for child in parent.children:
            if child.name == name and child.type == node_type:
                return child
        return None

    def import_node(node_data, parent_node):
        nonlocal imported_case_count, skipped_case_count
        node_type = node_data["type"]
        node_name = node_data["name"]
        tick("正在导入用例树…")
        if parent_node is None:
            existing = None
            for root in project_model.root_nodes:
                if root.name == node_name and root.type == node_type:
                    existing = root
                    break
            if existing:
                for child_data in node_data.get("children", []):
                    import_node(child_data, existing)
            else:
                new_node = TreeNode(
                    id=new_node_id(node_type),
                    name=node_name,
                    type=node_type,
                    children=[],
                    expanded=node_data.get("expanded", True),
                    selected=False,
                )
                project_model.root_nodes.append(new_node)
                for child_data in node_data.get("children", []):
                    import_node(child_data, new_node)
        else:
            existing = find_child(parent_node, node_name, node_type)
            if existing:
                if node_type == "case":
                    skipped_case_count += 1
                    return
                for child_data in node_data.get("children", []):
                    import_node(child_data, existing)
            else:
                if node_type == "case":
                    imported_case_count += 1
                    new_node = TreeNode(
                        id=new_node_id("case"),
                        name=node_name,
                        type="case",
                        children=[],
                        expanded=True,
                        selected=False,
                    )
                    parent_node.children.append(new_node)
                    old_case_id = node_data.get("id")
                    if old_case_id and old_case_id in imported_case_steps:
                        new_seq = remap_case_structure(
                            imported_case_steps[old_case_id], old_to_new_id)
                        if new_seq:
                            step_model.case_steps[new_node.id] = new_seq
                    for child_data in node_data.get("children", []):
                        import_node(child_data, new_node)
                else:
                    new_node = TreeNode(
                        id=new_node_id("folder"),
                        name=node_name,
                        type="folder",
                        children=[],
                        expanded=node_data.get("expanded", True),
                        selected=False,
                    )
                    parent_node.children.append(new_node)
                    for child_data in node_data.get("children", []):
                        import_node(child_data, new_node)

    for project_data in imported_projects:
        import_node(project_data, None)

    tick("正在保存项目…")
    project_model.save()
    tick("正在保存步骤…")
    step_model.save()
    report(total, total, "导入完成")
    return {
        "imported": imported_case_count,
        "skipped": skipped_case_count,
    }
