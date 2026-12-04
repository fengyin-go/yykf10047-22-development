"""批次领用对账（R15 场景）验收测试。

覆盖题述全部关键不变量：
- R15 余量为 1 时甲乙各领 1，并发提交只有一份量可用于标定；
- 先收甲的未核完整领件、再收乙的完整申请，系统能判定哪张单可领取/何时换批；
- 未核实申请不显示为已使用，且不能用于标定结账；
- 甲凭原回执补有效期核对；乙在原申请上换批到 R16，原单号与历史保留；
- 回包断线重投凭原申请查到同一结果，余量不二次扣减；
- 批次有效期修订后，已确认标定仍打开当时采用的回执快照；
- 通用资源路由适配（/api/reconciliation 的登记与动作）可用。
"""
from __future__ import annotations

import os
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from app.services.reconciliation import (
    APP_GRANTED,
    APP_SHORTAGE,
    ReconConflict,
    ReconValidation,
    ReconciliationService,
    reconciliation_service as rc,
)


@pytest.fixture(autouse=True)
def clean_reconciliation():
    """每个用例前后清空对账域（reset 会重建 R15=1/R16=4 演示台账）。"""
    rc.reset()
    yield
    rc.reset()


def setup_r15(remaining_r15: int = 1, expiry_r15: str = "2027-06-30",
              r16_remaining: int = 2, expiry_r16: str = "2027-12-31") -> None:
    rc.register_batch({
        "batch_no": "R15", "reagent_name": "R15标定试剂",
        "expiry_date": expiry_r15, "total_qty": remaining_r15, "remaining_qty": remaining_r15,
    })
    rc.register_batch({
        "batch_no": "R16", "reagent_name": "R16换批试剂",
        "expiry_date": expiry_r16, "total_qty": r16_remaining, "remaining_qty": r16_remaining,
    })


