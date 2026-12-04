"""试剂配制领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class ReagentService(BaseModuleService):
    MODULE = "reagent"
    ENTITY = "试剂配制"
    OPERATION_TERM = "批次确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["试剂名称", "配制日期", "批次编号", "有效期至", "负责人", "附注", "剩余可领"]
    REQUIRED_FIELDS = ["试剂名称", "配制日期", "批次编号"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"批次确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
