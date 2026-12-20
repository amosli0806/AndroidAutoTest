"""语音播报用例表格导入服务（后台线程使用）。

原实现直接在界面线程里读 xlsx、逐用例调用 add_case/set_case_steps（每次
都整份保存 JSON），大表格会把窗口卡死且没有任何进度提示。这里把整段逻辑
搬进纯 Python 服务：只改内存模型、整批结束只 save() 一次，进度通过回调
上报给后台线程转发到进度弹窗（2026-12-20 用户反馈）。
"""
from collections import Counter

from models.voice_model import KIND_PHRASE, get_wake_words
from services.voice_service import estimate_post_delay
from utils import voice_table


def import_voice_cases(model, path, progress=None) -> dict:
    """把 xlsx 表格导入 ``model``（一个工作表 = 一个分组）。

    progress(done, total, text)：done/total 为 0~100 的百分比进度。
    返回统计信息 + 原始解析警告 + 首步文本计数（供界面层汇总提示）。
    """
    def report(done, total, text):
        if progress is None:
            return
        try:
            progress(int(done), int(total), text)
        except Exception:
            pass

    report(0, 100, "正在读取表格…")
    sheets = voice_table.read_xlsx(path)

    total_rows = sum(max(1, len(rows)) for _name, rows in sheets) or 1
    parsed_sheets = []
    done_rows = 0
    report(0, 100, "正在解析表格…")
    for sheet_name, rows in sheets:
        base_rows = done_rows

        def _on_row(cur, total, _base=base_rows):
            pct = int((_base + min(cur, total)) * 38 / total_rows)
            report(min(38, pct), 100, "正在解析表格…")

        parsed, sheet_warnings = voice_table.parse_sheet(rows, progress=_on_row)
        done_rows += max(1, len(rows))
        parsed_sheets.append((sheet_name, parsed, sheet_warnings))
        pct = int(done_rows * 38 / total_rows)
        report(min(38, pct), 100, "正在解析表格…")

    total_cases = sum(len(parsed) for _n, parsed, _w in parsed_sheets)

    new_groups = created = overwritten = 0
    wake_converted = 0
    total_parsed = 0
    first_texts = Counter()
    wake_words = {w for w in get_wake_words() if w}
    warnings = []
    affected = []
    done_cases = 0

    for sheet_name, parsed, sheet_warnings in parsed_sheets:
        group_name = (sheet_name or "").strip() or "导入分组"
        group = next((g for g in model.groups if g.name == group_name), None)
        if group is None:
            group = model.add_group(group_name, save=False)
            new_groups += 1
        warnings += [f"[{sheet_name}] {w}" for w in sheet_warnings]
        for case_name, steps in parsed:
            total_parsed += 1
            done_cases += 1
            if steps and steps[0].kind == KIND_PHRASE:
                text0 = (steps[0].text or "").strip()
                if text0:
                    first_texts[text0] += 1
            # 老表格的首步是写死的唤醒词，导回来要还原成「跟随设置」
            steps, converted = voice_table.adopt_wake_steps(steps, wake_words)
            wake_converted += converted
            existing = next(
                (c for c in model.cases_of_group(group.id)
                 if c.name == case_name), None)
            if existing is not None:
                model.set_case_steps(existing.id, steps, save=False)
                overwritten += 1
                affected.append(existing)
            else:
                case = model.add_case(case_name, group.id, save=False)
                model.set_case_steps(case.id, steps, save=False)
                created += 1
                affected.append(case)
            if total_cases:
                pct = 40 + int(done_cases * 55 / total_cases)
                report(min(95, pct), 100,
                       f"正在导入用例 {done_cases}/{total_cases}")

    # 表格里没有「播后等待」列，导入时按文案长度估算一遍（只碰本次涉及用例），
    # 与视图页「批量重算」同一套公式；全部算完随最后一起落盘。
    filled = 0
    for case in affected:
        for step in case.steps:
            if step.kind != KIND_PHRASE:
                continue
            text = (step.text or "").strip()
            if not text:
                continue
            step.delay = estimate_post_delay(text)
            filled += 1

    report(97, 100, "正在保存…")
    if created or overwritten or new_groups:
        model.save()
    report(100, 100, "导入完成")
    return {
        "new_groups": new_groups,
        "created": created,
        "overwritten": overwritten,
        "wake_converted": wake_converted,
        "filled": filled,
        "total_parsed": total_parsed,
        "warnings": warnings,
        "first_texts": dict(first_texts),
    }