class TestR15Narrative:
    def test_demo_ledger_starts_with_single_r15_portion(self):
        r15 = rc.get_batch("R15")
        assert r15 is not None
        assert r15["remaining_qty"] == 1
        assert rc.get_batch("R16")["remaining_qty"] == 4

    def test_full_r15_sequence_ordered(self):
        setup_r15()

        # 1) 先收到甲的“未核完整领件”：申请+领件回包，缺有效期核对。
        jia = rc.create_application({
            "request_id": "jia-r15-01",
            "申请人": "甲",
            "批次编号": "R15",
            "数量": 1,
            "材料齐全": False,
            "auto_claim": True,
            "expiry_checked": False,
            "callback_id": "cb-jia-r15-1",
        })
        jia_app = jia["app_no"]
        jia_receipt = jia["receipt_no"]
        assert jia["status"] == APP_GRANTED
        assert jia["granted"] is True
        assert jia["receipts"][0]["receipt_no"] == jia_receipt
        assert jia["receipts"][0]["expiry_verified"] is False
        # 未核实 → 不能算已使用
        assert jia["used"] is False
        assert jia["receipts"][0]["used"] is False
        assert rc.get_batch("R15")["remaining_qty"] == 0  # 唯一一份已被扣给甲

        # 2) 乙带齐材料、提交完整申请（含有效期核对），申请同一份量。
        yi = rc.create_application({
            "request_id": "yi-r15-01",
            "applicant": "乙",
            "batch_no": "R15",
            "qty": 1,
            "materials_complete": True,
            "auto_claim": True,
            "expiry_checked": True,
            "callback_id": "cb-yi-r15-1",
        })
        yi_app = yi["app_no"]
        assert yi["status"] == APP_SHORTAGE
        assert yi["granted"] is False
        assert yi["receipts"] == []
        assert yi["grant"]["reason"] == "insufficient_stock"
        assert yi["grant"]["next_action"] == "switch_batch"
        # 两个结果不能各承诺一份：R15 仍为 0，且只有甲一张 R15 回执。
        assert rc.get_batch("R15")["remaining_qty"] == 0
        r15_receipts = [r for r in rc.list_receipts() if r["batch_no"] == "R15"]
        assert [r["applicant"] for r in r15_receipts] == ["甲"]

        # 3) 凭原申请/幂等号能查明哪张单可领取、哪张该换批。
        jia_view = rc.query_by_request("jia-r15-01")
        assert jia_view["result"]["granted"] is True
        assert jia_view["result"]["receipt_no"] == jia_receipt
        yi_view = rc.query_by_request("yi-r15-01")
        assert yi_view["result"]["granted"] is False
        assert "更换批次" in yi_view["result"]["message"]

        # 4) 甲断线后继续补证：凭原回执补有效期核对（不换回执、不改快照）。
        verified = rc.verify_receipt_expiry(jia_receipt, {"verifier": "标定经办人"})
        assert verified["receipt_no"] == jia_receipt
        assert verified["expiry_verified"] is True
        assert verified["expiry_date"] == "2027-06-30"  # 仍是领取当时冻结值
        jia_after = rc.get_application(app_no=jia_app)
        assert jia_after["receipts"][0]["核对状态"] == "有效期已核对"

        # 5) 标定经办人建标定单并采用甲的原回执结账 → 标定已确认。
        cal = rc.create_calibration({
            "标定单号": "CAL-R15-2026-001",
            "溶液名称": "氢氧化钠标准溶液",
            "标定日期": "2026-12-04",
            "标定浓度": "0.1000 mol/L",
            "负责人": "标定经办人",
            "app_no": jia_app,
        })
        cal_id = cal["id"]
        settled = rc.adopt_receipt(cal_id, jia_receipt, {"operator": "标定经办人"})
        assert settled["status"] == "已确认"
        assert settled["对账状态"] == "已计入标定（已结账）"
        assert settled["回执有效期"] == "2027-06-30"
        assert settled["adopted_receipt"]["expiry_date"] == "2027-06-30"

        # 未核实清单口径：此时甲在标定领用清单中为已结账/已使用。
        clist = {row["回执号"]: row for row in rc.calibration_list()}
        assert clist[jia_receipt]["对账状态"] == "已计入标定（已结账）"
        assert clist[jia_receipt]["已使用"] is True
        assert clist[jia_receipt]["标定单号"] == "CAL-R15-2026-001"

        # 6) 后来修订 R15 批次有效期；已确认标定仍打开当时采用的回执。
        rc.revise_batch_expiry("R15", {"expiry_date": "2028-01-15", "reason": "有效期复核延长"})
        assert rc.get_batch("R15")["expiry_date"] == "2028-01-15"  # 台账当前值已改
        cal_opened = rc.get_calibration(cal_id)
        assert cal_opened["回执有效期"] == "2027-06-30"            # 标定单保存快照
        assert cal_opened["adopted_receipt"]["expiry_date"] == "2027-06-30"
        receipt_opened = rc.get_receipt(jia_receipt)
        assert receipt_opened["expiry_date"] == "2027-06-30"      # 原回执快照不变

        # 7) 中断获领方（甲）的回包并重投一次：幂等返回原回执，余量不再扣。
        before = rc.get_batch("R15")["remaining_qty"]
        retry = rc.record_collection({
            "app_no": jia_app, "callback_id": "cb-jia-r15-1",
            "batch_no": "R15", "qty": 1, "expiry_checked": False,
        })
        assert retry["replayed"] is True
        assert retry["receipt"]["receipt_no"] == jia_receipt
        assert rc.get_batch("R15")["remaining_qty"] == before == 0
        # 再用通用 receive 路径（不带回包号）重试，仍然是同一张回执。
        retry2 = rc.record_collection({"app_no": jia_app})
        assert retry2["replayed"] is True
        assert retry2["receipt"]["receipt_no"] == jia_receipt
        assert rc.get_batch("R15")["remaining_qty"] == 0
        # 凭原申请仍能查到实际领取结果。
        assert rc.query_by_request("jia-r15-01")["result"]["receipt_no"] == jia_receipt

        # 8) 未领方（乙）在原申请上更换批次到 R16 并领取；原单号/幂等号不变。
        switched = rc.switch_batch(yi_app, "R16", {
            "expiry_checked": True, "verifier": "标定经办人",
            "reason": "R15 唯一份额已由甲方领取",
        })
        assert switched["app_no"] == yi_app
        assert switched["request_id"] == "yi-r15-01"
        assert switched["status"] == APP_GRANTED
        yi_receipt = switched["receipt_no"]
        assert yi_receipt is not None
        yi_rcv = rc.get_receipt(yi_receipt)
        assert yi_rcv["batch_no"] == "R16"
        assert yi_rcv["expiry_date"] == "2027-12-31"  # 新批次当时有效期快照
        assert rc.get_batch("R16")["remaining_qty"] == 1  # 2 - 1

        # 换批轨迹完整保留：创建 → 缺量 → 换批 → 领取。
        yi_history = rc.query_by_request("yi-r15-01")
        kinds = [e["kind"] for e in yi_history["events"]]
        assert kinds == ["application_created", "shortage", "batch_switched", "collection_received"]
        assert yi_history["result"]["granted"] is True
        assert yi_history["result"]["receipt_no"] == yi_receipt
        # 原结果里仍能看到 R15 缺量记录。
        shortage_event = next(e for e in yi_history["events"] if e["kind"] == "shortage")
        assert shortage_event["detail"]["available"] == 0

        # 9) 最终台账与清单：R15 扣 1 次（甲），R16 扣 1 次（乙），无超扣。
        ledger = {b["batch_no"]: b["remaining_qty"] for b in rc.list_batches()}
        assert ledger == {"R15": 0, "R16": 1}
        all_receipts = rc.list_receipts()
        assert sum(r["qty"] for r in all_receipts) == 2
        assert {(r["applicant"], r["batch_no"]) for r in all_receipts} == {("甲", "R15"), ("乙", "R16")}

        # 10) 同一 request_id 重复提交申请 → 返回原申请，不新建、不重复扣量。
        dup = rc.create_application({"request_id": "jia-r15-01", "申请人": "甲", "批次编号": "R15", "数量": 1})
        assert dup["app_no"] == jia_app
        assert dup.get("replayed") is True
        assert rc.get_batch("R15")["remaining_qty"] == 0

    def test_unverified_receipt_cannot_settle(self):
        setup_r15()
        jia = rc.create_application({
            "request_id": "jia-unverified", "申请人": "甲", "批次编号": "R15",
            "auto_claim": True, "expiry_checked": False,
        })
        cal = rc.create_calibration({
            "标定单号": "CAL-GUARD-1", "溶液名称": "待核对溶液",
            "标定日期": "2026-12-04", "标定浓度": "0.1",
        })
        with pytest.raises(ReconValidation):
            rc.adopt_receipt(cal["id"], jia["receipt_no"])
        # 清单口径：未核实行不是已使用。
        row = next(r for r in rc.calibration_list() if r["receipt_no"] == jia["receipt_no"])
        assert row["已使用"] is False
        assert row["对账状态"] == "凭证待有效期核对"

    def test_duplicate_callback_id_conflicts_across_apps(self):
        setup_r15()
        a = rc.create_application({"request_id": "req-a", "申请人": "甲", "批次编号": "R15",
                                  "auto_claim": False})
        b = rc.create_application({"request_id": "req-b", "申请人": "乙", "批次编号": "R16",
                                    "auto_claim": False})
        rc.record_collection({"app_no": a["app_no"], "callback_id": "shared-cb",
                             "batch_no": "R15", "expiry_checked": False})
        with pytest.raises(ReconConflict):
            rc.record_collection({"app_no": b["app_no"], "callback_id": "shared-cb",
                                  "batch_no": "R16"})


