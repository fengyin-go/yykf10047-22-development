"""溶液标定领域服务：字段、状态和动作来自业务配置，数据处理骨架由基类复用。"""
from __future__ import annotations

from app.services.base import BaseModuleService


class SolutionService(BaseModuleService):
    MODULE = "solution"
    ENTITY = "溶液标定"
    OPERATION_TERM = "标定确认"
    ACTION_HOLD = None
    LIST_FIELDS = ["溶液名称", "标定日期", "标定浓度", "有效期限", "负责人", "附注",
                   "标定单号", "关联申请单号", "领用回执号", "采用批次", "回执有效期", "对账状态"]
    REQUIRED_FIELDS = ["溶液名称", "标定日期", "标定浓度"]
    STATUS_ORDER = ["草稿", "待确认", "已确认", "已撤回"]
    ACTION_RULES = {"标定确认": "已确认", "提交确认": "待确认", "撤回记录": "已撤回"}
    NEGATIVE_ACTIONS = ["撤回记录"]
