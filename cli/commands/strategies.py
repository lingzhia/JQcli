"""cli.commands.strategies - strategies 子命令"""

import json as _json

from api.result import ApiResult
from cli._output import output_handler
from cli._formatters import (
    print_backtest_result,
    print_strategies_list,
    print_strategy_history,
    print_history_ls,
    print_history_stats,
    print_history_detail,
    print_history_log,
    print_history_trades,
    print_history_positions,
    print_backtest_result_detail,
    print_cancel_result,
)


# ===== 策略 CRUD =====

@output_handler(print_strategies_list)
def run_strategies_list(args, client):
    """列出所有策略"""
    return client.list_strategies()


@output_handler(lambda args, r: print(f"\n策略创建成功: {args.name}"))
def run_strategies_create(args, client):
    """创建策略"""
    return client.create_strategy(args.name, args.type)


@output_handler(print_backtest_result)
def run_strategy_run(args, client):
    """运行策略回测"""
    return client.run_strategies(
        name=args.name,
        start_date=args.start,
        end_date=args.end,
        capital=int(args.capital) if args.capital else 100000,
        frequency=args.frequency,
    )


@output_handler(print_strategy_history)
def run_strategy_history(args, client):
    """查看策略回测历史（兼容旧用法）"""
    return client.get_strategy_history(args.name)


@output_handler(lambda args, r: print(f"\n策略代码已保存: {r.data}"))
def run_strategy_code(args, client):
    """保存策略代码到本地文件"""
    if not args.save_path:
        return ApiResult.err(
            "错误: code 命令需要指定保存路径\n用法: jqcli strategies code <策略名称> <保存路径>",
            operation="code",
        )
    return client.get_strategy_code(args.name, args.save_path)


@output_handler(lambda args, r: print(f"\n策略代码 ({len(r.data or '')} 字符):\n{r.data}"))
def run_strategy_show(args, client):
    """显示策略代码"""
    return client.get_strategy_code(args.name)


@output_handler(lambda args, r: print(f"\n策略代码替换成功: {args.name}"))
def run_strategy_replace(args, client):
    """替换策略代码"""
    return client.replace_strategy_code(args.name, args.file_path)


@output_handler(lambda args, r: print(f"\n策略重命名成功: {args.name} -> {args.new_name}"))
def run_strategy_rename(args, client):
    """重命名策略"""
    return client.rename_strategy(args.name, args.new_name)


def _print_strategy_delete(args, r):
    """打印删除结果：用接口实际删掉的策略名，而不是用户输入的参数名。"""
    data = r.data if isinstance(r.data, dict) else {}
    deleted = data.get("success") or []
    missing = data.get("failed") or []
    if deleted:
        print(f"\n策略删除成功: {', '.join(deleted)}")
    if missing:
        print(f"未找到策略（未删除）: {', '.join(missing)}")


@output_handler(_print_strategy_delete)
def run_strategy_delete(args, client):
    """删除策略（支持单个或多个）"""
    return client.delete_strategies(args.names)


# ===== 策略回测历史 =====

@output_handler(print_history_ls)
def run_history_ls(args, client):
    """列出回测记录（history ls 或 history）"""
    strategy_name = getattr(args, "strategy", None)
    if not strategy_name:
        return ApiResult.err(
            "缺少必填参数 --strategy <名称>（按策略列出回测，不支持跨策略）",
            operation="history_ls",
        )
    return client.list_backtests(
        strategy_name=strategy_name,
        status=args.status,
        limit=args.limit,
        all_items=args.all,
    )


@output_handler(print_history_stats)
def run_history_stats(args, client):
    """查看回测统计指标"""
    return client.get_backtest_statistics(args.backtest_id)


@output_handler(print_history_detail)
def run_history_detail(args, client):
    """查看回测详情（含源码）"""
    return client.get_backtest_detail(args.backtest_id)


@output_handler(print_history_log)
def run_history_log(args, client):
    """查看回测日志（默认拉取全部，受 API 长度限制）"""
    return client.get_backtest_logs(
        args.backtest_id,
        offset=args.offset,
        error=args.error,
        all_items=args.all,
        max_pages=args.max_pages,
    )


@output_handler(print_cancel_result)
def run_strategy_cancel(args, client):
    """取消正在运行的回测"""
    return client.cancel_backtest(args.backtest_id)


@output_handler(print_history_trades)
def run_history_trades(args, client):
    """查看回测交易记录"""
    return client.get_backtest_trades(args.backtest_id)


@output_handler(print_history_positions)
def run_history_positions(args, client):
    """查看回测每日持仓"""
    return client.get_backtest_positions(args.backtest_id)


@output_handler(lambda args, r: print(f"\n删除 {('编译记录' if args.compile else '回测记录')}成功: {args.backtest_id[:12]}..."))
def run_history_delete(args, client):
    """删除回测记录"""
    return client.delete_backtest_record(args.backtest_id, compile_only=args.compile)


@output_handler(print_backtest_result_detail)
def run_backtest_result(args, client):
    """查看回测结果"""
    return client.get_backtest_result(args.backtest_id)