class TestConcurrency:
    def test_concurrent_submissions_only_one_portion(self):
        setup_r15()
        # 使用两个独立服务实例（各自进程内锁），让竞争落到 SQLite 条件扣量上。
        other = ReconciliationService(db_path=rc.path)
        barrier = threading.Barrier(2)
        outcomes: list[dict] = []
        lock = threading.Lock()

        def submit(service: ReconciliationService, request_id: str, applicant: str):
            barrier.wait()
            result = service.create_application({
                "request_id": request_id,
                "申请人": applicant,
                "批次编号": "R15",
                "数量": 1,
                "auto_claim": True,
                "expiry_checked": True,
            })
            with lock:
                outcomes.append(result)

        with ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(submit, rc, "concurrent-jia", "甲")
            f2 = pool.submit(submit, other, "concurrent-yi", "乙")
            f1.result(timeout=30)
            f2.result(timeout=30)

        granted = [o for o in outcomes if o.get("granted")]
        shortage = [o for o in outcomes if not o.get("granted")]
        assert len(outcomes) == 2
        assert len(granted) == 1
        assert len(shortage) == 1
        assert shortage[0]["status"] == APP_SHORTAGE
        assert rc.get_batch("R15")["remaining_qty"] == 0
        r15_receipts = [r for r in rc.list_receipts() if r["batch_no"] == "R15"]
        assert len(r15_receipts) == 1
        assert r15_receipts[0]["qty"] == 1
        # 两张申请单都真实存在且互不相同。
        apps = rc.list_applications()
        concurrent_apps = [a for a in apps if a["request_id"] in ("concurrent-jia", "concurrent-yi")]
        assert len({a["app_no"] for a in concurrent_apps}) == 2


