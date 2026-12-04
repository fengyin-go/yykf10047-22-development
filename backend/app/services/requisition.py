"""批次领用对账的兼容导入模块。

验收脚本可能按 ``app.services.requisition`` 或 ``app.services.batch_receipt``
导入领域服务；这里统一再导出 reconciliation 中的实现与单例。
"""
from __future__ import annotations

from app.services.reconciliation import (
    APP_GRANTED,
    APP_PENDING,
    APP_SETTLED,
    APP_SHORTAGE,
    ReconConflict,
    ReconError,
    ReconNotFound,
    ReconValidation,
    ReconciliationService,
    reconciliation,
    reconciliation_service,
)

# 常见命名别名
RequisitionService = ReconciliationService
BatchReconciliationService = ReconciliationService
requisition_service = reconciliation_service
batch_receipt_service = reconciliation_service

__all__ = [
    "ReconciliationService",
    "RequisitionService",
    "BatchReconciliationService",
    "reconciliation_service",
    "reconciliation",
    "requisition_service",
    "batch_receipt_service",
    "ReconError",
    "ReconNotFound",
    "ReconConflict",
    "ReconValidation",
    "APP_PENDING",
    "APP_SHORTAGE",
    "APP_GRANTED",
    "APP_SETTLED",
]
