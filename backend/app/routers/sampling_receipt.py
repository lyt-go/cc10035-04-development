"""取样签收单接口：批量导出工作台下按库区/标签/时段发起质检交付。

路由注册在通用资源路由之前，保证 /api/sampling-receipts 不被 /api/{module} 抢先匹配。
"""
from __future__ import annotations

import io

from fastapi import APIRouter, HTTPException
from fastapi.responses import StreamingResponse

from app.schemas import SamplingCreatePayload, SamplingLineIdsPayload
from app.services.sampling_receipt import sampling_receipt_service

router = APIRouter(prefix="/api/sampling-receipts", tags=["取样签收单"])


@router.get("/options")
def receipt_options():
    """页面初始化：库区与各库区内有效绑定标签。"""
    return sampling_receipt_service.options()


@router.get("")
def list_receipts():
    """历史签收单回查。"""
    return sampling_receipt_service.list_receipts()


@router.post("")
def create_receipt(payload: SamplingCreatePayload):
    """按库区 + 标签 + 时间段创建签收单，服务端审定成员范围。"""
    result = sampling_receipt_service.create_receipt(
        payload.zone,
        payload.labels,
        payload.time_start or "",
        payload.time_end or "",
    )
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@router.get("/{receipt_id}")
def get_receipt(receipt_id: int):
    """单据详情（旧链接刷新入口，返回与实际获准范围一致的最新审定结果）。"""
    receipt = sampling_receipt_service.get_receipt(receipt_id)
    if receipt is None:
        raise HTTPException(status_code=404, detail=f"签收单 {receipt_id} 不存在")
    return {"ok": True, "receipt": receipt}


@router.post("/{receipt_id}/sign")
def sign_receipt(receipt_id: int, payload: SamplingLineIdsPayload):
    """签收所选行；资格变化导致的冲突在服务端审定后逐行落状态。"""
    result = sampling_receipt_service.sign_lines(receipt_id, payload.line_ids)
    if not result["ok"]:
        raise HTTPException(status_code=409, detail=result["message"])
    return result


@router.post("/{receipt_id}/reissue")
def reissue_receipt(receipt_id: int, payload: SamplingLineIdsPayload):
    """对已退出行发起异常补领，重新审定通过后恢复为可领取。"""
    result = sampling_receipt_service.reissue_lines(receipt_id, payload.line_ids)
    if not result["ok"]:
        raise HTTPException(status_code=400, detail=result["message"])
    return result


@router.get("/{receipt_id}/download")
def download_receipt(receipt_id: int):
    """下载 CSV：内容取单据实际获准/签收/退出的行快照，不重新扩大范围。"""
    packaged = sampling_receipt_service.receipt_csv(receipt_id)
    if packaged is None:
        raise HTTPException(status_code=404, detail=f"签收单 {receipt_id} 不存在")
    filename, content = packaged
    output = io.StringIO()
    output.write("﻿")
    output.write(content)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
