"""配额配置领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。

配额配置列表仍展示配额台账行；按配额周期的额度结算视图、占用/归还/待核
逐笔办理由 ``app.services.settlement`` 结算引擎承担，这里做一层委托，
方便通过配额服务直接调用同一套口径。
"""
from __future__ import annotations

from typing import Any

from app.services.base import BaseModuleService
from app.services.settlement import parse_int, settlement


class QuotaService(BaseModuleService):
    MODULE = "quota"
    ENTITY = "配额"
    OPERATION_TERM = "配额确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["配额名称", "周期类型", "最大调用", "剩余额度", "负责人", "附注"]
    REQUIRED_FIELDS = ["配额名称", "周期类型", "最大调用"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "配额确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        # 兼容按配额台账行动作结束周期：联动冻结同名配额周期结算单。
        "结束周期": "已结束",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def after_action(self, entry: dict[str, Any], action: str) -> None:
        if action != "结束周期":
            return
        code = str(entry.get("配额名称") or entry.get("周期") or entry.get("周期编号") or "").strip()
        if not code:
            return
        if settlement.get_period(code) is None:
            limit = parse_int(entry.get("最大调用"))
            if limit and limit > 0:
                settlement.open_period(code, limit, name=str(entry.get("配额名称") or code),
                                       period_type=str(entry.get("周期类型") or "配额周期"))
        settlement.close_period(code)

    # ------------------------------------------------- 按周期的结算视图
    def settlement_periods(self) -> list[dict[str, Any]]:
        """列出全部配额周期结算单摘要。"""
        return settlement.list_periods()

    def settlement_view(self, period: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        """按配额周期返回结算视图（占用、归还、待核事项与余额）。"""
        return settlement.settlement_view(period)

    def open_period(self, period: str, limit: Any, **kwargs: Any):
        return settlement.open_period(period, limit, **kwargs)

    def close_period(self, period: str):
        return settlement.close_period(period)

    def occupy(self, period: str, occupation_no: str | None = None, **kwargs: Any):
        return settlement.occupy(period, occupation_no, **kwargs)

    def issue_startup_reply(self, period: str | None, occupation_no: str, **kwargs: Any):
        return settlement.issue_startup_reply(period, occupation_no, **kwargs)

    def submit_receipt(self, period: str | None, occupation_no: str, credential: Any, **kwargs: Any):
        return settlement.submit_receipt(period, occupation_no, credential, **kwargs)

    def reconcile_occupation(self, period: str | None, occupation_no: str, **kwargs: Any):
        return settlement.reconcile(period, occupation_no, **kwargs)

    def release_occupation(self, period: str | None, occupation_no: str, **kwargs: Any):
        return settlement.release(period, occupation_no, **kwargs)
