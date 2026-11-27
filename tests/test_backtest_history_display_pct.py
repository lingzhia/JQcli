"""cli.commands.strategies / cli._formatters 显示层 ×100 回归测试

bug 复现:
  59770211 真实收益 = +683.56%，但 jqcli backtest history <id> 详情页与
  jqcli strategies history stats <id> 都显示成 +6.84%，相差 100 倍。

根因:
  - SQLite BacktestRecord.total_return 直接存的是接口原值（如 6.835616049）
  - cli/commands/strategies.py 的 _print_backtest_history_detail / _print_backtest_history_list
    在拼字符串时漏了 × 100
  - cli/_formatters.print_history_stats 的 _p() 帮助函数也是直接拼 "%"

修复约定:
  - 存储层原样保留接口返回值（接口返回什么就存什么，事实校验通过）
  - 显示层在拼 "%" 前 × 100
"""

import os
import sys
import io
from datetime import datetime
from contextlib import redirect_stdout

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from modules.history.models import BacktestRecord
from cli.commands.strategies import (
    _print_backtest_history_detail,
    _print_backtest_history_list,
)
from cli._formatters import print_history_stats


def _make_record(**overrides):
    """构造一条测试用 BacktestRecord，total_return 默认 6.835616049"""
    defaults = dict(
        id=1,
        strategy_name="my_strategy",
        local_file_path="/tmp/my_strategy.py",
        backtest_id="59770211",
        start_time=datetime(2026, 1, 1),
        end_time=datetime(2026, 6, 30),
        capital=100000.0,
        frequency="day",
        status="回测完成",
        total_return=6.835616049,           # 接口原值 6.84 实际应是 +683.56%
        annualized_return=83.504878667538,  # 接口原值 83.50 → +8350.49%
        excess_return=6.2856547541116,      # 接口原值 → +628.57%
        benchmark_return=0.075485500404487,  # → +7.55%
        alpha=83.383581967215,              # → +8338.36
        beta=0.62630125718806,
        sharpe_ratio=107.68518808456,
        sortino_ratio=167.73532889226,
        volatility=0.0,
        max_drawdown=0.31765668320305,      # → 31.77%
        win_rate=0.625,                     # → 62.50%
        result_dir="/tmp/result_jq/...",
        log_path="/tmp/log",
        created_at=datetime(2026, 7, 6, 16, 35, 0),
    )
    defaults.update(overrides)
    return BacktestRecord(**defaults)


# ===== _print_backtest_history_detail 显示层 ×100 =====

def test_detail_total_return_shown_as_pct_not_raw():
    """59770211 total_return=6.8356 应显示 +683.56%，不是 +6.84%"""
    record = _make_record(total_return=6.835616049)
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "+683.56%" in out, f"应显示 +683.56%（×100），实际输出:\n{out}"
    assert "+6.84%" not in out, f"不应再出现 +6.84%（漏 ×100），实际输出:\n{out}"


def test_detail_max_drawdown_shown_as_pct():
    """0.3176 应显示 31.77%，不是 0.32%"""
    record = _make_record(max_drawdown=0.31765668320305)
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "31.77%" in out, f"应显示 31.77%，实际:\n{out}"
    assert "0.32%" not in out, f"不应再出现 0.32%，实际:\n{out}"


def test_detail_win_rate_shown_as_pct():
    """0.625 应显示 62.50%"""
    record = _make_record(win_rate=0.625)
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "62.50%" in out, f"应显示 62.50%，实际:\n{out}"
    assert "0.62%" not in out, f"不应再出现 0.62%，实际:\n{out}"


def test_detail_benchmark_return_shown_as_pct():
    """0.0754 应显示 +7.55%"""
    record = _make_record(benchmark_return=0.075485500404487)
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "+7.55%" in out, f"应显示 +7.55%，实际:\n{out}"


def test_detail_null_field_does_not_crash():
    """缺字段 (None) 时不应崩，应显示 '-' 占位"""
    record = _make_record(
        total_return=None,
        annualized_return=None,
        max_drawdown=None,
    )
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "总收益: -" in out, f"None 应显示 '-'，实际:\n{out}"
    assert "最大回撤: -" in out, f"None 应显示 '-'，实际:\n{out}"


def test_detail_negative_return_shows_minus_sign():
    """-26.99% 应显示 -26.99%（带负号）"""
    record = _make_record(total_return=-0.2699)
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_detail(record)
    out = f.getvalue()
    assert "-26.99%" in out, f"应显示 -26.99%，实际:\n{out}"


# ===== _print_backtest_history_list 列表 / 摘要行 ×100 =====

def test_list_row_total_return_shown_as_pct():
    """列表摘要行 total_return=6.8356 应显示为含 683.56 的格式"""
    record = _make_record()
    stats = {"total": 1, "success": 1, "success_rate": 100.0,
             "avg_return": 6.835616049, "max_return": 6.835616049, "min_return": 6.835616049}
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_list([record], stats)
    out = f.getvalue()
    assert "683.56" in out, f"列表行应显示 683.56%，实际:\n{out}"
    assert "6.84%" not in out, f"列表行不应再出现 6.84%（漏 ×100），实际:\n{out}"


def test_list_summary_avg_return_shown_as_pct():
    """stats['avg_return'] 是接口原值（6.8356），摘要行应显示 +683.56%，不是 +6.84%"""
    record = _make_record()
    stats = {"total": 1, "success": 1, "success_rate": 100.0,
             "avg_return": 6.835616049, "max_return": 6.835616049, "min_return": 6.835616049}
    f = io.StringIO()
    with redirect_stdout(f):
        _print_backtest_history_list([record], stats)
    out = f.getvalue()
    assert "平均收益: 683.56%" in out, f"摘要行 avg_return 应显示 683.56%，实际:\n{out}"
    assert "平均收益: 6.84%" not in out, f"摘要行 avg_return 不应再出现 6.84%，实际:\n{out}"


# ===== print_history_stats 的 _p() 帮助函数 ×100 =====

def test_stats_pct_helper_multiplies_by_100():
    """_p() 把 metrics 里的 algorithm_return=6.8356 转成 +683.56%"""
    args = MagicMock()
    args.backtest_id = "59770211"
    metrics = {
        "algorithm_return": 6.835616049,
        "annual_algo_return": 83.504878667538,
        "benchmark_return": 0.075485500404487,
        "excess_return": 6.2856547541116,
        "alpha": 83.383581967215,
        "beta": 0.62630125718806,
        "max_drawdown": 0.31765668320305,
        "win_ratio": 0.625,
    }
    from api.result import ApiResult
    result = ApiResult.ok({"metrics": metrics}, backtest_id="59770211")
    f = io.StringIO()
    with redirect_stdout(f):
        print_history_stats(args, result)
    out = f.getvalue()
    assert "+683.56%" in out, f"应显示 +683.56%，实际:\n{out}"
    assert "31.77%" in out, f"最大回撤应显示 31.77%，实际:\n{out}"
    assert "62.50%" in out, f"胜率应显示 62.50%，实际:\n{out}"
    assert "+6.84%" not in out, f"不应再出现 +6.84%，实际:\n{out}"
    assert "0.32%" not in out, f"最大回撤不应再出现 0.32%，实际:\n{out}"
    assert "0.62%" not in out, f"胜率不应再出现 0.62%，实际:\n{out}"


from unittest.mock import MagicMock
