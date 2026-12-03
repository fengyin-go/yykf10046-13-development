"""补跑结果联专用路由。

在通用资源路由之前注册，避免被 /api/{module} 动态路径抢先匹配。
路径全部挂在 /api/rerun 下，状态流转仍只发生在 RerunService 内。
"""
from __future__ import annotations

from fastapi import APIRouter, HTTPException

from app.schemas import ActionResult, RerunClaimPayload, RerunSubmitPayload
from app.services import service_for
from app.services.rerun import RerunService

router = APIRouter(prefix="/api/rerun", tags=["补跑结果联"])


def rerun_service() -> RerunService:
    service = service_for("rerun")
    if service is None or not isinstance(service, RerunService):
        raise HTTPException(status_code=404, detail="补跑结果联模块未启用")
    return service


@router.get("/batches/{batch_id}")
def batch_detail(batch_id: int) -> dict:
    """打开已开始任务：逐案核对模型结果、补跑轨迹与整组完结汇总。"""
    detail = rerun_service().batch_detail(batch_id)
    if detail is None:
        raise HTTPException(status_code=404, detail=f"批次 {batch_id} 不存在或已归档")
    return detail


@router.get("/batches/{batch_id}/cases/{case_code}")
def case_detail(batch_id: int, case_code: str) -> dict:
    """单案例补跑详情：受理记录、送达结果与关联预测、复核待办。"""
    detail = rerun_service().case_detail(batch_id, case_code)
    if detail is None:
        raise HTTPException(
            status_code=404, detail=f"批次 {batch_id} 中没有案例 {case_code}"
        )
    return detail


@router.get("/predictions/{case_code}/trace")
def prediction_trace(case_code: str) -> dict:
    """预测详情页按补跑结果联登记恢复后的结果。"""
    detail = rerun_service().prediction_trace(case_code)
    if detail is None:
        raise HTTPException(
            status_code=404, detail=f"补跑结果联中没有案例 {case_code} 的登记"
        )
    return detail


@router.post("/batches/{batch_id}/submit", response_model=ActionResult)
def submit_rerun(batch_id: int, payload: RerunSubmitPayload) -> ActionResult:
    """多选失败案例一次提交补跑；已交付案例拒绝重复计算。"""
    service = rerun_service()
    data, message = service.submit_rerun(
        batch_id,
        payload.case_codes,
        simulate=payload.simulate,
        model_version=payload.model_version,
        request_id=payload.request_id,
    )
    if data is None:
        return ActionResult(ok=False, message=message)
    return ActionResult(ok=True, message=message, entry=data)


@router.post("/batches/{batch_id}/cases/{case_code}/claim", response_model=ActionResult)
def claim_result(
    batch_id: int, case_code: str, payload: RerunClaimPayload
) -> ActionResult:
    """补领异常退出前模型已受理但没送达的类别结果。"""
    service = rerun_service()
    data, message = service.claim_result(
        batch_id, case_code, request_id=payload.request_id
    )
    if data is None:
        return ActionResult(ok=False, message=message)
    return ActionResult(ok=True, message=message, entry=data)


@router.post("/batches/{batch_id}/close", response_model=ActionResult)
def close_batch(batch_id: int) -> ActionResult:
    """服务端汇总整组完结状态，低分结果一次性写入人工复核待办。"""
    service = rerun_service()
    data, message = service.close_batch(batch_id)
    if data is None:
        return ActionResult(ok=False, message=message)
    return ActionResult(ok=True, message=message, entry=data)
