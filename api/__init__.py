"""
jqcli API 层

AI Agent 调用主入口，提供类型安全的 Python API。
"""

from api.result import ApiResult
from api.client import JQClient
from api.models import (
    BacktestMetrics,
    TimeRange,
    TradeRecord,
    DailyHolding,
    ChartData,
    BacktestResult,
    StrategyInfo,
    BacktestHistoryRecord,
    FileInfo,
    ScoreTaskResult,
    dict_to_backtest_result,
    dict_to_strategy_info,
    dict_to_backtest_history_record,
    dict_to_file_info,
    dict_to_score_task_result,
)

__all__ = [
    # 统一返回类型
    "ApiResult",
    # 主类
    "JQClient",
    # 数据模型
    "BacktestMetrics",
    "TimeRange",
    "TradeRecord",
    "DailyHolding",
    "ChartData",
    "BacktestResult",
    "StrategyInfo",
    "BacktestHistoryRecord",
    "FileInfo",
    "ScoreTaskResult",
    # dict 转 dataclass 辅助函数
    "dict_to_backtest_result",
    "dict_to_strategy_info",
    "dict_to_backtest_history_record",
    "dict_to_file_info",
    "dict_to_score_task_result",
]