"""评分核查工作流路由：复核令的只读证据查看、佐证采用、复核终结与审定回执。

通用资源路由 /api/{module} 仍负责三个新模块的登记与标准动作；本路由只承载
需要角色（评分复核/考核审定/受托人）和跨模块编排的核查操作。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel, Field

from app.schemas import ActionResult
from app.services.appeal_evidence import AppealEvidenceService
from app.services.review_order import REVIEW_ROLES, ReviewOrderService
from app.services.trust_auth import TrustAuthService

router = APIRouter(prefix="/api/review", tags=["评分核查"])


class EvidenceRef(BaseModel):
    evidence_id: int


class TrusteeSubmission(BaseModel):
    归属承运商: str = Field(min_length=1)
    考核周期: str = Field(min_length=1)
    考核指标: str = Field(min_length=1)
    受托人: str = Field(min_length=1)
    凭证摘要: str = Field(min_length=1)
    更正数值: str | None = None
    授权编号: str | None = None


def _result(ok: bool, message: str, entry: dict[str, Any] | None = None) -> ActionResult:
    return ActionResult(ok=ok, message=message, entry=entry)


@router.get("/orders/{order_id}/evidence", response_model=ActionResult)
def readonly_evidence(order_id: int, role: str, trustee: str | None = None) -> ActionResult:
    """评分复核/考核审定按归属只读查看佐证；受托人仅限本归属本人证据。"""
    svc = ReviewOrderService()
    if role not in REVIEW_ROLES and role != "受托人":
        return _result(False, f"角色「{role}」无评分核查权限")
    rows, msg = svc.readonly_evidence(order_id, role, trustee=trustee)
    if rows is None:
        return _result(False, msg)
    return _result(True, f"只读返回佐证{len(rows)}笔", {"evidence": rows, "count": len(rows)})


@router.post("/orders/{order_id}/evidence/adopt", response_model=ActionResult)
def adopt_evidence(order_id: int, payload: EvidenceRef) -> ActionResult:
    """评分复核采用一笔授权有效的待核佐证。"""
    entry, msg = ReviewOrderService().adopt_evidence(order_id, payload.evidence_id)
    return _result(entry is not None, msg, entry)


@router.post("/orders/{order_id}/evidence/release", response_model=ActionResult)
def release_evidence(order_id: int, payload: EvidenceRef) -> ActionResult:
    """复核终结前移出一笔已采用佐证。"""
    entry, msg = ReviewOrderService().release_evidence(order_id, payload.evidence_id)
    return _result(entry is not None, msg, entry)


@router.post("/orders/{order_id}/close-no-evidence", response_model=ActionResult)
def close_without_evidence(order_id: int) -> ActionResult:
    """无补件终结：与重算送审互斥，存在采用佐证时拒绝。"""
    entry, msg = ReviewOrderService().close_without_evidence(order_id)
    return _result(entry is not None, msg, entry)


@router.post("/orders/{order_id}/recalculate", response_model=ActionResult)
def recalculate(order_id: int) -> ActionResult:
    """重算送审：至少一笔授权有效佐证被采用，生成重算得分。"""
    entry, msg = ReviewOrderService().submit_recalculation(order_id)
    return _result(entry is not None, msg, entry)


@router.post("/orders/{order_id}/finalize/maintain", response_model=ActionResult)
def finalize_maintain(order_id: int) -> ActionResult:
    """考核审定维持：给出维持回执并关联佐证（空集合）。"""
    entry, msg = ReviewOrderService().finalize_maintain(order_id)
    return _result(entry is not None, msg, entry)


@router.post("/orders/{order_id}/finalize/recalculate", response_model=ActionResult)
def finalize_recalculate(order_id: int) -> ActionResult:
    """考核审定重算：关联采用佐证、回写新得分并给出重算回执。"""
    entry, msg = ReviewOrderService().finalize_recalculation(order_id)
    return _result(entry is not None, msg, entry)


@router.get("/carriers/{carrier}/eligibility", response_model=ActionResult)
def allocation_eligibility(carrier: str, period: str) -> ActionResult:
    """核对承运商能否据最新审定得分办理下一笔分配（整改资格）。"""
    info = ReviewOrderService().allocation_eligibility(carrier, period)
    return _result(True, info["整改资格"], info)


@router.post("/trustee/evidence", response_model=ActionResult, status_code=201)
def trustee_submit_evidence(payload: TrusteeSubmission) -> ActionResult:
    """受托人提交佐证：强制授权周期+指标+归属校验，授权无效不进入得分。

    授权边界以服务层校验为准：未确认/已撤回/周期或指标不符的提交仍登记留痕，
    但标记为「授权无效」且永不进入得分；查阅其他承运商资料由只读接口另行隔离。
    """
    values = payload.model_dump(by_alias=True, exclude_none=True)
    entry, missing = AppealEvidenceService().create_entry(values)
    if missing:
        return _result(False, f"缺少必填字段：{'、'.join(missing)}")
    if entry is not None and not entry.get("授权有效"):
        return _result(False, "授权无效的佐证已登记留痕但不进入得分", entry)
    return _result(True, "佐证已在授权范围内提交，进入待核查", entry)


@router.get("/trustee/{trustee}/carriers", response_model=ActionResult)
def trustee_visible_carriers(trustee: str) -> ActionResult:
    """受托人可见归属仅限有效授权覆盖的承运商，无法查看其他承运商采购资料。"""
    carriers = TrustAuthService().visible_carriers(trustee)
    return _result(True, f"可见承运商{len(carriers)}家", {"carriers": carriers})
