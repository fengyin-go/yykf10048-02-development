"""配额周期结算单领域服务。

额度结算单按配额周期（如 Q7）开立，逐笔登记：

- 占用（occupation）：租约分配提交时依据结算单建立，占用编号全局幂等，
  同一占用编号重复扣减只扣一次；
- 归还（return）：撤回或补送「未启动」凭据后把额度退回台账，归还只办一次；
- 待核事项（pending）：执行器已凭首次启动答复开工、但启动回执迟到，
  撤回时占用转入待核，额度继续保留，不能转给下一份登记；
- 核销（reconcile）：补送「启动」凭据后由当班人员核销，额度确认为已使用。

周期结束时按同一口径冻结计算结果，之后重新打开结算视图仍呈现原结果。

存储上每个周期是 ``quota_ledger`` 模块中的一行结算单，占用/归还/事件
内嵌在该行；跨模块写入（租约 -> 结算单 -> 配额台账）通过 Store 的活动
事务通道原子提交。所有状态流转都是对已加载周期列表的纯函数式修改，
一个业务动作只在一个 ``module_records`` 事务块内完成，避免嵌套覆盖。
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.services.base import BaseModuleService
from app.store import store

# 占用生命周期状态
STATE_OCCUPIED = "已占用"        # 已建立占用，额度在途
STATE_PENDING = "待核"           # 已开始且尚未核清，撤回争议，额度保留
STATE_RECONCILED = "已核销"       # 凭据证明已启动，核销后额度确认为消耗
STATE_RETURNED = "已归还"         # 未启动/撤回成立，额度退回
OCCUPATION_STATES = [STATE_OCCUPIED, STATE_PENDING, STATE_RECONCILED, STATE_RETURNED]

PERIOD_OPEN = "进行中"
PERIOD_CLOSED = "已结束"

CREDENTIAL_STARTED = "启动"
CREDENTIAL_NOT_STARTED = "未启动"
_CREDENTIAL_ALIASES = {
    "启动": CREDENTIAL_STARTED, "started": CREDENTIAL_STARTED,
    "start": CREDENTIAL_STARTED, "begin": CREDENTIAL_STARTED,
    "开工": CREDENTIAL_STARTED, "已启动": CREDENTIAL_STARTED,
    "未启动": CREDENTIAL_NOT_STARTED, "not_started": CREDENTIAL_NOT_STARTED,
    "not-started": CREDENTIAL_NOT_STARTED, "notstarted": CREDENTIAL_NOT_STARTED,
    "未开工": CREDENTIAL_NOT_STARTED, "没有启动": CREDENTIAL_NOT_STARTED,
}

CALC_BASIS = "余额 = 额度上限 − 未归还占用数量（含已占用、待核、已核销）"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def parse_int(value: Any, default: int | None = None) -> int | None:
    if value is None or value == "":
        return default
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        try:
            return int(float(str(value).strip()))
        except (TypeError, ValueError):
            return default


def normalize_credential(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip().lower()
    return _CREDENTIAL_ALIASES.get(text) or _CREDENTIAL_ALIASES.get(str(value).strip())


def find_period(periods: list[dict[str, Any]], period_code: str) -> dict[str, Any] | None:
    code = str(period_code or "").strip()
    if not code:
        return None
    for row in periods:
        if str(row.get("周期", "")) == code or str(row.get("period", "")) == code:
            return row
    return None


def find_occupation(
    periods: list[dict[str, Any]],
    occ_no: str,
    period_code: str | None = None,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """返回 (周期行, 占用行)；给定期周期时只在该周期内找。"""
    target = str(occ_no or "").strip()
    if period_code:
        row = find_period(periods, period_code)
        if row is not None:
            for occ in row.get("占用", []):
                if str(occ.get("占用编号", "")) == target:
                    return row, occ
        return row, None
    for row in periods:
        for occ in row.get("占用", []):
            if str(occ.get("占用编号", "")) == target:
                return row, occ
    return None, None


def compute_totals(period: dict[str, Any]) -> dict[str, int]:
    """结算单唯一计算口径：所有未归还占用继续占用额度。"""
    occupations = period.get("占用", []) or []
    limit = parse_int(period.get("额度上限"), 0) or 0
    held = sum(
        parse_int(occ.get("数量"), 1) or 1
        for occ in occupations
        if occ.get("状态") != STATE_RETURNED
    )
    returned = sum(
        parse_int(occ.get("数量"), 1) or 1
        for occ in occupations
        if occ.get("状态") == STATE_RETURNED
    )
    pending = sum(1 for occ in occupations if occ.get("状态") == STATE_PENDING)
    return {
        "额度上限": limit,
        "占用笔数": len(occupations),
        "已占用": held,
        "已归还": returned,
        "待核": pending,
        "余额": limit - held,
    }


# ---------------------------------------------------------------- 纯状态流转

def apply_reply(row: dict[str, Any], occ: dict[str, Any],
                reply_no: str | None = None) -> dict[str, Any]:
    reply = {
        "答复编号": reply_no or f"ANS-{occ['占用编号']}",
        "时间": now_text(),
        "说明": "网关凭占用编号发出首次启动答复，执行器可据此开工",
    }
    occ["启动答复"] = reply
    row.setdefault("事件", []).append(
        {"时间": now_text(), "类型": "启动答复", "占用编号": occ["占用编号"],
         "说明": f"已向执行器发出启动答复 {reply['答复编号']}（原号 {occ['占用编号']}）"}
    )
    return reply


def apply_receipt(row: dict[str, Any], occ: dict[str, Any], credential: str,
                  receipt_no: str | None = None) -> tuple[dict[str, Any] | None, str | None, bool]:
    prior = occ.get("启动回执")
    if prior:
        if prior.get("凭据类型") == credential:
            return occ, None, True
        return None, (f"占用 {occ['占用编号']} 已补送「{prior.get('凭据类型')}」凭据，"
                      f"不能改送为「{credential}」"), False
    receipt = {
        "凭据类型": credential,
        "回执编号": receipt_no or f"RCP-{occ['占用编号']}-{credential}",
        "时间": now_text(),
        "说明": "执行器重连后按原占用编号补送",
    }
    occ["启动回执"] = receipt
    row.setdefault("事件", []).append(
        {"时间": now_text(), "类型": "启动回执", "占用编号": occ["占用编号"],
         "说明": f"执行器补送原号 {occ['占用编号']} 的「{credential}」凭据 "
                 f"{receipt['回执编号']}，等待当班人员核销或归还"}
    )
    return occ, None, False


def apply_reconcile(row: dict[str, Any], occ: dict[str, Any],
                     operator: str | None = None) -> tuple[dict[str, Any] | None, str | None, bool]:
    if occ.get("状态") == STATE_RECONCILED:
        return occ, None, True
    if occ.get("状态") == STATE_RETURNED:
        return None, f"占用 {occ['占用编号']} 已归还，不能再核销", False
    occ["状态"] = STATE_RECONCILED
    occ["status"] = STATE_RECONCILED
    occ["核销记录"] = {
        "时间": now_text(),
        "操作人": operator or "当班人员",
        "凭据": occ.get("启动回执") or occ.get("启动答复") or {},
        "说明": "核销真正可用的占用，额度确认为已使用",
    }
    row.setdefault("事件", []).append(
        {"时间": now_text(), "类型": "核销", "占用编号": occ["占用编号"],
         "说明": f"当班人员核销占用 {occ['占用编号']}，额度按实际使用保留"}
    )
    return occ, None, False


def apply_release(row: dict[str, Any], occ: dict[str, Any], *,
                  reason: str | None = None, operator: str | None = None
                  ) -> tuple[dict[str, Any] | None, str | None, bool]:
    if occ.get("状态") == STATE_RETURNED:
        # 幂等：重复归还不得再次回补额度。
        return occ, None, True
    if occ.get("状态") == STATE_RECONCILED:
        return None, f"占用 {occ['占用编号']} 已核销（确认已启动使用），不能归还", False
    qty = parse_int(occ.get("数量"), 1) or 1
    occ["状态"] = STATE_RETURNED
    occ["status"] = STATE_RETURNED
    occ["归还记录"] = {
        "时间": now_text(),
        "操作人": operator or "当班人员",
        "原因": reason or "占用不成立（撤回/未启动凭据），额度归还",
    }
    voucher = {
        "归还编号": f"RET-{occ['占用编号']}",
        "占用编号": occ["占用编号"],
        "周期": row.get("周期"),
        "租约编号": occ.get("租约编号", ""),
        "租约id": occ.get("租约id"),
        "数量": qty,
        "时间": now_text(),
        "原因": occ["归还记录"]["原因"],
        "操作人": occ["归还记录"]["操作人"],
    }
    row.setdefault("归还", []).append(voucher)
    row.setdefault("事件", []).append(
        {"时间": now_text(), "类型": "归还", "占用编号": occ["占用编号"],
         "说明": f"占用 {occ['占用编号']} 归还 {qty} 次额度，余额已回写台账"}
    )
    return occ, None, False


class QuotaSettlementService(BaseModuleService):
    """配额周期结算单：周期开立、逐笔占用/答复/回执/核销/归还与冻结视图。"""

    MODULE = "quota_ledger"
    ENTITY = "额度结算单"
    OPERATION_TERM = "结算办理"
    LIST_FIELDS = ["周期", "配额名称", "额度上限", "状态", "已占用", "已归还", "待核", "余额"]
    REQUIRED_FIELDS = ["周期", "额度上限"]
    STATUS_ORDER = [PERIOD_OPEN, PERIOD_CLOSED]
    ACTION_RULES = {"结束周期": PERIOD_CLOSED}
    NEGATIVE_ACTIONS: list[str] = []
    ACTION_HOLD = None

    # ------------------------------------------------------------------ 构造

    def _new_period_row(self, periods: list[dict[str, Any]], code: str, limit: int,
                        *, name: str | None = None, period_type: str | None = None,
                        owner: str | None = None) -> dict[str, Any]:
        row_id = max((parse_int(r.get("id"), 0) or 0 for r in periods), default=0) + 1
        return {
            "id": row_id,
            "周期": code,
            "period": code,
            "配额名称": name or code,
            "额度上限": limit,
            "周期类型": period_type or "配额周期",
            "状态": PERIOD_OPEN,
            "status": PERIOD_OPEN,
            "pending": True,
            "abnormal": False,
            "开立时间": now_text(),
            "结束时间": None,
            "计算口径": CALC_BASIS,
            "负责人": owner or "",
            "附注": "",
            "占用": [],
            "归还": [],
            "事件": [{"时间": now_text(), "类型": "开立周期",
                      "说明": f"周期 {code} 开立，额度上限 {limit} 次"}],
            "快照": None,
            "已占用": 0, "已归还": 0, "待核": 0, "余额": limit,
        }

    def _new_occupation(self, period: dict[str, Any], occ_no: str, *,
                        lease_id: Any = None, lease_no: str = "",
                        task_type: str = "", quantity: int = 1,
                        source: str = "租约分配登记") -> dict[str, Any]:
        seq = max((parse_int(o.get("序号"), 0) or 0 for o in period.get("占用", [])), default=0) + 1
        return {
            "id": f"{period['周期']}-OCC-{seq:04d}",
            "序号": seq,
            "占用编号": occ_no,
            "occupation_no": occ_no,
            "周期": period["周期"],
            "租约id": lease_id,
            "租约编号": lease_no or "",
            "任务类型": task_type or period["周期"],
            "数量": quantity,
            "状态": STATE_OCCUPIED,
            "status": STATE_OCCUPIED,
            "来源": source,
            "登记时间": now_text(),
            "启动答复": None,
            "启动回执": None,
            "撤回记录": None,
            "核销记录": None,
            "归还记录": None,
            "备注": "",
            "事件": [{"时间": now_text(), "类型": "占用",
                      "说明": f"{source}：建立占用 {occ_no}，扣减 {quantity} 次额度"}],
        }

    def _refresh(self, period: dict[str, Any]) -> dict[str, int]:
        totals = compute_totals(period)
        period["已占用"] = totals["已占用"]
        period["已归还"] = totals["已归还"]
        period["待核"] = totals["待核"]
        period["余额"] = totals["余额"]
        period["abnormal"] = totals["待核"] > 0
        if period.get("状态") == PERIOD_OPEN:
            period["pending"] = True
        return totals

    def _sync_quota_ledger(self, period: dict[str, Any]) -> None:
        """把周期结算结果回写到配额配置台账（quota 模块行），保持剩余额度同源。"""
        code = str(period.get("周期", ""))
        totals = compute_totals(period)
        qrows = store.rows("quota")
        target = next((r for r in qrows if str(r.get("配额名称", "")) == code), None)
        if target is None:
            qid = max((parse_int(r.get("id"), 0) or 0 for r in qrows), default=0) + 1
            target = {
                "id": qid, "status": "已确认", "pending": False,
                "abnormal": totals["待核"] > 0,
                "配额名称": code,
                "周期类型": period.get("周期类型") or "配额周期",
                "最大调用": str(totals["额度上限"]),
                "剩余额度": str(totals["余额"]),
                "负责人": period.get("负责人", ""),
                "附注": "由额度结算单按周期同步",
            }
            qrows.append(target)
        else:
            target["最大调用"] = str(totals["额度上限"])
            target["剩余额度"] = str(totals["余额"])
            if totals["待核"] > 0:
                target["abnormal"] = True
        store.save_records("quota", qrows)

    def _ensure_period_from_quota(self, periods: list[dict[str, Any]], code: str) -> dict[str, Any] | None:
        """兼容旧配额配置：任务类型/周期名命中 quota 行且最大调用为数字时，自动开立结算周期。"""
        qrows = store.rows("quota")
        qrow = next((r for r in qrows if str(r.get("配额名称", "")) == code), None)
        if qrow is None:
            return None
        limit = parse_int(qrow.get("最大调用"))
        if not limit or limit <= 0:
            return None
        period = self._new_period_row(
            periods, code, limit,
            name=qrow.get("配额名称") or code,
            period_type=str(qrow.get("周期类型") or "配额周期"),
            owner=str(qrow.get("负责人") or ""),
        )
        periods.append(period)
        self._refresh(period)
        self._sync_quota_ledger(period)
        period["事件"].append({"时间": now_text(), "类型": "开立周期",
                               "说明": f"按配额配置 {code} 的最大调用 {limit} 自动开立结算周期"})
        return period

    def _finalize_close(self, row: dict[str, Any]) -> None:
        row.setdefault("占用", [])
        row.setdefault("归还", [])
        row.setdefault("事件", [])
        totals = self._refresh(row)
        row["状态"] = PERIOD_CLOSED
        row["status"] = PERIOD_CLOSED
        row["pending"] = False
        row["abnormal"] = totals["待核"] > 0
        row["结束时间"] = now_text()
        row["快照"] = {
            "时间": now_text(),
            "计算口径": CALC_BASIS,
            "额度上限": totals["额度上限"],
            "占用笔数": totals["占用笔数"],
            "已占用": totals["已占用"],
            "已归还": totals["已归还"],
            "待核": totals["待核"],
            "余额": totals["余额"],
            "占用编号": [o.get("占用编号") for o in row.get("占用", [])],
        }
        row["事件"].append({"时间": now_text(), "类型": "结束周期",
                            "说明": f"周期结束并冻结结算结果：余额 {totals['余额']}（同一口径 {CALC_BASIS}）"})

    def _create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        """通用登记入口（POST /api/quota_ledger）：按周期字段开立完整结算单。"""
        missing = [field for field in self.REQUIRED_FIELDS
                   if not str(values.get(field) or "").strip()]
        if missing:
            return None, missing
        code = str(values.get("周期") or values.get("period") or "").strip()
        limit = parse_int(values.get("额度上限"), parse_int(values.get("limit")))
        if limit is None or limit <= 0:
            return None, ["额度上限"]
        rows = store.rows(self.MODULE)
        existing = find_period(rows, code)
        if existing is not None:
            return existing, []
        row = self._new_period_row(
            rows, code, limit,
            name=values.get("配额名称") or values.get("name"),
            period_type=values.get("周期类型") or values.get("period_type"),
            owner=values.get("负责人") or values.get("owner"),
        )
        rows.append(row)
        self._refresh(row)
        self._sync_quota_ledger(row)
        return row, []

    # ------------------------------------------------------------- 周期操作

    def open_period(self, period: str, limit: Any, *, name: str | None = None,
                    period_type: str | None = None, owner: str | None = None
                    ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """开立（或幂等返回已存在的）配额周期。返回 (周期行, 错误, 是否已存在)。"""
        code = str(period or "").strip()
        if not code:
            return None, "缺少配额周期编号（例如 Q7）", False
        limit_value = parse_int(limit)
        if limit_value is None or limit_value <= 0:
            return None, "额度上限必须是正整数（开几次额度）", False
        with store.module_records(self.MODULE) as periods:
            existing = find_period(periods, code)
            if existing is not None:
                return existing, None, True
            row = self._new_period_row(
                periods, code, limit_value, name=name,
                period_type=period_type, owner=owner,
            )
            periods.append(row)
            self._refresh(row)
            self._sync_quota_ledger(row)
            return row, None, False

    def list_periods(self) -> list[dict[str, Any]]:
        rows = list(store.rows(self.MODULE))
        summaries = []
        for row in rows:
            totals = compute_totals(row)
            summaries.append({
                "id": row.get("id"),
                "周期": row.get("周期"),
                "period": row.get("周期"),
                "配额名称": row.get("配额名称"),
                "状态": row.get("状态"),
                "status": row.get("status") or row.get("状态"),
                "额度上限": totals["额度上限"],
                "已占用": totals["已占用"],
                "已归还": totals["已归还"],
                "待核": totals["待核"],
                "余额": totals["余额"],
                "开立时间": row.get("开立时间"),
                "结束时间": row.get("结束时间"),
                "已冻结": bool(row.get("快照")),
            })
        return summaries

    def get_period(self, period_code: str) -> dict[str, Any] | None:
        return find_period(list(store.rows(self.MODULE)), period_code)

    def settlement_view(self, period_code: str | None = None) -> dict[str, Any] | list[dict[str, Any]]:
        """结算视图：给周期返回完整单据视图；不给周期返回全部周期摘要。"""
        if not period_code:
            return self.list_periods()
        row = self.get_period(period_code)
        if row is None:
            return {}
        return self.build_view(row)

    def build_view(self, period: dict[str, Any]) -> dict[str, Any]:
        totals = compute_totals(period)
        frozen = period.get("状态") == PERIOD_CLOSED and bool(period.get("快照"))
        if frozen:
            snap = period["快照"]
            headline = {
                "额度上限": snap.get("额度上限", totals["额度上限"]),
                "已占用": snap.get("已占用", totals["已占用"]),
                "已归还": snap.get("已归还", totals["已归还"]),
                "待核": snap.get("待核", totals["待核"]),
                "余额": snap.get("余额", totals["余额"]),
            }
            basis_note = f"周期已于 {snap.get('时间')} 结束，按同一口径冻结的结算结果"
        else:
            headline = totals
            basis_note = CALC_BASIS
        occupations = period.get("占用", []) or []
        returns = period.get("归还", []) or []
        pending_items = [self._pending_item(occ) for occ in occupations if occ.get("状态") == STATE_PENDING]
        return {
            "ok": True,
            "id": period.get("id"),
            "周期": period.get("周期"),
            "period": period.get("周期"),
            "配额名称": period.get("配额名称"),
            "周期类型": period.get("周期类型"),
            "状态": period.get("状态"),
            "status": period.get("状态"),
            "进行中": period.get("状态") == PERIOD_OPEN,
            "已结束": period.get("状态") == PERIOD_CLOSED,
            "已冻结": frozen,
            "开立时间": period.get("开立时间"),
            "结束时间": period.get("结束时间"),
            "计算口径": CALC_BASIS,
            "口径说明": basis_note,
            "快照": period.get("快照"),
            **headline,
            "limit": headline["额度上限"],
            "occupied": headline["已占用"],
            "returned": headline["已归还"],
            "pending": headline["待核"],
            "balance": headline["余额"],
            "occupations": occupations,
            "占用": occupations,
            "returns": returns,
            "归还": returns,
            "pending_items": pending_items,
            "待核事项": pending_items,
            "events": period.get("事件", []) or [],
            "事件": period.get("事件", []) or [],
        }

    @staticmethod
    def _pending_item(occ: dict[str, Any]) -> dict[str, Any]:
        withdrawal = occ.get("撤回记录") or {}
        return {
            "事项编号": f"PEND-{occ.get('占用编号')}",
            "占用编号": occ.get("占用编号"),
            "occupation_no": occ.get("占用编号"),
            "周期": occ.get("周期"),
            "租约编号": occ.get("租约编号"),
            "租约id": occ.get("租约id"),
            "数量": occ.get("数量", 1),
            "状态": occ.get("状态"),
            "登记时间": occ.get("登记时间"),
            "撤回时间": withdrawal.get("时间"),
            "启动答复": occ.get("启动答复"),
            "启动回执": occ.get("启动回执"),
            "说明": "执行器已凭首次启动答复开工但启动回执迟到，占用尚未核清；额度保留，不得转给下一份登记",
        }

    def close_period(self, period_code: str) -> tuple[dict[str, Any] | None, str | None]:
        code = str(period_code or "").strip()
        with store.module_records(self.MODULE) as periods:
            row = find_period(periods, code)
            if row is None:
                return None, f"配额周期 {code} 不存在，无法结束"
            if row.get("状态") == PERIOD_CLOSED:
                return row, None
            self._finalize_close(row)
            self._sync_quota_ledger(row)
            return row, None

    # ------------------------------------------------------------- 占用逐笔

    def occupy(self, period_code: str, occupation_no: str | None = None, *,
               lease_id: Any = None, lease_no: str = "", task_type: str = "",
               quantity: Any = 1, source: str = "租约分配登记"
               ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """按结算单办理一笔占用。同一占用编号重复调用只扣一次。

        返回 (占用行, 错误, 是否幂等命中已有占用)。
        """
        code = str(period_code or "").strip()
        qty = parse_int(quantity, 1) or 1
        if qty <= 0:
            return None, "占用数量必须为正整数", False
        with store.module_records(self.MODULE) as periods:
            row = find_period(periods, code)
            if row is None:
                row = self._ensure_period_from_quota(periods, code)
            if row is None:
                return None, f"配额周期 {code or '（空）'} 尚未开立额度结算单", False
            if row.get("状态") == PERIOD_CLOSED:
                return None, f"周期 {code} 已结束，结算视图已冻结，不能再办理占用", False

            wanted_no = str(occupation_no or "").strip()
            if wanted_no:
                _p, existing = find_occupation(periods, wanted_no)
                if existing is not None:
                    # 同一占用编号重复扣减：只返回原占用，绝不二次扣减。
                    return existing, None, True

            totals = compute_totals(row)
            if totals["余额"] < qty:
                return None, (f"额度不足：周期 {code} 可用余额 {totals['余额']}，"
                             f"本次需占用 {qty}，请先核销或归还待核/已占用额度"), False

            seq = max((parse_int(o.get("序号"), 0) or 0 for o in row.get("占用", [])), default=0) + 1
            occ_no = wanted_no or f"OCC-{code}-{seq:04d}"
            if not wanted_no and any(o.get("占用编号") == occ_no for o in row.get("占用", [])):
                occ_no = f"OCC-{code}-{seq:04d}-{lease_id or 'X'}"
            occ = self._new_occupation(
                row, occ_no, lease_id=lease_id, lease_no=lease_no,
                task_type=task_type or code, quantity=qty, source=source,
            )
            row.setdefault("占用", []).append(occ)
            self._refresh(row)
            self._sync_quota_ledger(row)
            return occ, None, False

    def issue_startup_reply(self, period_code: str | None, occ_no: str,
                            reply_no: str | None = None
                            ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """登记首次发出的启动答复（携带原占用编号）；重复发送幂等。"""
        target_no = str(occ_no or "").strip()
        with store.module_records(self.MODULE) as periods:
            row, occ = find_occupation(periods, target_no, period_code or None)
            if occ is None:
                return None, f"占用编号 {target_no} 不存在", False
            if occ.get("状态") == STATE_RETURNED:
                return None, f"占用 {target_no} 已归还，不能再发出启动答复", False
            if occ.get("启动答复"):
                return occ, None, True
            apply_reply(row, occ, reply_no)
            self._refresh(row)
            self._sync_quota_ledger(row)
            return occ, None, False

    def submit_receipt(self, period_code: str | None, occ_no: str, credential: Any,
                       receipt_no: str | None = None
                       ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """执行器重连后补送原号的启动/未启动凭据（启动回执迟到后的补送）。"""
        cred = normalize_credential(credential)
        if cred is None:
            return None, "凭据类型必须是「启动」或「未启动」", False
        target_no = str(occ_no or "").strip()
        with store.module_records(self.MODULE) as periods:
            row, occ = find_occupation(periods, target_no, period_code or None)
            if occ is None:
                return None, f"占用编号 {target_no} 不存在", False
            if occ.get("状态") == STATE_RECONCILED:
                return None, f"占用 {target_no} 已核销，凭据无需再补送", False
            _occ, error, duplicated = apply_receipt(row, occ, cred, receipt_no)
            if error:
                return None, error, False
            self._refresh(row)
            self._sync_quota_ledger(row)
            return occ, None, duplicated

    def reconcile(self, period_code: str | None, occ_no: str,
                  operator: str | None = None) -> tuple[dict[str, Any] | None, str | None, bool]:
        """核销：确认占用真实发生（通常对应补送的启动凭据），额度保持扣减。"""
        target_no = str(occ_no or "").strip()
        with store.module_records(self.MODULE) as periods:
            row, occ = find_occupation(periods, target_no, period_code or None)
            if occ is None:
                return None, f"占用编号 {target_no} 不存在", False
            _occ, error, duplicated = apply_reconcile(row, occ, operator)
            if error:
                return None, error, False
            self._refresh(row)
            self._sync_quota_ledger(row)
            return occ, None, duplicated

    def release(self, period_code: str | None, occ_no: str, *,
                reason: str | None = None, operator: str | None = None
                ) -> tuple[dict[str, Any] | None, str | None, bool]:
        """归还：把占用额度退回结算单与配额台账；同一占用只归还一次。"""
        target_no = str(occ_no or "").strip()
        with store.module_records(self.MODULE) as periods:
            row, occ = find_occupation(periods, target_no, period_code or None)
            if occ is None:
                return None, f"占用编号 {target_no} 不存在", False
            _occ, error, duplicated = apply_release(row, occ, reason=reason, operator=operator)
            if error:
                return None, error, False
            self._refresh(row)
            self._sync_quota_ledger(row)
            return occ, None, duplicated

    # ------------------------------------------------------------- 租约联动

    def find_occupation_for_entry(self, entry: dict[str, Any]) -> dict[str, Any] | None:
        periods = list(store.rows(self.MODULE))
        occ_no = entry.get("占用编号")
        lease_id = entry.get("id")
        lease_no = entry.get("租约编号")
        for row in periods:
            for occ in row.get("占用", []):
                if occ_no and str(occ.get("占用编号", "")) == str(occ_no):
                    return occ
                if lease_id is not None and occ.get("租约id") == lease_id:
                    return occ
                if lease_no and occ.get("租约编号") == lease_no:
                    return occ
        return None

    def register_lease(self, entry: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        """租约分配提交时依据结算单办理登记：建立占用并发出首次启动答复。"""
        code = str(entry.get("配额周期") or entry.get("周期") or entry.get("任务类型") or "").strip()
        if not code:
            return None, "租约未指定配额周期/任务类型，无法办理额度占用"
        wanted_no = entry.get("占用编号") or None
        occ, error, _dedup = self.occupy(
            code, wanted_no,
            lease_id=entry.get("id"),
            lease_no=str(entry.get("租约编号") or ""),
            task_type=str(entry.get("任务类型") or code),
            quantity=1,
            source="租约分配登记",
        )
        if error or occ is None:
            entry["abnormal"] = True
            entry["附注"] = f"配额结算未办理：{error}"
            return None, error
        entry["占用编号"] = occ["占用编号"]
        entry["配额周期"] = occ["周期"]
        if not str(entry.get("附注") or "").strip():
            entry["附注"] = f"已按 {occ['周期']} 结算单建立占用 {occ['占用编号']}"
        # 网关在租约分配后凭占用编号发出首次启动答复（执行器据此开工）。
        if not occ.get("启动答复"):
            self.issue_startup_reply(occ["周期"], occ["占用编号"])
        return occ, None

    def withdraw_lease(self, entry: dict[str, Any]) -> str | None:
        """租约撤回结果回写结算单/配额台账，返回给办理人的说明（无占用时返回 None）。"""
        occ = self.find_occupation_for_entry(entry)
        if occ is None:
            return None
        target_no = occ.get("占用编号")
        code = occ.get("周期")
        with store.module_records(self.MODULE) as periods:
            row, mutable = find_occupation(periods, target_no, code)
            if row is None or mutable is None:
                return None
            mutable["撤回记录"] = {
                "时间": now_text(),
                "备注": str(entry.get("附注") or "调度员撤回租约草稿"),
                "租约状态": entry.get("status"),
            }
            row["事件"].append(
                {"时间": now_text(), "类型": "撤回", "占用编号": target_no,
                 "说明": f"租约 {entry.get('租约编号') or entry.get('id')} 撤回，撤回结果回写结算单"}
            )

            receipt = mutable.get("启动回执") or {}
            if mutable.get("状态") in (STATE_RECONCILED, STATE_RETURNED):
                note = f"占用 {target_no} 已{mutable['状态']}，撤回不重复回写额度"
                self._refresh(row)
                self._sync_quota_ledger(row)
                return note
            if receipt.get("凭据类型") == CREDENTIAL_NOT_STARTED:
                _o, err = apply_release(
                    row, mutable,
                    reason="租约撤回，执行器补送未启动凭据",
                    operator=entry.get("负责人") or "登记席",
                )[:2]
                self._refresh(row)
                self._sync_quota_ledger(row)
                return (f"撤回已回写台账：占用 {target_no} 凭未启动凭据归还，余额恢复"
                        if not err else f"撤回回写失败：{err}")
            started_evidence = bool(mutable.get("启动答复")) or receipt.get("凭据类型") == CREDENTIAL_STARTED
            if started_evidence:
                # 已开始且尚未核清：转入待核，额度保留，不能转给下一份登记。
                mutable["状态"] = STATE_PENDING
                mutable["status"] = STATE_PENDING
                row["事件"].append(
                    {"时间": now_text(), "类型": "待核", "占用编号": target_no,
                     "说明": f"撤回时占用 {target_no} 已凭首次启动答复开工、启动回执迟到，"
                             f"列为待核事项；额度保留，不得转给下一份登记，无争议余额仍可发放"}
                )
                self._refresh(row)
                self._sync_quota_ledger(row)
                return (f"租约已撤回并回写结算单；占用 {target_no} 已开始且尚未核清，"
                        f"列为待核占用，对应额度暂不归还、不得二次发放")
            # 尚无任何启动证据：撤回即归还。
            _o, err = apply_release(
                row, mutable, reason="租约草稿撤回，尚未发出启动/开工",
                operator=entry.get("负责人") or "登记席",
            )[:2]
            self._refresh(row)
            self._sync_quota_ledger(row)
            return (f"撤回已回写配额台账：占用 {target_no} 已归还，余额恢复"
                    if not err else f"撤回回写失败：{err}")

    # ------------------------------------------------- 基类通用动作适配

    def after_action(self, entry: dict[str, Any], action: str) -> None:
        if action == "结束周期":
            self._finalize_close(entry)
            with store.module_records(self.MODULE) as periods:
                row = find_period(periods, str(entry.get("周期") or ""))
                if row is not None:
                    self._sync_quota_ledger(row)


# 进程内单例：路由与租约服务共用同一结算引擎。
settlement = QuotaSettlementService()
