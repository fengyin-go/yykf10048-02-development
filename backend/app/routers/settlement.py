"""配额周期结算接口：按周期读取结算视图，并逐笔办理占用、启动答复、
迟到回执补送、核销与归还；周期结束后视图返回冻结的原计算结果。

除 REST 化的周期/占用路径外，还提供一个按中文动作名分派的
``POST /api/quota/settlement/action`` 入口，便于按结算单逐笔办理。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, HTTPException, Query, Request

from app.services.settlement import settlement

router = APIRouter(prefix="/api", tags=["配额结算"])


def pick(body: dict[str, Any], *keys: str, default: Any = None) -> Any:
    """从请求体（或 EntryPayload 风格的 values 嵌套）里按多个别名取字段。"""
    for key in keys:
        if key in body and body[key] not in (None, ""):
            return body[key]
    values = body.get("values")
    if isinstance(values, dict):
        for key in keys:
            if key in values and values[key] not in (None, ""):
                return values[key]
    return default


def view_or_404(period: str) -> dict[str, Any]:
    view = settlement.settlement_view(period)
    if not view:
        raise HTTPException(status_code=404, detail=f"配额周期 {period} 的额度结算单不存在")
    return view


def action_response(message: str, *, occupation: dict[str, Any] | None = None,
                    period: str | None = None, extra: dict[str, Any] | None = None,
                    ok: bool = True) -> dict[str, Any]:
    payload: dict[str, Any] = {"ok": ok, "message": message}
    if occupation is not None:
        payload["occupation"] = occupation
    if period:
        payload["view"] = settlement.settlement_view(period)
    if extra:
        payload.update(extra)
    return payload


# ---------------------------------------------------------------- 结算视图

@router.get("/quota/settlement")
@router.get("/quota/settlements")
def quota_settlement_index(request: Request, period: str | None = Query(default=None)) -> dict[str, Any]:
    code = period or request.query_params.get("周期") or request.query_params.get("q")
    if not code:
        return {"ok": True, "periods": settlement.list_periods()}
    return view_or_404(code)


@router.get("/quota/settlement/{period}")
@router.get("/quota/settlements/{period}")
def quota_settlement_view(period: str) -> dict[str, Any]:
    return view_or_404(period)


@router.get("/quota/periods")
def quota_periods() -> dict[str, Any]:
    items = settlement.list_periods()
    return {"ok": True, "items": items, "total": len(items)}


@router.get("/quota/periods/{period}")
def quota_period_view(period: str) -> dict[str, Any]:
    return view_or_404(period)


@router.get("/settlement")
def settlement_index(request: Request, period: str | None = Query(default=None)) -> dict[str, Any]:
    code = period or request.query_params.get("周期") or request.query_params.get("q")
    if not code:
        return {"ok": True, "periods": settlement.list_periods()}
    return view_or_404(code)


@router.get("/settlement/{period}")
def settlement_view(period: str) -> dict[str, Any]:
    return view_or_404(period)


# ---------------------------------------------------------------- 周期开立/结束

@router.post("/quota/periods")
def open_quota_period(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    code = pick(body, "period", "周期", "period_code", "cycle", "配额周期")
    limit = pick(body, "limit", "额度上限", "最大调用", "max", "quota_limit")
    name = pick(body, "配额名称", "name")
    period_type = pick(body, "周期类型", "period_type")
    owner = pick(body, "负责人", "owner")
    row, error, existed = settlement.open_period(
        code, limit, name=name, period_type=period_type, owner=owner)
    if error or row is None:
        return {"ok": False, "message": error or "周期开立失败"}
    return {
        "ok": True,
        "message": f"周期 {row['周期']} 已开立，额度上限 {row['额度上限']} 次"
                   + ("（周期已存在，按原结算单幂等返回）" if existed else ""),
        "period": row,
        "view": settlement.build_view(row),
        "deduplicated": existed,
    }


@router.post("/quota/settlement/open")
@router.post("/settlement/periods")
@router.post("/settlement/open")
def open_quota_period_alias(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return open_quota_period(body)


@router.post("/quota/periods/{period}/close")
def close_quota_period(period: str) -> dict[str, Any]:
    row, error = settlement.close_period(period)
    if error or row is None:
        return {"ok": False, "message": error or "周期结束失败"}
    return {
        "ok": True,
        "message": f"周期 {period} 已结束，结算结果按原口径冻结",
        "period": row,
        "view": settlement.build_view(row),
    }


@router.post("/quota/settlement/{period}/close")
@router.post("/settlement/periods/{period}/close")
@router.post("/settlement/{period}/close")
def close_quota_period_alias(period: str) -> dict[str, Any]:
    return close_quota_period(period)


# ---------------------------------------------------------------- 占用办理

@router.post("/quota/periods/{period}/occupations")
def occupy_occupation(period: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    occ_no = pick(body, "occupation_no", "占用编号", "occ_no", "占用号")
    occ, error, duplicated = settlement.occupy(
        period, occ_no,
        lease_id=pick(body, "lease_id", "租约id", "leaseId"),
        lease_no=str(pick(body, "lease_no", "租约编号", "leaseNo", default="") or ""),
        task_type=str(pick(body, "task_type", "任务类型", default="") or ""),
        quantity=pick(body, "quantity", "数量", "次数", default=1),
        source=str(pick(body, "source", "来源", default="结算单逐笔办理") or "结算单逐笔办理"),
    )
    if error or occ is None:
        return {"ok": False, "message": error or "占用办理失败"}
    if duplicated:
        message = f"占用编号 {occ['占用编号']} 已存在，同一编号重复扣减只扣一次"
    else:
        message = f"周期 {period} 已建立占用 {occ['占用编号']}，余额 {settlement.settlement_view(period)['余额']}"
    return action_response(
        message, occupation=occ, period=period,
        extra={"deduplicated": duplicated},
    )


@router.post("/quota/settlement/{period}/occupy")
@router.post("/settlement/{period}/occupy")
def occupy_occupation_alias(period: str, body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    return occupy_occupation(period, body)


@router.post("/quota/settlement/occupy")
@router.post("/settlement/occupations")
def occupy_occupation_by_body(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    period = str(pick(body, "period", "周期", "配额周期") or "").strip()
    if not period:
        return {"ok": False, "message": "缺少配额周期（period/周期）"}
    return occupy_occupation(period, body)


# ---------------------------------------------------------------- 答复/回执/核销/归还

def _occupation_body(body: dict[str, Any], *keys: str) -> Any:
    return pick(body, *keys)


@router.post("/quota/periods/{period}/occupations/{occ_no}/startup-reply")
@router.post("/quota/periods/{period}/occupations/{occ_no}/reply")
@router.post("/quota/settlement/{period}/occupations/{occ_no}/startup-reply")
def issue_startup_reply(period: str, occ_no: str,
                        body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    reply_no = _occupation_body(body, "reply_no", "答复编号", "answer_no")
    occ, error, duplicated = settlement.issue_startup_reply(period, occ_no, reply_no)
    if error or occ is None:
        return {"ok": False, "message": error or "启动答复登记失败"}
    message = (f"启动答复 {occ.get('启动答复', {}).get('答复编号')} 已按原号 {occ_no} 发出"
               + ("（已登记，幂等返回）" if duplicated else ""))
    return action_response(message, occupation=occ, period=occ.get("周期", period),
                           extra={"deduplicated": duplicated})


@router.post("/quota/periods/{period}/occupations/{occ_no}/receipt")
@router.post("/quota/periods/{period}/occupations/{occ_no}/credential")
@router.post("/quota/settlement/{period}/occupations/{occ_no}/receipt")
def submit_receipt(period: str, occ_no: str,
                   body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    credential = _occupation_body(body, "credential", "凭据类型", "凭据", "回执状态", "type")
    receipt_no = _occupation_body(body, "receipt_no", "回执编号", "credential_no")
    occ, error, duplicated = settlement.submit_receipt(period, occ_no, credential, receipt_no)
    if error or occ is None:
        return {"ok": False, "message": error or "启动凭据补送失败"}
    cred = occ.get("启动回执", {}).get("凭据类型")
    message = (f"已按原号 {occ_no} 补送「{cred}」凭据，等待当班人员核销或归还"
               + ("（同一凭据已登记，幂等返回）" if duplicated else ""))
    return action_response(message, occupation=occ, period=occ.get("周期", period),
                           extra={"deduplicated": duplicated})


@router.post("/quota/periods/{period}/occupations/{occ_no}/reconcile")
@router.post("/quota/settlement/{period}/occupations/{occ_no}/reconcile")
def reconcile_occupation(period: str, occ_no: str,
                         body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    operator = _occupation_body(body, "operator", "操作人", "当班人员")
    occ, error, duplicated = settlement.reconcile(period, occ_no, operator=operator)
    if error or occ is None:
        return {"ok": False, "message": error or "核销失败"}
    message = f"占用 {occ_no} 已核销，额度确认为实际使用" + ("（此前已核销，幂等返回）" if duplicated else "")
    return action_response(message, occupation=occ, period=occ.get("周期", period),
                           extra={"deduplicated": duplicated})


@router.post("/quota/periods/{period}/occupations/{occ_no}/release")
@router.post("/quota/settlement/{period}/occupations/{occ_no}/release")
def release_occupation(period: str, occ_no: str,
                       body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    reason = _occupation_body(body, "reason", "原因", "归还原因")
    operator = _occupation_body(body, "operator", "操作人", "当班人员")
    occ, error, duplicated = settlement.release(period, occ_no, reason=reason, operator=operator)
    if error or occ is None:
        return {"ok": False, "message": error or "归还失败"}
    message = f"占用 {occ_no} 已归还，额度回写结算台账" + ("（此前已归还，不重复扣减/回补）" if duplicated else "")
    return action_response(message, occupation=occ, period=occ.get("周期", period),
                           extra={"deduplicated": duplicated})


# ---------------------------------------------------------------- 中文动作统一入口

_ACTION_MAP = {
    "开立周期": "open", "打开周期": "open", "开周期": "open", "开额度": "open",
    "结束周期": "close", "关闭周期": "close", "周期结束": "close",
    "占用": "occupy", "登记占用": "occupy", "办理占用": "occupy", "扣减额度": "occupy",
    "启动答复": "reply", "发出启动答复": "reply", "发送启动答复": "reply", "首次启动答复": "reply",
    "补送启动回执": "receipt", "补送启动凭据": "receipt", "补送凭据": "receipt",
    "启动回执": "receipt", "回执补送": "receipt",
    "核销": "reconcile", "核销占用": "reconcile", "办理核销": "reconcile",
    "归还": "release", "归还占用": "release", "办理归还": "release",
}


@router.post("/quota/settlement/action")
def settlement_action(body: dict[str, Any] = Body(default_factory=dict)) -> dict[str, Any]:
    action = str(pick(body, "action", "动作", "op") or "").strip()
    kind = _ACTION_MAP.get(action)
    if kind is None:
        return {"ok": False,
                "message": f"结算动作「{action}」不可识别；可选：开立周期/结束周期/占用/"
                           f"启动答复/补送启动回执/核销占用/归还占用"}
    period = str(pick(body, "period", "周期", "配额周期") or "").strip()
    occ_no = str(pick(body, "occupation_no", "占用编号", "occ_no") or "").strip()

    if kind == "open":
        return open_quota_period(body)
    if kind == "close":
        if not period:
            return {"ok": False, "message": "结束周期需要提供 period/周期"}
        return close_quota_period(period)
    if kind == "occupy":
        if not period:
            return {"ok": False, "message": "办理占用需要提供 period/周期"}
        return occupy_occupation(period, body)
    if not occ_no:
        return {"ok": False, "message": f"{action} 需要提供 occupation_no/占用编号"}
    if kind == "reply":
        return issue_startup_reply(period or None, occ_no, body)  # type: ignore[arg-type]
    if kind == "receipt":
        return submit_receipt(period or None, occ_no, body)  # type: ignore[arg-type]
    if kind == "reconcile":
        return reconcile_occupation(period or None, occ_no, body)  # type: ignore[arg-type]
    if kind == "release":
        return release_occupation(period or None, occ_no, body)  # type: ignore[arg-type]
    return {"ok": False, "message": "未分派的结算动作"}
