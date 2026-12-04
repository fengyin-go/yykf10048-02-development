"""业务路由汇总：结算专用路由优先注册，通用资源路由按模块 key 分派。"""
from __future__ import annotations

from app.routers import resource, settlement

ROUTERS = [settlement, resource]
