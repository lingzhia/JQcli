"""
jqcli 数据模型定义

所有 API 返回的复杂数据结构都定义为 dataclass，
提供类型安全和 IDE 自动补全支持。
"""

from dataclasses import dataclass, field
from typing import TypedDict


# ===== 回测结果相关 =====


@dataclass
class BacktestMetrics:
    """回测指标"""
    total_return: float | None = None
    annualized_return: float | None = None
    excess_return: float | None = None
    benchmark_return: float | None = None
    alpha: float | None = None
    beta: float | None = None
    sharpe_ratio: float | None = None
    sortino_ratio: float | None = None
    info_ratio: float | None = None
    volatility: float | None = None
    benchmark_volatility: float | None = None
    max_drawdown: float | None = None
    win_rate: float | None = None
    profit_loss_ratio: float | None = None
    profit_count: int | None = None
    loss_count: int | None = None

    def to_dict(self) -> dict:
        return {
            "total_return": self.total_return,
            "annualized_return": self.annualized_return,
            "excess_return": self.excess_return,
            "benchmark_return": self.benchmark_return,
            "alpha": self.alpha,
            "beta": self.beta,
            "sharpe_ratio": self.sharpe_ratio,
            "sortino_ratio": self.sortino_ratio,
            "info_ratio": self.info_ratio,
            "volatility": self.volatility,
            "benchmark_volatility": self.benchmark_volatility,
            "max_drawdown": self.max_drawdown,
            "win_rate": self.win_rate,
            "profit_loss_ratio": self.profit_loss_ratio,
            "profit_count": self.profit_count,
            "loss_count": self.loss_count,
        }


@dataclass
class TimeRange:
    """时间范围"""
    start_time: str = ""
    end_time: str = ""

    def to_dict(self) -> dict:
        return {"start_time": self.start_time, "end_time": self.end_time}


@dataclass
class TradeRecord:
    """交易记录"""
    date: str = ""
    symbol: str = ""
    name: str = ""
    side: str = ""  # "buy" / "sell"
    amount: str = ""
    price: float | None = None
    commission: float | None = None

    def to_dict(self) -> dict:
        return {
            "date": self.date, "symbol": self.symbol, "name": self.name,
            "side": self.side, "amount": self.amount,
            "price": self.price, "commission": self.commission,
        }


@dataclass
class DailyHolding:
    """每日持仓"""
    date: str = ""
    symbol: str = ""
    name: str = ""
    amount: str = ""
    cost: float | None = None
    current_value: float | None = None

    def to_dict(self) -> dict:
        return {
            "date": self.date, "symbol": self.symbol, "name": self.name,
            "amount": self.amount, "cost": self.cost, "current_value": self.current_value,
        }


@dataclass
class ChartData:
    """收益曲线数据"""
    dates: list[int] = field(default_factory=list)  # timestamp ms
    portfolio_values: list[float | None] = field(default_factory=list)  # 收益率%
    benchmark_values: list[float | None] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "dates": self.dates,
            "portfolio_values": self.portfolio_values,
            "benchmark_values": self.benchmark_values,
        }


@dataclass
class BacktestResult:
    """完整回测结果"""
    backtest_id: str = ""
    status: str = ""  # "回测完成" / "失败" / "运行中" / "未知"
    basic: BacktestMetrics = field(default_factory=BacktestMetrics)
    timestamps: TimeRange = field(default_factory=TimeRange)
    trades: list[TradeRecord] = field(default_factory=list)
    holdings: list[DailyHolding] = field(default_factory=list)
    chart_data: ChartData = field(default_factory=ChartData)
    dir: str | None = None  # 结果目录（如果有）
    frequency: str | None = None  # 频率 (daily/minute/tick)
    capital: str | None = None  # 起始资金

    def to_dict(self) -> dict:
        return {
            "backtest_id": self.backtest_id,
            "status": self.status,
            "basic": self.basic.to_dict() if self.basic else None,
            "timestamps": self.timestamps.to_dict() if self.timestamps else None,
            "trades": [t.to_dict() for t in self.trades],
            "holdings": [h.to_dict() for h in self.holdings],
            "chart_data": self.chart_data.to_dict() if self.chart_data else None,
            "dir": self.dir,
            "frequency": self.frequency,
            "capital": self.capital,
        }


