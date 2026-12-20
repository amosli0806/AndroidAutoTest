"""元素库表格导入服务（后台线程使用）。

与语音用例导入同样的思路：读 xlsx、逐行校验、批量 upsert 都放在后台，
进度按百分比回调给界面进度弹窗；整批只让 ElementModel 落盘一次。
"""
from utils import element_table


def import_elements_file(model, path, progress=None) -> dict:
    """读取元素 xlsx 并合并进 ``model``，返回统计与警告。"""
    def report(done, total, text):
        if progress is None:
            return
        try:
            progress(int(done), int(total), text)
        except Exception:
            pass

    report(0, 100, "正在读取表格…")
    sheets = element_table.read_xlsx(path)

    total_rows = sum(max(1, len(rows)) for _name, rows in sheets) or 1
    rows_out = []
    warnings = []
    done_rows = 0
    for sheet_name, sheet_rows in sheets:
        app = (sheet_name or "").strip() or "未指定应用"
        base_rows = done_rows

        def _on_row(cur, total, _base=base_rows):
            pct = int((_base + min(cur, total)) * 55 / total_rows)
            report(min(55, pct), 100, "正在解析表格…")

        parsed, sheet_warnings = element_table.parse_sheet(
            sheet_rows, progress=_on_row)
        warnings += [f"[{sheet_name}] {w}" for w in sheet_warnings]
        rows_out += [(app, module, name, loc_type, loc_value, remark)
                     for module, name, loc_type, loc_value, remark in parsed]
        done_rows += max(1, len(sheet_rows))
        pct = int(done_rows * 55 / total_rows)
        report(min(55, pct), 100, "正在解析表格…")

    report(58, 100, "正在写入元素库…")
    last_pct = [58]

    def _on_upsert(done, total):
        pct = 60 + int(done * 38 / max(1, total))
        if pct != last_pct[0]:
            last_pct[0] = pct
            report(min(98, pct), 100,
                   f"正在写入元素库 {done}/{total}")

    stats = model.upsert_elements(rows_out, progress=_on_upsert)
    report(100, 100, "导入完成")
    return {
        "created": int(stats.get("created", 0)),
        "overwritten": int(stats.get("overwritten", 0)),
        "warnings": warnings,
    }
