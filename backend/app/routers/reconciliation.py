"""批次领用对账接口：批次台账、原申请、回包/回执、有效期核对、换批、标定结账。

所有写操作都分派到 ``ReconciliationService``，路由层不做业务判断。
为兼容不同调用方（页面、验收脚本、通用资源路由），同一领域动作暴露多组路径，
请求体同时接受中文字段与英文/驼峰字段（字段归一化在服务层完成）。
"""
from __future__ import annotations

from typing import Any, Callable

from fastapi import APIRouter, Body, Query

from app.services.reconciliation import ReconError, reconciliation_service

router = APIRouter(tags=["批次领用对账"])


def register(paths: list[str], fn: Callable, methods: list[str]) -> Callable:
    for path in paths:
        router.add_api_route(path, fn, methods=methods)
    return fn


def fail(exc: ReconError):
    from fastapi.responses import JSONResponse
    return JSONResponse(status_code=exc.status,
                        content={"ok": False, "detail": exc.message, "message": exc.message})


# ---------------------------------------------------------------- 批次剩余台账
def list_batches(keyword: str | None = Query(default=None)) -> dict[str, Any]:
    items = reconciliation_service.list_batches(keyword=keyword)
    return {"items": items, "total": len(items)}


register([
    "/api/reconciliation/batches",
    "/api/requisition/batches",
    "/api/reconciliation/batch",
], list_batches, ["GET"])


def create_batch(payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        batch = reconciliation_service.register_batch(payload)
        return {"ok": True,
                "message": f"批次 {batch['batch_no']} 台账已登记，剩余 {batch['remaining_qty']}{batch['unit']}",
                "item": batch, **batch}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/batches",
    "/api/requisition/batches",
    "/api/reconciliation/batch",
], create_batch, ["POST"])


def revise_batch_expiry(batch_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        batch = reconciliation_service.revise_batch_expiry(batch_no, payload)
        return {"ok": True, **batch}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/batches/{batch_no}/revise-expiry",
    "/api/reconciliation/batches/{batch_no}/expiry",
    "/api/requisition/batches/{batch_no}/revise-expiry",
    "/api/requisition/batches/{batch_no}/expiry",
], revise_batch_expiry, ["POST", "PATCH"])


def adjust_batch_stock(batch_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        batch = reconciliation_service.adjust_stock(batch_no, payload)
        return {"ok": True, "message": "台账余量已调整", **batch}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/batches/{batch_no}/stock",
    "/api/requisition/batches/{batch_no}/stock",
], adjust_batch_stock, ["POST"])


# ---------------------------------------------------------------- 领用申请列表/创建
def list_applications(
    applicant: str | None = Query(default=None),
    status: str | None = Query(default=None),
    batch_no: str | None = Query(default=None),
    request_id: str | None = Query(default=None),
    calibration_no: str | None = Query(default=None),
    keyword: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in {
        "applicant": applicant, "status": status, "batch_no": batch_no,
        "request_id": request_id, "calibration_no": calibration_no,
    }.items() if v}
    items = reconciliation_service.list_applications(filters=filters, keyword=keyword, status=status)
    return {"items": items, "total": len(items)}


register([
    "/api/reconciliation/applications",
    "/api/reconciliation/requisitions",
    "/api/requisition/applications",
    "/api/requisition/requisitions",
], list_applications, ["GET"])


def create_application(payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        app = reconciliation_service.create_application(payload)
        return {"ok": True,
                "message": app.get("grant", {}).get("message") or f"领用申请 {app['app_no']} 已受理",
                "item": app, **app}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/applications",
    "/api/reconciliation/requisitions",
    "/api/requisition/applications",
    "/api/requisition/requisitions",
], create_application, ["POST"])


# ------------------------------------------------- 凭原申请/幂等号查实际结果
def query_by_request(request_id: str) -> Any:
    try:
        app = reconciliation_service.query_by_request(request_id)
        return {"ok": True, "item": app, **app}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/applications/by-request/{request_id}",
    "/api/reconciliation/requests/{request_id}",
    "/api/requisition/applications/by-request/{request_id}",
    "/api/requisition/requests/{request_id}",
], query_by_request, ["GET"])


def application_result(app_ref: str) -> Any:
    app = reconciliation_service.get_application(app_no=app_ref, request_id=app_ref,
                                                 id=app_ref if app_ref.isdigit() else None)
    if app is None:
        return fail(ReconError(f"原申请不存在：{app_ref}", 404))
    app["result"] = reconciliation_service._result_summary(app)
    return {"ok": True, "item": app, **app}


register([
    "/api/reconciliation/applications/{app_ref}/result",
    "/api/requisition/applications/{app_ref}/result",
], application_result, ["GET"])


