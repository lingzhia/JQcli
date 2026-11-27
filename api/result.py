"""
统一 API 返回类型
所有 jqcli API 方法返回 ApiResult[T]，而非裸值或异常
"""

from dataclasses import dataclass, field
from typing import TypeVar, Generic, Any

T = TypeVar("T")


@dataclass
class ApiResult(Generic[T]):
    """统一返回类型

    Attributes:
        success: 是否成功
        data: 成功时返回的数据（类型 T）
        error: 失败时的错误信息
        metadata: 附加元数据（backtest_id, timing 等）
    """

    success: bool
    data: T | None = None
    error: str | None = None
    metadata: dict = field(default_factory=dict)

    @classmethod
    def ok(cls, data: T, **metadata) -> "ApiResult[T]":
        """成功结果工厂方法"""
        return cls(success=True, data=data, error=None, metadata=metadata)

    @classmethod
    def err(cls, error: str, **metadata) -> "ApiResult":
        """失败结果工厂方法"""
        return cls(success=False, data=None, error=error, metadata=metadata)

    def to_dict(self) -> dict:
        """序列化为字典（用于 JSON 输出）"""
        return {
            "success": self.success,
            "data": self._serialize(self.data),
            "error": self.error,
            "metadata": self.metadata,
        }

    def to_json(self) -> str:
        """序列化为 JSON 字符串"""
        import json
        return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)

    def _serialize(self, obj):
        """递归序列化对象（处理 dataclass）"""
        if obj is None:
            return None
        if hasattr(obj, "to_dict"):
            return obj.to_dict()
        if isinstance(obj, list):
            return [self._serialize(item) for item in obj]
        if isinstance(obj, dict):
            return {k: self._serialize(v) for k, v in obj.items()}
        return obj