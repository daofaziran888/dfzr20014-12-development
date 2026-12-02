"""业务路由汇总：通用模块资源路由 + 评分核查工作流路由。"""
from __future__ import annotations

from app.routers import resource, review

ROUTERS = [resource, review]