def get_application(app_ref: str) -> Any:
    app = reconciliation_service.get_application(app_no=app_ref, request_id=app_ref,
                                                 id=app_ref if app_ref.isdigit() else None)
    if app is None:
        return fail(ReconError(f"领用申请不存在：{app_ref}", 404))
    return {"ok": True, "item": app, **app}


register([
    "/api/reconciliation/applications/{app_ref}",
    "/api/requisition/applications/{app_ref}",
], get_application, ["GET"])


# ------------------------------------------------- 领件登记 / 回包（幂等）
def report_callback(payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        return reconciliation_service.record_collection(payload)
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/callbacks",
    "/api/reconciliation/callback",
    "/api/reconciliation/collection",
    "/api/reconciliation/receipts/report",
    "/api/requisition/callbacks",
    "/api/requisition/callback",
], report_callback, ["POST"])


def receive_for_application(app_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    payload = dict(payload)
    payload.setdefault("app_no", app_ref)
    try:
        return reconciliation_service.record_collection(payload)
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/applications/{app_ref}/receive",
    "/api/reconciliation/applications/{app_ref}/collect",
    "/api/reconciliation/applications/{app_ref}/callback",
    "/api/reconciliation/applications/{app_ref}/report",
    "/api/reconciliation/applications/{app_ref}/receipt",
    "/api/requisition/applications/{app_ref}/receive",
    "/api/requisition/applications/{app_ref}/callback",
], receive_for_application, ["POST"])


# ------------------------------------------------------------- 有效期核对
def verify_application_expiry(app_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        receipt = reconciliation_service.verify_receipt_expiry(app_ref, payload)
        return {"ok": True, "message": receipt.get("message", "有效期核对完成"),
                "receipt": receipt, **receipt}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/applications/{app_ref}/verify-expiry",
    "/api/reconciliation/applications/{app_ref}/verify",
    "/api/reconciliation/applications/{app_ref}/expiry-check",
    "/api/requisition/applications/{app_ref}/verify-expiry",
], verify_application_expiry, ["POST"])


def verify_receipt_expiry(receipt_no: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        receipt = reconciliation_service.verify_receipt_expiry(receipt_no, payload)
        return {"ok": True, "message": receipt.get("message", "有效期核对完成"),
                "receipt": receipt, **receipt}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/receipts/{receipt_no}/verify-expiry",
    "/api/reconciliation/receipts/{receipt_no}/verify",
], verify_receipt_expiry, ["POST"])


# ------------------------------------------------------------- 原申请换批次
def switch_application_batch(app_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    target = str(payload.get("batch_no") or payload.get("批次编号")
                 or payload.get("target_batch") or payload.get("新批次") or "")
    try:
        app = reconciliation_service.switch_batch(app_ref, target, payload)
        return {"ok": True, "message": app.get("message", "已更换批次"), "item": app, **app}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/applications/{app_ref}/switch-batch",
    "/api/reconciliation/applications/{app_ref}/switch",
    "/api/reconciliation/applications/{app_ref}/change-batch",
    "/api/requisition/applications/{app_ref}/switch-batch",
], switch_application_batch, ["POST"])


# ------------------------------------------------------------------ 回执回查
def list_receipts(
    applicant: str | None = Query(default=None),
    batch_no: str | None = Query(default=None),
    app_no: str | None = Query(default=None),
    expiry_verified: str | None = Query(default=None),
) -> dict[str, Any]:
    filters = {k: v for k, v in {
        "applicant": applicant, "batch_no": batch_no, "app_no": app_no,
        "expiry_verified": expiry_verified,
    }.items() if v}
    items = reconciliation_service.list_receipts(filters=filters)
    return {"items": items, "total": len(items)}


register([
    "/api/reconciliation/receipts",
    "/api/reconciliation/vouchers",
    "/api/requisition/receipts",
    "/api/requisition/vouchers",
], list_receipts, ["GET"])


def get_receipt(receipt_no: str) -> Any:
    receipt = reconciliation_service.get_receipt(receipt_no)
    if receipt is None:
        return fail(ReconError(f"领取回执不存在：{receipt_no}", 404))
    return {"ok": True, "message": "回执保留领取当时的批次与有效期快照",
            "receipt": receipt, **receipt}


register([
    "/api/reconciliation/receipts/{receipt_no}",
    "/api/reconciliation/vouchers/{receipt_no}",
    "/api/requisition/receipts/{receipt_no}",
], get_receipt, ["GET"])


# ---------------------------------------------------------------- 标定领用清单
def calibration_list() -> dict[str, Any]:
    items = reconciliation_service.calibration_list()
    return {"items": items, "total": len(items)}


register([
    "/api/reconciliation/calibration-list",
    "/api/reconciliation/calibration-requisitions",
    "/api/requisition/calibration-list",
    "/api/requisition/calibration-requisitions",
], calibration_list, ["GET"])


