"""
cli._formatters - CLI 输出格式化函数

被多个 commands/*.py 复用的打印函数,作为 output_handler 装饰器的 human_func 传入。
"""

import json as _json


def print_backtest_result(args, result):
    """统一打印回测结果(供 run_backtest / run_strategy_run 复用)"""
    print(f"\n回测完成! backtest_id={result.metadata.get('backtest_id', '')}")
    print(f"  状态: {result.data.status}")
    if result.data.timestamps:
        print(f"  日期范围: {result.data.timestamps.start_time or '?'} ~ {result.data.timestamps.end_time or '?'}")
    if result.data.frequency:
        print(f"  频率: {result.data.frequency}")
    if result.data.capital:
        print(f"  起始资金: {result.data.capital}")
    print(f"  策略收益: {result.data.basic.total_return * 100:.2f}%")
    print(f"  年化收益: {result.data.basic.annualized_return * 100:.2f}%")
    print(f"  最大回撤: {result.data.basic.max_drawdown * 100:.2f}%")


def print_strategies_list(args, result):
    print(f"\n策略列表 (共 {len(result.data)} 个):")
    print("-" * 60)
    for s in result.data:
        print(f"  {s.name:<30} | {s.modified}")


def print_strategy_history(args, result):
    print(f"\n{args.name} 回测历史:")
    print("-" * 80)
    for h in result.data:
        print(f"  {h.backtest_id[:12]}... | {h.created_at} | {h.time_range} | {h.return_}")


def print_history_ls(args, result):
    strategy_name = getattr(args, "strategy", None)
    items = result.data.get("items", []) if isinstance(result.data, dict) else result.data
    strategy_label = f" [{strategy_name}]" if strategy_name else " (所有策略)"
    total = len(items)
    done = sum(1 for i in items if i.get("status") == "done")
    print(f"\n回测记录{strategy_label} (共 {total} 条, 完成 {done} 条)")
    print()
    print(f"{'回测ID':<12} {'策略名':<20} {'状态':<8} {'时间段':<22} {'资金':>10} {'频率':<6} {'提交时间'}")
    print("-" * 100)
    for item in items:
        bt_id = item.get("id", "")
        status_raw = item.get("status", "")
        status_icon = {"done": "✓", "failed": "✗", "cancelled": "⊘", "running": "..."}.get(status_raw, "?")
        start = item.get("start_date", "-")
        end = item.get("end_date", "-")
        period = f"{start[:10]}~{end[:10]}" if start and end else "-"
        capital = item.get("capital")
        capital_str = f"{capital:,.0f}" if capital else "-"
        freq = item.get("frequency", "-")
        submitted = item.get("submitted_at", "-")
        if submitted and len(submitted) > 16:
            submitted = submitted[:16]
        print(f"{bt_id:<12} {item.get('name', ''):<20} {status_icon} {status_raw:<6} {period:<22} {capital_str:>10} {freq:<6} {submitted}")
    print()
    print(f"提示: 查看回测详情用 jqcli strategies history detail <回测ID>")


def print_backtest_all_result(args, result):
    """jqcli backtest all 输出格式化:HTTP 抓取聚宽平台最近 10 条回测"""
    items = result.data if isinstance(result.data, list) else result.data.get("items", [])
    total = len(items)
    finished = sum(1 for i in items if i.get("status") == "完成")
    print(f"\n聚宽平台最近 {total} 条回测 (完成 {finished} 条)")
    print()
    print(f"{'#':<4} {'策略名':<22} {'创建时间':<19} {'时间范围':<26} {'资金':>10} {'状态':<8} {'收益':>8} {'回撤':>8}")
    print("-" * 120)
    for i, item in enumerate(items, 1):
        strategy = item.get("strategy_name", "")
        created = item.get("created_at", "")
        if created and len(created) > 19:
            created = created[:19]
        time_range = item.get("time_range", "")
        capital = item.get("capital")
        capital_str = f"{capital:,}" if isinstance(capital, int) else "-"
        status = item.get("status", "")
        algo_ret = item.get("algo_return", "-")
        max_dd = item.get("max_drawdown", "-")
        print(f"{i:<4} {strategy:<22} {created:<19} {time_range:<26} {capital_str:>10} {status:<8} {algo_ret:>8} {max_dd:>8}")
    print()
    print(f"提示: 数据来源 = HTTP 调 /algorithm/backtest/items + /statsList (最近 {total} 条)")


