"""配额周期结算视图与租约逐笔办理的跨模块场景测试。

覆盖任务说明中的验收剧本：
1. Q7 开 5 次额度后登记两份租约 -> 两个占用编号、余额 3；
2. 结束旧周期后结算视图仍按同一口径呈现 3（冻结快照）；
3. 第一笔启动答复开工后断线、撤回第一份草稿 -> 一份待核占用且不被二次发放；
4. 同一占用编号重复扣减只扣一次；
5. 另一席继续登记到最后一份，待核占用始终只有一份；
6. 重连补送原号「未启动/启动」凭据后可归还或核销，下一份租约凭实际额度办理；
7. 尚未建立占用的租约确认不能成功。
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.seed import SEED_ROWS
from app.store import store
from app.services import SERVICES


@pytest.fixture
def ledger_store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """把全局内存仓库切到临时 SQLite，并建好表与种子数据。"""
    db_path = tmp_path / "quota_scenario.sqlite3"
    monkeypatch.setattr(store, "path", db_path)
    with closing(store.connect()) as db, db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
        )
        db.executemany(
            "INSERT OR IGNORE INTO modules VALUES (?,?)",
            [(name, json.dumps(rows, ensure_ascii=False)) for name, rows in SEED_ROWS.items()],
        )
    return store


@pytest.fixture
def quota():
    return SERVICES["quota"]


@pytest.fixture
def lease():
    return SERVICES["lease"]


def _create_lease(lease_svc, no: str, task: str = "Q7", **extra):
    values = {
        "租约编号": no,
        "任务类型": task,
        "分配时间": "2026-12-04 09:00",
        "过期时间": "2026-12-04 10:00",
        "负责人": "值班员",
        "附注": "",
    }
    values.update(extra)
    entry, missing = lease_svc.create_entry(values)
    assert entry is not None, f"租约登记失败 missing={missing}"
    return entry


class TestQ7SettlementBasics:
    def test_open_five_two_leases_balance_three(self, ledger_store, quota, lease):
        row, err, existed = quota.open_period("Q7", 5)
        assert err is None and not existed
        assert row["额度上限"] == 5

        l1 = _create_lease(lease, "LEAS-Q7-01")
        l2 = _create_lease(lease, "LEAS-Q7-02")

        view = quota.settlement_view("Q7")
        assert view["ok"] is True
        occ_nos = [o["占用编号"] for o in view["占用"]]
        assert len(occ_nos) == 2
        assert all(no.startswith("OCC-Q7-") for no in occ_nos)
        assert len(set(occ_nos)) == 2
        assert view["余额"] == 3
        assert view["balance"] == 3
        assert view["已占用"] == 2
        # 租约行回写了占用编号与周期
        assert l1["占用编号"] in occ_nos and l2["占用编号"] in occ_nos
        assert l1["配额周期"] == "Q7"
        # 配额台账同步为相同余额
        qrow = next(r for r in store.rows("quota") if r["配额名称"] == "Q7")
        assert int(qrow["剩余额度"]) == 3 and int(qrow["最大调用"]) == 5

    def test_closed_period_view_keeps_original_result(self, ledger_store, quota, lease):
        quota.open_period("Q7", 5)
        _create_lease(lease, "LEAS-Q7-01")
        _create_lease(lease, "LEAS-Q7-02")

        closed, err = quota.close_period("Q7")
        assert err is None and closed["状态"] == "已结束"

        view = quota.settlement_view("Q7")
        assert view["已结束"] is True and view["已冻结"] is True
        assert view["余额"] == 3
        assert view["快照"]["余额"] == 3
        assert set(view["快照"]["占用编号"]) == {
            o["占用编号"] for o in view["占用"]
        }
        # 冻结后不能再新增占用
        occ, err, _dup = quota.occupy("Q7", "OCC-Q7-X")
        assert occ is None and "已结束" in err

    def test_same_occupation_number_deducts_once(self, ledger_store, quota):
        quota.open_period("Q7", 5)
        occ1, err, dup1 = quota.occupy("Q7", "OCC-Q7-DUP")
        assert err is None and dup1 is False and occ1["占用编号"] == "OCC-Q7-DUP"
        view = quota.settlement_view("Q7")
        assert view["余额"] == 4

        occ2, err, dup2 = quota.occupy("Q7", "OCC-Q7-DUP")
        assert err is None and dup2 is True
        assert occ2["占用编号"] == occ1["占用编号"]
        view = quota.settlement_view("Q7")
        assert view["余额"] == 4
        assert len(view["占用"]) == 1


class TestWithdrawalPendingDrama:
    def _setup_drama(self, quota, lease):
        quota.open_period("Q7", 5)
        l1 = _create_lease(lease, "LEAS-Q7-FIRST")
        l2 = _create_lease(lease, "LEAS-Q7-SECOND")
        o1 = l1["占用编号"]
        o2 = l2["占用编号"]
        # 第一笔答复已经随登记发出（幂等再登记一次不重复）
        reply, err, dup = quota.issue_startup_reply("Q7", o1)
        assert err is None and (reply["启动答复"] is not None)
        return l1, l2, o1, o2

    def test_withdraw_first_marks_single_pending_not_reissued(self, ledger_store, quota, lease):
        l1, l2, o1, o2 = self._setup_drama(quota, lease)

        # 调度员撤回第一份草稿：执行器已凭首次答复开工、回执迟到
        withdrawn, msg = lease.run_action(l1["id"], "撤回记录")
        assert withdrawn is not None
        assert withdrawn["status"] == "已撤回"
        assert "待核" in msg and o1 in msg

        view = quota.settlement_view("Q7")
        pending = view["待核事项"]
        assert len(pending) == 1
        assert pending[0]["占用编号"] == o1
        o1_row = next(o for o in view["占用"] if o["占用编号"] == o1)
        assert o1_row["状态"] == "待核"
        assert o1_row["撤回记录"] is not None
        # 待核占用仍占用额度：余额仍是 3，没有因为撤回而凭空释放
        assert view["余额"] == 3

        # 另一席继续办理第三、四、五份，直到最后一份
        l3 = _create_lease(lease, "LEAS-Q7-THIRD")
        l4 = _create_lease(lease, "LEAS-Q7-FOURTH")
        l5 = _create_lease(lease, "LEAS-Q7-FIFTH")
        view = quota.settlement_view("Q7")
        assert view["余额"] == 0
        assert len(view["占用"]) == 5
        assert len(view["待核事项"]) == 1
        assert [p["占用编号"] for p in view["待核事项"]] == [o1]
        # 待核的第一笔没有被二次发放：编号只出现一次，状态仍是待核
        assert sum(1 for o in view["占用"] if o["占用编号"] == o1) == 1
        assert l3["占用编号"] != o1 and l4["占用编号"] != o1 and l5["占用编号"] != o1

        # 额度用尽后再登记的租约不建立占用（异常标记），且确认被拒
        l6 = _create_lease(lease, "LEAS-Q7-SIXTH")
        assert not l6.get("占用编号")
        assert l6["abnormal"] is True
        confirmed, msg = lease.run_action(l6["id"], "租约确认")
        assert confirmed is None
        assert "尚未建立额度占用" in msg

        # 已有占用的第二份租约可以确认成功
        ok, msg = lease.run_action(l2["id"], "租约确认")
        assert ok is not None and ok["status"] == "已确认"

    def test_late_not_started_credential_then_return_and_next_lease(self, ledger_store, quota, lease):
        l1, _l2, o1, _o2 = self._setup_drama(quota, lease)
        lease.run_action(l1["id"], "撤回记录")
        assert quota.settlement_view("Q7")["待核"] == 1

        # 重连后补送原号的「未启动」凭据
        rec, err, _ = quota.submit_receipt("Q7", o1, "未启动", receipt_no="RCP-LATE-1")
        assert err is None and rec["启动回执"]["凭据类型"] == "未启动"

        # 当班人员归还真正可用的占用
        rel, err, dup = quota.release_occupation("Q7", o1, operator="值班员")
        assert err is None and dup is False and rel["状态"] == "已归还"
        view = quota.settlement_view("Q7")
        assert view["余额"] == 4  # 5 - 其余 1 笔在途（第二份）
        assert view["待核"] == 0
        assert len(view["归还"]) == 1 and view["归还"][0]["占用编号"] == o1

        # 重复归还只办一次，不二次回补
        rel2, err2, dup2 = quota.release_occupation("Q7", o1)
        assert err2 is None and dup2 is True
        assert quota.settlement_view("Q7")["余额"] == 4

        # 下一份租约凭实际额度办理：可再占用一笔
        l3 = _create_lease(lease, "LEAS-Q7-NEXT")
        assert l3.get("占用编号")
        view = quota.settlement_view("Q7")
        assert view["余额"] == 3

    def test_late_started_credential_then_reconcile(self, ledger_store, quota, lease):
        l1, _l2, o1, _o2 = self._setup_drama(quota, lease)
        lease.run_action(l1["id"], "撤回记录")

        rec, err, _ = quota.submit_receipt("Q7", o1, "启动")
        assert err is None and rec["启动回执"]["凭据类型"] == "启动"

        done, err, dup = quota.reconcile_occupation("Q7", o1, operator="当班人员")
        assert err is None and dup is False
        assert done["状态"] == "已核销" and done["核销记录"] is not None
        view = quota.settlement_view("Q7")
        # 核销确认真实使用，额度不退回：初始两笔 + 无新增 -> 余额 3
        assert view["余额"] == 3
        assert view["待核"] == 0
        # 已核销不能再归还
        _rel, err, _dup = quota.release_occupation("Q7", o1)
        assert err is not None and "已核销" in err

    def test_confirm_lease_without_occupation_fails(self, ledger_store, quota, lease):
        quota.open_period("Q7", 5)
        # 任务类型对不上任何周期/配额 -> 不建立占用
        stray = _create_lease(lease, "LEAS-STRAY", task="不存在的任务类型")
        assert not stray.get("占用编号")
        result, msg = lease.run_action(stray["id"], "租约确认")
        assert result is None
        assert "尚未建立额度占用" in msg


class TestGenericLedgerModuleSurface:
    def test_generic_create_and_close_action(self, ledger_store):
        svc = SERVICES["quota_ledger"]
        entry, missing = svc.create_entry({"周期": "Q9", "额度上限": "3", "配额名称": "Q9"})
        assert entry is not None and missing == []
        assert entry["状态"] == "进行中" and entry["余额"] == 3
        # 同一周期重复通用登记幂等返回原单
        again, missing2 = svc.create_entry({"周期": "Q9", "额度上限": "9"})
        assert again is entry or again["id"] == entry["id"]
        assert missing2 == []

        closed, msg = svc.run_action(entry["id"], "结束周期")
        assert closed is not None
        assert closed["状态"] == "已结束" and closed["快照"]["余额"] == 3
        view = SERVICES["quota"].settlement_view("Q9")
        assert view["已冻结"] is True and view["余额"] == 3

    def test_registry_aliases_share_engine(self, ledger_store):
        assert SERVICES["settlement"] is SERVICES["quota_settlement"]
        assert SERVICES["settlement"] is SERVICES["quota_ledger"]
        items, total = SERVICES["quota_ledger"].list_entries(page=1, size=50)
        assert total == 0 or isinstance(items, list)

    def test_quota_action_close_links_period(self, ledger_store):
        quota_svc = SERVICES["quota"]
        qrow, missing = quota_svc.create_entry({
            "配额名称": "Q10", "周期类型": "季度", "最大调用": "4", "剩余额度": "4",
        })
        assert qrow is not None and missing == []
        # 先登记一笔租约占用 1
        lease_svc = SERVICES["lease"]
        lease_svc.create_entry({
            "租约编号": "LEAS-Q10-1", "任务类型": "Q10", "分配时间": "2026-12-04",
        })
        view = SERVICES["quota"].settlement_view("Q10")
        assert view["余额"] == 3
        # 通过配额台账行的通用动作结束周期，联动冻结结算单
        closed, msg = quota_svc.run_action(qrow["id"], "结束周期")
        assert closed is not None and closed["status"] == "已结束"
        frozen = SERVICES["quota"].settlement_view("Q10")
        assert frozen["已冻结"] is True and frozen["余额"] == 3
        assert int(store.find("quota", qrow["id"])["剩余额度"]) == 3


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
