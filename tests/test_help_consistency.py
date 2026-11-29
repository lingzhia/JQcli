"""跨 jqcli 所有 -h 的一致性检查(硬规则,不变量)。

约束:
- 任何调用 _add_global_flags(p) 的子 parser,其 -h 必须有「全局选项」add_argument_group 标题
- 顶层 jqcli -h 必须有「模式」组(装 --http/--browser/--cdp/--agent)和「账号」组(装 --account)
- 所有可解析子命令 -h 退出码 0,stdout 非空
"""

import os
import subprocess
import sys

import pytest

_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 优先用环境变量 JQCLI_BIN 指定的二进制；默认用当前解释器直接跑**本仓库**的 cli。
# 不写死 pip 安装的 jqcli 路径：本机的 editable 安装可能指向另一个仓库副本，
# 那样测到的就不是当前代码。
JQCLI_BIN = os.environ.get("JQCLI_BIN", "")


# 全部可解析的 jqcli 子命令路径(不含顶层,不含父层不带业务的)
# 与代码里 add_parser 路径保持一致;父层 strategies/auth/community/research 是 sub-only
# 不调 _add_global_flags,故也不要求「全局选项」分组。
SUBPATHS = [
    ["setup"],
    # config 子命令(全部)
    ["config"],
    ["config", "list"],
    ["config", "get"],
    ["config", "set"],
    ["config", "unset"],
    ["config", "edit"],
    ["config", "path"],
    # tools 子命令(全部)
    ["tools"],
    ["tools", "check"],
    ["tools", "show"],
    ["tools", "config"],
    ["tools", "upload"],
    # probe 子命令(全部)
    ["probe"],
    ["probe", "list"],
    ["probe", "show"],
    ["probe", "record"],
    ["probe", "compare"],
    ["score"],
    ["query"],
    # auth 子命令(全部)
    ["auth", "status"],
    ["auth", "update"],
    ["auth", "login"],
    ["auth", "logout"],
    ["auth", "list"],
    ["auth", "add"],
    ["auth", "switch"],
    ["auth", "delete"],
    ["auth", "rename"],
    # strategies 子命令(全部)
    ["strategies", "list"],
    ["strategies", "create"],
    ["strategies", "history"],
    ["strategies", "history", "ls"],
    ["strategies", "history", "stats"],
    ["strategies", "history", "log"],
    ["strategies", "history", "trades"],
    ["strategies", "history", "positions"],
    ["strategies", "history", "delete"],
    ["strategies", "history", "detail"],
    ["strategies", "run"],
    ["strategies", "show"],
    ["strategies", "code"],
    ["strategies", "replace"],
    ["strategies", "rename"],
    ["strategies", "delete"],
    ["strategies", "cancel"],
    ["strategies", "result"],
    ["strategies", "error"],
    ["backtest"],
    # backtest run -h (与上一条 backtest -h 不同,是子命令)
    ["backtest", "run"],
    # community
    ["community", "latest"],
    ["community", "detail"],
    # research
    ["research", "list"],
    ["research", "show"],
    ["research", "create"],
    ["research", "delete"],
    ["research", "rename"],
    ["research", "download"],
    ["research", "upload"],
]


def _run_help(path):
    if JQCLI_BIN:
        cmd = [JQCLI_BIN, *path, "-h"]
    else:
        cmd = [sys.executable, "-m", "cli", *path, "-h"]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=15,
        cwd=_REPO_ROOT,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
    )


@pytest.mark.parametrize("path", SUBPATHS)
def test_subcommand_help_exits_zero(path):
    """任何可解析的子命令 -h 都能成功跑出帮助。"""
    r = _run_help(path)
    assert r.returncode == 0, (
        f"jqcli {' '.join(path)} -h 退出码 {r.returncode}:\n"
        f"--- stderr ---\n{r.stderr}\n--- stdout ---\n{r.stdout}"
    )
    assert r.stdout, f"jqcli {' '.join(path)} -h stdout 为空"