def print_history_stats(args, result):
    data = result.data
    metrics = data.get("metrics", {}) if isinstance(data, dict) else {}

    def _v(v, fmt="+.2f", null="-"):
        if v is None or v == "" or v == "--":
            return null
        try:
            return format(float(v), fmt)
        except (ValueError, TypeError):
            return str(v)

    def _p(v):
        """百分比字段：接口原值（如 6.8356） ×100 显示 +683.56%；None/空保留 '-'。"""
        if v is None or v == "" or v == "--":
            return "-"
        try:
            return format(float(v) * 100, "+.2f") + "%"
        except (ValueError, TypeError):
            return str(v)

    m = metrics
    print(f"\n回测 {args.backtest_id} 统计指标")
    print("=" * 60)
    print(f"\n--- 收益 ---")
    print(f"  总收益: {_p(m.get('algorithm_return'))}")
    print(f"  年化收益: {_p(m.get('annual_algo_return'))}")
    print(f"  基准收益: {_p(m.get('benchmark_return'))}")
    print(f"  超额收益: {_p(m.get('excess_return'))}")
    print(f"  Alpha: {_v(m.get('alpha'), '+.4f')}")
    print(f"  Beta: {_v(m.get('beta'), '+.4f')}")
    print(f"\n--- 风险 ---")
    print(f"  夏普比率: {_v(m.get('sharpe'), '.4f')}")
    print(f"  索提诺比率: {_v(m.get('sortino'), '.4f')}")
    print(f"  信息比率: {_v(m.get('information'), '.4f')}")
    print(f"  波动率: {_v(m.get('algorithm_volatility'), '.4f')}")
    print(f"  最大回撤: {_p(m.get('max_drawdown'))}")
    print(f"\n--- 交易 ---")
    print(f"  胜率: {_p(m.get('win_ratio'))}")
    print(f"  盈亏比: {_v(m.get('profit_loss_ratio'), '.2f')}")
    win_count = m.get("win_count")
    lose_count = m.get("lose_count")
    if win_count and lose_count:
        trade_count = f"{win_count + lose_count}"
    elif win_count:
        trade_count = str(win_count)
    else:
        trade_count = m.get("total_trades", "-")
    print(f"  交易次数: {trade_count}")
    print(f"  日均收益: {m.get('avg_excess_return', '-')}")


def print_history_detail(args, result):
    data = result.data
    print(f"\n回测详情 {args.backtest_id[:12]}...:")
    print("-" * 60)
    print(f"  回测 ID: {data.get('id', '')}")
    print(f"  策略 ID: {data.get('strategy_id', '')}")
    print(f"  状态: {data.get('status', '')}")
    print(f"  开始日期: {data.get('start_date', '')}")
    metrics = data.get("metrics", {})
    if isinstance(metrics, dict) and metrics:
        print(f"  指标:")
        for key, val in metrics.items():
            if val is not None and val != "":
                print(f"    {key}: {val}")
    code = data.get("code", "")
    if code:
        print(f"\n  源码 ({len(code)} 字符):")
        print("  " + "-" * 40)
        for line in code.split("\n")[:50]:
            print(f"  {line}")
        if code.count("\n") > 50:
            print(f"  ... (共 {code.count(chr(10))} 行)")


def print_history_log(args, result):
    data = result.data
    if isinstance(data, dict):
        logs = data.get("logs", [])
        total = data.get("total", len(logs))
    else:
        logs = data if isinstance(data, list) else []
        total = len(logs)
    print(f"\n回测 {args.backtest_id[:12]}... 日志 (共 {total} 条):")
    print("-" * 80)
    for log in logs:
        print(log)
    print("\n⚠️  后端接口可能截断数据，完整日志建议用 jqcli backtest 一键回测")


