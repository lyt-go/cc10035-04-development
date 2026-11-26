"""业务路由汇总：所有模块共用一套资源路由，由领域服务完成分派。"""
from __future__ import annotations

from app.routers import cross_module, resource, sampling_receipt

# sampling_receipt 含 /api/sampling-receipts 固定前缀，必须在通用 /api/{module} 之前注册，
# 否则固定路径会被动态路径抢先匹配。
ROUTERS = [sampling_receipt, cross_module, resource]
