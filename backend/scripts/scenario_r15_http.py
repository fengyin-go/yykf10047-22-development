#!/usr/bin/env python3
"""R15 批次领用对账端到端验收脚本（仅用标准库，对运行中的后端发 HTTP 请求）。

用法：
    cd backend
    WORKBENCH_DB=/tmp/r15-demo.sqlite3 ./run.sh &     # 或 make backend
    python3 scripts/scenario_r15_http.py                 # 默认打 http://127.0.0.1:8000
    python3 scripts/scenario_r15_http.py --base-url http://127.0.0.1:8000

脚本按题述顺序复现：
  R15 余量 1 → 甲的未核完整领件先到 → 乙提交完整申请 → 甲补有效期核对 →
  标定单采用原回执并确认 → 修订 R15 有效期后回执快照不变 →
  获领方回包中断重投不二次扣量 → 乙未领方在原申请换批 R16 并可查原结果 →
  另起并发双提交验证只有一份量被承诺。
注意：固定使用 jia-r15-01 / yi-r15-01 等幂等号，建议对全新数据库运行一次。
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PASS = 0
FAIL = 0


def check(name: str, condition: bool, detail: str = "") -> None:
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  ✅ {name}" + (f" — {detail}" if detail else ""))
    else:
        FAIL += 1
        print(f"  ❌ {name}" + (f" — {detail}" if detail else ""))


def call(base: str, method: str, path: str, body: dict | None = None,
         timeout: float = 20) -> dict:
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = Request(base.rstrip("/") + path, data=data, method=method,
                  headers={"Content-Type": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace")
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            payload = {"detail": raw}
        payload["_http_status"] = exc.code
        return payload
    except URLError as exc:
        raise SystemExit(f"无法连接后端 {base}：{exc.reason}。请先启动 backend（./run.sh）。")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    base = args.base_url

    health = call(base, "GET", "/api/health")
    check("健康检查", health.get("ok") is True, f"modules={health.get('modules')}")

    print("\n[1] 置数：R15 仅剩 1 份（有效期 2027-06-30），R16 备用 2 份")
    call(base, "POST", "/api/reconciliation/batches", {
        "batch_no": "R15", "reagent_name": "R15标定试剂",
        "expiry_date": "2027-06-30", "total_qty": 1, "remaining_qty": 1,
    })
    call(base, "POST", "/api/reconciliation/batches", {
        "batch_no": "R16", "reagent_name": "R16换批试剂",
        "expiry_date": "2027-12-31", "total_qty": 2, "remaining_qty": 2,
    })
    batches = {b["batch_no"]: b for b in call(base, "GET", "/api/reconciliation/batches")["items"]}
    check("R15 余量=1", batches["R15"]["remaining_qty"] == 1, f"remaining={batches['R15']['remaining_qty']}")

    print("\n[2] 先收到甲的未核完整领件（缺有效期核对，回包号 cb-jia-1）")
    jia = call(base, "POST", "/api/reconciliation/applications", {
        "request_id": "jia-r15-01", "申请人": "甲", "批次编号": "R15", "数量": 1,
        "材料齐全": False, "auto_claim": True, "expiry_checked": False,
        "callback_id": "cb-jia-1",
    })
    jia_app, jia_rcv = jia.get("app_no"), jia.get("receipt_no")
    check("甲申请已领取 R15", jia.get("granted") is True and jia["status"] == "已领取",
          f"app={jia_app} receipt={jia_rcv}")
    check("甲回执缺有效期核对", jia["receipts"][0]["expiry_verified"] is False)
    check("未核实申请不显示为已使用", jia.get("used") is False)
    check("R15 唯一一份已扣给甲",
          call(base, "GET", "/api/reconciliation/batches")["items"] and
          {b["batch_no"]: b["remaining_qty"] for b in call(base, "GET", "/api/reconciliation/batches")["items"]}["R15"] == 0)

    print("\n[3] 乙带齐材料提交完整申请，同领 R15 一份")
    yi = call(base, "POST", "/api/reconciliation/applications", {
        "request_id": "yi-r15-01", "applicant": "乙", "batch_no": "R15", "qty": 1,
        "materials_complete": True, "auto_claim": True, "expiry_checked": True,
        "callback_id": "cb-yi-1",
    })
    yi_app = yi.get("app_no")
    check("乙未获 R15（缺量待换批）", yi.get("granted") is False and yi["status"] == "缺量待换批",
          yi.get("grant", {}).get("reason", ""))
    check("乙没有 R15 回执", yi.get("receipts") == [])
    r15_receipts = [r for r in call(base, "GET", "/api/reconciliation/receipts?batch_no=R15")["items"]]
    check("R15 只有甲一张回执（两个结果不各承诺一份）",
          len(r15_receipts) == 1 and r15_receipts[0]["applicant"] == "甲",
          f"receipts={[r['receipt_no'] for r in r15_receipts]}")

    print("\n[4] 凭原申请查明可领取/换批结果（断线后查询）")
    qj = call(base, "GET", "/api/reconciliation/applications/by-request/jia-r15-01")
    qy = call(base, "GET", "/api/reconciliation/applications/by-request/yi-r15-01")
    check("甲原申请可查实际领取结果", qj["result"]["granted"] is True and qj["result"]["receipt_no"] == jia_rcv)
    check("乙原申请提示换批", qy["result"]["granted"] is False and "更换批次" in qy["result"]["message"])

    print("\n[5] 甲凭原回执补上有效期核对")
    v = call(base, "POST", f"/api/reconciliation/applications/{jia_app}/verify-expiry",
             {"verifier": "标定经办人"})
    check("原回执完成有效期核对", v.get("receipt", {}).get("expiry_verified") is True,
          f"状态={v.get('receipt', {}).get('核对状态')}")
    check("核对不改写回执冻结有效期", v.get("expiry_date") == "2027-06-30")

    print("\n[6] 标定经办人建标定单并采用甲的原回执结账")
    cal = call(base, "POST", "/api/reconciliation/calibrations", {
        "标定单号": "CAL-R15-HTTP-1", "溶液名称": "盐酸标准溶液",
        "标定日期": "2026-12-04", "标定浓度": "0.1000 mol/L",
        "负责人": "标定经办人", "app_no": jia_app,
    })
    cal_id = cal.get("id")
    adopted = call(base, "POST", f"/api/reconciliation/calibrations/{cal_id}/adopt-receipt",
                   {"receipt_no": jia_rcv})
    check("标定单已确认并采用回执", adopted.get("ok") is True and adopted["item"]["status"] == "已确认",
          adopted.get("message", "")[:60])
    clist = {r["回执号"]: r for r in call(base, "GET", "/api/reconciliation/calibration-list")["items"]}
    check("标定领用清单同步为已结账/已使用",
          clist[jia_rcv]["对账状态"] == "已计入标定（已结账）" and clist[jia_rcv]["已使用"] is True)

    print("\n[7] 修订 R15 批次有效期 → 已确认标定仍打开当时回执")
    call(base, "POST", "/api/reconciliation/batches/R15/revise-expiry",
         {"有效期至": "2028-01-15", "reason": "有效期复核延长"})
    cal_opened = call(base, "GET", f"/api/reconciliation/calibrations/{cal_id}")
    rcv_opened = call(base, "GET", f"/api/reconciliation/receipts/{jia_rcv}")
    check("台账当前有效期已修订",
          {b["batch_no"]: b for b in call(base, "GET", "/api/reconciliation/batches")["items"]}["R15"]["expiry_date"] == "2028-01-15")
    check("标定单仍保存采用时快照 2027-06-30", cal_opened["item"]["回执有效期"] == "2027-06-30")
    check("原回执回查仍是当时批次/有效期 R15 / 2027-06-30",
          rcv_opened["batch_no"] == "R15" and rcv_opened["expiry_date"] == "2027-06-30")

    print("\n[8] 中断获领方回包并重投一次：幂等、余量不再扣")
    before = {b["batch_no"]: b["remaining_qty"] for b in call(base, "GET", "/api/reconciliation/batches")["items"]}["R15"]
    retry = call(base, "POST", "/api/reconciliation/callbacks", {
        "app_no": jia_app, "callback_id": "cb-jia-1", "batch_no": "R15", "qty": 1,
    })
    after = {b["batch_no"]: b["remaining_qty"] for b in call(base, "GET", "/api/reconciliation/batches")["items"]}["R15"]
    check("重投返回同一回执且标记 replayed",
          retry.get("replayed") is True and retry["receipt"]["receipt_no"] == jia_rcv)
    check(f"R15 余量未二次扣减（{before}→{after}）", before == after == 0)
    check("重投后凭原申请仍查到原结果",
          call(base, "GET", "/api/reconciliation/applications/by-request/jia-r15-01")["result"]["receipt_no"] == jia_rcv)

    print("\n[9] 未领方乙在原申请上换批 R16，仍可看原结果")
    sw = call(base, "POST", f"/api/reconciliation/applications/{yi_app}/switch-batch",
              {"batch_no": "R16", "expiry_checked": True, "reason": "R15 已由甲方领取"})
    yi_rcv = sw.get("receipt_no")
    check("乙原申请单号不变并领取 R16",
          sw.get("app_no") == yi_app and sw.get("granted") is True and bool(yi_rcv),
          f"receipt={yi_rcv}")
    yi_rcv_view = call(base, "GET", f"/api/reconciliation/receipts/{yi_rcv}")
    check("乙回执冻结 R16 / 2027-12-31",
          yi_rcv_view["batch_no"] == "R16" and yi_rcv_view["expiry_date"] == "2027-12-31")
    yi_hist = call(base, "GET", "/api/reconciliation/applications/by-request/yi-r15-01")
    kinds = [e["kind"] for e in yi_hist["events"]]
    check("原申请保留 缺量→换批→领取 轨迹",
          kinds == ["application_created", "shortage", "batch_switched", "collection_received"], str(kinds))
    ledger = {b["batch_no"]: b["remaining_qty"] for b in call(base, "GET", "/api/reconciliation/batches")["items"]}
    check("最终台账 R15=0、R16=1", ledger == {"R15": 0, "R16": 1}, str(ledger))

    print("\n[10] 真实 HTTP 并发：R15C 仅 1 份，两个线程同时提交")
    call(base, "POST", "/api/reconciliation/batches", {
        "batch_no": "R15C", "expiry_date": "2027-06-30", "total_qty": 1, "remaining_qty": 1,
    })
    barrier = threading.Barrier(2)
    concurrent_out: list[dict] = []

    def fire(request_id: str, applicant: str) -> None:
        barrier.wait()
        concurrent_out.append(call(base, "POST", "/api/reconciliation/applications", {
            "request_id": request_id, "申请人": applicant, "批次编号": "R15C",
            "数量": 1, "auto_claim": True, "expiry_checked": True,
        }))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(fire, "conc-http-jia", "甲")
        f2 = pool.submit(fire, "conc-http-yi", "乙")
        f1.result(); f2.result()
    granted_n = sum(1 for o in concurrent_out if o.get("granted"))
    check("并发两份申请只有一份获领", len(concurrent_out) == 2 and granted_n == 1,
          f"granted={granted_n}")
    r15c = {b["batch_no"]: b["remaining_qty"] for b in call(base, "GET", "/api/reconciliation/batches")["items"]}["R15C"]
    check("并发后 R15C 余量=0", r15c == 0, f"remaining={r15c}")

    print(f"\n结果：{PASS} 通过，{FAIL} 失败")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
