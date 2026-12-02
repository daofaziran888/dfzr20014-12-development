"""考核复核令领域服务：评分核查权限的载体，串联授权、佐证与履约审定。

复核令按「考核周期 + 归属承运商」界定只读核查范围，把准时率、完好率、受理
范围三项指标交给「评分复核」与「考核审定」两个角色。核心不变量：

1. 复核员/审定员只能按归属只读查看本周期本承运商的佐证，受托人无权跨归属；
2. 一次复核只能有一个终态：要么「无补件终结」（不存在任何采用佐证），
   要么「重算送审」（至少一笔授权有效的佐证被采用并计入新分数），二者互斥；
3. 授权无效的佐证不进入得分，也不能被采用；
4. 正式采用的佐证在审定时刻做快照关联，随后撤权不改写历史审定得分；
5. 审定后给出「重算」或「维持」回执，下一次分配按新审定结果办理整改资格。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.appeal_evidence import AppealEvidenceService
from app.services.performance import PerformanceService
from app.services.rating import RatingService
from app.store import store

# 评分复核 / 考核审定两类角色持有的评分核查权限。
REVIEW_ROLES = {"评分复核", "考核审定"}
READONLY_METRICS = ("准时率", "完好率", "受理范围")
TERMINAL_STATUSES = ("无补件终结", "已重算送审", "已审定维持", "已审定重算")


class ReviewOrderService(BaseModuleService):
    MODULE = "review_order"
    ENTITY = "考核复核令"
    OPERATION_TERM = "考核审定"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "考核周期", "归属承运商", "考核指标", "复核员", "审定员",
        "原报告编号", "原版得分", "复核结论", "审定结果", "重算得分",
        "回执类型", "登记编号", "负责人", "生效版本", "备注说明",
    ]
    REQUIRED_FIELDS = ["考核周期", "归属承运商", "复核员", "审定员"]
    STATUS_ORDER = [
        "草稿", "待复核", "无补件终结", "已重算送审", "已审定维持", "已审定重算",
    ]
    ACTION_RULES = {
        "提交复核": "待复核",
        "无补件终结": "无补件终结",
        "重算送审": "已重算送审",
        "考核审定": "已审定重算",
        "审定维持": "已审定维持",
    }
    NEGATIVE_ACTIONS: list[str] = []

    # ── 创建与权限 ───────────────────────────────────────────────

    def run_action(self, entry_id: int, action: str):
        """通用动作入口同样走受控工作流，避免绕过终态互斥与佐证关联。"""
        if action == "无补件终结":
            return self.close_without_evidence(entry_id)
        if action == "重算送审":
            return self.submit_recalculation(entry_id)
        if action == "审定维持":
            return self.finalize_maintain(entry_id)
        if action == "考核审定":
            return self.finalize_recalculation(entry_id)
        return super().run_action(entry_id, action)

    def _validate_business(self, values: dict[str, Any]) -> str | None:
        carrier = str(values.get("归属承运商", "")).strip()
        if carrier and not any(r.get("公司名称") == carrier for r in store.rows("carrier")):
            return f"归属承运商「{carrier}」不存在"
        return None

    def _on_created(self, entry: dict[str, Any], values: dict[str, Any]) -> None:
        entry["登记编号"] = f"REVW-{entry['id']:04d}"
        entry["考核指标"] = values.get("考核指标", "、".join(READONLY_METRICS))
        # 快照原报告与原版得分：已正式采用的证据始终可从报告原版复查。
        origin = self._find_origin_report(values["归属承运商"], values["考核周期"])
        entry["原报告编号"] = origin.get("登记编号", "") if origin else ""
        entry["原版得分"] = origin.get("综合得分") if origin else None
        entry["复核结论"] = ""
        entry["审定结果"] = ""
        entry["重算得分"] = None
        entry["采用佐证"] = []
        entry["采用佐证快照"] = []
        entry["回执类型"] = ""

    @staticmethod
    def _find_origin_report(carrier: str, period: str) -> dict[str, Any] | None:
        for row in store.rows("performance"):
            if row.get("承运商") == carrier and str(row.get("考核周期")) == str(period):
                return row
        return None

    def require_review_role(self, role: str) -> str | None:
        """评分核查权限：仅评分复核与考核审定可操作复核令。"""
        if role not in REVIEW_ROLES:
            return f"角色「{role}」不具备评分核查权限，仅评分复核/考核审定可执行"
        return None

    def readonly_evidence(
        self, order_id: int, role: str, *, trustee: str | None = None
    ) -> tuple[list[dict[str, Any]] | None, str]:
        """按归属只读查看复核令范围内的上诉证据。

        - 评分复核/考核审定：可看本复核令归属承运商、本周期的全部佐证；
        - 受托人：只能看本人在有效授权归属下的佐证，且不得跨承运商查阅。
        """
        order = store.find(self.MODULE, order_id)
        if order is None:
            return None, f"考核复核令 {order_id} 不存在或已归档"
        carrier = order["归属承运商"]
        period = order["考核周期"]
        evidence_svc = AppealEvidenceService()

        if role in REVIEW_ROLES:
            return evidence_svc.list_for_carrier_period(carrier, period), ""
        if role == "受托人":
            if not trustee or not evidence_svc.can_view_carrier_material(trustee, carrier):
                return None, "受托人无权查看该归属承运商的资料"
            return [
                r for r in evidence_svc.list_for_carrier_period(carrier, period)
                if r.get("受托人") == trustee
            ], ""
        return None, f"角色「{role}」无权查看评分上诉证据"

    # ── 佐证采用（评分复核） ─────────────────────────────────────

    def adopt_evidence(self, order_id: int, evidence_id: int) -> tuple[dict[str, Any] | None, str]:
        """评分复核把一笔授权有效的待核佐证采用到复核令。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            if order["status"] in TERMINAL_STATUSES:
                return None, "复核令已终结，不得再采用佐证"
            evidence = store.find("appeal_evidence", evidence_id)
            if evidence is None:
                return None, f"上诉佐证 {evidence_id} 不存在"
            if evidence.get("归属承运商") != order["归属承运商"]:
                return None, "佐证归属与复核令不一致，禁止跨归属采用"
            if str(evidence.get("考核周期")) != str(order["考核周期"]):
                return None, "佐证考核周期与复核令不一致"
            if not evidence.get("授权有效") or evidence.get("status") == "授权无效":
                return None, "授权无效的佐证不进入得分，不得采用"
            if evidence.get("status") != "待核查":
                return None, f"佐证当前状态为「{evidence.get('status')}」，不可重复采用"

            evidence["status"] = "已采用"
            evidence["pending"] = False
            adopted = order.setdefault("采用佐证", [])
            if evidence_id not in adopted:
                adopted.append(evidence_id)
        return order, f"佐证 {evidence_id} 已采用到复核令 {order_id}"

    def release_evidence(self, order_id: int, evidence_id: int) -> tuple[dict[str, Any] | None, str]:
        """复核终结前移除一笔已采用佐证（退回待核查），保证终态与采用集合一致。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            if order["status"] in TERMINAL_STATUSES:
                return None, "复核令已终结，采用关系已固化，不得变更"
            evidence = store.find("appeal_evidence", evidence_id)
            adopted = order.setdefault("采用佐证", [])
            if evidence_id not in adopted:
                return None, "该佐证未被本复核令采用"
            adopted.remove(evidence_id)
            if evidence is not None and evidence.get("status") == "已采用":
                evidence["status"] = "待核查"
                evidence["pending"] = True
        return order, f"佐证 {evidence_id} 已移出复核令 {order_id}"

    # ── 复核终结：无补件 vs 重算，互斥 ──────────────────────────

    def _guard_not_terminal(self, order: dict[str, Any]) -> str | None:
        if order["status"] in TERMINAL_STATUSES:
            return f"复核令已处于终态「{order['status']}」，不能重复终结"
        return None

    def close_without_evidence(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        """无补件终结：要求不存在任何采用佐证，也不得遗留待核凭证被计入。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            err = self._guard_not_terminal(order)
            if err:
                return None, err
            if order.get("采用佐证"):
                return None, "已存在采用佐证，不能终结为无补件；请改为重算送审或先移出佐证"
            # 同一笔待核凭证不得在无补件终结后又计入新分数：终结即固化空采用集合。
            pending = AppealEvidenceService().list_for_carrier_period(
                order["归属承运商"], order["考核周期"], only_adoptable=True
            )
            order["status"] = "无补件终结"
            order["pending"] = False
            order["abnormal"] = False
            order["复核结论"] = f"无补件终结，待核佐证{len(pending)}笔均不计分"
            order["采用佐证快照"] = []
            order["回执类型"] = ""
        return order, "复核令已无补件终结，维持原得分"

    def submit_recalculation(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        """重算送审：必须至少采用一笔授权有效佐证，按更正指标重算分数。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            err = self._guard_not_terminal(order)
            if err:
                return None, err
            adopted_ids = order.get("采用佐证", [])
            if not adopted_ids:
                return None, "没有任何采用佐证，不能重算送审；请先采用佐证或无补件终结"
            adopted_rows = [
                store.find("appeal_evidence", eid)
                for eid in adopted_ids
            ]
            adopted_rows = [r for r in adopted_rows if r is not None and r.get("授权有效")]
            if not adopted_rows:
                return None, "采用佐证均已授权失效，不能计入新分数"

            new_score = self._recalculate(order, adopted_rows)
            order["重算得分"] = new_score
            order["status"] = "已重算送审"
            order["pending"] = True
            order["复核结论"] = (
                f"采用佐证{len(adopted_rows)}笔，重算综合得分{new_score}，提请考核审定"
            )
            # 固化采用快照：之后撤权不改写历史审定得分。
            order["采用佐证快照"] = [
                {
                    "佐证编号": r.get("登记编号"),
                    "考核指标": r.get("考核指标"),
                    "更正数值": r.get("更正数值"),
                    "授权编号": r.get("授权编号"),
                    "授权有效": r.get("授权有效"),
                }
                for r in adopted_rows
            ]
        return order, f"复核令已重算送审，新得分 {order['重算得分']}"

    def _recalculate(self, order: dict[str, Any], adopted_rows: list[dict[str, Any]]) -> float:
        """按采用佐证的更正指标覆盖评分，再用运力评分口径重算综合分。"""
        rating_svc = RatingService()
        overrides: dict[str, float] = {}
        for row in adopted_rows:
            metric = row.get("考核指标")
            try:
                overrides[metric] = float(row.get("更正数值"))
            except (ValueError, TypeError):
                continue
        return rating_svc.composite_with_overrides(order["归属承运商"], overrides)

    # ── 考核审定：关联佐证 + 重算/维持回执 ───────────────────────

    def finalize_maintain(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        """审定维持：无补件终结的复核令经审定后维持原版得分。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            if order["status"] != "无补件终结":
                return None, "仅「无补件终结」的复核令可审定维持"
            order["status"] = "已审定维持"
            order["pending"] = False
            order["审定结果"] = f"维持原版得分 {order.get('原版得分')}"
            order["回执类型"] = "维持"
            self._attach_evidence_to_report(order)
        receipt = self._build_receipt(order, changed=False)
        return order, f"审定完成：{receipt['回执类型']}回执，得分 {receipt['审定得分']}"

    def finalize_recalculation(self, order_id: int) -> tuple[dict[str, Any] | None, str]:
        """审定重算：把采用佐证正式关联到复核令与考核报告，落地新得分。"""
        with store.edit(self.MODULE):
            order = store.find(self.MODULE, order_id)
            if order is None:
                return None, f"考核复核令 {order_id} 不存在或已归档"
            if order["status"] != "已重算送审":
                return None, "仅「已重算送审」的复核令可审定重算"
            new_score = order.get("重算得分")
            if new_score is None:
                return None, "缺少重算得分，无法审定"

            # 把更正指标正式写入运力评分，供下一次匹配/分配与考核使用。
            overrides: dict[str, float] = {}
            for snap in order.get("采用佐证快照", []):
                try:
                    overrides[snap["考核指标"]] = float(snap["更正数值"])
                except (ValueError, TypeError, KeyError):
                    continue
            RatingService().apply_corrections(order["归属承运商"], overrides)

            order["status"] = "已审定重算"
            order["pending"] = False
            order["审定结果"] = f"采用佐证重算，审定得分 {new_score}"
            order["回执类型"] = "重算"
            self._attach_evidence_to_report(order)
            self._write_back_report(order, new_score)
        receipt = self._build_receipt(order, changed=True)
        return order, f"审定完成：{receipt['回执类型']}回执，新得分 {receipt['审定得分']}"

    def _attach_evidence_to_report(self, order: dict[str, Any]) -> None:
        """履约考核提交审定后，把该次采用的佐证关联到考核复核令与原报告。"""
        report = self._find_origin_report(order["归属承运商"], order["考核周期"])
        linkage = {
            "复核令": order["登记编号"],
            "采用佐证": list(order.get("采用佐证", [])),
            "佐证快照": order.get("采用佐证快照", []),
        }
        order["佐证关联"] = linkage
        if report is not None:
            report.setdefault("复核关联", []).append(linkage)

    def _write_back_report(self, order: dict[str, Any], new_score: float) -> None:
        """新审定结果回写考核报告（新版本），原版得分保留可复查。"""
        report = self._find_origin_report(order["归属承运商"], order["考核周期"])
        if report is None:
            return
        report.setdefault("历史版本", []).append(
            {"生效版本": report.get("生效版本"), "综合得分": report.get("综合得分")}
        )
        report["综合得分"] = new_score
        report["生效版本"] = self._bump_version(report.get("生效版本", "v1"))
        report["奖惩建议"] = PerformanceService().reward_for_score(new_score)
        report["status"] = "已确认"
        report["pending"] = False

    @staticmethod
    def _bump_version(version: Any) -> str:
        try:
            n = int(str(version).lstrip("v"))
            return f"v{n + 1}"
        except ValueError:
            return "v2"

    def _build_receipt(self, order: dict[str, Any], *, changed: bool) -> dict[str, Any]:
        return {
            "复核令": order["登记编号"],
            "归属承运商": order["归属承运商"],
            "考核周期": order["考核周期"],
            "回执类型": "重算" if changed else "维持",
            "原版得分": order.get("原版得分"),
            "审定得分": order.get("重算得分") if changed else order.get("原版得分"),
            "采用佐证": list(order.get("采用佐证", [])),
        }

    # ── 下一次分配的整改资格 ─────────────────────────────────────

    def allocation_eligibility(self, carrier: str, period: str) -> dict[str, Any]:
        """下一笔分配按最新审定结果办理整改资格。

        得分 >= 60 具备分配资格；< 60 进入约谈整改/终止，暂缓新单分配。
        """
        latest = self._latest_finalized(carrier, period)
        score = None
        if latest is not None:
            score = latest.get("重算得分") if latest.get("回执类型") == "重算" else latest.get("原版得分")
        if score is None:
            # 回退到考核报告当前生效得分。
            report = self._find_origin_report(carrier, period)
            score = report.get("综合得分") if report else None
        eligible = score is not None and float(score) >= 60
        return {
            "归属承运商": carrier,
            "考核周期": period,
            "依据复核令": latest.get("登记编号") if latest else None,
            "审定得分": score,
            "可办理下一笔分配": eligible,
            "整改资格": "具备分配资格" if eligible else "暂缓新单分配，进入整改",
        }

    def _latest_finalized(self, carrier: str, period: str) -> dict[str, Any] | None:
        rows = [
            r for r in store.rows(self.MODULE)
            if r.get("归属承运商") == carrier
            and str(r.get("考核周期")) == str(period)
            and r.get("status") in ("已审定维持", "已审定重算")
        ]
        return rows[-1] if rows else None
