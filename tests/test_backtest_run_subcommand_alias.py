"""验证 jqcli backtest run <file> 与省略写法走同一条回测路径。

回归保护：skill 文件 jqcli-backtest-workflow.md 用 `jqcli backtest run <file>`
作为推荐语法；CLI 必须直接路由到回测 handler，不能错位到 run_backtest_history
(dispatcher 在 backtest_id 有值时优先走 history,这是省略写法的副作用)。

拒绝路径：
- `jqcli backtest run /tmp/nonexistent.py --start X --end Y` 命中 history handler
    → stdout 含 "未找到回测记录"
- 正确路径：`run` 子命令解析后应该走到客户端 run_backtest,典型现象：
    - 创建新策略（"策略 '...' 不存在,创建新策略"） 或
    - 文件读取失败("读取本地文件失败") 或
    - 提交回测请求

关键观察：run_backtest_history 的副作用是写一条 SQLite 记录后会
找不到；所以即使子命令误走 history 也不会立刻出错,但 stderr/stdout
文本不会出现 run_backtest 路径的日志。两个写法的可观测差异是
"未找到回测记录" vs "读取本地文件失败/创建新策略"。

策略：分别跑两个命令,断言省略写法的输出和显式 run 写法的输出
都不含 "未找到回测记录"（即都没误进 history handler）。
"""

import os
import subprocess
import sys


JQCLI_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _run_cli(*args, timeout=30):
    """在 JQCLI checkout 根目录下跑 python -m cli <args>。"""
    return subprocess.run(
        [sys.executable, "-m", "cli", *args],
        cwd=JQCLI_ROOT,
        capture_output=True,
        text=True,
        timeout=timeout,
    )


# 明显不存在的本地文件 — 不会成功,但路径分歧点是可读的
NONEXISTENT_PATH = "/tmp/jqcli_test_nonexistent_file_for_router_check.py"


def _is_history_route(combined_output: str) -> bool:
    """判断 CLI 是不是误进了 run_backtest_history。

    触发路径:`jqcli backtest run <file>` 写法的第二位置参 <file>
    落到了 args.backtest_id 槽位,dispatcher 看到 truthy backtest_id
    就丢到 history handler,典型输出是 "未找到回测记录"。
    """
    return "未找到回测记录" in combined_output


def _run_backtest(*extra_args, expect_route_check: bool = True):
    return _run_cli(
        *extra_args,
        NONEXISTENT_PATH,
        "--start", "2026-01-01",
        "--end", "2026-06-30",
    )


def test_backtest_omit_run_does_not_route_to_history():
    """省略写法 `jqcli backtest <file>` 走 run_backtest,不是 history。"""
    r = _run_backtest("backtest")
    combined = r.stdout + r.stderr
    assert not _is_history_route(combined), (
        f"省略写法误进 history handler:\n--- combined ---\n{combined[-1500:]}"
    )


def test_backtest_run_subcommand_does_not_route_to_history():
    """显式 run 子命令 `jqcli backtest run <file>` 也必须走 run_backtest,不是 history。"""
    r = _run_backtest("backtest", "run")
    combined = r.stdout + r.stderr
    assert not _is_history_route(combined), (
        f"`backtest run <file>` 误进 history handler (skill 文件示例会失败):\n"
        f"--- combined ---\n{combined[-1500:]}"
    )


def test_backtest_run_subcommand_is_known_subcommand():
    """`jqcli backtest run --help` 应当被 parser 接受,不能命中 argparse 错误。"""
    r = _run_cli("backtest", "run", "--help")
    assert r.returncode == 0, (
        f"`backtest run` 子命令未注册或报错:\n--- stderr ---\n{r.stderr}\n--- stdout ---\n{r.stdout}"
    )
    assert "usage" in r.stdout.lower(), (
        f"`backtest run --help` 输出不像 argparse help:\n{r.stdout}"
    )
    assert "file_path" in r.stdout or "策略文件" in r.stdout, (
        f"`backtest run --help` 没有 file_path 参数:\n{r.stdout}"
    )