class TestGenericResourceAdapter:
    def test_generic_list_create_action_flow(self):
        setup_r15()
        # 通用资源路由 GET /api/reconciliation
        items, total = rc.list_entries(page=1, size=5)
        assert total == 0 and items == []
        # 通用 POST /api/reconciliation（values 中文字段）
        entry, missing = rc.create_entry({
            "申请人": "甲", "批次编号": "R15", "数量": 1,
            "有效期核对": False,
        })
        assert missing == [] and entry is not None
        assert entry["status"] == APP_GRANTED
        entry_id = entry["id"]
        # 通用动作：补有效期核对（extra 携带参数）
        result, msg = rc.run_action(entry_id, "补有效期核对", {"verifier": "经办人"})
        assert result is not None and "有效期核对" in msg
        assert result["receipts"][0]["expiry_verified"] is True
        # 通用动作：对缺量申请换批次（extra.batch_no 透传）
        entry2, _ = rc.create_entry({"申请人": "乙", "批次编号": "R15", "数量": 1})
        assert entry2["status"] == APP_SHORTAGE
        switched, msg2 = rc.run_action(entry2["id"], "更换批次", {"batch_no": "R16"})
        assert switched is not None and switched["status"] == APP_GRANTED
        assert "R16" in msg2 or switched["batch_no"] == "R16"
        # 未知动作 / 不存在 id
        assert rc.run_action(999999, "登记领件")[0] is None
        bad, _ = rc.run_action(entry_id, "不存在的动作")
        assert bad is None

    def test_snapshot_contract(self):
        snap = rc.domain_snapshot()
        assert snap["module"] == "reconciliation"
        assert "count" in snap and "by_status" in snap


class TestRouterFunctions:
    """直接调用路由处理函数（无需 httpx/TestClient），验证别名与错误响应。"""

    def test_router_endpoints_and_aliases(self):
        from app.routers.reconciliation import (
            calibration_list as ep_list,
            create_application as ep_create,
            create_batch as ep_batch,
            get_receipt as ep_receipt,
            query_by_request as ep_query,
        )

        resp = ep_batch({"batch_no": "R77", "有效期至": "2027-03-03", "remaining_qty": 1})
        assert resp["ok"] is True and resp["remaining_qty"] == 1

        created = ep_create({"request_id": "ep-jia", "申请人": "甲", "批次编号": "R77",
                             "auto_claim": True, "expiry_checked": False})
        assert created["ok"] is True and created["granted"] is True
        rcv_no = created["receipt_no"]

        queried = ep_query("ep-jia")
        assert queried["ok"] is True and queried["result"]["receipt_no"] == rcv_no

        receipt_resp = ep_receipt(rcv_no)
        assert receipt_resp["ok"] is True and receipt_resp["expiry_date"] == "2027-03-03"

        listing = ep_list()
        assert listing["total"] >= 1 and listing["items"][0]["回执号"]

        # 错误路径返回 JSONResponse 而非抛异常
        missing = ep_receipt("NO-SUCH-RECEIPT")
        assert getattr(missing, "status_code", None) == 404
        bad_create = ep_create({"申请人": " nobody "})
        assert getattr(bad_create, "status_code", None) == 400


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
