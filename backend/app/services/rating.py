"""运力评分领域服务：综合准时率、完好率、服务评价计算承运商得分，被匹配和考核模块调用。"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class RatingService(BaseModuleService):
    MODULE = "rating"
    ENTITY = "评分记录"
    OPERATION_TERM = "更新评分"
    ACTION_HOLD = None
    LIST_FIELDS = ["承运商", "准时率", "完好率", "服务评分", "登记编号", "负责人", "生效版本", "备注说明"]
    REQUIRED_FIELDS = ["承运商", "准时率", "完好率"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"更新评分": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        for field in ["准时率", "完好率"]:
            try:
                val = float(values.get(field, 0))
                if val < 0 or val > 100:
                    return f"{field}必须在0-100之间"
            except (ValueError, TypeError):
                return f"{field}必须为有效数字"
        return None

    def get_composite_score(self, carrier_name: str) -> float:
        """综合评分 = 准时率×0.35 + 完好率×0.35 + 服务评分×0.30。"""
        rows = store.rows(self.MODULE)
        for row in rows:
            if row.get("承运商") == carrier_name:
                timely = self._safe_float(row.get("准时率", 80))
                intact = self._safe_float(row.get("完好率", 90))
                service = self._safe_float(row.get("服务评分", 75))
                return round(timely * 0.35 + intact * 0.35 + service * 0.30, 1)
        return 80.0

    def composite_with_overrides(
        self, carrier_name: str, overrides: dict[str, float]
    ) -> float:
        """按复核采用的更正指标覆盖准时率/完好率后重算综合分。

        受理范围类佐证不直接改分数，仅在 overrides 不含数值时自然忽略。
        未提供更正的指标沿用当前评分记录，保证重算口径与原评分一致。
        """
        timely = intact = service = None
        for row in store.rows(self.MODULE):
            if row.get("承运商") == carrier_name:
                timely = self._safe_float(row.get("准时率", 80))
                intact = self._safe_float(row.get("完好率", 90))
                service = self._safe_float(row.get("服务评分", 75))
                break
        if timely is None:
            timely, intact, service = 80.0, 90.0, 75.0
        if "准时率" in overrides:
            timely = float(overrides["准时率"])
        if "完好率" in overrides:
            intact = float(overrides["完好率"])
        return round(timely * 0.35 + intact * 0.35 + service * 0.30, 1)

    def apply_corrections(self, carrier_name: str, overrides: dict[str, float]) -> dict[str, Any] | None:
        """审定重算后把更正指标正式写入评分记录（新版本，保留历史）。"""
        for row in store.rows(self.MODULE):
            if row.get("承运商") == carrier_name:
                row.setdefault("历史版本", []).append(
                    {"生效版本": row.get("生效版本"),
                     "准时率": row.get("准时率"), "完好率": row.get("完好率")}
                )
                if "准时率" in overrides:
                    row["准时率"] = str(float(overrides["准时率"]))
                if "完好率" in overrides:
                    row["完好率"] = str(float(overrides["完好率"]))
                row["生效版本"] = self._bump(row.get("生效版本", "v1"))
                row["status"] = "已确认"
                row["pending"] = False
                return row
        return None

    @staticmethod
    def _bump(version: Any) -> str:
        try:
            return f"v{int(str(version).lstrip('v')) + 1}"
        except ValueError:
            return "v2"

    def _safe_float(self, value: Any) -> float:
        try:
            return float(value)
        except (ValueError, TypeError):
            return 80.0