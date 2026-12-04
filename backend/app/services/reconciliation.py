"""批次领用对账领域服务：试剂剩余台账 ↔ 领用申请/领取回执 ↔ 溶液标定单。

业务背景（R15 场景）：
- 试剂批次（如 R15）在“试剂剩余台账”中维护可领份数；
- 标定经办人凭“领用申请”领取批次，领取时生成不可改写的“领取回执”，
  回执冻结当时的批次号与有效期；回执可能只收了一半（缺有效期核对），
  未完成有效期核对的回执不能计入标定已使用、不能用于结账；
- 回包（领取结果回调）断线重投必须幂等：凭 callback_id / 原申请查到同一张回执，
  余量不得二次扣减；
- 批次余量不足时，在原申请单号上更换批次，申请历史保留缺量与换批轨迹；
- 批次有效期后来修订只改台账当前值，已确认标定采用的回执仍保留当时快照。

并发安全：所有余量扣减都在单个 SQLite 写事务内用条件 UPDATE 完成
（``UPDATE ... WHERE remaining_qty >= ?`` 并检查 rowcount），
进程内再加一把锁串行化，跨进程由 SQLite ``BEGIN IMMEDIATE`` + busy_timeout 兜底。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import uuid
from contextlib import closing
from datetime import datetime
from typing import Any

from app.store import store


class ReconError(Exception):
    """对账业务错误；status 决定 HTTP 状态码。"""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


class ReconNotFound(ReconError):
    def __init__(self, message: str):
        super().__init__(message, 404)


class ReconConflict(ReconError):
    def __init__(self, message: str):
        super().__init__(message, 409)


# ---- 状态词汇（界面与接口共用中文状态） -------------------------------------

APP_PENDING = "待办理"
APP_SHORTAGE = "缺量待换批"
APP_GRANTED = "已领取"
APP_SETTLED = "已结账"

RECEIPT_PENDING_CHECK = "待有效期核对"
RECEIPT_CHECKED = "有效期已核对"

RECON_PENDING = "凭证待有效期核对"
RECON_READY = "已核对待结账"
RECON_SETTLED = "已计入标定（已结账）"


def now_text() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_text() -> str:
    return datetime.now().strftime("%Y-%m-%d")


def as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if value is None:
        return False
    text = str(value).strip().lower()
    return text in {"1", "true", "yes", "y", "on", "是", "已核对", "已验证", "完整", "齐全", "true"}


def as_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    match = re.search(r"-?\d+", str(value))
    return int(match.group(0)) if match else default


def pick(data: dict[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    """按候选键名取值，兼容中英文/驼峰/下划线以及大小写差异。"""
    if not isinstance(data, dict):
        return default
    for name in names:
        if name in data and data[name] not in (None, ""):
            return data[name]
    lowered = {str(k).strip().casefold(): v for k, v in data.items()}
    for name in names:
        key = name.strip().casefold()
        if key in lowered and lowered[key] not in (None, ""):
            return lowered[key]
    return default


def unwrap_payload(values: Any) -> dict[str, Any]:
    """容忍通用资源接口的 ``{"values": {...}}`` 信封；扁平请求原样返回。"""
    if not isinstance(values, dict):
        return {}
    inner = values.get("values")
    if isinstance(inner, dict) and inner:
        merged = dict(inner)
        for key, val in values.items():
            if key != "values" and val is not None:
                merged[key] = val
        return merged
    return values


class ReconciliationService:
    """批次领用对账的全部领域逻辑；不依赖 FastAPI，可直接在测试/脚本中调用。"""

    MODULE = "reconciliation"
    ENTITY = "批次领用对账"

    # 供通用资源路由（/api/reconciliation）复用的字段与状态。
    LIST_FIELDS = [
        "申请单号", "幂等请求号", "申请人", "申请批次", "当前批次",
        "数量", "材料齐全", "状态", "关联标定单", "领取回执", "创建时间", "附注",
    ]
    REQUIRED_FIELDS = ["申请人", "批次编号"]
    STATUS_ORDER = [APP_PENDING, APP_SHORTAGE, APP_GRANTED, APP_SETTLED]
    ACTION_RULES: dict[str, str] = {}
    NEGATIVE_ACTIONS: list[str] = []

    def __init__(self, db_path: str | None = None) -> None:
        self.path = db_path or str(store.path)
        self._lock = threading.RLock()
        self._init_schema()
        self.bootstrap_demo()

    # ------------------------------------------------------------------ 存储
    def _connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15, check_same_thread=False)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=15000")
        db.execute("PRAGMA journal_mode=WAL")
        return db

    def _init_schema(self) -> None:
        with self._lock, closing(self._connect()) as db:
            db.executescript(
                """
                CREATE TABLE IF NOT EXISTS rc_batch (
                    batch_no TEXT PRIMARY KEY,
                    reagent_name TEXT NOT NULL DEFAULT '',
                    expiry_date TEXT NOT NULL DEFAULT '',
                    total_qty INTEGER NOT NULL DEFAULT 0,
                    remaining_qty INTEGER NOT NULL DEFAULT 0,
                    unit TEXT NOT NULL DEFAULT '份',
                    remark TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rc_application (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_no TEXT NOT NULL UNIQUE,
                    request_id TEXT NOT NULL UNIQUE,
                    applicant TEXT NOT NULL,
                    materials_complete INTEGER NOT NULL DEFAULT 0,
                    original_batch_no TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    qty INTEGER NOT NULL DEFAULT 1,
                    calibration_no TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL,
                    remark TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rc_receipt (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    receipt_no TEXT NOT NULL UNIQUE,
                    app_no TEXT NOT NULL,
                    request_id TEXT NOT NULL,
                    applicant TEXT NOT NULL,
                    batch_no TEXT NOT NULL,
                    reagent_name TEXT NOT NULL DEFAULT '',
                    expiry_date TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 1,
                    stock_after INTEGER NOT NULL DEFAULT 0,
                    expiry_verified INTEGER NOT NULL DEFAULT 0,
                    expiry_verified_at TEXT,
                    expiry_verifier TEXT NOT NULL DEFAULT '',
                    callback_id TEXT NOT NULL DEFAULT '',
                    adopted_cal_id INTEGER,
                    adopted_cal_no TEXT NOT NULL DEFAULT '',
                    settled_at TEXT,
                    issued_at TEXT NOT NULL
                );
                CREATE UNIQUE INDEX IF NOT EXISTS idx_rc_receipt_callback
                    ON rc_receipt(callback_id) WHERE callback_id <> '';
                CREATE INDEX IF NOT EXISTS idx_rc_receipt_app ON rc_receipt(app_no);
                CREATE INDEX IF NOT EXISTS idx_rc_receipt_batch ON rc_receipt(batch_no);
                CREATE TABLE IF NOT EXISTS rc_event (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    app_no TEXT NOT NULL DEFAULT '',
                    batch_no TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL,
                    detail TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rc_event_app ON rc_event(app_no);
                """
            )
            db.commit()

    def bootstrap_demo(self) -> None:
        """首次初始化时放入题述 R15（仅剩 1 份）与可换批的 R16，便于页面直接演示。"""
        with self._lock, closing(self._connect()) as db:
            count = db.execute("SELECT COUNT(*) AS n FROM rc_batch").fetchone()["n"]
            if count:
                return
            ts = now_text()
            demo_batches = [
                ("R15", "标定用基准试剂 R15", "2027-06-30", 1, 1, "份",
                 "题述场景批次：只剩一份可领", ts, ts),
                ("R16", "标定用基准试剂 R16（换批备用）", "2027-12-31", 4, 4, "份",
                 "缺量时可在原申请上更换到该批次", ts, ts),
            ]
            db.executemany(
                """INSERT INTO rc_batch
                   (batch_no, reagent_name, expiry_date, total_qty, remaining_qty,
                    unit, remark, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                demo_batches,
            )
            # 同步镜像到通用 reagent 模块，试剂配制页常规清单也能看到 R15/R16。
            for row in demo_batches:
                batch = {
                    "batch_no": row[0], "reagent_name": row[1], "expiry_date": row[2],
                    "total_qty": row[3], "remaining_qty": row[4], "unit": row[5],
                    "remark": row[6], "created_at": row[7], "updated_at": row[8],
                }
                self._mirror_reagent_batch(db, batch)
            db.commit()

    def reset(self) -> None:
        """清空对账域数据与本服务镜像到 reagent/solution 模块的记录（测试用）。"""
        with self._lock, closing(self._connect()) as db:
            for table in ("rc_event", "rc_receipt", "rc_application", "rc_batch"):
                db.execute(f"DELETE FROM {table}")
            for module in ("reagent", "solution"):
                rows = self._module_rows(db, module)
                kept = [r for r in rows if not r.get("对账同步")]
                if len(kept) != len(rows):
                    self._save_module_rows(db, module, kept)
            db.commit()
        self.bootstrap_demo()

    # ----------------------------------------------------------- 通用模块适配
    def list_entries(self, *, filters: dict[str, str] | None = None,
                     keyword: str | None = None, status: str | None = None,
                     page: int = 1, size: int = 20) -> tuple[list[dict[str, Any]], int]:
        apps = self.list_applications(filters=filters, keyword=keyword, status=status)
        total = len(apps)
        start = (page - 1) * size
        return apps[start:start + size], total

    def get_entry(self, entry_id: int) -> dict[str, Any] | None:
        return self.get_application(id=entry_id)

    def create_entry(self, values: dict[str, Any]) -> tuple[dict[str, Any] | None, list[str]]:
        missing = [
            field for field in self.REQUIRED_FIELDS
            if not str(pick(values, ("申请人", "applicant", "领用人", "申报人")) or "").strip()
            and field == "申请人"
        ]
        if not str(pick(values, ("批次编号", "batch_no", "批次号", "batch")) or "").strip():
            missing.append("批次编号")
        if missing:
            return None, missing
        try:
            app = self.create_application(values)
            return app, []
        except ReconError as exc:
            return None, [exc.message]

    def run_action(self, entry_id: int, action: str,
                   extra: dict[str, Any] | None = None) -> tuple[dict[str, Any] | None, str]:
        extra = dict(extra or {})
        # 兼容把动作参数放在 {"values": {...}} 里的通用调用。
        nested = extra.get("values")
        if isinstance(nested, dict) and nested:
            merged = dict(nested)
            for key, val in extra.items():
                if key != "values" and val is not None:
                    merged.setdefault(key, val)
            extra = merged
        app = self.get_application(id=entry_id)
        if app is None:
            return None, f"{self.ENTITY} {entry_id} 不存在或已归档"
        app_no = app["app_no"]
        try:
            if action in ("登记领件", "领件登记", "领取回包", "回包上报", "回包", "登记回执", "receive", "callback"):
                payload = dict(extra)
                payload.setdefault("app_no", app_no)
                result = self.record_collection(payload)
                return result.get("application") or app, result["message"]
            if action in ("补有效期核对", "有效期核对", "核对有效期", "确认有效期", "verify_expiry"):
                receipt_no = extra.get("receipt_no") or extra.get("回执号") or (
                    app["receipts"][0]["receipt_no"] if app.get("receipts") else None)
                if not receipt_no:
                    return None, "该申请还没有领取回执，无法补有效期核对"
                receipt = self.verify_receipt_expiry(receipt_no, extra)
                return self.get_application(app_no=app_no), f"回执 {receipt['receipt_no']} 已完成有效期核对"
            if action in ("更换批次", "换批", "切换批次", "switch_batch"):
                batch_no = pick(extra, ("batch_no", "批次编号", "新批次", "target_batch"), "")
                if not batch_no:
                    return None, "请提供要更换的批次编号"
                fresh = self.switch_batch(app_no, batch_no, extra)
                return fresh, fresh.get("message", f"申请 {app_no} 已更换批次到 {batch_no}")
            if action in ("回包重试", "重投回包", "重试回包", "retry_callback"):
                receipt = app["receipts"][0] if app.get("receipts") else None
                payload = {"app_no": app_no}
                if receipt and receipt.get("callback_id"):
                    payload["callback_id"] = receipt["callback_id"]
                result = self.record_collection(payload)
                return result.get("application") or app, result["message"]
            if action in ("采用回执结账", "标定结账", "回执结账", "adopt_receipt"):
                receipt_no = pick(extra, ("receipt_no", "回执号", "领用回执号"), "")
                cal_ref = pick(extra, ("calibration_no", "标定单号", "calibration_id", "solution_id"),
                                app.get("calibration_no") or None)
                if not receipt_no or not cal_ref:
                    return None, "结账需要标定单与回执编号"
                cal = self.adopt_receipt(cal_ref, receipt_no, extra)
                return cal, f"标定单 {cal.get('标定单号') or cal.get('id')} 已采用回执 {receipt_no} 结账"
            return None, f"动作「{action}」不属于{self.MODULE}可执行范围"
        except ReconError as exc:
            return None, exc.message

    # ----------------------------------------------------------- 模块 JSON 镜像
    @staticmethod
    def _module_rows(db: sqlite3.Connection, module: str) -> list[dict[str, Any]]:
        row = db.execute("SELECT records FROM modules WHERE name=?", (module,)).fetchone()
        return json.loads(row[0]) if row else []

    @staticmethod
    def _save_module_rows(db: sqlite3.Connection, module: str, rows: list[dict[str, Any]]) -> None:
        db.execute(
            "INSERT INTO modules(name, records) VALUES(?,?) "
            "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
            (module, json.dumps(rows, ensure_ascii=False)),
        )

    def _mirror_reagent_batch(self, db: sqlite3.Connection, batch: dict[str, Any]) -> None:
        """把批次台账同步成 reagent 模块的配制批次记录（试剂配制页通用清单可见）。"""
        rows = self._module_rows(db, "reagent")
        ts = now_text()
        existing = next((r for r in rows if str(r.get("批次编号")) == batch["batch_no"]), None)
        values = {
            "试剂名称": batch["reagent_name"] or batch["batch_no"],
            "配制日期": batch.get("created_at", "")[:10] or today_text(),
            "批次编号": batch["batch_no"],
            "有效期至": batch["expiry_date"],
            "负责人": batch.get("remark") and "批次台账" or "批次台账",
            "附注": f"批次领用对账同步：剩余 {batch['remaining_qty']}{batch['unit']}",
            "剩余可领": batch["remaining_qty"],
            "对账同步": True,
            "台账更新时间": ts,
        }
        if existing is None:
            next_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            entry = {"id": next_id, "status": "已确认", "pending": False, "abnormal": False}
            entry.update(values)
            rows.append(entry)
        else:
            existing.update(values)
        self._save_module_rows(db, "reagent", rows)

    # ------------------------------------------------------------------ 批次台账
    def list_batches(self, *, keyword: str | None = None) -> list[dict[str, Any]]:
        with closing(self._connect()) as db:
            sql = "SELECT * FROM rc_batch"
            params: list[Any] = []
            if keyword:
                sql += " WHERE batch_no LIKE ? OR reagent_name LIKE ?"
                params += [f"%{keyword}%", f"%{keyword}%"]
            sql += " ORDER BY batch_no"
            rows = [dict(r) for r in db.execute(sql, params).fetchall()]
        for row in rows:
            row["unit_label"] = row.get("unit") or "份"
            row["low_stock"] = row["remaining_qty"] <= 0
        return rows

    def get_batch(self, batch_no: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
            return dict(row) if row else None

    def register_batch(self, values: dict[str, Any]) -> dict[str, Any]:
        """登记/更新批次台账；显式给出余量时以给定值为准（测试置数与录入共用）。"""
        values = unwrap_payload(values)
        batch_no = str(pick(values, ("batch_no", "批次编号", "批次号", "batch"), "") or "").strip()
        if not batch_no:
            raise ReconError("缺少批次编号（batch_no / 批次编号）")
        reagent_name = str(pick(values, ("reagent_name", "试剂名称", "物料名称"), batch_no) or batch_no)
        expiry = str(pick(values, ("expiry_date", "expiry", "有效期至", "有效期", "到期日"), "") or "").strip()
        unit = str(pick(values, ("unit", "单位"), "份") or "份")
        remark = str(pick(values, ("remark", "备注", "附注"), "") or "")
        total = as_int(pick(values, ("total_qty", "quantity", "总量", "总份数", "数量_total")), default=0)
        remaining_raw = pick(values, ("remaining_qty", "remaining", "余量", "剩余", "剩余可领", "可领量", "stock"), None)
        remaining = as_int(remaining_raw, default=None) if remaining_raw not in (None, "") else None

        with self._lock, closing(self._connect()) as db, db:
            row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
            ts = now_text()
            if row is None:
                if remaining is None:
                    remaining = total
                total = total or remaining
                db.execute(
                    """INSERT INTO rc_batch
                       (batch_no, reagent_name, expiry_date, total_qty, remaining_qty,
                        unit, remark, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?)""",
                    (batch_no, reagent_name, expiry, total, remaining, unit, remark, ts, ts),
                )
            else:
                current = dict(row)
                if remaining is None:
                    remaining = current["remaining_qty"]
                if total == 0:
                    total = max(current["total_qty"], remaining)
                db.execute(
                    """UPDATE rc_batch SET reagent_name=?, expiry_date=?, total_qty=?,
                       remaining_qty=?, unit=?, remark=?, updated_at=?
                       WHERE batch_no=?""",
                    (reagent_name, expiry or current["expiry_date"], total, remaining,
                     unit, remark or current["remark"], ts, batch_no),
                )
            batch = dict(db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone())
            self._mirror_reagent_batch(db, batch)
            self._add_event(db, app_no="", batch_no=batch_no, kind="batch_registered",
                            detail={"batch": batch})
        return self._batch_view(batch)

    def revise_batch_expiry(self, batch_no: str, values: dict[str, Any] | str) -> dict[str, Any]:
        """修订批次当前有效期；已发放回执中的有效期快照保持不变。"""
        if isinstance(values, str):
            new_expiry, remark, operator = values, "", ""
        else:
            new_expiry = str(pick(values, ("expiry_date", "expiry", "有效期至", "新有效期", "有效期"), "") or "").strip()
            remark = str(pick(values, ("remark", "reason", "修订原因", "备注"), "") or "")
            operator = str(pick(values, ("operator", "operator_name", "修订人", "经办人"), "") or "")
        if not new_expiry:
            raise ReconError("缺少新的有效期（expiry_date / 有效期至）")
        with self._lock, closing(self._connect()) as db, db:
            row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
            if row is None:
                raise ReconNotFound(f"批次 {batch_no} 不在试剂剩余台账中")
            old_expiry = row["expiry_date"]
            ts = now_text()
            db.execute("UPDATE rc_batch SET expiry_date=?, updated_at=? WHERE batch_no=?",
                       (new_expiry, ts, batch_no))
            batch = dict(db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone())
            self._mirror_reagent_batch(db, batch)
            self._add_event(db, app_no="", batch_no=batch_no, kind="expiry_revised",
                            detail={"old_expiry": old_expiry, "new_expiry": new_expiry,
                                    "remark": remark, "operator": operator})
        view = self._batch_view(batch)
        view["old_expiry_date"] = old_expiry
        view["message"] = f"批次 {batch_no} 有效期已修订为 {new_expiry}；历史回执仍保留领取时的有效期快照"
        return view

    def adjust_stock(self, batch_no: str, values: dict[str, Any]) -> dict[str, Any]:
        """台账盘点调整：delta 增减或直接设置 remaining。"""
        with self._lock, closing(self._connect()) as db, db:
            row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
            if row is None:
                raise ReconNotFound(f"批次 {batch_no} 不在试剂剩余台账中")
            current = dict(row)
            remaining = None
            if pick(values, ("remaining_qty", "remaining", "余量", "剩余"), None) not in (None, ""):
                remaining = as_int(pick(values, ("remaining_qty", "remaining", "余量", "剩余")))
            elif pick(values, ("delta", "增减", "调整量"), None) not in (None, ""):
                remaining = max(0, current["remaining_qty"] + as_int(pick(values, ("delta", "增减", "调整量"))))
            if remaining is None:
                raise ReconError("需要提供 remaining（设置余量）或 delta（增减量）")
            ts = now_text()
            db.execute("UPDATE rc_batch SET remaining_qty=?, updated_at=? WHERE batch_no=?",
                       (remaining, ts, batch_no))
            batch = dict(db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone())
            self._mirror_reagent_batch(db, batch)
            self._add_event(db, app_no="", batch_no=batch_no, kind="stock_adjusted",
                            detail={"before": current["remaining_qty"], "after": remaining})
        return self._batch_view(batch)

    @staticmethod
    def _batch_view(batch: dict[str, Any]) -> dict[str, Any]:
        view = dict(batch)
        view["试剂名称"] = batch.get("reagent_name", "")
        view["批次编号"] = batch["batch_no"]
        view["有效期至"] = batch.get("expiry_date", "")
        view["总量"] = batch.get("total_qty", 0)
        view["剩余可领"] = batch.get("remaining_qty", 0)
        view["单位"] = batch.get("unit", "份")
        view["low_stock"] = batch.get("remaining_qty", 0) <= 0
        return view

    # ------------------------------------------------------------------ 申请
    def _add_event(self, db: sqlite3.Connection, *, app_no: str, batch_no: str,
                   kind: str, detail: dict[str, Any]) -> None:
        db.execute(
            "INSERT INTO rc_event(app_no, batch_no, kind, detail, created_at) VALUES (?,?,?,?,?)",
            (app_no, batch_no, kind, json.dumps(detail, ensure_ascii=False), now_text()),
        )

    def _event_dicts(self, db: sqlite3.Connection, app_no: str) -> list[dict[str, Any]]:
        rows = db.execute(
            "SELECT * FROM rc_event WHERE app_no=? ORDER BY id", (app_no,)
        ).fetchall()
        events = []
        for r in rows:
            item = dict(r)
            try:
                item["detail"] = json.loads(r["detail"] or "{}")
            except json.JSONDecodeError:
                item["detail"] = {}
            events.append(item)
        return events

    def _receipt_dict(self, row: sqlite3.Row | dict[str, Any],
                      events: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        r = dict(row)
        verified = bool(r.get("expiry_verified"))
        adopted = r.get("adopted_cal_id") is not None
        view = {
            **r,
            "receipt_no": r["receipt_no"],
            "回执号": r["receipt_no"],
            "app_no": r["app_no"],
            "申请单号": r["app_no"],
            "request_id": r["request_id"],
            "申请人": r["applicant"],
            "batch_no": r["batch_no"],
            "批次编号": r["batch_no"],
            "reagent_name": r.get("reagent_name", ""),
            "试剂名称": r.get("reagent_name", ""),
            "expiry_date": r.get("expiry_date", ""),
            "回执有效期": r.get("expiry_date", ""),  # 领取当时冻结的有效期快照
            "当时有效期": r.get("expiry_date", ""),
            "qty": r.get("qty", 1),
            "数量": r.get("qty", 1),
            "stock_after": r.get("stock_after", 0),
            "余量扣后": r.get("stock_after", 0),
            "expiry_verified": verified,
            "verified": verified,
            "有效期已核对": verified,
            "核对状态": RECEIPT_CHECKED if verified else RECEIPT_PENDING_CHECK,
            "expiry_verified_at": r.get("expiry_verified_at"),
            "expiry_verifier": r.get("expiry_verifier", ""),
            "callback_id": r.get("callback_id", ""),
            "adopted_cal_id": r.get("adopted_cal_id"),
            "adopted_cal_no": r.get("adopted_cal_no", ""),
            "settled_at": r.get("settled_at"),
            "adopted": adopted,
            "settled": adopted,
            # 未完成有效期核对的回执绝不能显示为已使用
            "used": verified and adopted,
            "已使用": verified and adopted,
            "can_settle": verified and not adopted,
            "issued_at": r.get("issued_at"),
        }
        if events is not None:
            view["events"] = events
        return view

    def _app_dict(self, db: sqlite3.Connection, row: sqlite3.Row | dict[str, Any]) -> dict[str, Any]:
        a = dict(row)
        receipt_rows = db.execute(
            "SELECT * FROM rc_receipt WHERE app_no=? ORDER BY id", (a["app_no"],)
        ).fetchall()
        receipts = [self._receipt_dict(r) for r in receipt_rows]
        events = self._event_dicts(db, a["app_no"])
        granted = bool(receipts)
        used = any(r["used"] for r in receipts)
        view = {
            **a,
            "id": a["id"],
            "app_no": a["app_no"],
            "申请单号": a["app_no"],
            "request_id": a["request_id"],
            "幂等请求号": a["request_id"],
            "applicant": a["applicant"],
            "申请人": a["applicant"],
            "materials_complete": bool(a["materials_complete"]),
            "材料齐全": bool(a["materials_complete"]),
            "original_batch_no": a["original_batch_no"],
            "申请批次": a["original_batch_no"],
            "batch_no": a["batch_no"],
            "当前批次": a["batch_no"],
            "qty": a["qty"],
            "数量": a["qty"],
            "calibration_no": a.get("calibration_no", ""),
            "关联标定单": a.get("calibration_no", ""),
            "status": a["status"],
            "状态": a["status"],
            "remark": a.get("remark", ""),
            "附注": a.get("remark", ""),
            "created_at": a.get("created_at"),
            "创建时间": a.get("created_at"),
            "updated_at": a.get("updated_at"),
            "receipts": receipts,
            "receipt": receipts[-1] if receipts else None,
            "回执": receipts[-1] if receipts else None,
            "receipt_no": receipts[-1]["receipt_no"] if receipts else "",
            "领取回执": receipts[-1]["receipt_no"] if receipts else "",
            "events": events,
            "granted": granted,
            "已领取": granted,
            "shortage": a["status"] == APP_SHORTAGE,
            "used": used,
            "已使用": used,
        }
        return view

    def list_applications(self, *, filters: dict[str, str] | None = None,
                          keyword: str | None = None, status: str | None = None) -> list[dict[str, Any]]:
        filters = filters or {}
        with closing(self._connect()) as db:
            sql = "SELECT * FROM rc_application WHERE 1=1"
            params: list[Any] = []
            eq_map = {
                "applicant": "applicant", "申请人": "applicant",
                "status": "status", "状态": "status",
                "batch_no": "batch_no", "当前批次": "batch_no",
                "request_id": "request_id", "幂等请求号": "request_id",
                "app_no": "app_no", "申请单号": "app_no",
                "calibration_no": "calibration_no", "关联标定单": "calibration_no",
            }
            for key, col in eq_map.items():
                if key in filters and str(filters[key]).strip():
                    sql += f" AND {col}=?"
                    params.append(str(filters[key]).strip())
            if status:
                sql += " AND status=?"
                params.append(status)
            if keyword:
                sql += (" AND (app_no LIKE ? OR request_id LIKE ? OR applicant LIKE ?"
                        " OR original_batch_no LIKE ? OR batch_no LIKE ?)")
                like = f"%{keyword}%"
                params += [like] * 5
            for field in ("申请人", "状态", "当前批次", "申请单号"):
                if field in filters and field not in eq_map:
                    pass
            sql += " ORDER BY id DESC"
            rows = db.execute(sql, params).fetchall()
            return [self._app_dict(db, r) for r in rows]

    def get_application(self, *, app_no: str | None = None, request_id: str | None = None,
                         id: int | str | None = None) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = None
            if app_no:
                row = db.execute("SELECT * FROM rc_application WHERE app_no=?", (app_no,)).fetchone()
            if row is None and request_id:
                row = db.execute("SELECT * FROM rc_application WHERE request_id=?", (request_id,)).fetchone()
            if row is None and id is not None:
                if isinstance(id, int) or str(id).isdigit():
                    row = db.execute("SELECT * FROM rc_application WHERE id=?", (int(id),)).fetchone()
                if row is None:
                    row = db.execute(
                        "SELECT * FROM rc_application WHERE app_no=? OR request_id=?",
                        (str(id), str(id)),
                    ).fetchone()
            if row is None:
                return None
            return self._app_dict(db, row)

    def query_by_request(self, request_id: str) -> dict[str, Any]:
        """回包断线重试后，凭原申请（幂等请求号/申请单号）查实际领取结果。"""
        app = self.get_application(request_id=request_id) or self.get_application(app_no=request_id)
        if app is None:
            raise ReconNotFound(f"查不到原申请：{request_id}")
        app["result"] = self._result_summary(app)
        return app

    @staticmethod
    def _result_summary(app: dict[str, Any]) -> dict[str, Any]:
        receipt = app.get("receipt")
        if receipt:
            return {
                "granted": True,
                "status": app["status"],
                "receipt_no": receipt["receipt_no"],
                "batch_no": receipt["batch_no"],
                "expiry_date": receipt["expiry_date"],
                "expiry_verified": receipt["expiry_verified"],
                "qty": receipt["qty"],
                "message": "原申请已有实际领取结果，重试返回同一回执",
            }
        if app["status"] == APP_SHORTAGE:
            return {
                "granted": False,
                "status": app["status"],
                "batch_no": app["batch_no"],
                "message": f"批次 {app['batch_no']} 可领份额不足，请在原申请上更换批次",
            }
        return {"granted": False, "status": app["status"], "message": "申请已受理，尚未领取"}

    def create_application(self, values: dict[str, Any]) -> dict[str, Any]:
        values = unwrap_payload(values)
        applicant = str(pick(values, ("applicant", "申请人", "领用人", "申报人"), "") or "").strip()
        batch_no = str(pick(values, ("batch_no", "批次编号", "批次号", "batch", "目标批次"), "") or "").strip()
        if not applicant:
            raise ReconError("缺少申请人（applicant / 申请人，如 甲、乙）")
        if not batch_no:
            raise ReconError("缺少申请批次（batch_no / 批次编号，如 R15）")
        qty = max(1, as_int(pick(values, ("qty", "quantity", "数量", "领用数量", "份数"), 1), 1))
        materials = as_bool(pick(values, ("materials_complete", "material_complete", "材料齐全", "带齐材料", "材料完整"), False))
        calibration_no = str(pick(values, ("calibration_no", "calibration_id", "标定单号", "关联标定单", "标定单"), "") or "").strip()
        remark = str(pick(values, ("remark", "备注", "附注"), "") or "")
        request_id = str(pick(values, ("request_id", "requestId", "idempotency_key", "idempotencyKey",
                                       "client_request_id", "申请单号", "幂等号", "幂等请求号"), "") or "").strip()
        auto_claim = as_bool(pick(values, ("auto_claim", "autoClaim", "claim", "immediate",
                                          "submit_and_receive", "提交即领取", "立即登记领件", "登记领件"), True))
        expiry_checked = as_bool(pick(values, ("expiry_checked", "expiry_verified", "expiryChecked",
                                               "expiry_confirmed", "有效期核对", "已核对有效期", "含有效期核对"), False))
        callback_id = str(pick(values, ("callback_id", "callbackId", "回包号", "回包ID", "回包编号"), "") or "").strip()

        with self._lock, closing(self._connect()) as db, db:
            if request_id:
                existing = db.execute(
                    "SELECT * FROM rc_application WHERE request_id=?", (request_id,)
                ).fetchone()
                if existing is not None:
                    app = self._app_dict(db, existing)
                    app["replayed"] = True
                    if auto_claim and not app["receipts"]:
                        grant = self._grant_locked(
                            db, app_no=app["app_no"], batch_no=batch_no or app["batch_no"],
                            qty=qty, expiry_checked=expiry_checked, callback_id=callback_id,
                            verifier="", values=values,
                        )
                        app = self._app_dict(db, db.execute(
                            "SELECT * FROM rc_application WHERE app_no=?", (app["app_no"],)).fetchone())
                        app["grant"] = grant
                        app.update({k: grant[k] for k in ("granted", "replayed") if k in grant})
                        app["receipt"] = grant.get("receipt") or app.get("receipt")
                    return app
            else:
                request_id = f"REQ-{uuid.uuid4().hex[:12].upper()}"

            batch = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
            if batch is None:
                raise ReconNotFound(f"批次 {batch_no} 不在试剂剩余台账中，请先登记批次或更换批次")

            cur = db.execute(
                """INSERT INTO rc_application
                   (app_no, request_id, applicant, materials_complete, original_batch_no,
                    batch_no, qty, calibration_no, status, remark, created_at, updated_at)
                   VALUES ('',?,?,?,?,?,?,?,?,?,?,?)""",
                (request_id, applicant, int(materials), batch_no, batch_no, qty,
                 calibration_no, APP_PENDING, remark, now_text(), now_text()),
            )
            app_id = cur.lastrowid
            app_no = f"LY-{app_id:06d}"
            db.execute("UPDATE rc_application SET app_no=? WHERE id=?", (app_no, app_id))
            self._add_event(db, app_no=app_no, batch_no=batch_no, kind="application_created",
                            detail={"applicant": applicant, "batch_no": batch_no, "qty": qty,
                                    "materials_complete": materials, "request_id": request_id,
                                    "calibration_no": calibration_no})
            app_row = db.execute("SELECT * FROM rc_application WHERE id=?", (app_id,)).fetchone()
            app = self._app_dict(db, app_row)

            grant: dict[str, Any] | None = None
            if auto_claim:
                grant = self._grant_locked(
                    db, app_no=app_no, batch_no=batch_no, qty=qty,
                    expiry_checked=expiry_checked, callback_id=callback_id,
                    verifier="", values=values,
                )
                app_row = db.execute("SELECT * FROM rc_application WHERE app_no=?", (app_no,)).fetchone()
                app = self._app_dict(db, app_row)
                app["grant"] = grant
                app["granted"] = grant["granted"]
                app["grant_replayed"] = grant["replayed"]
                if grant.get("receipt"):
                    app["receipt"] = grant["receipt"]
                    app["receipt_no"] = grant["receipt"]["receipt_no"]
            app["replayed"] = False
            return app

    # ------------------------------------------------------------- 领取/回包核心
    def record_collection(self, values: dict[str, Any]) -> dict[str, Any]:
        """登记领件凭证 / 处理领取回包（幂等）。

        同一申请只产生一张回执；同一 callback_id 重投返回原回执且不再扣量。
        库存不足时返回 ``granted=False`` 与缺量信息，不写回执、不扣余量。
        """
        app_ref = pick(values, ("app_no", "application_no", "申请单号", "application_id",
                                "app_id", "原申请", "request_id", "requestId", "id"), "")
        if not app_ref:
            raise ReconError("回包/领件登记需要 app_no（申请单号）或 request_id（原申请幂等号）")
        app = self.get_application(app_no=str(app_ref), request_id=str(app_ref),
                                   id=app_ref if str(app_ref).isdigit() else None)
        if app is None:
            raise ReconNotFound(f"原申请不存在：{app_ref}")

        batch_no = str(pick(values, ("batch_no", "批次编号", "领取批次", "actual_batch"), app["batch_no"]) or app["batch_no"]).strip()
        qty = as_int(pick(values, ("qty", "quantity", "数量", "领用数量"), app["qty"]), app["qty"])
        expiry_checked = as_bool(pick(values, ("expiry_checked", "expiry_verified", "expiryChecked",
                                               "有效期核对", "已核对有效期", "含有效期核对"), False))
        callback_id = str(pick(values, ("callback_id", "callbackId", "回包号", "回包ID", "回包编号",
                                        "idempotency_key", "Idempotency-Key"), "") or "").strip()
        verifier = str(pick(values, ("verifier", "expiry_verifier", "核对人", "有效期核对人", "经办人"), "") or "")

        with self._lock, closing(self._connect()) as db, db:
            result = self._grant_locked(
                db, app_no=app["app_no"], batch_no=batch_no, qty=qty,
                expiry_checked=expiry_checked, callback_id=callback_id,
                verifier=verifier, values=values,
            )
        result["application"] = self.get_application(app_no=app["app_no"])
        return result

    def _grant_locked(self, db: sqlite3.Connection, *, app_no: str, batch_no: str, qty: int,
                      expiry_checked: bool, callback_id: str, verifier: str,
                      values: dict[str, Any]) -> dict[str, Any]:
        """必须在持有 self._lock 与写事务的连接内调用；完成条件扣量与回执落库。"""
        app_row = db.execute("SELECT * FROM rc_application WHERE app_no=?", (app_no,)).fetchone()
        if app_row is None:
            raise ReconNotFound(f"申请 {app_no} 不存在")
        app = dict(app_row)

        # 1) 幂等：该申请已有回执 → 重放原结果，绝不二次扣量。
        existing = db.execute("SELECT * FROM rc_receipt WHERE app_no=? ORDER BY id LIMIT 1", (app_no,)).fetchone()
        if existing is not None:
            if callback_id and existing["callback_id"] and callback_id != existing["callback_id"]:
                raise ReconConflict(
                    f"申请 {app_no} 已生成回执 {existing['receipt_no']}，"
                    f"回包号不一致，拒绝重复领取")
            receipt = self._receipt_dict(existing)
            if callback_id and not existing["callback_id"]:
                db.execute("UPDATE rc_receipt SET callback_id=? WHERE id=?",
                           (callback_id, existing["id"]))
                receipt["callback_id"] = callback_id
            self._add_event(db, app_no=app_no, batch_no=existing["batch_no"],
                            kind="callback_retry",
                            detail={"receipt_no": existing["receipt_no"], "callback_id": callback_id,
                                    "message": "回包重投：返回原回执，余量未重复扣减"})
            return {
                "ok": True, "granted": True, "replayed": True,
                "reason": "idempotent_replay",
                "message": f"回包重投成功：原回执 {existing['receipt_no']} 已存在，余量未重复扣减",
                "receipt": receipt,
                "batch": self._batch_view(dict(db.execute(
                    "SELECT * FROM rc_batch WHERE batch_no=?", (existing["batch_no"],)).fetchone())),
            }

        # 2) callback_id 全局幂等（同一回包号不得落到别的申请）。
        if callback_id:
            dup = db.execute("SELECT * FROM rc_receipt WHERE callback_id=?", (callback_id,)).fetchone()
            if dup is not None:
                if dup["app_no"] != app_no:
                    raise ReconConflict(f"回包号 {callback_id} 已用于申请 {dup['app_no']}")
                receipt = self._receipt_dict(dup)
                return {
                    "ok": True, "granted": True, "replayed": True,
                    "reason": "callback_id_replay",
                    "message": f"相同回包号 {callback_id} 重投，返回原回执 {dup['receipt_no']}",
                    "receipt": receipt,
                    "batch": self._batch_view(dict(db.execute(
                        "SELECT * FROM rc_batch WHERE batch_no=?", (dup["batch_no"],)).fetchone())),
                }

        # 3) 批次存在性。
        batch_row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone()
        if batch_row is None:
            raise ReconNotFound(f"批次 {batch_no} 不在试剂剩余台账中")
        batch = dict(batch_row)

        # 4) 原子条件扣量：只有余量足够时 rowcount=1。
        ts = now_text()
        cur = db.execute(
            "UPDATE rc_batch SET remaining_qty=remaining_qty-?, updated_at=? "
            "WHERE batch_no=? AND remaining_qty>=?",
            (qty, ts, batch_no, qty),
        )
        if cur.rowcount == 0:
            available = batch["remaining_qty"]
            db.execute("UPDATE rc_application SET status=?, batch_no=?, updated_at=? WHERE app_no=?",
                       (APP_SHORTAGE, batch_no, ts, app_no))
            self._add_event(db, app_no=app_no, batch_no=batch_no, kind="shortage",
                            detail={"requested_qty": qty, "available": available,
                                    "message": f"批次 {batch_no} 仅剩 {available} 份，申请 {qty} 份无法全额领取"})
            return {
                "ok": True, "granted": False, "replayed": False,
                "reason": "insufficient_stock",
                "message": f"批次 {batch_no} 实际可领 {available} 份，不足申请 {qty} 份；"
                           f"请在原申请 {app_no} 上更换批次，两个申请不会各承诺一份",
                "application_no": app_no,
                "batch": self._batch_view(batch),
                "available_qty": available,
                "requested_qty": qty,
                "next_action": "switch_batch",
            }

        # 5) 扣量成功：以扣减后的台账行快照批次与“当时有效期”。
        batch_after = dict(db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (batch_no,)).fetchone())
        seq_row = db.execute("SELECT COALESCE(MAX(id),0)+1 AS n FROM rc_receipt").fetchone()
        receipt_no = f"HZ-{int(seq_row['n']):06d}"
        verified_at = now_text() if expiry_checked else None
        db.execute(
            """INSERT INTO rc_receipt
               (receipt_no, app_no, request_id, applicant, batch_no, reagent_name, expiry_date,
                qty, stock_after, expiry_verified, expiry_verified_at, expiry_verifier,
                callback_id, issued_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (receipt_no, app_no, app["request_id"], app["applicant"], batch_no,
             batch_after["reagent_name"], batch_after["expiry_date"], qty,
             batch_after["remaining_qty"], int(expiry_checked), verified_at,
             verifier if expiry_checked else "", callback_id, ts),
        )
        db.execute("UPDATE rc_application SET status=?, batch_no=?, updated_at=? WHERE app_no=?",
                   (APP_GRANTED, batch_no, ts, app_no))
        self._mirror_reagent_batch(db, batch_after)
        self._add_event(db, app_no=app_no, batch_no=batch_no, kind="collection_received",
                        detail={"receipt_no": receipt_no, "batch_no": batch_no,
                                "expiry_snapshot": batch_after["expiry_date"], "qty": qty,
                                "stock_after": batch_after["remaining_qty"],
                                "expiry_checked": expiry_checked, "callback_id": callback_id})
        receipt_row = db.execute("SELECT * FROM rc_receipt WHERE receipt_no=?", (receipt_no,)).fetchone()
        receipt = self._receipt_dict(receipt_row)
        return {
            "ok": True, "granted": True, "replayed": False,
            "reason": "granted",
            "message": f"领用成功：回执 {receipt_no} 已冻结批次 {batch_no} 与有效期 "
                       f"{batch_after['expiry_date']}，用量 {qty} 已写回剩余台账",
            "receipt": receipt,
            "batch": self._batch_view(batch_after),
        }

    # ------------------------------------------------------------- 有效期核对
    def verify_receipt_expiry(self, receipt_ref: str, values: dict[str, Any] | None = None) -> dict[str, Any]:
        values = values or {}
        with self._lock, closing(self._connect()) as db, db:
            row = db.execute(
                "SELECT * FROM rc_receipt WHERE receipt_no=? OR app_no=?",
                (receipt_ref, receipt_ref),
            ).fetchone()
            if row is None:
                raise ReconNotFound(f"领取回执不存在：{receipt_ref}")
            receipt = dict(row)
            if receipt["expiry_verified"]:
                view = self._receipt_dict(row)
                view["replayed"] = True
                view["message"] = f"回执 {receipt['receipt_no']} 已完成有效期核对，保留原回执"
                return view
            verifier = str(pick(values, ("verifier", "expiry_verifier", "核对人", "有效期核对人", "标定经办人", "operator"),
                                "标定经办人") or "标定经办人")
            checked_expiry = str(pick(values, ("expiry_date", "verified_expiry", "核对有效期", "有效期"),
                                      receipt["expiry_date"]) or receipt["expiry_date"])
            ts = now_text()
            # 只登记核对动作；回执冻结的当时有效期不被台账修订或本次核对改写。
            db.execute(
                "UPDATE rc_receipt SET expiry_verified=1, expiry_verified_at=?, expiry_verifier=? WHERE id=?",
                (ts, verifier, receipt["id"]),
            )
            self._add_event(db, app_no=receipt["app_no"], batch_no=receipt["batch_no"],
                            kind="expiry_verified",
                            detail={"receipt_no": receipt["receipt_no"],
                                    "snapshot_expiry": receipt["expiry_date"],
                                    "checked_expiry": checked_expiry, "verifier": verifier})
            row = db.execute("SELECT * FROM rc_receipt WHERE id=?", (receipt["id"],)).fetchone()
            view = self._receipt_dict(row)
            view["message"] = f"已凭原回执 {receipt['receipt_no']} 补上有效期核对（{receipt['expiry_date']}），原回执继续用于标定结账"
        return view

    # ------------------------------------------------------------- 原申请换批次
    def switch_batch(self, app_ref: str, target_batch_no: str,
                     values: dict[str, Any] | None = None) -> dict[str, Any]:
        values = dict(values or {})
        target = str(target_batch_no or pick(values, ("batch_no", "批次编号", "新批次", "target_batch"), "") or "").strip()
        if not target:
            raise ReconError("更换批次需要提供目标批次编号")
        app = self.get_application(app_no=str(app_ref), request_id=str(app_ref),
                                   id=app_ref if str(app_ref).isdigit() else None)
        if app is None:
            raise ReconNotFound(f"原申请不存在：{app_ref}")
        if app.get("receipts"):
            raise ReconConflict(
                f"申请 {app['app_no']} 已领取回执 {app['receipt_no']}，不能再更换批次；"
                f"如需其他批次请新建领用申请")
        claim = as_bool(pick(values, ("claim", "auto_claim", "立即领取", "换批即领"), True))
        expiry_checked = as_bool(pick(values, ("expiry_checked", "expiry_verified", "有效期核对", "含有效期核对"),
                                      False))
        callback_id = str(pick(values, ("callback_id", "回包号", "callbackId"), "") or "").strip()
        with self._lock, closing(self._connect()) as db, db:
            target_row = db.execute("SELECT * FROM rc_batch WHERE batch_no=?", (target,)).fetchone()
            if target_row is None:
                raise ReconNotFound(f"目标批次 {target} 不在试剂剩余台账中")
            ts = now_text()
            db.execute("UPDATE rc_application SET batch_no=?, updated_at=? WHERE app_no=?",
                       (target, ts, app["app_no"]))
            self._add_event(db, app_no=app["app_no"], batch_no=target, kind="batch_switched",
                            detail={"from_batch": app["batch_no"], "to_batch": target,
                                    "reason": str(pick(values, ("reason", "更换原因", "备注"), "原批次缺量") or "原批次缺量")})
            grant = None
            if claim:
                grant = self._grant_locked(
                    db, app_no=app["app_no"], batch_no=target, qty=app["qty"],
                    expiry_checked=expiry_checked, callback_id=callback_id,
                    verifier=str(pick(values, ("verifier", "核对人", "经办人"), "") or ""), values=values,
                )
        fresh = self.get_application(app_no=app["app_no"])
        fresh["switch"] = {"from_batch": app["batch_no"], "to_batch": target}
        if grant is not None:
            fresh["grant"] = grant
            fresh["granted"] = grant["granted"]
            if grant.get("receipt"):
                fresh["receipt"] = grant["receipt"]
                fresh["receipt_no"] = grant["receipt"]["receipt_no"]
        fresh["message"] = (
            f"已在原申请 {app['app_no']} 上把批次从 {app['batch_no']} 更换为 {target}；"
            f"申请单号与历史结果保持不变，可凭原申请查询"
        )
        return fresh

    # ------------------------------------------------------------------ 回执查询
    def list_receipts(self, *, filters: dict[str, str] | None = None) -> list[dict[str, Any]]:
        filters = filters or {}
        with closing(self._connect()) as db:
            sql = "SELECT * FROM rc_receipt WHERE 1=1"
            params: list[Any] = []
            for key, col in (("applicant", "applicant"), ("申请人", "applicant"),
                             ("batch_no", "batch_no"), ("批次编号", "batch_no"),
                             ("app_no", "app_no"), ("申请单号", "app_no"),
                             ("receipt_no", "receipt_no"), ("回执号", "receipt_no")):
                if key in filters and str(filters[key]).strip():
                    sql += f" AND {col}=?"
                    params.append(str(filters[key]).strip())
            if as_bool(filters.get("expiry_verified")) or filters.get("expiry_verified") == "true":
                sql += " AND expiry_verified=1"
            sql += " ORDER BY id DESC"
            rows = db.execute(sql, params).fetchall()
            return [self._receipt_dict(r) for r in rows]

    def get_receipt(self, receipt_ref: str) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            row = db.execute(
                "SELECT * FROM rc_receipt WHERE receipt_no=? OR app_no=? OR request_id=?",
                (receipt_ref, receipt_ref, receipt_ref),
            ).fetchone()
            if row is None:
                return None
            receipt = self._receipt_dict(row)
            receipt["events"] = self._event_dicts(db, row["app_no"])
            app_row = db.execute("SELECT * FROM rc_application WHERE app_no=?", (row["app_no"],)).fetchone()
            receipt["application"] = self._app_dict(db, app_row) if app_row else None
            return receipt

    # ------------------------------------------------------------- 标定单/清单
    def list_calibrations(self) -> list[dict[str, Any]]:
        """溶液标定模块中的标定单（含对账字段），按 id 倒序。"""
        with closing(self._connect()) as db:
            rows = self._module_rows(db, "solution")
        return sorted(rows, key=lambda r: int(r.get("id", 0)), reverse=True)

    def create_calibration(self, values: dict[str, Any]) -> dict[str, Any]:
        """创建标定单（写入 solution 模块，溶液标定页可见）。"""
        values = unwrap_payload(values)
        name = str(pick(values, ("solution_name", "溶液名称", "名称"), "") or "").strip()
        if not name:
            raise ReconError("缺少溶液名称（solution_name / 溶液名称）")
        cal_date = str(pick(values, ("calibration_date", "标定日期", "date"), today_text()) or today_text())
        concentration = str(pick(values, ("concentration", "标定浓度"), "") or "")
        valid_until = str(pick(values, ("valid_until", "expiry", "有效期限"), "") or "")
        handler = str(pick(values, ("handler", "operator", "负责人", "标定经办人", "经办人"), "") or "")
        cal_no = str(pick(values, ("calibration_no", "标定单号", "cal_no"), "") or "").strip()
        app_ref = str(pick(values, ("app_no", "申请单号", "request_id", "关联申请"), "") or "").strip()
        remark = str(pick(values, ("remark", "附注"), "") or "")

        with self._lock, closing(self._connect()) as db, db:
            rows = self._module_rows(db, "solution")
            next_id = max((int(r.get("id", 0)) for r in rows), default=0) + 1
            if not cal_no:
                cal_no = f"CAL-{next_id:06d}"
            if any(str(r.get("标定单号")) == cal_no for r in rows):
                raise ReconConflict(f"标定单号 {cal_no} 已存在")
            entry = {
                "id": next_id,
                "status": "待确认",
                "pending": True,
                "abnormal": False,
                "溶液名称": name,
                "标定日期": cal_date,
                "标定浓度": concentration,
                "有效期限": valid_until,
                "负责人": handler,
                "附注": remark,
                "标定单号": cal_no,
                "关联申请单号": app_ref,
                "领用回执号": "",
                "采用批次": "",
                "回执有效期": "",
                "对账状态": "待采用回执",
                "对账同步": True,
                "created_at": now_text(),
            }
            rows.append(entry)
            self._save_module_rows(db, "solution", rows)
            self._add_event(db, app_no=app_ref, batch_no="", kind="calibration_created",
                            detail={"calibration_id": next_id, "calibration_no": cal_no,
                                    "solution_name": name, "handler": handler})
        return entry

    def get_calibration(self, cal_ref: str | int) -> dict[str, Any] | None:
        with closing(self._connect()) as db:
            rows = self._module_rows(db, "solution")
            cal = None
            if isinstance(cal_ref, int) or str(cal_ref).isdigit():
                cal = next((r for r in rows if int(r.get("id", -1)) == int(cal_ref)), None)
            if cal is None:
                cal = next((r for r in rows if str(r.get("标定单号")) == str(cal_ref)
                            or str(r.get("id")) == str(cal_ref)), None)
            if cal is None:
                return None
            result = dict(cal)
            receipt_no = cal.get("领用回执号")
            if receipt_no:
                rrow = db.execute("SELECT * FROM rc_receipt WHERE receipt_no=?", (receipt_no,)).fetchone()
                if rrow:
                    result["adopted_receipt"] = self._receipt_dict(rrow)
            return result

    def adopt_receipt(self, cal_ref: str | int, receipt_ref: str,
                      values: dict[str, Any] | None = None) -> dict[str, Any]:
        """标定经办人用原回执结账：核对通过后把回执快照挂到已确认标定单上。"""
        values = values or {}
        with self._lock, closing(self._connect()) as db, db:
            rows = self._module_rows(db, "solution")
            cal = None
            if isinstance(cal_ref, int) or str(cal_ref).isdigit():
                cal = next((r for r in rows if int(r.get("id", -1)) == int(cal_ref)), None)
            if cal is None:
                cal = next((r for r in rows if str(r.get("标定单号")) == str(cal_ref)
                            or str(r.get("id")) == str(cal_ref)), None)
            if cal is None:
                raise ReconNotFound(f"标定单不存在：{cal_ref}")
            rrow = db.execute(
                "SELECT * FROM rc_receipt WHERE receipt_no=? OR app_no=? OR request_id=?",
                (receipt_ref, receipt_ref, receipt_ref),
            ).fetchone()
            if rrow is None:
                raise ReconNotFound(f"领取回执不存在：{receipt_ref}")
            receipt = dict(rrow)
            if not receipt["expiry_verified"]:
                raise ReconValidation(
                    f"回执 {receipt['receipt_no']} 尚缺有效期核对，"
                    f"不能计入标定已使用；请先用原回执补有效期核对")
            if receipt.get("adopted_cal_id") and receipt["adopted_cal_id"] != cal["id"]:
                raise ReconConflict(
                    f"回执 {receipt['receipt_no']} 已被标定单 {receipt['adopted_cal_no']} 采用，"
                    f"一张回执只能对应一个标定单")
            if cal.get("领用回执号") and cal["领用回执号"] != receipt["receipt_no"]:
                raise ReconConflict(
                    f"标定单 {cal.get('标定单号') or cal['id']} 已采用回执 {cal['领用回执号']}")

            ts = now_text()
            cal["status"] = "已确认"
            cal["pending"] = False
            cal["abnormal"] = False
            cal["领用回执号"] = receipt["receipt_no"]
            cal["采用批次"] = receipt["batch_no"]
            # 关键：标定单上保存的是回执冻结的当时有效期，而非批次当前有效期。
            cal["回执有效期"] = receipt["expiry_date"]
            cal["对账状态"] = RECON_SETTLED
            cal["关联申请单号"] = receipt["app_no"]
            cal["结账时间"] = ts
            self._save_module_rows(db, "solution", rows)

            db.execute(
                "UPDATE rc_receipt SET adopted_cal_id=?, adopted_cal_no=?, settled_at=? WHERE id=?",
                (cal["id"], cal.get("标定单号") or f"CAL-{cal['id']:06d}", ts, receipt["id"]),
            )
            db.execute("UPDATE rc_application SET status=?, updated_at=? WHERE app_no=?",
                       (APP_SETTLED, ts, receipt["app_no"]))
            self._add_event(db, app_no=receipt["app_no"], batch_no=receipt["batch_no"],
                            kind="calibration_adopted",
                            detail={"calibration_id": cal["id"],
                                    "calibration_no": cal.get("标定单号", ""),
                                    "receipt_no": receipt["receipt_no"],
                                    "snapshot_expiry": receipt["expiry_date"]})
            rrow = db.execute("SELECT * FROM rc_receipt WHERE id=?", (receipt["id"],)).fetchone()
            adopted_receipt = self._receipt_dict(rrow)
            cal_out = dict(cal)
            cal_out["adopted_receipt"] = adopted_receipt
            cal_out["message"] = (
                f"标定单 {cal.get('标定单号') or cal['id']} 已确认并采用回执 "
                f"{receipt['receipt_no']}：批次 {receipt['batch_no']}，"
                f"回执有效期 {receipt['expiry_date']}（快照，不受批次有效期修订影响）"
            )
            return cal_out

    def calibration_list(self) -> list[dict[str, Any]]:
        """标定领用清单：每张领取回执一行，同步其核对/结账状态与标定单。"""
        receipts = self.list_receipts()
        cals = {int(c["id"]): c for c in self.list_calibrations()}
        result = []
        for receipt in receipts:
            cal = cals.get(receipt.get("adopted_cal_id") or -1)
            if not receipt["expiry_verified"]:
                recon_status = RECON_PENDING
            elif cal is not None:
                recon_status = RECON_SETTLED
            else:
                recon_status = RECON_READY
            result.append({
                "receipt_no": receipt["receipt_no"],
                "回执号": receipt["receipt_no"],
                "app_no": receipt["app_no"],
                "申请单号": receipt["app_no"],
                "request_id": receipt["request_id"],
                "applicant": receipt["applicant"],
                "申请人": receipt["applicant"],
                "batch_no": receipt["batch_no"],
                "批次编号": receipt["batch_no"],
                "reagent_name": receipt["reagent_name"],
                "expiry_date": receipt["expiry_date"],
                "回执有效期": receipt["expiry_date"],
                "qty": receipt["qty"],
                "数量": receipt["qty"],
                "expiry_verified": receipt["expiry_verified"],
                "核对状态": receipt["核对状态"],
                "recon_status": recon_status,
                "对账状态": recon_status,
                "used": receipt["used"],
                "已使用": receipt["used"],
                "adopted_cal_id": receipt.get("adopted_cal_id"),
                "adopted_cal_no": receipt.get("adopted_cal_no", ""),
                "标定单号": (cal or {}).get("标定单号", receipt.get("adopted_cal_no", "")),
                "calibration": {k: cal.get(k) for k in ("id", "标定单号", "溶液名称", "status", "负责人")} if cal else None,
                "settled_at": receipt.get("settled_at"),
                "issued_at": receipt.get("issued_at"),
            })
        return result

    # ------------------------------------------------------------- 总览/快照
    def domain_snapshot(self) -> dict[str, Any]:
        batches = self.list_batches()
        apps = self.list_applications()
        receipts = self.list_receipts()
        return {
            "module": self.MODULE,
            "entity": self.ENTITY,
            "artifact": "批次领用对账台账与回执",
            "count": len(apps),
            "batch_count": len(batches),
            "receipt_count": len(receipts),
            "remaining_total": sum(int(b["remaining_qty"]) for b in batches),
            "pending_check": sum(1 for r in receipts if not r["expiry_verified"]),
            "settled": sum(1 for r in receipts if r["adopted"]),
            "by_status": {s: sum(1 for a in apps if a["status"] == s) for s in self.STATUS_ORDER},
            "abnormal": 0,
        }


class ReconValidation(ReconError):
    def __init__(self, message: str):
        super().__init__(message, 422)


# 单例：路由、注册表与测试共用同一套状态与锁。
reconciliation_service = ReconciliationService()
reconciliation = reconciliation_service
