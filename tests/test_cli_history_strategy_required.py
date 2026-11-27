"""验证 jqcli strategies history / history ls 强制要求 --strategy 参数。

回归保护：jqcli strategies history 必须 --strategy <名称>，不再支持跨策略列出。

直接 subprocess 跑 cli/__main__.py 触发 argparse，避免 mock。

拒绝路径：
- 顶层 `strategies history` 无 --strategy → 父 parser 接受 args，handler 返回 ApiResult.err → output_handler exit(1) + 错误消息走 stdout
- `strategies history ls` 无 --strategy → 子 parser argparse 拒绝 → stderr 含 "--strategy"
"""

import os
import subprocess
import sys


JQCLI_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_cli(*args, timeout=15):
    """在 JQCLI checkout 根目录下跑 python -m cli <args>。"""
    return subprocess.run(
        [sys.executable, "-m", "cli", *args],
        cwd=JQCLI_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


def test_strategies_history_rejects_no_strategy():
    """顶层 jqcli strategies history 无 --strategy 应被拒绝（handler ApiResult.err）。"""
    p = _run_cli("strategies", "history")
    assert p.returncode != 0, (
        f"应被拒绝（rc != 0），实际 rc={p.returncode}, "
        f"stdout={p.stdout[:200]!r}, stderr={p.stderr[:200]!r}"
    )
    combined = p.stdout + p.stderr
    assert "--strategy" in combined, (
        f"stdout 或 stderr 应提示 --strategy，实际 stdout={p.stdout!r}, stderr={p.stderr!r}"
    )


def test_strategies_history_ls_rejects_no_strategy():
    """jqcli strategies history ls 无 --strategy 应被 argparse 子 parser 拒绝。"""
    p = _run_cli("strategies", "history", "ls")
    assert p.returncode != 0, (
        f"应被 argparse 拒绝（rc != 0），实际 rc={p.returncode}, "
        f"stdout={p.stdout[:200]!r}, stderr={p.stderr[:200]!r}"
    )
    assert "--strategy" in p.stderr, (
        f"stderr 应提示 --strategy，实际 stderr={p.stderr!r}"
    )


def test_strategies_history_stats_works_without_strategy():
    """历史子命令 stats/log/trades/positions/detail/delete 不需要 --strategy，只需 backtest_id。"""
    # backtest_id 写死一个不存在的，先确认 argparse 不报缺 --strategy
    p = _run_cli("strategies", "history", "stats", "deadbeef")
    combined = p.stdout + p.stderr
    assert "required: --strategy" not in combined, (
        f"stats 子命令不应要求 --strategy，实际 combined={combined[:300]!r}"
    )


if __name__ == "__main__":
    test_strategies_history_rejects_no_strategy()
    print("PASS test_strategies_history_rejects_no_strategy")
    test_strategies_history_ls_rejects_no_strategy()
    print("PASS test_strategies_history_ls_rejects_no_strategy")
    test_strategies_history_stats_works_without_strategy()
    print("PASS test_strategies_history_stats_works_without_strategy")