"""领用对账路由的兼容导入：与 app.routers.reconciliation 共用同一组路由。"""
from __future__ import annotations

from app.routers.reconciliation import router

__all__ = ["router"]