# ===== 策略相关 =====


@dataclass
class StrategyInfo:
    """策略信息"""
    name: str = ""
    algorithm_id: str = ""
    modified: str = ""
    folder: str = ""
    backtest_count: int = 0

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "algorithm_id": self.algorithm_id,
            "modified": self.modified,
            "folder": self.folder,
            "backtest_count": self.backtest_count,
        }


@dataclass
class BacktestHistoryRecord:
    """回测历史记录"""
    backtest_id: str = ""
    created_at: str = ""
    time_range: str = ""
    capital: int = 0
    status: str = ""
    return_: str = ""  # 注意：Python 不能用 return 作属性名
    max_drawdown: str = ""
    sharpe: str = ""
    calmar: str = ""
    volatility: str = ""
    win_rate: str = ""
    frequency: str = ""
    duration: str = ""

    def to_dict(self) -> dict:
        return {
            "backtest_id": self.backtest_id,
            "created_at": self.created_at,
            "time_range": self.time_range,
            "capital": self.capital,
            "status": self.status,
            "return": self.return_,
            "max_drawdown": self.max_drawdown,
            "sharpe": self.sharpe,
            "calmar": self.calmar,
            "volatility": self.volatility,
            "win_rate": self.win_rate,
            "frequency": self.frequency,
            "duration": self.duration,
        }


# ===== 研究环境文件相关 =====


@dataclass
class FileInfo:
    """研究环境文件信息

    兼容两种数据源：
    - 浏览器路径（Playwright DOM 解析）：name/type/href 有效，其余字段为空
    - HTTP 路径（Jupyter API）：name/type/path/writable/mimetype/created/last_modified 都有值
    """
    name: str = ""
    type: str = ""  # "notebook" / "file" / "directory"
    href: str = ""
    path: str = ""  # 相对路径（HTTP 路径有效，浏览器路径为空）
    writable: bool | None = None
    mimetype: str = ""
    created: str = ""
    last_modified: str = ""
    size: int | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "type": self.type,
            "href": self.href,
            "path": self.path,
            "writable": self.writable,
            "mimetype": self.mimetype,
            "created": self.created,
            "last_modified": self.last_modified,
            "size": self.size,
        }


# ===== 积分任务相关 =====


@dataclass
class ScoreTaskResult:
    """积分任务执行结果"""
    checkin_done: bool = False
    reading_done: bool = False
    gain_score: int = 0
    total_score: int = 0

    def to_dict(self) -> dict:
        return {
            "checkin_done": self.checkin_done,
            "reading_done": self.reading_done,
            "gain_score": self.gain_score,
            "total_score": self.total_score,
        }


# ===== 辅助函数：dict 转 dataclass =====


def dict_to_backtest_metrics(d: dict) -> BacktestMetrics:
    """dict -> BacktestMetrics"""
    return BacktestMetrics(
        total_return=d.get("total_return"),
        annualized_return=d.get("annualized_return"),
        excess_return=d.get("excess_return"),
        benchmark_return=d.get("benchmark_return"),
        alpha=d.get("alpha"),
        beta=d.get("beta"),
        sharpe_ratio=d.get("sharpe_ratio"),
        sortino_ratio=d.get("sortino_ratio"),
        info_ratio=d.get("info_ratio"),
        volatility=d.get("volatility"),
        benchmark_volatility=d.get("benchmark_volatility"),
        max_drawdown=d.get("max_drawdown"),
        win_rate=d.get("win_rate"),
        profit_loss_ratio=d.get("profit_loss_ratio"),
        profit_count=d.get("profit_count"),
        loss_count=d.get("loss_count"),
    )


def dict_to_time_range(d: dict) -> TimeRange:
    """dict -> TimeRange"""
    return TimeRange(
        start_time=d.get("start_time", ""),
        end_time=d.get("end_time", ""),
    )


