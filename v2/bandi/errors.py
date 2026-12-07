"""统一错误分类：与 M1 交互失败 / 本地入参非法 / 路径未接线。"""

from __future__ import annotations


class BandiError(Exception):
    """所有业务异常的基类。"""


class LocalInputError(BandiError):
    """本地入参非法：还没发请求就该被拦住。"""


class ContractError(BandiError):
    """冻结契约缺失、漂移或无法解析。"""


class M1InteractionError(BandiError):
    """与 M1 控制面交互失败（网络、5xx、非预期响应）。"""

    def __init__(self, message: str, *, status: int | None = None, code: str | None = None, body=None):
        super().__init__(message)
        self.status = status
        self.code = code
        self.body = body

    def __str__(self) -> str:  # pragma: no cover - 展示用
        prefix = f"[{self.status}/{self.code}] " if self.status is not None else ""
        return prefix + super().__str__()


class TaskStateError(BandiError):
    """本地任务状态不允许当前操作（例如运行中取消、重试未结束任务）。"""


class NotFoundError(M1InteractionError):
    """M1 明确返回 404。"""


class ConflictError(M1InteractionError):
    """M1 明确返回 409（非法转移、已终态、预算不足等）。"""


class NotWiredError(BandiError):
    """端点或外部通道未接线（例如飞书长连接、M1 列表端点）。"""
