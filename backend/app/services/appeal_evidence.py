"""评分上诉佐证领域服务：外部受托人在授权范围内提交更正凭证。

边界规则：
- 受托人只能就「授权周期 + 授权指标 + 归属承运商」三维同时命中的有效授权提交；
- 授权无效（未确认、已撤回、周期或指标不符）的佐证标记为「授权无效」，不进入得分；
- 佐证归属隔离，受托人只能看到本归属的证据，不能查看其他承运商的采购资料；
- 撤权不改写历史：已被复核令正式采用的佐证保留原采用痕迹与授权有效快照。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.trust_auth import TrustAuthService
from app.store import store


class AppealEvidenceService(BaseModuleService):
    MODULE = "appeal_evidence"
    ENTITY = "上诉佐证"
    OPERATION_TERM = "提交佐证"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "归属承运商", "考核周期", "考核指标", "受托人", "授权编号",
        "更正数值", "凭证摘要", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["归属承运商", "考核周期", "考核指标", "受托人", "凭证摘要"]
    # 待核查 → 已采用 / 授权无效；已采用的佐证可随复核被「排除采用」但保留留痕。
    STATUS_ORDER = ["待核查", "已采用", "授权无效", "已排除"]
    ACTION_RULES = {
        "提交佐证": "待核查",
        "采用佐证": "已采用",
        "标记授权无效": "授权无效",
        "排除采用": "已排除",
    }
    NEGATIVE_ACTIONS = ["标记授权无效", "排除采用"]

    VALID_METRICS = {"准时率", "完好率", "受理范围"}

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        metric = str(values.get("考核指标", "")).strip()
        if metric and metric not in self.VALID_METRICS:
            valid_str = "、".join(sorted(self.VALID_METRICS))
            return f"考核指标必须为{valid_str}之一"
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        entry["登记编号"] = f"EVID-{entry['id']:04d}"
        entry["授权编号"] = values.get("授权编号", "")
        entry["更正数值"] = values.get("更正数值", "")

    def _create_entry(self, values: dict[str, Any]):
        """提交时强制做授权校验：授权无效的佐证单独入册但不进入得分。"""
        rows = store.rows(self.MODULE)
        eid = max((int(r.get("id", 0)) for r in rows), default=0) + 1
        entry: dict[str, Any] = {"id": eid}
        for f in self.LIST_FIELDS:
            entry[f] = values.get(f)
        self._on_created(entry, values)

        carrier = str(values.get("归属承运商", "")).strip()
        trustee = str(values.get("受托人", "")).strip()
        period = str(values.get("考核周期", "")).strip()
        metric = str(values.get("考核指标", "")).strip()

        auth_svc = TrustAuthService()
        auth = auth_svc.find_active_authorization(carrier, trustee, period, metric)
        entry["授权有效"] = auth is not None
        if auth is not None:
            # 记录提交时刻的授权快照，撤权后历史痕迹仍可复查。
            entry["授权编号"] = auth.get("授权编号", entry.get("授权编号", ""))
            entry["status"] = "待核查"
            entry["pending"] = True
            entry["abnormal"] = False
        else:
            entry["status"] = "授权无效"
            entry["pending"] = False
            entry["abnormal"] = True
        rows.append(entry)
        return entry, []

    def _pre_action_check(self, entry: dict[str, Any], action: str) -> str | None:
        # 采用/排除必须挂在具体考核复核令下完成，禁止脱离复核令直接改状态。
        if action in ("采用佐证", "排除采用"):
            return f"「{action}」须通过考核复核令的采用/移出流程执行"
        # 已采用佐证与复核令绑定，只能经复核令移出，避免绕过终态互斥。
        if entry.get("status") == "已采用":
            return "已采用佐证由考核复核令管理，请通过复核令移出流程变更"
        # 授权无效是终态留痕：不得借通用动作翻回待核查而混入得分。
        if entry.get("status") == "授权无效" and action != "标记授权无效":
            return "授权无效的佐证不得变更状态，且不进入得分"
        return None

    def list_for_trustee(self, trustee: str) -> list[dict[str, Any]]:
        """受托人视角：仅返回其本人提交的佐证，归属隔离。"""
        return [r for r in store.rows(self.MODULE) if r.get("受托人") == trustee]

    def list_for_carrier_period(
        self, carrier: str, period: str, *, only_adoptable: bool = False
    ) -> list[dict[str, Any]]:
        """复核视角：按归属承运商与考核周期只读列示证据。

        only_adoptable=True 时仅返回授权有效且尚待核查的佐证；授权无效的
        佐证永远不会进入可采用集合，因此不进入得分。
        """
        rows = [
            r for r in store.rows(self.MODULE)
            if r.get("归属承运商") == carrier
            and str(r.get("考核周期")) == str(period)
        ]
        if only_adoptable:
            rows = [r for r in rows if r.get("授权有效") and r.get("status") == "待核查"]
        return rows

    def can_view_carrier_material(self, trustee: str, carrier: str) -> bool:
        """受托人无权查看非授权归属承运商的采购资料。"""
        return carrier in TrustAuthService().visible_carriers(trustee)

    def mark_invalid(self, entry_id: int) -> tuple[dict[str, Any] | None, str]:
        """将授权失效后仍待核查的佐证标记为授权无效（不进入得分）。"""
        return self.run_action(entry_id, "标记授权无效")
