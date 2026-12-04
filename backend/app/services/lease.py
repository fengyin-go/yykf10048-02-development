"""租约分配领域服务：登记时依据配额周期结算单逐笔建立占用，
确认前校验占用已经建立，撤回时把结果回写结算单与配额台账。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.settlement import settlement
from app.store import store


class LeaseService(BaseModuleService):
    MODULE = "lease"
    ENTITY = "租约"
    OPERATION_TERM = "租约确认"
    ACTION_HOLD = None
    LIST_FIELDS = [
        "租约编号", "任务类型", "分配时间", "过期时间",
        "配额周期", "占用编号", "负责人", "附注",
    ]
    REQUIRED_FIELDS = ["租约编号", "任务类型", "分配时间"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {
        "租约确认": "已确认",
        "提交确认": "待确认",
        "撤回记录": "已撤回",
        # 结算协同动作（也可直接在配额结算视图按占用编号逐笔办理）
        "启动答复": "待确认",
        "补送启动回执": "待确认",
        "核销占用": "已确认",
        "归还占用": "已撤回",
    }
    NEGATIVE_ACTIONS = ["撤回记录"]

    def validate_action(self, entry, action, remark=None):
        if action == "租约确认":
            # 尚未建立额度占用的租约，确认不能返回成功。
            if settlement.find_occupation_for_entry(entry) is None:
                return "该租约尚未建立额度占用（额度结算单无占用记录），租约确认不能返回成功"
        return None

    def after_create(self, entry):
        # 租约分配提交请求时，依据额度结算单办理登记（占用 + 首次启动答复）。
        try:
            settlement.register_lease(entry)
        except Exception as exc:  # 结算故障不应吞掉登记，但要留下异常标记
            entry["abnormal"] = True
            entry["附注"] = f"额度结算办理异常：{exc}"

    def _run_action(self, entry_id, action, remark=None):
        entry, message = super()._run_action(entry_id, action, remark)
        if entry is None:
            return entry, message
        try:
            if action == "撤回记录":
                note = settlement.withdraw_lease(entry)
                if note:
                    message = f"{message}；{note}"
            elif action in ("启动答复", "补送启动回执", "核销占用", "归还占用"):
                occ = settlement.find_occupation_for_entry(entry)
                if occ is None:
                    message = f"{message}；该租约尚未建立占用，结算单无对应事项"
                else:
                    period = occ.get("周期")
                    no = occ.get("占用编号")
                    if action == "启动答复":
                        _o, err, _dup = settlement.issue_startup_reply(period, no)
                        message = f"{message}；启动答复已按原号 {no} 发出" if not err else f"{message}；{err}"
                    elif action == "补送启动回执":
                        cred = remark or entry.get("回执凭据") or "启动"
                        _o, err, _dup = settlement.submit_receipt(period, no, cred)
                        message = f"{message}；原号 {no} 的{cred}凭据已补送" if not err else f"{message}；{err}"
                    elif action == "核销占用":
                        _o, err, _dup = settlement.reconcile(period, no, operator=entry.get("负责人"))
                        message = f"{message}；占用 {no} 已核销" if not err else f"{message}；{err}"
                    else:
                        _o, err, _dup = settlement.release(period, no, reason="租约动作办理归还",
                                                           operator=entry.get("负责人"))
                        message = f"{message}；占用 {no} 已归还，额度回写台账" if not err else f"{message}；{err}"
        except Exception as exc:  # 结算联动失败要把可读原因带回办理人
            message = f"{message}；额度结算回写异常：{exc}"
        return entry, message

    def after_action(self, entry, action):
        if action == "回收确认" or entry.get("status") == "已撤回":
            dr = store.rows("deadletter")
            did = max((int(r.get("id", 0)) for r in dr), default=0) + 1
            dr.append({"id": did, "死信编号": f"DL-{entry['id']}",
                "原始队列": entry.get("任务类型", ""), "失败原因": "租约超时未确认",
                "重投次数": 0, "负责人": entry.get("负责人", ""), "附注": "",
                "status": "草稿", "pending": True, "abnormal": True})
            # 当前处于租约模块的写事务中，跨模块追加必须显式写回同一事务。
            store.save_records("deadletter", dr)
