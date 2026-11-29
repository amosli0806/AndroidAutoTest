"""MCP 步骤工具的回归自测（条件 / 循环 / 路径 / 移动）。

跑法：`.venv/Scripts/python.exe mcp_steps_selftest.py`，全部通过返回 0。

每个小节用**独立用例**，避免前一步改动路径导致后面的断言互相干扰。
"""
import ast
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

FAILED = []


def check(name, cond, detail=""):
    if cond:
        print(f"  ok   {name}")
    else:
        print(f"  FAIL {name} {detail}")
        FAILED.append(name)


CLICK = {"locationType": "资源ID", "locationValue": "btn"}


def _save(title, steps, allow=False):
    import mcp_server.server as S
    return S._save_case("MCP", "自测", title, steps=steps,
                        allow_destructive=allow)


def main():
    tmp = tempfile.mkdtemp(prefix="chongshi_mcp_")
    os.environ["CHONGSHI_APP_DIR"] = tmp

    from models.step_model import StepModel
    import mcp_server.server as S

    print("== 1. save_case 新语法 ==")
    res = _save("条件与循环", [
        {"type": "click", "name": "A", "params": dict(CLICK,
                                                      locationValue="a")},
        {"loop": 3, "steps": [
            {"type": "click", "name": "B",
             "params": dict(CLICK, locationValue="b"),
             "condition": {"kind": "exists", "locationType": "资源ID",
                           "locationValue": "dialog", "timeout": 2}},
            {"type": "wait", "name": "C", "params": {"duration": 1}},
        ]},
        {"type": "click", "name": "D", "params": dict(CLICK,
                                                      locationValue="d")},
    ])
    cid = res["case_id"]
    sm = StepModel()
    seq = sm.case_steps.get(cid, [])
    check("顶层 3 项", len(seq) == 3, seq)
    check("第二项是块且次数 3",
          isinstance(seq[1], dict) and seq[1]["count"] == 3, seq)
    check("返回 loops=1", res.get("loops") == 1, res)
    check("展开 8 步", len(sm.get_steps_for_case(cid)) == 8)
    check("条件保留 3 份", sum(1 for s in sm.get_steps_for_case(cid)
                               if s.condition) == 3)

    print("== 1b. 非法输入 ==")
    cases = [
        ("次数 101", [{"loop": 101, "steps": [
            {"type": "click", "name": "x", "params": dict(CLICK)}]}]),
        ("嵌套块", [{"loop": 2, "steps": [
            {"loop": 2, "steps": [
                {"type": "click", "name": "y", "params": dict(CLICK)}]}]}]),
        ("图像+文本条件", [{"type": "click", "name": "z", "params": dict(CLICK),
                           "condition": {"kind": "text_contains",
                                         "locationType": "图像",
                                         "locationValue": "a.png",
                                         "expect": "x"}}]),
        ("条件缺 expect", [{"type": "click", "name": "w", "params": dict(CLICK),
                            "condition": {"kind": "text_equals",
                                          "locationType": "资源ID",
                                          "locationValue": "a"}}]),
    ]
    for label, steps in cases:
        try:
            S._normalize_case_steps(steps)
            check(f"拒绝 {label}", False, "没有报错")
        except S.ToolFailure:
            check(f"拒绝 {label}", True)

    print("== 2. step_list ==")
    rows = S._step_list(cid)["steps"]
    check("路径序列", [r["path"] for r in rows] == ["1", "2", "2.1", "2.2", "3"],
          [r["path"] for r in rows])
    check("块头 count=3", rows[1].get("count") == 3, rows[1])
    check("块头 children=2", rows[1].get("children") == 2, rows[1])
    check("条件压成一句话", isinstance(rows[2].get("condition"), str),
          rows[2].get("condition"))
    check("默认不带 params", "params" not in rows[0])
    check("count 数的是真实步骤 4 条", S._step_list(cid)["count"] == 4,
          S._step_list(cid)["count"])
    check("has_loop", S._step_list(cid)["has_loop"] is True)
    check("include_params 生效",
          "params" in S._step_list(cid, include_params=True)["steps"][0])
    check("condition_raw 返回对象",
          isinstance(S._step_list(cid, condition_raw=True)["steps"][2]
                     .get("condition"), dict))

    print("== 3. step_edit ==")
    out = S._step_edit(cid, "2.2", name="C2")
    check("改名称", out["updated"] and out["path"] == "2.2", out)
    out = S._step_edit(cid, "3", condition={
        "kind": "not_exists", "locationType": "文本", "locationValue": "加载中"})
    check("加条件", out["condition"] and out["condition"]["kind"] == "not_exists",
          out)
    out = S._step_edit(cid, "3", clear_condition=True)
    check("清条件", not out["condition"], out)
    try:
        S._step_edit(cid, "2", name="改块")
        check("拒绝改块", False)
    except S.ToolFailure as e:
        check("拒绝改块", "循环块" in str(e))

    print("== 4. step_loop ==")
    lc = _save("纯循环测试", [
        {"type": "click", "name": "A", "params": dict(CLICK, locationValue="a")},
        {"type": "click", "name": "B", "params": dict(CLICK, locationValue="b")},
        {"type": "wait", "name": "C", "params": {"duration": 1}},
        {"type": "click", "name": "D", "params": dict(CLICK, locationValue="d")},
    ])["case_id"]
    out = S._step_loop(lc, "wrap", targets=["2", "3"], count=2)
    check("包块", out["loop_path"] == "2" and out["wrapped"] == 2, out)
    check("包块后结构 3 项", len(StepModel().case_steps[lc]) == 3)
    out = S._step_loop(lc, "set_count", path="2", count=4)
    check("改次数", out["count"] == 4, out)
    out = S._step_loop(lc, "unwrap", path="2")
    check("拆块释放 2 步", out["released"] == 2, out)
    check("拆块后结构 4 项", len(StepModel().case_steps[lc]) == 4,
          len(StepModel().case_steps[lc]))
    try:
        S._step_loop(lc, "wrap", targets=["1", "2"], count=2)
        out = S._step_loop(lc, "wrap", targets=["1", "2"], count=2)
    except S.ToolFailure:
        pass
    out = S._step_loop(lc, "wrap", targets=["2", "3"], count=2)
    check("重新包块", out["loop_path"] == "2", out)
    try:
        S._step_loop(lc, "wrap", targets=["1", "2.1"], count=2)
        check("拒绝跨层包块", False)
    except S.ToolFailure:
        check("拒绝跨层包块", True)
    try:
        S._step_loop(lc, "delete", path="2")
        check("删块需授权", False)
    except S.ToolFailure as e:
        check("删块需授权", e.code == "DESTRUCTIVE_DENIED", e.code)
    out = S._step_loop(lc, "delete", path="2", allow_destructive=True)
    check("授权后删块", out["removed"] == 2, out)

    print("== 4b. 风险放大 ==")
    risk = {"type": "physical_key", "name": "按电源", "params": {"keyName": "电源"}}
    # 保存本身就会触发危险步骤闸门，所以这里先授权
    rc = _save("高危单步", [risk], allow=True)["case_id"]
    try:
        S._step_loop(rc, "wrap", targets=["1"], count=3)
        check("高危包块需授权", False)
    except S.ToolFailure as e:
        check("高危包块需授权", e.code == "DESTRUCTIVE_DENIED", e.code)
    out = S._step_loop(rc, "wrap", targets=["1"], count=3, allow_destructive=True)
    check("授权后可包块", out["action"] == "wrap", out)
    check("次数为 3",
          StepModel().case_steps[rc][0].get("count") == 3,
          StepModel().case_steps[rc])

    print("== 5. step_move ==")
    mc = _save("移动测试", [
        {"type": "click", "name": "A", "params": dict(CLICK, locationValue="a")},
        {"type": "click", "name": "B", "params": dict(CLICK, locationValue="b")},
        {"type": "click", "name": "C", "params": dict(CLICK, locationValue="c")},
    ])["case_id"]
    out = S._step_move(mc, target="3", before="1")
    check("路径移动", out.get("moved") == "3", out)
    names = [s.name for s in StepModel().get_steps_for_case(mc)]
    check("移动后顺序 C,A,B", names == ["C", "A", "B"], names)
    out = S._step_move(mc, target="1", before="3", after=True)
    names = [s.name for s in StepModel().get_steps_for_case(mc)]
    check("after=true 放到后面", names == ["A", "B", "C"], names)
    bc = _save("跨层测试", [
        {"type": "click", "name": "A", "params": dict(CLICK, locationValue="a")},
        {"loop": 2, "steps": [
            {"type": "click", "name": "B",
             "params": dict(CLICK, locationValue="b")}]},
    ])["case_id"]
    try:
        S._step_move(bc, target="1", before="2.1")
        check("拒绝跨层移动", False)
    except S.ToolFailure as e:
        check("拒绝跨层移动", "块内外" in str(e), str(e))
    try:
        S._step_move(bc, from_index=0, to_index=1)
        check("有块时旧下标报错", False)
    except S.ToolFailure as e:
        check("有块时旧下标报错", e.code == "CASE_HAS_LOOP", e.code)

    print("== 6. 用例级操作 ==")
    copied = S._case_copy(cid, new_name="副本")
    check("复制保留结构",
          len(StepModel().case_steps.get(copied["case_id"], [])) == 3)
    own_ids = StepModel().all_step_ids(cid)
    S._case_delete(cid, allow_destructive=True)
    after = StepModel()
    check("删除后用例消失", cid not in after.case_steps)
    check("删除后步骤被清", not any(i in after._steps for i in own_ids),
          [i for i in own_ids if i in after._steps])

    print("== 7. 结构守则（AST）==")
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "mcp_server", "server.py")
    tree = ast.parse(open(path, encoding="utf-8").read())
    bad = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.For):
            continue
        it = node.iter
        while isinstance(it, (ast.Call, ast.Subscript)):
            it = it.func if isinstance(it, ast.Call) else it.value
        if isinstance(it, ast.Attribute) and it.attr == "case_steps":
            bad.append(node.lineno)
    check("server.py 无裸遍历 case_steps", not bad, bad)

    print()
    if FAILED:
        print(f"失败 {len(FAILED)} 项：{FAILED}")
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
