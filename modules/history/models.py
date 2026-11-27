"""回测记录数据模型"""

from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class BacktestRecord:
    """回测记录"""

    id: Optional[int] = None
    strategy_name: str = ""
    local_file_path: str = ""
    backtest_id: str = ""
    start_time: Optional[datetime] = None
    end_time: Optional[datetime] = None
    capital: float = 0.0
    frequency: str = ""
    status: str = ""
    total_return: float = 0.0
    annualized_return: float = 0.0
    excess_return: float = 0.0
    benchmark_return: float = 0.0
    alpha: float = 0.0
    beta: float = 0.0
    sharpe_ratio: float = 0.0
    sortino_ratio: float = 0.0
    volatility: float = 0.0
    max_drawdown: float = 0.0
    win_rate: float = 0.0
    result_dir: str = ""
    log_path: str = ""
    created_at: Optional[datetime] = None

    def to_dict(self) -> dict:
        """转换为字典"""
        return {
            "id": self.id,
            "strategy_name": self.strategy_name,
            "local_file_path": self.local_file_path,
            "backtest_id": self.backtest_id,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "capital": self.capital,
            "frequency": self.frequency,
            "status": self.status,
            "total_return": self.total_return,
            "annualized_return": self.annualized_return,
            "excess_return": self.excess_return,
            "benchmark_return": self.benchmark_return,
            "alpha": self.alpha,
            "beta": self.beta,
            "sharpe_ratio": self.sharpe_ratio,
            "sortino_ratio": self.sortino_ratio,
            "volatility": self.volatility,
            "max_drawdown": self.max_drawdown,
            "win_rate": self.win_rate,
            "result_dir": self.result_dir,
            "log_path": self.log_path,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
