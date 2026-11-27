"""cli.commands.backtest - backtest 子命令"""

import json
import os

from api.result import ApiResult
from cli._output import output_handler
from cli._formatters import (
    print_backtest_result,
    print_backtest_all_result,
    write_json,
    count_entries,
    print_parse_result,
    format_trade_row,
    format_holding_row,
)


@output_handler(print_backtest_result)
def run_backtest(args, client):
    """运行回测(从文件)"""
    file_path = getattr(args, "target", None)
    name = os.path.splitext(os.path.basename(file_path))[0] if file_path else None
    return client.run_backtest(
        name=name,
        file_path=file_path,
        start_date=args.start,
        end_date=args.end,
        capital=int(args.capital) if args.capital else 100000,
        frequency=args.frequency,
        use_credit=getattr(args, "use_credit", False),
    )


def run_backtest_dispatch(args, client=None):
    """backtest 命令的复合入口:parse / history / run 三种用法分发

    不走 @output_handler,内部自己处理 client 创建。
    """
    if client is None:
        from cli.__main__ import _create_client as _cc
        with _cc(args) as c:
            return run_backtest_dispatch(args, c)

    target = getattr(args, "target", None)
    backtest_id = getattr(args, "backtest_id", None)

    if target == "all":
        return _run_backtest_all(args)
    if target == "parse":
        return _run_backtest_parse(args)
    if backtest_id or target == "history" or target is None:
        from cli.commands.strategies import run_backtest_history
        return run_backtest_history(args)

    return run_backtest(args)


@output_handler(print_backtest_all_result)
def _run_backtest_all(args, client):
    """jqcli backtest all - 浏览器模式抓聚宽平台最近 10 条回测

    通过 BacktestReader.list_all_backtests() 解析 /algorithm/backtest/all 首页
    (无 HTTP 端点,必须走浏览器)。dispatcher 看到 list_all_backtests 跳过 HTTP。
    当前固定抓首页 10 条(--max-pages 翻页暂未生效,见 BacktestReader)。
    """
    return client.list_all_backtests()


def _run_backtest_parse(args):
    """从本地日志文件解析交易/持仓"""
    log_file = getattr(args, "log_file", None)
    sub = getattr(args, "backtest_id", None)

    if log_file is None and sub and sub not in ("trades", "holdings"):
        log_file = sub
        sub = None

    if not log_file:
        print("\n错误: 缺少日志文件路径")
        print("用法: jqcli backtest parse [trades|holdings] <file>")
        return ApiResult.err("缺少参数")
    if not os.path.exists(log_file):
        print(f"\n文件不存在: {log_file}")
        return ApiResult.err("文件不存在")

    from modules.parse import parse_trades, parse_holdings

    fmt = "markdown" if args.markdown else "json"
    write_file = not getattr(args, "no_output", False)
    base, _ = os.path.splitext(log_file)
    written_paths = []

    try:
        if sub == "trades":
            data = parse_trades(log_file)
            if write_file:
                p = write_json(f"{base}.trades.json", data)
                written_paths.append(p)
            else:
                print_parse_result("交易记录", data, fmt, format_trade_row)
        elif sub == "holdings":
            data = parse_holdings(log_file)
            if write_file:
                p = write_json(f"{base}.holdings.json", data)
                written_paths.append(p)
            else:
                print_parse_result("每日持仓", data, fmt, format_holding_row)
        else:
            trades = parse_trades(log_file)
            holdings = parse_holdings(log_file)
            if write_file:
                written_paths.append(write_json(f"{base}.trades.json", trades))
                written_paths.append(write_json(f"{base}.holdings.json", holdings))
            else:
                payload = {"trades": trades, "holdings": holdings}
                print(json.dumps(payload, ensure_ascii=False, indent=2))
    except Exception as e:
        print(f"\n解析失败: {e}")
        return ApiResult.err(str(e))

    if write_file:
        for p in written_paths:
            n = count_entries(p)
            print(f"已写入 {p} ({n} 条)")
    return ApiResult.ok(None)