def dict_to_trade_record(d: dict) -> TradeRecord:
    """dict -> TradeRecord"""
    return TradeRecord(
        date=d.get("date", ""),
        symbol=d.get("symbol", ""),
        name=d.get("name", ""),
        side=d.get("side", ""),
        amount=d.get("amount", ""),
        price=_try_float(d.get("price")),
        commission=_try_float(d.get("commission")),
    )


def dict_to_daily_holding(d: dict) -> DailyHolding:
    """dict -> DailyHolding"""
    return DailyHolding(
        date=d.get("date", ""),
        symbol=d.get("symbol", ""),
        name=d.get("name", ""),
        amount=d.get("amount", ""),
        cost=_try_float(d.get("cost")),
        current_value=_try_float(d.get("current_value")),
    )


def dict_to_chart_data(d: dict) -> ChartData:
    """dict -> ChartData"""
    return ChartData(
        dates=d.get("dates", []),
        portfolio_values=d.get("portfolio_values", []),
        benchmark_values=d.get("benchmark_values", []),
    )


def dict_to_backtest_result(d: dict) -> BacktestResult:
    """dict -> BacktestResult"""
    return BacktestResult(
        backtest_id=d.get("backtest_id", ""),
        status=d.get("status", ""),
        basic=dict_to_backtest_metrics(d.get("basic", {})),
        timestamps=dict_to_time_range(d.get("timestamps", {})),
        trades=[dict_to_trade_record(t) for t in d.get("trades", [])],
        holdings=[dict_to_daily_holding(h) for h in d.get("holdings", [])],
        chart_data=dict_to_chart_data(d.get("chart_data", {})),
        dir=d.get("dir"),
        frequency=d.get("frequency"),
        capital=d.get("capital"),
    )


def dict_to_strategy_info(d: dict) -> StrategyInfo:
    """dict -> StrategyInfo

    同时兼容 transport（HTTP）返回的字段名（id/updated_at）
    和 browser 解析返回的字段名（algorithmId/modified）
    """
    return StrategyInfo(
        name=d.get("name", ""),
        algorithm_id=d.get("algorithmId", "") or d.get("id", ""),
        modified=d.get("modified", "") or d.get("updated_at", ""),
        folder=d.get("folder", ""),
        backtest_count=d.get("backtest_count", 0),
    )


def dict_to_backtest_history_record(d: dict) -> BacktestHistoryRecord:
    """dict -> BacktestHistoryRecord"""
    return BacktestHistoryRecord(
        backtest_id=d.get("backtest_id", ""),
        created_at=d.get("created_at", ""),
        time_range=d.get("time_range", ""),
        capital=int(d.get("capital", 0) or 0),
        status=d.get("status", ""),
        return_=d.get("return", ""),
        max_drawdown=d.get("max_drawdown", ""),
        sharpe=d.get("sharpe", ""),
        calmar=d.get("calmar", ""),
        volatility=d.get("volatility", ""),
        win_rate=d.get("win_rate", ""),
        frequency=d.get("frequency", ""),
        duration=d.get("duration", ""),
    )


def dict_to_file_info(d: dict) -> FileInfo:
    """dict -> FileInfo"""
    writable_raw = d.get("writable")
    return FileInfo(
        name=d.get("name", ""),
        type=d.get("type", ""),
        href=d.get("href", ""),
        path=d.get("path", ""),
        writable=bool(writable_raw) if writable_raw is not None else None,
        mimetype=d.get("mimetype", ""),
        created=d.get("created", ""),
        last_modified=d.get("last_modified", ""),
        size=d.get("size"),
    )


def dict_to_score_task_result(d: dict) -> ScoreTaskResult:
    """dict -> ScoreTaskResult"""
    return ScoreTaskResult(
        checkin_done=d.get("checkin_done", False),
        reading_done=d.get("reading_done", False),
        gain_score=int(d.get("gain_score", 0) or 0),
        total_score=int(d.get("total_score", 0) or 0),
    )


def _try_float(v) -> float | None:
    """尝试将值转为 float"""
    if v is None:
        return None
    try:
        return float(v)
    except (ValueError, TypeError):
        return None