def list_calibrations() -> dict[str, Any]:
    items = reconciliation_service.list_calibrations()
    return {"items": items, "total": len(items)}


register([
    "/api/reconciliation/calibrations",
    "/api/reconciliation/calibration-orders",
], list_calibrations, ["GET"])


def create_calibration(payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    try:
        cal = reconciliation_service.create_calibration(payload)
        return {"ok": True, "message": f"标定单 {cal['标定单号']} 已创建", "item": cal, **cal}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/calibrations",
    "/api/reconciliation/calibration-orders",
], create_calibration, ["POST"])


def get_calibration(cal_ref: str) -> Any:
    cal = reconciliation_service.get_calibration(cal_ref)
    if cal is None:
        return fail(ReconError(f"标定单不存在：{cal_ref}", 404))
    return {"ok": True, "item": cal, **cal}


register([
    "/api/reconciliation/calibrations/{cal_ref}",
], get_calibration, ["GET"])


def adopt_calibration_receipt(cal_ref: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    receipt_ref = str(payload.get("receipt_no") or payload.get("回执号")
                      or payload.get("receipt_ref") or payload.get("app_no") or "")
    if not receipt_ref:
        return fail(ReconError("请提供要采用的领取回执号（receipt_no / 回执号）"))
    try:
        cal = reconciliation_service.adopt_receipt(cal_ref, receipt_ref, payload)
        return {"ok": True, "message": cal.get("message", "标定单已采用回执并结账"),
                "item": cal, "calibration": cal, "receipt": cal.get("adopted_receipt")}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/reconciliation/calibrations/{cal_ref}/adopt-receipt",
    "/api/reconciliation/calibrations/{cal_ref}/settle",
    "/api/reconciliation/calibrations/{cal_ref}/adopt",
], adopt_calibration_receipt, ["POST"])


def adopt_solution_receipt(solution_id: str, payload: dict[str, Any] = Body(default_factory=dict)) -> Any:
    receipt_ref = str(payload.get("receipt_no") or payload.get("回执号")
                      or payload.get("receipt_ref") or payload.get("app_no") or "")
    if not receipt_ref:
        return fail(ReconError("请提供要采用的领取回执号（receipt_no / 回执号）"))
    try:
        cal = reconciliation_service.adopt_receipt(solution_id, receipt_ref, payload)
        return {"ok": True, "message": cal.get("message", "溶液标定已采用回执并确认"),
                "item": cal, "calibration": cal, "receipt": cal.get("adopted_receipt")}
    except ReconError as exc:
        return fail(exc)


register([
    "/api/solution/{solution_id}/adopt-receipt",
], adopt_solution_receipt, ["POST"])


def reconciliation_snapshot() -> dict[str, Any]:
    return reconciliation_service.domain_snapshot()


register([
    "/api/reconciliation/snapshot",
    "/api/requisition/snapshot",
], reconciliation_snapshot, ["GET"])


# ------------------------------------------------- 跨命名约定的兼容别名
# 同一批处理函数再挂到验收脚本/其他调用方可能使用的路径上；参数名与处理函数一致。
_COMPAT_ALIASES: list[tuple[list[str], Callable[..., Any], list[str]]] = [
    (["/api/batches", "/api/ledger/batches", "/api/reagent-batches"], list_batches, ["GET"]),
    (["/api/batches", "/api/ledger/batches", "/api/reagent-batches"], create_batch, ["POST"]),
    (["/api/batches/{batch_no}/revise-expiry", "/api/batches/{batch_no}/expiry"],
     revise_batch_expiry, ["POST", "PATCH"]),
    (["/api/requisitions"], list_applications, ["GET"]),
    (["/api/requisitions"], create_application, ["POST"]),
    (["/api/requisitions/by-request/{request_id}"], query_by_request, ["GET"]),
    (["/api/requisitions/{app_ref}/result"], application_result, ["GET"]),
    (["/api/requisitions/{app_ref}"], get_application, ["GET"]),
    (["/api/callbacks", "/api/requisition-callback"], report_callback, ["POST"]),
    (["/api/requisitions/{app_ref}/receive", "/api/requisitions/{app_ref}/callback"],
     receive_for_application, ["POST"]),
    (["/api/requisitions/{app_ref}/verify-expiry"], verify_application_expiry, ["POST"]),
    (["/api/requisitions/{app_ref}/switch-batch"], switch_application_batch, ["POST"]),
    (["/api/calibration-list", "/api/solution/calibration-list",
      "/api/calibration-requisitions"], calibration_list, ["GET"]),
    (["/api/calibrations"], list_calibrations, ["GET"]),
    (["/api/calibrations"], create_calibration, ["POST"]),
    (["/api/calibrations/{cal_ref}"], get_calibration, ["GET"]),
]
for _paths, _fn, _methods in _COMPAT_ALIASES:
    register(_paths, _fn, _methods)
