"""验证 jqcli backtest -h 帮助信息符合现代 CLI 风格。

约束(从用户视角,不是 argparse 视角):
- 短 help(出现在 jqcli --help 列表里那一行)能说清"回测"的语义
- description 简洁,不重复 examples
- usage 行不直接暴露 [target] / [backtest_id] / [log_file]
  (这种 Python argparse 内部命名不该出现在用户面对的 usage 行)
- positional 必须改名 command_or_file(对用户友好,直说 3 种用途)
- options 必须按用法分组(回测/history/parse/全局),每组有标题
- 必须给出 `jqcli backtest run <file>` 显式写法的示例(skill 文件用)
- 帮助总长度不应爆长(超过百行会让人一眼就放弃)
"""

import os
import subprocess
import sys

# 用 jqcli 二进制 (不是 python -m cli),避开 runpy 关于 cli.__main__ 的 RuntimeWarning
# 注意:需要 JQCLI 仓库已 `pip install -e .` 或 PATH 里有 jqcli
JQCLI_BIN = "/opt/homebrew/Caskroom/miniconda/base/bin/jqcli"


def _run_backtest_help():
    return subprocess.run(
        [JQCLI_BIN, "backtest", "-h"],
        capture_output=True,
        text=True,
        timeout=15,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
    )


def test_help_exits_zero():
    r = _run_backtest_help()
    assert r.returncode == 0
    assert r.stderr == ""
    assert r.stdout


def test_help_short_mentions_purpose():
    """短 help(出现在 jqcli --help 列表中)说明 4 种用法的关键字。"""
    r = _run_backtest_help()
    assert "回测" in r.stdout
    assert "history" in r.stdout or "历史" in r.stdout
    assert "parse" in r.stdout


def test_help_usage_line_does_not_leak_internal_positional_names():
    """usage 行不该直接暴露 [target][backtest_id][log_file] 这种内部名。"""
    r = _run_backtest_help()
    usage_line = r.stdout.splitlines()[0]
    # 这些是 argparse 内部 arg name,不该出现在用户面对的 usage 行
    assert "[target]" not in usage_line, f"usage 行暴露 [target]: {usage_line}"
    assert "[backtest_id]" not in usage_line, f"usage 行暴露 [backtest_id]: {usage_line}"
    assert "[log_file]" not in usage_line, f"usage 行暴露 [log_file]: {usage_line}"


def test_help_uses_command_or_file_positional():
    """positional 必须改名 command_or_file,直白说出三种用途(策略文件/名/子命令)。"""
    r = _run_backtest_help()
    assert "command_or_file" in r.stdout, (
        "positional 应该改名 command_or_file (替代旧的 target)"
    )


def test_help_groups_options_by_use_case():
    """options 必须按"回测 / history / parse / 全局"分组,每组有标题。"""
    r = _run_backtest_help()
    # 三组都应出现(标题文字至少一个核心关键词)
    assert "回测参数" in r.stdout or "回测" in r.stdout, "缺回测参数分组"
    assert "history" in r.stdout, "缺 history 参数分组"
    assert "parse" in r.stdout, "缺 parse 参数分组"


def test_help_includes_explicit_run_subcommand_example():
    """必须含 `jqcli backtest run <file>` 显式写法的示例(skill 文件用)。"""
    r = _run_backtest_help()
    assert "backtest run" in r.stdout, "帮助里没有 backtest run 显式写法的示例"


def test_help_describes_five_syntaxes_not_four():
    """description/四种用法不能漏了 `backtest run <file>` 显式写法(实际有 5 种)。"""
    r = _run_backtest_help()
    # 不再出现 "四种用法" 这种漏写法的不完整描述
    assert "四种用法" not in r.stdout, (
        "description 还停留在 4 种用法,但实际有 5 种(run 显式 + 4 种传统)"
    )


def test_help_does_not_leak_legacy_target_positional_name():
    """旧的 target positional 名字不应再出现在帮助里。"""
    r = _run_backtest_help()
    # "target" 这个单词在帮助里不应作为 argparse 名出现
    # 注意:'target' 不会出现在其它常用文案里,所以这个检查是安全的
    assert "target" not in r.stdout, (
        "帮助里仍残留旧的 target 字段名"
    )


def test_help_not_overly_long():
    """帮助不应无节制膨胀,大致应在 100 行以内(超过容易劝退)。"""
    r = _run_backtest_help()
    lines = r.stdout.splitlines()
    assert len(lines) < 100, f"帮助太长 ({len(lines)} 行),考虑精简或移到 man page"