@pytest.mark.parametrize("path", SUBPATHS)
def test_global_options_grouped_under_label(path):
    """任何调用 _add_global_flags(p) 的子 parser -h 都要有「全局选项」add_argument_group 标题。

    修复点:`_add_global_flags` 当前用 p.add_argument(...),没有 add_argument_group,
    所以全局选项和正经 options 平铺,视觉混乱。该函数应该用
        group = p.add_argument_group("全局选项")
        group.add_argument(...)
    才能在 -h 里出现独立的「全局选项」分组标题。
    """
    r = _run_help(path)
    assert "全局选项" in r.stdout, (
        f"jqcli {' '.join(path)} -h 缺「全局选项」分组。"
        f"\n检查 `_add_global_flags(p)` 是否用了 add_argument_group。"
        f"\n--- 截取末尾 ---\n{r.stdout[-800:]}"
    )


def test_top_level_has_mode_group():
    """顶层 jqcli -h 的 --http/--browser/--cdp/--agent 必须落在「模式」group 里。

    检测 group 标题:argparse add_argument_group 默认输出 `标题:\\n  --xxx`,即 group
    标题以冒号结尾,后接缩进选项行。允许标题名包含延伸词（如「模式选择」）,
    所以用「模式[^:\\n]*:\\n  --」这种通配模式。
    """
    import re
    r = _run_help([])
    assert r.returncode == 0
    assert re.search(r"模式[^:\n]*:\s*\n\s*--", r.stdout), (
        "顶层 jqcli -h 缺「模式」add_argument_group,或 group 标题后没紧跟 -- 选项。"
        "\n预期:独立的「模式」/「模式选择」group 标题(以冒号结尾),下含 --http / --cdp / --browser / --trace-network。"
    )


def test_top_level_has_all_mode_flags():
    """顶层 jqcli -h 必须真的暴露 --http / --cdp / --browser / --agent 四个模式 flag。

    回归背景：SKILL.md 与 docs/USAGE.md 一直把 `--agent` 写成顶层 flag，
    但 argparse 曾漏定义它，`jqcli --agent query` 直接报 unrecognized arguments，
    JQClient(agent=True) 那条独立浏览器路径等于从 CLI 无法触达。
    """
    r = _run_help([])
    assert r.returncode == 0
    for flag in ("--http", "--cdp", "--browser", "--agent"):
        assert flag in r.stdout, f"顶层 jqcli -h 缺模式 flag {flag}"


def test_top_level_has_account_group():
    """顶层 jqcli -h 的 --account 必须落在「账号」group 里。

    同 test_top_level_has_mode_group 的严格判别。
    """
    import re
    r = _run_help([])
    assert r.returncode == 0
    assert re.search(r"账号[^:\n]*:\s*\n\s*--", r.stdout), (
        "顶层 jqcli -h 缺「账号」add_argument_group,或 group 标题后没紧跟 -- 选项。"
        "\n预期:独立的「账号」group 标题(以冒号结尾),下含 --account。"
    )


def test_subcommand_global_group_appears_after_business_options():
    """「全局选项」分组必须出现在正经 options 段(或对应分组)之后,而不是挤在前面。

    防止一种 regression:误把 group.add_argument 顺序倒过来,把「全局选项」放到了业务参数前。
    """
    # 用 backtest -h 当样本:它有完整的「回测参数/history 参数/parse 参数」+ 全局选项
    r = _run_help(["backtest"])
    assert r.returncode == 0
    run_pos = r.stdout.find("回测参数")
    global_pos = r.stdout.find("全局选项")
    assert run_pos > 0, "backtest -h 缺「回测参数」分组"
    assert global_pos > 0, "backtest -h 缺「全局选项」分组"
    assert global_pos > run_pos, (
        "backtest -h 「全局选项」出现在「回测参数」前面,顺序不对。"
        "\n应保持调用顺序:业务参数 add_argument → _add_global_flags。"
    )


def _run_bare():
    """不带任何参数运行 jqcli（历史 bug：默认执行 score，会拉起浏览器）。"""
    cmd = [JQCLI_BIN] if JQCLI_BIN else [sys.executable, "-m", "cli"]
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=15,
        cwd=_REPO_ROOT,
        env={**os.environ, "PYTHONWARNINGS": "ignore"},
    )


def test_bare_invocation_prints_help():
    """空参数等价于 jqcli -h：退出码 0、输出帮助，而不是跑去执行 score。"""
    r = _run_bare()
    assert r.returncode == 0, f"jqcli 空参数退出码 {r.returncode}:\n{r.stderr}"
    assert "usage:" in r.stdout, "空参数没有打印 usage"
    assert "setup" in r.stdout and "backtest" in r.stdout, "空参数没有打印命令列表"
