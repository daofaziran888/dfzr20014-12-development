"""受托授权领域服务：管理外部受托人的授权周期、指标与归属。

授权按「归属承运商 + 考核周期 + 考核指标」三维界定边界。受托人只能在
授权有效期内、针对授权归属承运商的授权指标提交佐证；撤权只影响后续提交，
不撤销撤权前已被正式采用的历史证据，也不改写历史审定得分。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.store import store


class TrustAuthService(BaseModuleService):
    MODULE = "trust_auth"
    ENTITY = "受托授权"
    OPERATION_TERM = "确认授权"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "归属承运商", "受托人", "授权周期", "授权指标",
        "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["归属承运商", "受托人", "授权周期", "授权指标"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"确认授权": "已确认", "提交确认": "待确认", "撤回代理": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回代理"]

    VALID_METRICS = {"准时率", "完好率", "受理范围"}

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        metric = str(values.get("授权指标", "")).strip()
        if metric and metric not in self.VALID_METRICS:
            valid_str = "、".join(sorted(self.VALID_METRICS))
            return f"授权指标必须为{valid_str}之一"
        carrier_name = str(values.get("归属承运商", "")).strip()
        if carrier_name:
            if not any(r.get("公司名称") == carrier_name for r in store.rows("carrier")):
                return f"归属承运商「{carrier_name}」不存在"
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        entry["授权编号"] = f"AUTH-{entry['id']:04d}"

    def find_active_authorization(
        self, carrier: str, trustee: str, period: str, metric: str
    ) -> dict[str, Any] | None:
        """返回在授权周期内覆盖指定归属、指标且当前有效的授权。

        撤权后该授权状态变为「已撤回」，不再命中；但撤权前已采用的佐证
        自身保留「授权有效」痕迹，不依赖本方法回溯。
        """
        for row in store.rows(self.MODULE):
            if (
                row.get("归属承运商") == carrier
                and row.get("受托人") == trustee
                and str(row.get("授权周期")) == str(period)
                and row.get("授权指标") == metric
                and row.get("status") == "已确认"
            ):
                return row
        return None

    def is_authorized(
        self, carrier: str, trustee: str, period: str, metric: str
    ) -> bool:
        """受托人是否可就该承运商、周期、指标提交证据。"""
        return self.find_active_authorization(carrier, trustee, period, metric) is not None

    def visible_carriers(self, trustee: str) -> list[str]:
        """受托人可见的归属承运商仅限其有效授权覆盖的承运商。

        用于隔离：受托人不能据此查看其他承运商的采购资料。
        """
        carriers = {
            row.get("归属承运商")
            for row in store.rows(self.MODULE)
            if row.get("受托人") == trustee and row.get("status") == "已确认"
        }
        return sorted(c for c in carriers if c)
