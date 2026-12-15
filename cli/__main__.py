#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
jqcli CLI - 人类调试用命令行工具

底层调用 api.JQClient 实现所有功能。
AI Agent 应使用 Python API 或 MCP Server。
"""

import sys
import os
import json
import re as _re
import argparse
import configparser
from pathlib import Path

# 添加项目根目录到路径
_project_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, _project_root)
_config_path = "config.ini"

# 把 argparse 的 "invalid choice" 错误翻译为中文,其他错误走默认行为
_original_argparse_error = argparse.ArgumentParser.error
_invalid_choice_re = _re.compile(
    r"^argument \w+: invalid choice: '([^']+)' \(choose from ([^)]+)\)"
)


def _chinese_argparse_error(self, message):
    m = _invalid_choice_re.match(message)
    if m:
        # 模仿默认 error 行为: 先打印 usage, 再打印错误信息
        self.print_usage(sys.stderr)
        choice, choices_str = m.group(1), m.group(2)
        sys.stderr.write(f"\n错误: '{choice}' 不是有效命令。\n")
        sys.stderr.write(f"可用: {choices_str}\n")
        sys.stderr.write("提示: 运行 'jqcli -h' 查看所有顶层命令，或 'jqcli <命令> -h' 查看子命令。\n")
        self.exit(2)
    _original_argparse_error(self, message)


argparse.ArgumentParser.error = _chinese_argparse_error

from api import JQClient
# 命令实现已拆分到 commands/ 包
from cli.commands.score import run_score, run_query
from cli.commands.strategies import (
    run_strategies_list, run_strategies_create,
    run_strategy_run, run_strategy_history, run_strategy_code,
    run_strategy_show, run_strategy_replace, run_strategy_rename, run_strategy_delete,
    run_strategy_cancel,
    run_history_ls, run_history_stats, run_history_detail, run_history_log,
    run_history_trades, run_history_positions, run_history_delete,
    run_backtest_result, run_backtest_error, run_backtest_history,
)
from cli.commands.backtest import run_backtest_dispatch as run_backtest
from cli.commands.community import run_community_latest, run_community_detail, run_community_clone
from cli.commands.research import (
    run_research_list, run_research_show, run_research_create,
    run_research_delete, run_research_rename, run_research_download, run_research_upload,
)
from cli.commands.auth import (
    run_auth_status, run_auth_update, run_auth_login, run_auth_logout,
    run_auth_list, run_auth_add, run_auth_switch, run_auth_delete, run_auth_rename,
)
from cli.commands.tools import (
    run_tools_check, run_tools_show, run_tools_config, run_tools_upload,
)
from cli.commands.probe import (
    run_probe_list, run_probe_show, run_probe_record, run_probe_compare,
)
from cli.commands.config import (
    run_config_list, run_config_get, run_config_set,
    run_config_unset, run_config_edit, run_config_path,
)
from cli.commands.setup import run_setup_command


# 持有最近创建的 client 引用,用于退出时打印 HAR 路径
_LAST_CLIENTS: list = []


def _create_client(args):
    """根据 --cdp / --agent / --http / --browser 参数创建对应的客户端

    浏览器路径**默认走 agent**（Playwright 内置 Chromium，无头、独立 context、
    用完即关），程序因此不再依赖系统安装的 Google Chrome。`--cdp` 是开发模式：
    需要看得见窗口、需要接管用户手动开的浏览器时才显式指定。
    """
    use_cdp = getattr(args, "cdp", False)
    agent = not use_cdp  # 只有显式 --cdp 才退回 CDP 模式
    use_http = getattr(args, "http", False)
    use_browser = use_cdp or getattr(args, "browser", False) or getattr(args, "agent", False)

    # 确定模式
    if use_http:
        mode = "http"
    elif use_browser:
        mode = "browser"
    else:
        mode = "hybrid"  # 默认混合模式

    client = JQClient(
        config_path=_config_path,
        debug=args.debug,
        account=args.account,
        agent=agent,
        cookies_file=args.cookies_file,
        mode=mode,
        trace_network=getattr(args, "trace_network", False),
    )
    _LAST_CLIENTS.append(client)
    return client


def _print_last_har_path():
    """任务结束后打印最近一次生成的 HAR 路径(若有)。"""
    for client in reversed(_LAST_CLIENTS):
        har = client.har_path
        if har:
            print(f"\n网络抓取已保存: {har}")
            return


def _hint_setup_if_needed(args) -> None:
    """没有配置任何账号时，提示先跑 setup。

    只往 stderr 打一行，不改变任何命令原有的成功/失败行为，也不污染
    ``--json`` 的 stdout。
    """
    if getattr(args, "command", "") in ("setup", "auth", "config", "tools"):
        return
    try:
        from core import config as _config

        _, accounts, _ = _config.read_accounts_config()
    except Exception:  # noqa: BLE001 - 提示失败绝不能影响主流程
        return
    if accounts:
        return
    sys.stderr.write("提示: 尚未配置账号，运行 'jqcli setup' 完成初始化\n")


def main():
    parser = argparse.ArgumentParser(
        prog="jqcli",
        add_help=False,
        description="聚宽（JoinQuant）平台 CLI：积分任务、策略管理与回测、研究环境、社区。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例:
  jqcli setup                    初始化配置、登录与自检（幂等）
  jqcli score                    执行每日积分任务
  jqcli backtest strategy.py     一键回测本地策略

子命令用法: jqcli <command> --help；完整文档见 docs/USAGE.md。
""",
    )
    parser.usage = "jqcli [选项] <命令> [参数]"
    parser._positionals.title = "命令"
    parser._optionals.title = "选项"

    parser.add_argument("-h", "--help", action="help", help="显示帮助并退出")

    # 顶层 options 按用途分组,跟子命令的「全局选项」一致风格
    account_group = parser.add_argument_group("账号")
    account_group.add_argument(
        "--account", metavar="N",
        help="临时指定账号（索引/名称/手机号），必须放在命令之前",
    )

    mode_group = parser.add_argument_group("模式")
    mode_group.add_argument("--http", action="store_true", help="强制 HTTP 模式（失败直接返回）")
    mode_group.add_argument(
        "--cdp", action="store_true",
        help="开发模式：接管/启动可见 Chrome，结束后保留（需系统 Chrome，各平台自动查找）",
    )
    mode_group.add_argument(
        "--browser", action="store_true",
        help="强制浏览器模式（默认用内置 Chromium，无头）",
    )
    mode_group.add_argument(
        "--agent", action="store_true",
        help="同 --browser（保留兼容）",
    )
    mode_group.add_argument("--trace-network", action="store_true", help="录制浏览器网络请求到 traces/*.har")

    output_group = parser.add_argument_group("输出")
    output_group.add_argument("--debug", action="store_true", help="调试模式（保存截图）")
    output_group.add_argument("--json", action="store_true", help="以 JSON 输出（脚本/Agent 友好）")

    advanced_group = parser.add_argument_group("高级")
    advanced_group.add_argument(
        "--cookies-file", metavar="FILE", default=None,
        help="指定 cookies 文件（默认 joinquant_cookies.json）",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<命令>", prog="jqcli")

    def _cn_help(p):
        """把 argparse 自带的 -h 说明换成中文，与顶层保持一致。"""
        for action in p._actions:
            if action.dest == "help":
                action.help = "显示帮助并退出"

    def _add_global_flags(p):
        """给子解析器添加全局 flags(仅限非 mode 相关的;mode 相关 flag 在顶层定义,避免 argparse 重复定义冲突)

        用 add_argument_group 包一层「全局选项」,在 -h 中跟业务 options 视觉分离。
        调用时机:在业务参数 add_argument 之后,这样 -h 中「全局选项」自然出现在业务参数段之后。

        注意:--account 不在此处定义,只在顶层 parser 定义,详见顶层 parser 注释。
        """
        p._positionals.title = "参数"
        p._optionals.title = "选项"
        global_group = p.add_argument_group("全局选项")
        global_group.add_argument("--debug", action="store_true", help="开启调试模式（保存截图）")
        global_group.add_argument("--json", action="store_true", help="JSON 格式输出")
        global_group.add_argument("--cookies-file", default=None,
                                  help="cookies 文件路径（默认 joinquant_cookies.json）")
        # 注意:--browser/--http/--cdp/--agent/--trace-network 只在顶层 parser 定义,
        # 因为 argparse 在 subparser 重复定义时会把这些 flag 让给 subparser,导致顶层拿不到值。

    # setup（放在最前：第一次使用的人应该先看到它）
    setup_parser = subparsers.add_parser(
        "setup", help="初始化配置、登录与自检",
        description="一次性把用起来必需的东西配好：检查环境依赖、生成配置、"
                    "写入账号、登录、跑一遍功能自检。重复执行是安全的（幂等）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""人类用户（逐项提问）：
  jqcli setup

Agent / CI（一次性配齐，不提问）：
  printf '%s' "$JQ_PASS" | jqcli setup --yes -u 15500000000 --account-name 主力 --password-stdin --json
  jqcli setup --check --json                 # 只体检，不写任何文件

密码取值优先级：--password-stdin > 环境变量 JQCLI_PASSWORD > --password。
--password 会出现在进程列表里，能用 stdin 就别用它。

退出码：0 已就绪 / 1 未就绪（看 code） / 2 参数错误。
""",
    )
    setup_parser.add_argument(
        "-y", "--yes", action="store_true",
        help="不提问，用参数直接配齐（stdin 非终端时自动生效）",
    )
    setup_parser.add_argument("-u", "--username", help="聚宽手机号")
    setup_parser.add_argument("-p", "--password", help="密码（会出现在进程列表，建议改用 --password-stdin）")
    setup_parser.add_argument(
        "--password-stdin", action="store_true",
        help="从标准输入读一行作为密码（推荐 Agent 使用）",
    )
    setup_parser.add_argument("-n", "--account-name", help="账号显示名称，默认「主要账号」")
    setup_parser.add_argument(
        "--accounts-file", metavar="PATH",
        help="批量账号文件（JSON 或 INI，'-' 表示从标准输入读）",
    )
    setup_default_group = setup_parser.add_mutually_exclusive_group()
    setup_default_group.add_argument(
        "--set-default", dest="set_default", action="store_true", default=True,
        help="把新写入的账号设为默认（默认行为）",
    )
    setup_default_group.add_argument(
        "--no-set-default", dest="set_default", action="store_false",
        help="不改变当前默认账号",
    )
    setup_parser.add_argument("--no-login", action="store_true", help="只写配置，不登录")
    setup_parser.add_argument(
        "--check", action="store_true",
        help="只体检：不写配置文件、不登录，只报告现状（优先级高于 --yes）",
    )
    setup_parser.add_argument("--full", action="store_true", help="自检扩展到全部模块（含社区、回测历史库）")
    setup_parser.add_argument("--force", action="store_true", help="覆盖已存在的同名账号")
    setup_parser.add_argument(
        "--timeout", type=float, default=10.0, metavar="SECONDS",
        help="单项网络检查超时秒数，默认 10",
    )
    # jqtools 自定义库：库里的配置由 jqcli 管理；按功能开关收集，
    # 只把开启功能所需的配置写进 config.ini，注入后上传研究环境。
    jqtools_group = setup_parser.add_argument_group(
        "jqtools 库配置",
        "库内配置由 jqcli 收集管理：只配置已开启功能需要的项，"
        "注入后连同库一起上传到聚宽研究环境。",
    )
    jqtools_group.add_argument(
        "--no-jqtools", dest="jqtools", action="store_false", default=True,
        help="跳过 jqtools 配置收集与上传",
    )
    jqtools_group.add_argument(
        "--no-jqtools-upload", dest="jqtools_upload", action="store_false", default=True,
        help="只把配置写进 config.ini，不上传库",
    )
    feishu_group = jqtools_group.add_mutually_exclusive_group()
    feishu_group.add_argument(
        "--jqtools-feishu", dest="jqtools_feishu", action="store_true", default=None,
        help="启用飞书告警（需再给 app id / secret / 接收方）",
    )
    feishu_group.add_argument(
        "--no-jqtools-feishu", dest="jqtools_feishu", action="store_false",
        help="关闭飞书告警",
    )
    jqtools_group.add_argument(
        "--jqtools-trade-bridge", dest="jqtools_trade_bridge", default=None,
        choices=["none", "qmt", "mini", "ths", "zx"],
        help="启用交易桥并选类型；none 表示关闭",
    )
    jqtools_group.add_argument("--jqtools-feishu-app-id", default=None, help="飞书应用 ID")
    jqtools_group.add_argument("--jqtools-feishu-app-secret", default=None, help="飞书应用 Secret")
    jqtools_group.add_argument("--jqtools-feishu-receive-id", default=None, help="飞书接收方 ID")
    jqtools_group.add_argument(
        "--jqtools-feishu-receive-id-type", default=None,
        help="接收方类型：chat_id / open_id",
    )
    jqtools_group.add_argument("--jqtools-qmt-server", default=None, help="QMT 服务端地址")
    jqtools_group.add_argument("--jqtools-qmt-api-key", default=None, help="QMT API Key")
    jqtools_group.add_argument("--jqtools-qmt-account", default=None, help="QMT 账户号（仅 qmt）")
    jqtools_group.add_argument("--jqtools-ths-server", default=None, help="同花顺跟单器地址")
    jqtools_group.add_argument("--jqtools-ths-token", default=None, help="同花顺跟单器 Token")
    jqtools_group.add_argument("--jqtools-zx-server", default=None, help="中信跟单器地址")
    jqtools_group.add_argument("--jqtools-zx-token", default=None, help="中信跟单器 Token")
    jqtools_group.add_argument(
        "--jqtools-set", dest="jqtools_set", action="append", default=[], metavar="KEY=VALUE",
        help="通用覆盖任意 jqtools 配置项，可重复",
    )
    _add_global_flags(setup_parser)
    setup_parser.set_defaults(func=run_setup_command)

    # score
    score_parser = subparsers.add_parser(
        "score", help="执行积分任务（签到 + 阅读）",
        description="每日积分任务：自动签到 + 阅读文章领取积分。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli score                 # 执行积分任务
  jqcli score --json          # JSON 格式输出
  jqcli score --debug         # 调试模式（保存关键步骤截图）
""",
    )
    _add_global_flags(score_parser)
    score_parser.set_defaults(func=run_score)

    # query
    query_parser = subparsers.add_parser(
        "query", help="查询当前积分",
        description="查询当前账号的总积分（用于验证登录态 + 跑分任务前后对照）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli query                  # 输出当前积分
  jqcli query --json          # JSON 格式输出
""",
    )
    _add_global_flags(query_parser)
    query_parser.set_defaults(func=run_query)

    # config（配置项查看与编辑：不创建 client、不发网络请求、无需登录）
    config_parser = subparsers.add_parser(
        "config", help="查看/修改配置项（无需登录）",
        description="查看和编辑 ~/.jqcli/config.ini 的全部配置项。键统一写成 "
                    "section.option，例如 settings.active_index、jqtools.feishu、"
                    "account_0.username。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config                                   # 列出全部配置项（敏感值明文）
  jqcli config get jqtools.feishu                # 查看单项
  jqcli config set jqtools.feishu true           # 开启飞书告警
  jqcli config set paths.hk_img_path img/hk.png  # 改验证码图片路径
  jqcli config set account_0.username 15500000000
  jqcli config unset jqtools.feishu_app_secret   # 删除该键，恢复默认
  jqcli config edit                              # 交互逐项编辑
  jqcli config path                              # 配置文件路径与权限

敏感值默认显示明文（只有本机可见），加 --mask 可隐藏。
""",
    )
    config_parser.add_argument("--mask", action="store_true", help="隐藏敏感值（默认显示明文）")
    config_parser.add_argument("--verbose", action="store_true", help="附加每项的用途说明")
    _add_global_flags(config_parser)
    config_sub = config_parser.add_subparsers(dest="config_action", metavar="<动作>")
    config_parser.set_defaults(func=run_config_list)

    config_list = config_sub.add_parser(
        "list", help="列出全部配置项",
        description="按分组列出全部配置项；未设置的项显示默认值，敏感值明文显示。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config list                 # 人类可读
  jqcli config list --json          # 结构化输出（脚本用）
  jqcli config list --mask          # 隐藏敏感值
""",
    )
    config_list.add_argument("--mask", action="store_true", help="隐藏敏感值（默认显示明文）")
    config_list.add_argument("--verbose", action="store_true", help="附加每项的用途说明")
    _add_global_flags(config_list)
    config_list.set_defaults(func=run_config_list)

    config_get = config_sub.add_parser(
        "get", help="查看单个配置项",
        description="查看单个配置项的当前值；未设置时回退默认值并注明。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config get settings.active_index
  jqcli config get jqtools.feishu --json
""",
    )
    config_get.add_argument("key", help="配置键，形如 section.option")
    config_get.add_argument("--mask", action="store_true", help="隐藏敏感值（默认显示明文）")
    _add_global_flags(config_get)
    config_get.set_defaults(func=run_config_get)

    config_set = config_sub.add_parser(
        "set", help="修改单个配置项",
        description="校验后写入单个配置项。布尔项接受 true/false/yes/no/1/0；"
                    "交易桥类型只能填 qmt/mini/ths/zx。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config set jqtools.trade_bridge true
  jqcli config set jqtools.trade_bridge_vendor qmt
  jqcli config set settings.max_verification_attempts 8
""",
    )
    config_set.add_argument("key", help="配置键，形如 section.option")
    config_set.add_argument("value", help="新值")
    config_set.add_argument("--mask", action="store_true", help="回显时隐藏敏感值")
    _add_global_flags(config_set)
    config_set.set_defaults(func=run_config_set)

    config_unset = config_sub.add_parser(
        "unset", help="删除单个配置项（恢复默认）",
        description="删除配置项，让它回到代码里的默认值。账号字段不支持 unset。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config unset jqtools.feishu_app_secret
""",
    )
    config_unset.add_argument("key", help="配置键，形如 section.option")
    _add_global_flags(config_unset)
    config_unset.set_defaults(func=run_config_unset)

    config_edit = config_sub.add_parser(
        "edit", help="交互逐项编辑",
        description="逐项提示当前值，回车跳过，输入新值即修改；退出时一次写入。"
                    "账号字段请用 jqcli auth 或 jqcli config set 修改。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config edit                 # 逐项编辑
  jqcli config edit --mask          # 敏感项隐藏
""",
    )
    config_edit.add_argument("--mask", action="store_true", help="敏感项隐藏")
    config_edit.add_argument("--all", action="store_true", help="未开启功能的配置项也强制编辑")
    _add_global_flags(config_edit)
    config_edit.set_defaults(func=run_config_edit)

    config_path = config_sub.add_parser(
        "path", help="显示配置文件路径",
        description="显示当前配置文件路径、是否存在、权限。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli config path
  jqcli config path --json
""",
    )
    _add_global_flags(config_path)
    config_path.set_defaults(func=run_config_path)
    for _p in (config_parser, config_list, config_get, config_set,
               config_unset, config_edit, config_path):
        _cn_help(_p)

    # tools：自定义库（检查 / 补充配置 / 注入上传）
    tools_parser = subparsers.add_parser(
        "tools", help="自定义库检查、配置与上传",
        description="管理 jqtools 自定义库：体检配置完整性、补充配置、"
                    "把带配置的库上传到聚宽研究环境。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli tools check             # 体检：功能开关/配置/库文件
  jqcli tools show              # 预览会注入哪些常量
  jqcli tools config            # 交互补充配置（按功能开关展开）
  jqcli tools config --set feishu=true
  jqcli tools upload --dry-run  # 只看会传什么，不联网
  jqcli tools upload            # 注入配置后上传（需登录）
""",
    )
    tools_parser.add_argument("--mask", action="store_true", help="隐藏敏感值（默认明文）")
    _add_global_flags(tools_parser)
    tools_sub = tools_parser.add_subparsers(dest="tools_action", metavar="<动作>")
    tools_parser.set_defaults(func=run_tools_check)

    tools_check = tools_sub.add_parser(
        "check", help="检查配置与库文件是否就绪",
        description="只读体检：功能开关、开启功能的配置是否齐全、库文件是否存在、"
                    "将要上传哪些文件。全部就绪退出码 0，有缺口退出码 1。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli tools check          # 人类可读
  jqcli tools check --json   # 结构化输出（脚本用）
""",
    )
    _add_global_flags(tools_check)
    tools_check.set_defaults(func=run_tools_check)

    tools_show = tools_sub.add_parser(
        "show", help="预览将注入的常量",
        description="列出本地源文件 → 研究环境文件名，以及每个文件会被写入的常量。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli tools show             # 常量明文
  jqcli tools show --mask      # 敏感常量打码
  jqcli tools show --json
""",
    )
    tools_show.add_argument("--mask", action="store_true", help="隐藏敏感值（默认明文）")
    _add_global_flags(tools_show)
    tools_show.set_defaults(func=run_tools_show)

    tools_config = tools_sub.add_parser(
        "config", help="补充自定义库配置",
        description="按功能开关逐项补充配置：先问是否启用功能，启用的才问配置项。"
                    "非交互环境用 --set KEY=VALUE。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli tools config                             # 交互
  jqcli tools config --set feishu=true           # 开飞书告警
  jqcli tools config --set feishu_app_id=cli_xxx --set feishu_app_secret=xxx
""",
    )
    tools_config.add_argument(
        "--set", action="append", dest="set_values", metavar="KEY=VALUE",
        help="非交互写入，可重复；键可省略 jqtools. 前缀",
    )
    _add_global_flags(tools_config)
    tools_config.set_defaults(func=run_tools_config)

    tools_upload = tools_sub.add_parser(
        "upload", help="注入配置并上传到研究环境",
        description="读取 [jqtools] 配置、注入常量、上传到聚宽研究环境根目录（同名覆盖）。"
                    "需要登录；--dry-run 只打印计划。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli tools upload --dry-run   # 不联网，只看会传什么
  jqcli tools upload             # 真上传（需登录）
""",
    )
    tools_upload.add_argument("--dry-run", action="store_true", dest="dry_run",
                              help="只打印上传计划，不联网")
    _add_global_flags(tools_upload)
    tools_upload.set_defaults(func=run_tools_upload)

    for _p in (tools_parser, tools_check, tools_show, tools_config, tools_upload):
        _cn_help(_p)

    # probe：浏览器规格录制与 HTTP 对照
    probe_parser = subparsers.add_parser(
        "probe", help="浏览器规格录制与 HTTP 对照",
        description="把浏览器实现当作「人类操作的可执行规格」：录制真实浏览器的请求序列作为基线，"
                    "再跑纯 HTTP 实现与基线比对，暴露实现偏离规格的地方。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli probe list                       # 已登记的规格与基线状态
  jqcli probe show run_score_task        # 打开哪个地址、点哪些按钮、必须发哪些请求
  jqcli probe record run_score_task --yes    # 浏览器真实跑一遍，写基线
  jqcli probe compare run_score_task --yes   # HTTP 跑一遍，与基线比对
""",
    )
    _add_global_flags(probe_parser)
    probe_sub = probe_parser.add_subparsers(dest="probe_action", metavar="<动作>")
    probe_parser.set_defaults(func=run_probe_list)

    probe_list = probe_sub.add_parser(
        "list", help="列出已登记的规格与基线状态",
        description="列出可对照的操作、真实动作摘要、是否有基线、副作用。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli probe list
  jqcli probe list --json
""",
    )
    _add_global_flags(probe_list)
    probe_list.set_defaults(func=run_probe_list)

    probe_show = probe_sub.add_parser(
        "show", help="打印某个操作的人类动作记录",
        description="打印规格：进入哪个地址、要点哪些按钮、HTTP 实现必须发出哪些请求。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli probe show run_score_task
  jqcli probe show run_score_task --json
""",
    )
    probe_show.add_argument("op", help="操作名（见 jqcli probe list）")
    _add_global_flags(probe_show)
    probe_show.set_defaults(func=run_probe_show)

    probe_record = probe_sub.add_parser(
        "record", help="用真实浏览器录制基线",
        description="用独立浏览器（不接管已开的 Chrome）执行一次该操作，抓取 joinquant "
                    "XHR/fetch 请求，归一化后写入 probe/baselines/<op>.json。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli probe record run_score_task          # 只打印副作用提示
  jqcli probe record run_score_task --yes    # 真执行并录制
""",
    )
    probe_record.add_argument("op", help="操作名（见 jqcli probe list）")
    probe_record.add_argument("--yes", action="store_true", help="确认执行（会真实改变账户状态）")
    _add_global_flags(probe_record)
    probe_record.set_defaults(func=run_probe_record)

    probe_compare = probe_sub.add_parser(
        "compare", help="HTTP 实现与基线比对",
        description="用纯 HTTP 执行一次该操作，抓取它发出的请求，与浏览器基线比对，"
                    "输出缺失/多余/字段不符/顺序四类差异。missing 或 field 非空退出码 1。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli probe compare run_score_task           # 只打印副作用提示
  jqcli probe compare run_score_task --yes     # 真执行并对照
  jqcli probe compare run_score_task --yes --json
""",
    )
    probe_compare.add_argument("op", help="操作名（见 jqcli probe list）")
    probe_compare.add_argument("--yes", action="store_true", help="确认执行（会真实改变账户状态）")
    _add_global_flags(probe_compare)
    probe_compare.set_defaults(func=run_probe_compare)

    for _p in (probe_parser, probe_list, probe_show, probe_record, probe_compare):
        _cn_help(_p)


    # auth
    auth_parser = subparsers.add_parser(
        "auth", help="账号认证与切换",
        description="账号认证、登录态管理、cookie 维护。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth status            # 检查当前认证状态
  jqcli auth update            # 刷新登录态（失效时自动 fallback 浏览器重新登录）
  jqcli auth list              # 列出所有已配置账号
  jqcli auth add -n work -u 13800000000 -p 'mypwd'   # 添加新账号
""",
    )
    auth_sub = auth_parser.add_subparsers(dest="subcommand")

    auth_status = auth_sub.add_parser(
        "status", help="检查认证状态",
        description="检查当前账号是否已登录 + cookie 是否有效（最快判断登录态的方式）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth status            # 输出当前认证状态
""",
    )
    _add_global_flags(auth_status)
    auth_status.set_defaults(func=run_auth_status)

    auth_update = auth_sub.add_parser(
        "update", help="检查登录状态和手机号，更新缓存；失效自动登录",
        description="强制刷新：检查 cookie + 手机号，失效时自动 fallback 浏览器重新登录。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_global_flags(auth_update)
    auth_update.set_defaults(func=run_auth_update)

    auth_login = auth_sub.add_parser(
        "login", help="强制重新登录，更新 cookie 和登录状态",
        description="强制走浏览器重新登录，更新本地 cookie + 登录态缓存。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth login             # 浏览器交互登录当前账号
""",
    )
    _add_global_flags(auth_login)
    auth_login.set_defaults(func=run_auth_login)

    auth_logout = auth_sub.add_parser(
        "logout", help="清除登录态缓存（logout）",
        description="清除当前账号的本地登录态缓存（不删除账号配置）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth logout            # 只清状态,保留账号配置和 cookies
  jqcli auth logout --cookies  # 同时清 cookies 文件
""",
    )
    auth_logout.add_argument("--cookies", action="store_true", help="同时清除 cookies 文件")
    _add_global_flags(auth_logout)
    auth_logout.set_defaults(func=run_auth_logout)

    auth_list = auth_sub.add_parser(
        "list", help="列出所有账号",
        description="列出所有已配置的聚宽账号（标记当前默认账号）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth list              # 列出所有账号
""",
    )
    _add_global_flags(auth_list)
    auth_list.set_defaults(func=run_auth_list)

    auth_add = auth_sub.add_parser(
        "add", help="添加账号",
        description="添加一个新聚宽账号到本地配置（不立即登录）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth add -n work -u 13800000000 -p 'mypwd'   # 添加名为 work 的账号
  jqcli auth add -u 13800000000 -p 'mypwd'          # 不命名,自动用手机号作名
""",
    )
    auth_add.add_argument("-n", "--name", help="账号名称（自定义）")
    auth_add.add_argument("-u", "--username", required=True, help="用户名（手机号）")
    auth_add.add_argument("-p", "--password", required=True, help="密码")
    _add_global_flags(auth_add)
    auth_add.set_defaults(func=run_auth_add)

    auth_switch = auth_sub.add_parser(
        "switch", help="切换账号",
        description="切换默认账号为指定索引对应的账号（索引看 auth list）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth list              # 先看账号索引
  jqcli auth switch 2          # 切到索引 2 的账号
  jqcli --account 2 strategies list   # 或临时指定账号(不改默认)
""",
    )
    auth_switch.add_argument("index", type=int, help="账号索引")
    _add_global_flags(auth_switch)
    auth_switch.set_defaults(func=run_auth_switch)

    auth_delete = auth_sub.add_parser(
        "delete", help="删除账号",
        description="从本地配置删除指定索引的账号（不登出当前会话）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth list              # 先看账号索引
  jqcli auth delete 2          # 删除索引 2 的账号
""",
    )
    auth_delete.add_argument("index", type=int, help="账号索引")
    _add_global_flags(auth_delete)
    auth_delete.set_defaults(func=run_auth_delete)

    auth_rename = auth_sub.add_parser(
        "rename", help="重命名账号",
        description="修改指定索引账号的本地名称。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli auth rename 2 -n newname    # 把索引 2 改名为 newname
""",
    )
    auth_rename.add_argument("index", type=int, help="账号索引")
    auth_rename.add_argument("-n", "--name", required=True, help="新名称")
    _add_global_flags(auth_rename)
    auth_rename.set_defaults(func=run_auth_rename)

    # strategies
    strategies_parser = subparsers.add_parser(
        "strategies", help="策略管理与回测历史",
        description="聚宽策略的 CRUD、回测运行、回测历史查询。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies list                       # 列出所有策略
  jqcli strategies run my_strategy           # 运行策略回测（默认日期/资金）
  jqcli strategies run my_strategy --start 2024-01-01 --end 2024-12-31 --capital 500000
  jqcli strategies history                    # 查看最近回测历史
  jqcli strategies replace my_strategy ./v2.py  # 用本地文件替换策略代码
  jqcli strategies delete old_strategy        # 删除策略（支持模糊匹配）
""",
    )
    strategies_sub = strategies_parser.add_subparsers(dest="subcommand")

    s_list = strategies_sub.add_parser(
        "list", help="列出所有策略",
        description="列出聚宽平台账号下所有策略（含算法 ID + 最近修改时间 + 回测数）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies list                    # 列出所有策略
  jqcli strategies list --json            # JSON 输出(便于 AI Agent 解析)
""",
    )
    _add_global_flags(s_list)
    s_list.set_defaults(func=run_strategies_list)

    s_create = strategies_sub.add_parser(
        "create", help="创建策略",
        description="创建一个新的空策略。type: empty/stock/future/margin/multi_factor/portfolio。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies create my_strategy          # 默认 empty 类型
  jqcli strategies create my_strategy stock    # 创建股票策略模板
""",
    )
    s_create.add_argument("name", help="策略名称")
    s_create.add_argument("type", nargs="?", default="empty", help="策略类型")
    _add_global_flags(s_create)
    s_create.set_defaults(func=run_strategies_create)

    # strategies history 子命令组（history 本身默认等同于 history ls）
    s_history = strategies_sub.add_parser(
        "history", help="回测历史与记录管理",
        description="按策略查询聚宽平台的回测记录（HTTP 模式优先）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history --strategy my_strategy    # 列出该策略最近 50 条回测
  jqcli strategies history --strategy my_strategy --status failed   # 仅看失败回测
  jqcli strategies history --strategy my_strategy --all --status done   # 列出该策略所有成功的回测
""",
    )
    s_history.add_argument("--strategy", help="策略名称（必填，handler 检查）")
    s_history.add_argument("--status", default="all", help="状态筛选 (all/done/failed/running)")
    s_history.add_argument("--limit", type=int, default=50, help="返回数量")
    s_history.add_argument("--all", action="store_true", help="返回该策略下的全部回测（不限 limit）")
    _add_global_flags(s_history)
    s_history.set_defaults(func=run_history_ls)
    s_history_sub = s_history.add_subparsers(dest="history_action", help="子命令")

    # history ls（等同于 history）
    s_history_ls = s_history_sub.add_parser(
        "ls", help="按策略列出回测记录",
        description="按策略查询聚宽平台的回测记录（HTTP 模式优先）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history ls --strategy my_strategy    # 列出该策略最近 50 条回测
  jqcli strategies history ls --strategy my_strategy --status failed   # 仅看失败回测
  jqcli strategies history ls --strategy my_strategy --all   # 列出该策略全部回测
""",
    )
    s_history_ls.add_argument("--strategy", required=True, help="策略名称（必填）")
    s_history_ls.add_argument("--status", default="all", help="状态筛选 (all/done/failed/running)")
    s_history_ls.add_argument("--limit", type=int, default=50, help="返回数量")
    s_history_ls.add_argument("--all", action="store_true", help="返回该策略下的全部回测（不限 limit）")
    _add_global_flags(s_history_ls)
    s_history_ls.set_defaults(func=run_history_ls)

    # history stats
    s_history_stats = s_history_sub.add_parser(
        "stats", help="查看回测统计指标",
        description="查看单次回测的统计指标（总收益/年化/夏普/最大回撤等汇总）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history stats <回测ID>
""",
    )
    s_history_stats.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_history_stats)
    s_history_stats.set_defaults(func=run_history_stats)

    # history log
    s_history_log = s_history_sub.add_parser(
        "log", help="查看回测日志（返回数据可能不全）",
        description=(
            "查看回测日志。\n"
            "⚠️  后端接口可能截断数据，返回条数少于实际日志。\n"
            "完整日志建议用 jqcli backtest 一键回测，日志会自动落盘到 result_jq/ 目录。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history log <回测ID>              # 拉取全部（默认）
  jqcli strategies history log <回测ID> --no-all     # 只取单页
  jqcli strategies history log <回测ID> --error     # 只看错误日志
""",
    )
    s_history_log.add_argument("backtest_id", help="回测 ID")
    s_history_log.add_argument("--offset", type=int, default=0, help="分页偏移（默认 0）")
    s_history_log.add_argument("--error", action="store_true", help="只看错误日志")
    s_history_log.add_argument(
        "--no-all", dest="all", action="store_false", default=True,
        help="不拉全部，只取单页（默认拉全部）",
    )
    s_history_log.add_argument("--max-pages", type=int, default=50, help="最大页数（默认 50）")
    _add_global_flags(s_history_log)
    s_history_log.set_defaults(func=run_history_log)

    # history trades
    s_history_trades = s_history_sub.add_parser(
        "trades", help="查看回测交易记录（返回数据可能不全）",
        description=(
            "查看回测期间的每笔成交（买卖股票/价格/数量/手续费）。\n"
            "⚠️  后端接口返回的交易笔数可能少于实际回测区间的全部交易。\n"
            "完整交易明细建议在策略中用 log.info() 输出每笔 order，回测后从落盘日志解析。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history trades <回测ID>
""",
    )
    s_history_trades.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_history_trades)
    s_history_trades.set_defaults(func=run_history_trades)

    # history positions
    s_history_positions = s_history_sub.add_parser(
        "positions", help="查看回测每日持仓（返回数据可能不全）",
        description=(
            "查看回测期间的每日持仓快照（日期/股票/数量/成本/市值）。\n"
            "⚠️  后端接口返回的持仓日期范围可能远少于实际回测区间。\n"
            "完整持仓建议在策略中用 log.info() 输出，回测后从落盘日志解析。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history positions <回测ID>
""",
    )
    s_history_positions.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_history_positions)
    s_history_positions.set_defaults(func=run_history_positions)

    # history delete
    s_history_delete = s_history_sub.add_parser(
        "delete", help="删除回测记录",
        description="删除指定回测记录（--compile 仅删编译记录，保留回测）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history delete <回测ID>
  jqcli strategies history delete <回测ID> --compile   # 仅删编译记录
""",
    )
    s_history_delete.add_argument("backtest_id", help="回测 ID")
    s_history_delete.add_argument("--compile", action="store_true", help="仅删除编译记录")
    _add_global_flags(s_history_delete)
    s_history_delete.set_defaults(func=run_history_delete)

    # history detail
    s_history_detail = s_history_sub.add_parser(
        "detail", help="查看回测详情（含源码）",
        description="查看单次回测的详情（参数 + 源码 + 关键指标）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies history detail <回测ID>
""",
    )
    s_history_detail.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_history_detail)
    s_history_detail.set_defaults(func=run_history_detail)

    # history 本身（无子命令时默认执行 ls）
    s_history.set_defaults(func=run_history_ls)

    s_run = strategies_sub.add_parser(
        "run", help="运行策略回测",
        description="运行已存在的策略的回测。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies run my_strategy                                  # 默认日期/资金
  jqcli strategies run my_strategy --start 2024-01-01 --end 2024-12-31
  jqcli strategies run my_strategy --capital 500000                # 50万起
  jqcli strategies run my_strategy --frequency minute              # 分钟级回测
""",
    )
    s_run.add_argument("name", help="策略名称")
    s_run.add_argument("--start", default="", help="开始日期 YYYY-MM-DD")
    s_run.add_argument("--end", default="", help="结束日期 YYYY-MM-DD")
    s_run.add_argument("--capital", default=None, help="起始资金")
    s_run.add_argument("--frequency", default="daily", help="频率 (daily/minute/tick)")
    _add_global_flags(s_run)
    s_run.set_defaults(func=run_strategy_run)

    s_show = strategies_sub.add_parser(
        "show", help="显示策略代码",
        description="在终端打印聚宽平台上的策略代码（不写入本地）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies show my_strategy        # 终端查看代码
  jqcli strategies show my_strategy --json # JSON 输出
""",
    )
    s_show.add_argument("name", help="策略名称")
    _add_global_flags(s_show)
    s_show.set_defaults(func=run_strategy_show)

    s_code = strategies_sub.add_parser(
        "code", help="保存策略代码到本地文件",
        description="把聚宽平台上的策略代码下载到本地文件（与 show 的区别：保存到文件而非终端打印）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies code my_strategy ./my_strategy.py    # 保存到指定路径
""",
    )
    s_code.add_argument("name", help="策略名称")
    s_code.add_argument("save_path", help="保存路径")
    _add_global_flags(s_code)
    s_code.set_defaults(func=run_strategy_code)

    s_replace = strategies_sub.add_parser(
        "replace", help="替换策略代码",
        description="用本地 .py 文件替换聚宽平台上的策略代码。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies replace my_strategy ./v2.py
""",
    )
    s_replace.add_argument("name", help="策略名称")
    s_replace.add_argument("file_path", help="本地策略文件路径")
    _add_global_flags(s_replace)
    s_replace.set_defaults(func=run_strategy_replace)

    s_rename = strategies_sub.add_parser(
        "rename", help="重命名策略",
        description="修改聚宽平台上的策略名称（不影响代码和回测记录）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies rename my_strategy new_name
""",
    )
    s_rename.add_argument("name", help="策略名称")
    s_rename.add_argument("new_name", help="新名称")
    _add_global_flags(s_rename)
    s_rename.set_defaults(func=run_strategy_rename)

    s_delete = strategies_sub.add_parser(
        "delete", help="删除策略（支持单个或多个）",
        description="删除一个或多个策略。名称支持模糊匹配。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies delete old_strategy              # 删除单个
  jqcli strategies delete a b c                     # 批量删除（模糊匹配）
""",
    )
    s_delete.add_argument("names", nargs="+", help="策略名称（支持模糊匹配，多个用空格分隔）")
    _add_global_flags(s_delete)
    s_delete.set_defaults(func=run_strategy_delete)

    s_cancel = strategies_sub.add_parser(
        "cancel", help="取消正在运行的回测",
        description="取消一个正在运行的回测。\n"
                    "默认走 HTTP 模式（POST /algorithm/index/cancel + window.tokenData，0.9s 完成）。\n"
                    "需要 --browser 模式时用 BacktestCanceller 三步流程（点取消 → 弹窗确认 → 等状态）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies cancel 4e04dd07fa53...    # 默认 HTTP 模式取消
  jqcli --browser strategies cancel 4e04dd...  # 强制浏览器模式
""",
    )
    s_cancel.add_argument("backtest_id", help="回测 ID（32 字符长 ID）")
    _add_global_flags(s_cancel)
    s_cancel.set_defaults(func=run_strategy_cancel)

    # backtest — 聚宽回测管理 (跑 / 历史 / 解析 / 列表)
    backtest_parser = subparsers.add_parser(
        "backtest",
        help="一键回测本地策略",
        usage="jqcli backtest [command_or_file] [args ...]\n\n"
              "      command_or_file 是本地策略文件路径、或子命令关键字 (run / history / parse / all)。\n"
              "      `jqcli backtest run <file>` 跟 `jqcli backtest <file>` 完全等价。\n"
              "      跑平台上已有的策略用 `jqcli strategies run <名称>`(不上传代码)。",
        description=(
            "聚宽回测管理。第一个位置参决定走哪条路径:\n"
            "  - .py 文件路径  →  上传代码并跑回测(简写,等价于 `run` 子命令)\n"
            "  - history / parse / all  →  进入对应子用法\n"
            "\n"
            "运行平台已有策略(不上传本地代码)请用 `jqcli strategies run <名称>`。\n"
            "详细示例和参数分组见末尾。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""\
快速开始
────────
  # 跑回测 —— 简写跟显式 run 完全等价,挑一个用
  jqcli backtest ./my_strategy.py --start 2024-01-01 --end 2024-12-31
  jqcli backtest run ./my_strategy.py --start 2024-01-01 --end 2024-12-31
  jqcli strategies run my_strategy --start 2024-01-01 --end 2024-12-31
                                                                  # 跑平台已有策略(不上传代码)

  # 自定义参数
  jqcli backtest ./my_strategy.py --capital 500000 --frequency minute --use-credit

  # 历史 / 解析 / 列表
  jqcli backtest history --strategy my_strategy --limit 20
  jqcli backtest history <回测ID>                                # 单条详情
  jqcli backtest parse result_jq/my_strategy_xxx/run.log
  jqcli backtest all                                            # 平台最近 10 条 (HTTP)

参数分组
────────
  回测   --start / --end / --capital / --frequency / --use-credit
  history --strategy <必填> / --status / --limit / --sort / --order
  parse   --markdown / --no-output
  全局    --debug / --json / --cookies-file""",
    )
    backtest_parser.add_argument(
        "command_or_file", nargs="?", default=None,
        help="本地策略文件路径,或子命令 (run / history / parse / all)",
    )
    backtest_parser.add_argument(
        "backtest_id", nargs="?", default=None,
        help="回测 ID,仅 `jqcli backtest history <ID>` 查单条时用",
    )
    backtest_parser.add_argument(
        "log_file", nargs="?", default=None,
        help="日志文件路径,仅 `jqcli backtest parse <log>` 时用",
    )
    # options 按用法分组,argparse help 按 add_argument_group 顺序列出
    run_group = backtest_parser.add_argument_group(
        "回测参数(只有 `backtest [run] <file>` 跑回测时生效)",
    )
    run_group.add_argument("--start", default="", help="开始日期 YYYY-MM-DD")
    run_group.add_argument("--end", default="", help="结束日期 YYYY-MM-DD")
    run_group.add_argument("--capital", default=None, help="起始资金 (默认 100000)")
    run_group.add_argument("--frequency", default="daily", help="频率: daily / minute / tick")
    run_group.add_argument("--use-credit", action="store_true",
                           help="免费时长不足时,消耗积分继续跑回测")

    history_group = backtest_parser.add_argument_group(
        "history 参数(只有 `backtest history [..]` 时生效)",
    )
    history_group.add_argument("--strategy", default=None,
                              help="策略名(历史列表筛选,建议必填)")
    history_group.add_argument("--status", default=None,
                              help="状态筛选: done / failed / running")
    history_group.add_argument("--limit", type=int, default=50, help="返回条数 (默认 50)")
    history_group.add_argument("--sort", default="created_at", help="排序字段 (默认 created_at)")
    history_group.add_argument("--order", default="desc", help="排序方向: asc / desc (默认 desc)")

    parse_group = backtest_parser.add_argument_group(
        "parse 参数(只有 `backtest parse [..]` 时生效)",
    )
    parse_group.add_argument("--markdown", action="store_true",
                            help="Markdown 表格输出(配合 --no-output)")
    parse_group.add_argument("--no-output", action="store_true",
                            help="不写 .json,只输出到 stdout")
    _add_global_flags(backtest_parser)  # --debug / --json / --cookies-file
    backtest_parser.set_defaults(func=run_backtest)

    # community
    community_parser = subparsers.add_parser(
        "community", help="社区浏览",
        description="浏览聚宽社区帖子、查看详情、克隆策略。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli community latest                              # 最新 50 篇
  jqcli community detail 12345                        # 看帖子详情
  jqcli community clone-strategy 12345 --backtest-id bt_xxx --yes  # 克隆
""",
    )
    community_sub = community_parser.add_subparsers(dest="subcommand")

    c_latest = community_sub.add_parser(
        "latest", help="浏览社区最新帖子",
        description="按发布时间倒序列出社区帖子。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli community latest                                      # 最新 50 篇
  jqcli community latest --page-size 20 --max-pages 3         # 拉 3 页，每页 20 篇
  jqcli community latest --until 2024-12-31                   # 增量到指定日期
  jqcli community latest --tags 101,102                       # 按标签筛选
""",
    )
    c_latest.add_argument("--page-size", type=int, default=50, help="每页条数")
    c_latest.add_argument("--max-pages", type=int, default=None, help="最多读取页数")
    c_latest.add_argument("--until", help="读取到该发布时间为止，支持 YYYY-MM-DD 或 YYYY-MM-DD HH:MM:SS")
    c_latest.add_argument("--list-type", type=int, default=1, help="社区 listType，1 为文章")
    c_latest.add_argument("--tags", default="", help="标签 ID，多个用逗号分隔")
    c_latest.add_argument("--since-id", default="", help="遇到该文章 ID 后停止，用于增量拉取")
    _add_global_flags(c_latest)
    c_latest.set_defaults(func=run_community_latest)

    c_detail = community_sub.add_parser(
        "detail", help="查看帖子详情",
        description="查看社区帖子详情（正文 + 讨论区回复，可选附带回测指标）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli community detail 12345                                # 看帖子和 1 页回复
  jqcli community detail 12345 --all-replies --with-backtest-stats   # 全回复+回测指标
""",
    )
    c_detail.add_argument("post_id", help="帖子 ID")
    c_detail.add_argument("--reply-page", type=int, default=1, help="讨论区起始页")
    c_detail.add_argument("--reply-pages", type=int, default=1, help="读取讨论区页数")
    c_detail.add_argument("--all-replies", action="store_true", help="读取全部讨论区页")
    c_detail.add_argument("--with-backtest-stats", action="store_true", help="同时读取回测指标")
    _add_global_flags(c_detail)
    c_detail.set_defaults(func=run_community_detail)

    c_clone = community_sub.add_parser(
        "clone-strategy", help="从社区克隆策略",
        description="把社区帖子（含回测）克隆到自己的策略库。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli community clone-strategy 12345 --backtest-id bt_xxx --yes
  jqcli community clone-strategy 12345 --reply-id 67890 --yes
""",
    )
    c_clone.add_argument("post_id", help="帖子 ID")
    c_clone.add_argument("--backtest-id", help="文章内回测 ID")
    c_clone.add_argument("--reply-id", help="回复中附带回测的回复 ID")
    c_clone.add_argument("--yes", action="store_true", help="确认执行克隆")
    _add_global_flags(c_clone)
    c_clone.set_defaults(func=run_community_clone)

    # strategies result
    s_result = strategies_sub.add_parser(
        "result", help="查看回测结果",
        description="查看回测汇总结果（总收益/年化/夏普/最大回撤 等指标）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies result 4e04dd07fa53...   # 单次回测结果汇总
""",
    )
    s_result.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_result)
    s_result.set_defaults(func=run_backtest_result)

    # strategies error
    s_error = strategies_sub.add_parser(
        "error", help="查看失败回测的错误日志",
        description="查看失败回测的错误日志（用于排查运行时报错）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli strategies error 4e04dd07fa53...    # 看失败回测的错误日志
""",
    )
    s_error.add_argument("backtest_id", help="回测 ID")
    _add_global_flags(s_error)
    s_error.set_defaults(func=run_backtest_error)

    # research
    research_parser = subparsers.add_parser(
        "research", help="研究环境文件",
        description="聚宽研究环境的文件 CRUD（list/show/create/rename/download/upload/delete）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research list                          # 列出根目录文件
  jqcli research list logs                     # 列出 logs 子目录
  jqcli research show logs/run.log             # 查看文件内容（不写入本地）
  jqcli research create analysis.ipynb         # 新建 notebook
  jqcli research upload ./local.py             # 上传本地文件
  jqcli research download analysis.ipynb       # 下载到当前目录
  jqcli research delete old1 old2 --permanent  # 永久删除多个
""",
    )
    research_sub = research_parser.add_subparsers(dest="subcommand")

    r_list = research_sub.add_parser(
        "list", help="列出文件",
        description="列出研究环境指定目录下的文件（不传子目录则列根目录）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research list                       # 根目录
  jqcli research list logs                  # logs 子目录
  jqcli research list logs/sub1             # 多级子目录
""",
    )
    r_list.add_argument("subdir", nargs="*", help="子目录")
    _add_global_flags(r_list)
    r_list.set_defaults(func=run_research_list)

    r_show = research_sub.add_parser(
        "show", help="查看文件内容（不写入本地）",
        description="查看研究环境文件内容并打印到 stdout（不下载到本地）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research show logs/run.log                # 查看日志内容
  jqcli research show analysis.ipynb              # 查看 notebook 内容
""",
    )
    r_show.add_argument("name", help="文件名（支持子目录语法 logs/file.log）")
    _add_global_flags(r_show)
    r_show.set_defaults(func=run_research_show)

    r_create = research_sub.add_parser(
        "create", help="创建文件",
        description="在研究环境创建新文件（默认按后缀判断类型：.ipynb→notebook，其他→text）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research create analysis.ipynb      # 新建 notebook
  jqcli research create notes.py            # 新建文本文件
  jqcli research create notes.py text       # 显式指定类型
""",
    )
    r_create.add_argument("name", help="文件名")
    r_create.add_argument("type", nargs="?", default=None, help="类型（默认根据后缀自动判断：.ipynb→notebook，其他→text）")
    _add_global_flags(r_create)
    r_create.set_defaults(func=run_research_create)

    r_delete = research_sub.add_parser(
        "delete", help="删除文件",
        description="删除一个或多个研究环境文件。默认移到回收站，--permanent 直接永久删除。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research delete old.py                  # 单个删除（移到回收站）
  jqcli research delete old1.py old2.py         # 批量删除
  jqcli research delete old.py --permanent      # 永久删除（不可恢复）
""",
    )
    r_delete.add_argument("names", nargs="+", help="文件名列表")
    r_delete.add_argument("--permanent", action="store_true", help="永久删除")
    _add_global_flags(r_delete)
    r_delete.set_defaults(func=run_research_delete)

    r_rename = research_sub.add_parser(
        "rename", help="重命名文件",
        description="重命名研究环境里的文件（支持子目录路径）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research rename old.py new.py
  jqcli research rename logs/old.log logs/new.log
""",
    )
    r_rename.add_argument("old_name", help="原文件名")
    r_rename.add_argument("new_name", help="新文件名")
    _add_global_flags(r_rename)
    r_rename.set_defaults(func=run_research_rename)

    r_download = research_sub.add_parser(
        "download", help="下载文件",
        description="下载研究环境的一个或多个文件到本地目录（默认当前目录）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research download analysis.ipynb            # 下载到当前目录
  jqcli research download analysis.ipynb ./saved   # 下载到指定目录
  jqcli research download logs/strategy.log         # 下载子目录下的文件
""",
    )
    r_download.add_argument("name", help="文件名（支持子目录语法 logs/file.log）")
    r_download.add_argument("save_dir", nargs="*", help="保存目录")
    _add_global_flags(r_download)
    r_download.set_defaults(func=run_research_download)

    r_upload = research_sub.add_parser(
        "upload", help="上传文件",
        description="把本地文件上传到研究环境根目录（同名文件会覆盖）。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""示例：
  jqcli research upload ./local.py                  # 上传到根目录
""",
    )
    r_upload.add_argument("local_path", help="本地文件路径")
    _add_global_flags(r_upload)
    r_upload.set_defaults(func=run_research_upload)

    # 父级子命令 parser 也统一中文分组标题
    for _p in (auth_parser, strategies_parser, community_parser, research_parser):
        _p._positionals.title = "参数"
        _p._optionals.title = "选项"

    args = parser.parse_args()

    # backtest 兼容性层:
    # 1. argparse 把第一个位置参命名为 command_or_file(对外友好的名字)。
    #    cli/commands/backtest.py 里 dispatcher / run_backtest 都还在读
    #    args.target,这里把 command_or_file 同步到 target 字段,避免
    #    大面积改 backtest 模块。
    # 2. `jqcli backtest run <file>` 写法(skill 文件用)等价于省略写法。
    #    argparse 把 "run" 当 command_or_file 吞了,把 file 路径挤进了
    #    backtest_id 槽位,导致 dispatcher 看 backtest_id 有值就误走
    #    run_backtest_history。这里在 parse 之后立刻 shift:command_or_file=="run"
    #    时把 backtest_id 抽回 command_or_file,后续 dispatcher 走 file fall-through。
    # 这条必须放在外层(不受 hasattr(args, "subcommand") 影响),因为 backtest
    # parser 没有 subcommand 属性。
    if getattr(args, "command", None) == "backtest":
        args.target = getattr(args, "command_or_file", None)
        if getattr(args, "command_or_file", None) == "run":
            args.target = args.backtest_id
            args.backtest_id = None
            args.command_or_file = args.target

    # 无参数时等价于 jqcli -h
    if not args.command:
        parser.print_help()
        return 0

    # 根据子命令选择处理函数
    if hasattr(args, "subcommand") and args.subcommand:
        if args.command == "strategies":
            strategies_map = {
                "list": run_strategies_list,
                "create": run_strategies_create,
                "history": run_history_ls,
                "run": run_strategy_run,
                "show": run_strategy_show,
                "code": run_strategy_code,
                "replace": run_strategy_replace,
                "rename": run_strategy_rename,
                "delete": run_strategy_delete,
                "cancel": run_strategy_cancel,
                "result": run_backtest_result,
                "error": run_backtest_error,
            }
            args.func = strategies_map.get(args.subcommand)
            # history 子命令优先使用 history_action 对应的函数
            if args.subcommand == "history" and hasattr(args, "history_action") and args.history_action:
                history_map = {
                    "ls": run_history_ls,
                    "stats": run_history_stats,
                    "log": run_history_log,
                    "trades": run_history_trades,
                    "positions": run_history_positions,
                    "delete": run_history_delete,
                    "detail": run_history_detail,
                }
                args.func = history_map.get(args.history_action)
        elif args.command == "research":
            research_map = {
                "list": run_research_list,
                "show": run_research_show,
                "create": run_research_create,
                "delete": run_research_delete,
                "rename": run_research_rename,
                "download": run_research_download,
                "upload": run_research_upload,
            }
            args.func = research_map.get(args.subcommand)
        elif args.command == "backtest":
            # 兼容 shift(把 backtest run <file> 的第二个位置参抽回 target)在
            # parser.parse_args() 之后立刻做了(见上面),这里 args.target 已经是
            # 真实文件路径,直接交给 run_backtest (= run_backtest_dispatch)。
            args.func = run_backtest
        elif args.command == "community":
            community_map = {
                "latest": run_community_latest,
                "detail": run_community_detail,
                "clone-strategy": run_community_clone,
            }
            args.func = community_map.get(args.subcommand)
        elif args.command == "auth":
            auth_map = {
                "status": run_auth_status,
                "update": run_auth_update,
                "login": run_auth_login,
                "logout": run_auth_logout,
                "list": run_auth_list,
                "add": run_auth_add,
                "switch": run_auth_switch,
                "delete": run_auth_delete,
                "rename": run_auth_rename,
            }
            args.func = auth_map.get(args.subcommand)
        else:
            args.func = None
        if not args.func:
            parser.print_help()
            return 1

    if args.command == "strategies":
        if not hasattr(args, "subcommand") or not args.subcommand:
            # strategies 无子命令时列出策略
            args.func = run_strategies_list
    elif args.command == "research":
        if not hasattr(args, "subcommand") or not args.subcommand:
            args.subcommand = "list"
            args.subdir = []
            args.func = run_research_list
    elif args.command == "backtest":
        # backtest 命令：target 参数决定走哪个逻辑，不需要 subcommand
        pass  # args.func 已在前面设置为 run_backtest
    elif args.command == "community":
        if not hasattr(args, "subcommand") or not args.subcommand:
            parser.print_help()
            return 1
    elif args.command == "auth":
        if not hasattr(args, "subcommand") or not args.subcommand:
            parser.print_help()
            return 1

    try:
        _hint_setup_if_needed(args)
        raw = args.func(args)
        # 不走 @output_handler 的函数直接返回 ApiResult → 提取退出码
        if hasattr(raw, "success"):
            return 0 if raw.success else 1
        return raw or 0
    except ValueError as e:
        print(f"\n错误: {e}")
        return 1
    except Exception as e:
        print(f"\n错误: {e}")
        import traceback
        traceback.print_exc()
        return 1
    finally:
        _print_last_har_path()


if __name__ == "__main__":
    sys.exit(main() or 0)