@output_handler(lambda args, r: print(f"\n错误日志:\n{r.data}"))
def run_backtest_error(args, client):
    """查看失败回测的错误日志"""
    return client.get_backtest_error(args.backtest_id)


# ===== 本地 SQLite 回测历史（不走装饰器，直接读 DB） =====

def run_backtest_history(args):
    """查询本地 SQLite 回测历史(纯本地,不连平台)"""
    from modules.history import db
    db.init_db()

    if args.backtest_id:
        record = db.get_record_by_backtest_id(args.backtest_id)
        if not record:
            print(f"未找到回测记录: {args.backtest_id}")
            return ApiResult.err(f"未找到回测记录: {args.backtest_id}", operation="history")
        if args.json:
            print(_json.dumps(record.to_dict(), ensure_ascii=False, indent=2))
            return ApiResult.ok(None)
        _print_backtest_history_detail(record)
        return ApiResult.ok(None)

    records = db.get_records(
        strategy_name=args.strategy,
        status=args.status,
        limit=args.limit,
        sort_by=args.sort,
        sort_order=args.order,
    )
    stats = db.get_stats()

    if args.json:
        print(_json.dumps({
            "records": [r.to_dict() for r in records],
            "stats": stats,
        }, ensure_ascii=False, indent=2))
        return ApiResult.ok(None)

    _print_backtest_history_list(records, stats)
    return ApiResult.ok(None)


def _print_backtest_history_detail(record):
    def _fmt(v, fmt, null="-"):
        return format(v, fmt) if v is not None else null

    def _pct(v, fmt="+.2f"):
        """百分比字段：接口原值 (如 6.8356) ×100 显示为 +683.56%"""
        return format(v * 100, fmt) + "%" if v is not None else "-"

    print(f"\n{'='*60}")
    print(f"策略: {record.strategy_name}")
    print(f"状态: {record.status}")
    print(f"{'='*60}")
    print(f"回测ID: {record.backtest_id}")
    print(f"本地文件: {record.local_file_path}")
    print(f"结果目录: {record.result_dir}")
    print(f"日志路径: {record.log_path}")
    print(f"创建时间: {record.created_at.strftime('%Y-%m-%d %H:%M:%S') if record.created_at else '-'}")
    print(f"\n--- 回测参数 ---")
    print(f"起始资金: {_fmt(record.capital, ',.0f')}")
    print(f"频率: {record.frequency or '-'}")
    print(f"开始时间: {record.start_time.strftime('%Y-%m-%d') if record.start_time else '-'}")
    print(f"结束时间: {record.end_time.strftime('%Y-%m-%d') if record.end_time else '-'}")
    print(f"\n--- 收益指标 ---")
    print(f"总收益: {_pct(record.total_return)}")
    print(f"年化收益: {_pct(record.annualized_return)}")
    print(f"超额收益: {_pct(record.excess_return)}")
    print(f"基准收益: {_pct(record.benchmark_return)}")
    print(f"Alpha: {_pct(record.alpha, '+.4f').rstrip('%')}")
    print(f"Beta: {_fmt(record.beta, '+.4f')}")
    print(f"\n--- 风险指标 ---")
    print(f"夏普比率: {_fmt(record.sharpe_ratio, '.4f')}")
    print(f"索提诺比率: {_fmt(record.sortino_ratio, '.4f')}")
    print(f"波动率: {_fmt(record.volatility, '.4f')}")
    print(f"最大回撤: {_pct(record.max_drawdown, '.2f')}")
    print(f"胜率: {_pct(record.win_rate, '.2f')}")


def _print_backtest_history_list(records, stats):
    def _pct_num(v, fmt=">7.2f"):
        return format(v * 100, fmt) + "%" if v is not None else "-"

    print(f"\n本地回测历史 (共 {stats['total']} 条, 成功 {stats['success']} 条, 成功率 {stats['success_rate']:.1f}%)")
    print(f"平均收益: {_pct_num(stats['avg_return'], '.2f')}  |  "
          f"最大收益: {_pct_num(stats['max_return'], '.2f')}  |  "
          f"最小收益: {_pct_num(stats['min_return'], '.2f')}")
    print()
    print(f"{'回测ID':<12} {'策略名':<22} {'状态':<8} {'时间段':<22} {'资金':>10} {'收益':>8} {'时间'}")
    print("-" * 110)
    for r in records:
        status_icon = {"回测完成": "✓", "回测失败": "✗", "回测中": "..."}.get(r.status, "?")
        created = r.created_at.strftime("%m-%d %H:%M") if r.created_at else "-"
        period = f"{r.start_time.strftime('%Y%m%d') if r.start_time else ''}-{r.end_time.strftime('%Y%m%d') if r.end_time else ''}"
        capital_str = f"{r.capital:,.0f}" if r.capital else "-"
        print(f"{r.backtest_id:<12} {r.strategy_name:<22} {status_icon} {r.status:<6} {period:<22} {capital_str:>10} {_pct_num(r.total_return):>8} {created}")