def print_history_trades(args, result):
    trades = result.data or []
    count = result.metadata.get("count", len(trades))
    print(f"\n回测 {args.backtest_id[:12]}... 交易记录 (共 {count} 笔):")
    print("-" * 100)
    print(f"  {'日期':<12} {'代码':<10} {'名称':<10} {'方向':<6} {'数量':>10} {'价格':>10} {'手续费':>10}")
    print("-" * 100)
    for t in trades:
        side = "买" if str(t.side).lower() in ("buy", "买入", "0") else (
            "卖" if str(t.side).lower() in ("sell", "卖出", "1") else str(t.side or "-")
        )
        price = f"{t.price:.2f}" if isinstance(t.price, (int, float)) else (t.price or "-")
        commission = f"{t.commission:.2f}" if isinstance(t.commission, (int, float)) else (t.commission or "-")
        print(f"  {str(t.date):<12} {str(t.symbol or '-'):<10} {str(t.name or '-'):<10} {side:<6} {str(t.amount or '-'):>10} {price:>10} {commission:>10}")
    print("\n⚠️  后端接口返回的交易笔数可能少于实际回测区间，完整明细建议用 jqcli backtest 一键回测")
    print("   本地解析命令: jqcli backtest parse trades <log-file>")


def print_history_positions(args, result):
    holdings = result.data or []
    count = result.metadata.get("count", len(holdings))
    print(f"\n回测 {args.backtest_id[:12]}... 每日持仓 (共 {count} 条):")
    print("-" * 100)
    print(f"  {'日期':<12} {'代码':<10} {'名称':<10} {'数量':>10} {'成本':>12} {'市值':>12}")
    print("-" * 100)
    for h in holdings:
        cost = f"{h.cost:.2f}" if isinstance(h.cost, (int, float)) else (h.cost or "-")
        cv = f"{h.current_value:.2f}" if isinstance(h.current_value, (int, float)) else (h.current_value or "-")
        print(f"  {str(h.date):<12} {str(h.symbol or '-'):<10} {str(h.name or '-'):<10} {str(h.amount or '-'):>10} {cost:>12} {cv:>12}")
    print("\n⚠️  后端接口返回的持仓日期范围可能远少于实际回测区间，完整数据建议用 jqcli backtest 一键回测")
    print("   本地解析命令: jqcli backtest parse holdings <log-file>")


def print_backtest_result_detail(args, result):
    """run_backtest_result 用的详细打印"""
    print(f"\n回测结果: {result.data.backtest_id}")
    print(f"  状态: {result.data.status}")
    if result.data.timestamps:
        print(f"  日期范围: {result.data.timestamps.start_time or '?'} ~ {result.data.timestamps.end_time or '?'}")
    if result.data.frequency:
        print(f"  频率: {result.data.frequency}")
    if result.data.capital:
        print(f"  起始资金: {result.data.capital}")
    print(f"  策略收益: {result.data.basic.total_return * 100:.2f}%")
    print(f"  年化收益: {result.data.basic.annualized_return * 100:.2f}%")
    print(f"  最大回撤: {result.data.basic.max_drawdown * 100:.2f}%")
    print(f"  夏普比率: {result.data.basic.sharpe_ratio}")


def print_cancel_result(args, result):
    """strategies cancel 用的简洁打印"""
    print(f"\n✅ 回测已取消: {args.backtest_id[:12]}...")
    if result.metadata:
        elapsed = result.metadata.get("elapsed", "")
        if elapsed:
            print(f"  实际耗时: {elapsed}")


# ===== parse 相关的格式化函数（run_backtest_parse 用）=====

def write_json(path, data):
    with open(path, "w", encoding="utf-8") as f:
        _json.dump(data, f, ensure_ascii=False, indent=2)
    return path


def count_entries(path):
    with open(path, encoding="utf-8") as f:
        data = _json.load(f)
    return len(data) if isinstance(data, list) else len(data)


def format_trade_row(t):
    return (
        f"  {t['date']} {t['time']} 方向={t['direction']:<4s} "
        f"代码={t['code']:<12s} 价={t['price']:>7.2f} 量={t['quantity']:>6d} "
        f"收益={t['return_rate']:>8s} 持{t['hold_days']}天"
    )


def format_holding_row(snap):
    n = len(snap['holdings'])
    summary = (
        f"  {snap['date']} 持仓={snap['positions_count']} "
        f"总资产={snap['total_value']:.2f} 现金={snap['cash']:.2f} "
        f"当日收益={snap['daily_return']}"
    )
    if n == 0:
        return summary + "  (空仓)"
    return summary + f"  ({n} 只持仓)"


def print_parse_result(title, data, fmt, row_formatter):
    if fmt == "markdown":
        print(f"\n{title} (共 {len(data)} 条):")
        print("-" * 80)
        for item in data:
            print(row_formatter(item))
        print("-" * 80)
    else:
        print(_json.dumps(data, ensure_ascii=False, indent=2))
