# controllers/element_controller.py
from typing import List, Optional
from models.element_model import ElementModel, Element
from models.step_model import StepModel
from utils.theme import ThemeMode


class ElementController:
    """
    元素库控制器
    职责：
    1. 元素的增删改查
    2. 检查元素是否被步骤引用
    3. 清理步骤中的元素引用
    4. 解析步骤中的 element_id（执行时）
    5. 导入导出
    """

    def __init__(self, element_model: ElementModel, step_model: StepModel,
                 project_model=None):
        self.element_model = element_model
        self.step_model = step_model
        # 只为「检查引用」时把 case_id 翻译成用例名；不传也能跑（显示 id）
        self.project_model = project_model

    def apply_theme(self, theme_mode: ThemeMode):
        """应用主题到控制器（占位方法，保持接口一致性）"""
        # 控制器不涉及界面样式，无需实际操作
        pass

    # ---------- 查询 ----------
    def get_elements(self) -> List[Element]:
        """获取所有元素"""
        return self.element_model.get_elements()

    def get_element_by_id(self, elem_id: str) -> Optional[Element]:
        """根据 ID 获取元素"""
        return self.element_model.get_element_by_id(elem_id)

    def get_all_apps(self) -> List[str]:
        """获取所有应用名称（用于下拉过滤）"""
        return self.element_model.get_all_apps()

    # ---------- 增删改 ----------
    def add_element(self, name: str, app: str, module: str,
                   loc_type: str, loc_value: str, remark: str = "") -> Element:
        """创建元素"""
        elem = Element(
            id=self.element_model._generate_id(),
            name=name,
            app=app,
            module=module,
            loc_type=loc_type,
            loc_value=loc_value,
            remark=remark
        )
        self.element_model.add_element(elem)
        return elem

    def update_element(self, elem_id: str, **kwargs) -> bool:
        """更新元素信息（支持 name, app, module, loc_type, loc_value, remark）"""
        return self.element_model.update_element(elem_id, **kwargs)

    def delete_element(self, elem_id: str) -> bool:
        """
        删除元素（仅删除自身，不清理引用）
        调用者应先调用 find_referencing_steps() 检查，再决定是否清理
        """
        return self.element_model.delete_element(elem_id)

    # ---------- 引用管理 ----------
    def find_referencing_steps(self, elem_id: str) -> List[dict]:
        """
        查找所有引用指定元素的步骤
        返回格式：[{'case_id': str, 'step_id': int, 'step_name': str}, ...]
        """
        refs = []
        # all_step_ids 会展开循环块：case_steps 的元素可能是块 dict，
        # 直接遍历会把 dict 当 id 去 _steps 里查，抛 unhashable
        for case_id in list(self.step_model.case_steps.keys()):
            for step_id in self.step_model.all_step_ids(case_id):
                step = self.step_model._steps.get(step_id)
                if step and step.params.get('element_id') == elem_id:
                    refs.append({
                        'case_id': case_id,
                        'step_id': step_id,
                        'step_name': step.name
                    })
        return refs

    def remove_element_references(self, elem_id: str) -> int:
        """
        清理所有引用指定元素的步骤中的 element_id 字段
        返回清理的步骤数量
        """
        count = 0
        for case_id in list(self.step_model.case_steps.keys()):
            for step_id in self.step_model.all_step_ids(case_id):
                step = self.step_model._steps.get(step_id)
                if step and step.params.get('element_id') == elem_id:
                    step.params.pop('element_id', None)
                    # 注意：定位方式和值保留，避免误删用户手动输入的内容
                    count += 1
        if count > 0:
            self.step_model.save()
        return count

    def safe_delete_element(self, elem_id: str, auto_cleanup: bool = False) -> bool:
        """
        安全删除元素（整合引用检查和清理）
        :param elem_id: 元素ID
        :param auto_cleanup: 是否自动清理引用（若为False，仅当无引用时才删除）
        :return: 是否删除成功
        """
        refs = self.find_referencing_steps(elem_id)
        if refs:
            if auto_cleanup:
                self.remove_element_references(elem_id)
            else:
                return False  # 有引用且不允许自动清理
        return self.delete_element(elem_id)

    # ---------- 引用健康检查（批量） ----------
    def find_broken_references(self) -> List[dict]:
        """扫描所有用例步骤，列出 element_id 指向「已不存在的元素」的引用。

        执行期 resolve_element() 找不到元素是**直接抛错**（不是静默回退），
        所以这些步骤一跑就失败。这里一次性列全，供「检查引用」对话框批量修。
        返回：[{case_id, case_name, step_id, step_name, seq, element_id,
                loc_type, loc_value}, ...]
        """
        valid_ids = {e.id for e in self.element_model.get_elements()}
        case_names = {}
        if self.project_model is not None:
            try:
                case_names = {c.id: c.name for c in self.project_model.get_all_cases()}
            except Exception:
                case_names = {}

        rows = []
        for case_id in list(self.step_model.case_steps.keys()):
            # 序号按展开后的顺序数（循环体重复出现，序号也跟着重复段）——
            # 与执行页看到的步骤顺序一致，用户照着序号能找到
            for seq, step_id in enumerate(
                    self.step_model.all_step_ids(case_id), 1):
                step = self.step_model._steps.get(step_id)
                if step is None:
                    continue
                params = step.params or {}
                elem_id = params.get("element_id")
                if not elem_id or elem_id in valid_ids:
                    continue
                rows.append({
                    "case_id": case_id,
                    "case_name": case_names.get(case_id) or case_id,
                    "step_id": step_id,
                    "step_name": step.name or "",
                    "seq": seq,
                    "element_id": elem_id,
                    "loc_type": params.get("locationType", ""),
                    "loc_value": params.get("locationValue", ""),
                })
        rows.sort(key=lambda r: (r["case_name"], r["seq"]))
        return rows

    def detach_step_element(self, step_id) -> bool:
        """解除单个步骤的元素引用（保留步骤里已有的定位方式与值）。"""
        step = self.step_model._steps.get(step_id)
        if step is None or "element_id" not in (step.params or {}):
            return False
        step.params.pop("element_id", None)
        self.step_model.save()
        return True

    def set_step_locator(self, step_id, loc_type: str, loc_value: str) -> bool:
        """把刚拾取到的定位写回步骤，并解除那条失效引用。"""
        step = self.step_model._steps.get(step_id)
        if step is None:
            return False
        step.params = dict(step.params or {})
        step.params["locationType"] = loc_type
        step.params["locationValue"] = loc_value
        step.params.pop("element_id", None)
        self.step_model.save()
        return True

    # ---------- 执行时解析 ----------
    def resolve_element(self, step_params: dict) -> dict:
        """
        解析步骤参数中的元素ID，返回完整的定位方式和值
        若元素失效，抛出 ValueError
        """
        elem_id = step_params.get('element_id')
        if elem_id:
            elem = self.element_model.get_element_by_id(elem_id)
            if elem:
                # 用元素库中的定位方式和值覆盖步骤中的值
                step_params['locationType'] = elem.loc_type
                step_params['locationValue'] = elem.loc_value
            else:
                raise ValueError(f"元素ID '{elem_id}' 已失效，请更新元素库")
        return step_params

    # ---------- 导入导出 ----------
    def import_elements(self, file_path: str) -> int:
        """从 JSON 文件导入元素，返回导入数量"""
        return self.element_model.import_from_file(file_path)

    def export_elements(self, file_path: str) -> bool:
        """导出元素到 JSON 文件"""
        return self.element_model.export_to_file(file_path)