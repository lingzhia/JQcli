"""
回测 HTML 报告生成器
使用 ECharts 生成包含收益曲线、指标卡片、交易/持仓表格的可视化报告
"""

import json
import os


def generate_backtest_html_report(result: dict, output_path: str = None) -> str:
    """
    根据回测结果生成 HTML 可视化报告

    Args:
        result: get_backtest_result() 返回的完整结果字典
        output_path: 可选，HTML 文件输出路径

    Returns:
        str: HTML 文件路径
    """
    basic = result.get("basic", {})
    trades = result.get("trades", [])
    holdings = result.get("holdings", [])
    chart_data = result.get("chart_data", {})
    timestamps = result.get("timestamps", {})

    dates = chart_data.get("dates", [])
    portfolio_values = chart_data.get("portfolio_values", [])
    benchmark_values = chart_data.get("benchmark_values", [])

    # 转换为收益率百分比
    if portfolio_values and len(portfolio_values) > 1 and portfolio_values[0] is not None:
        base = float(portfolio_values[0])
        returns_pct = [(v / base - 1) * 100 for v in portfolio_values if v is not None]
        if benchmark_values and len(benchmark_values) > 1 and benchmark_values[0] is not None:
            base_bench = float(benchmark_values[0])
            benchmark_returns_pct = [(v / base_bench - 1) * 100 for v in benchmark_values if v is not None]
        else:
            benchmark_returns_pct = []
    else:
        returns_pct = []
        benchmark_returns_pct = []

    html_content = _build_html_template(
        basic=basic,
        timestamps=timestamps,
        dates=dates,
        returns_pct=returns_pct,
        benchmark_returns_pct=benchmark_returns_pct,
        trades=trades,
        holdings=holdings,
    )

    if output_path:
        os.makedirs(os.path.dirname(output_path) or ".", exist_ok=True)
        with open(output_path, "w", encoding="utf-8") as f:
            f.write(html_content)
        return output_path

    import tempfile
    with tempfile.NamedTemporaryFile(mode="w", suffix=".html", delete=False, encoding="utf-8") as f:
        f.write(html_content)
        return f.name


def _build_html_template(basic, timestamps, dates, returns_pct, benchmark_returns_pct, trades, holdings):
    metrics_html = _build_metrics_cards(basic)
    trades_table_html = _build_trades_table(trades)
    holdings_table_html = _build_holdings_table(holdings)
    chart_option = _build_chart_option(dates, returns_pct, benchmark_returns_pct)

    strategy_name = basic.get("strategy_name", "回测报告")
    start_time = timestamps.get("start_time", "")
    end_time = timestamps.get("end_time", "")

    template = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>回测报告 - {strategy_name}</title>
    <script src="https://cdn.jsdelivr.net/npm/echarts@5.4.3/dist/echarts.min.js"></script>
    <style>
        * {{ margin: 0; padding: 0; box-sizing: border-box; }}
        body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; background: #f5f7fa; padding: 20px; }}
        .container {{ max-width: 1400px; margin: 0 auto; }}
        h1 {{ text-align: center; color: #333; margin-bottom: 20px; font-size: 24px; }}
        .card {{ background: white; border-radius: 8px; box-shadow: 0 2px 8px rgba(0,0,0,0.08); margin-bottom: 20px; padding: 20px; }}
        .chart-container {{ height: 400px; }}
        .metrics-grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; }}
        .metric-card {{ background: #f8f9fa; border-radius: 6px; padding: 14px; text-align: center; }}
        .metric-label {{ color: #666; font-size: 12px; margin-bottom: 6px; }}
        .metric-value {{ color: #333; font-size: 18px; font-weight: 600; }}
        .metric-value.positive {{ color: #e8243c; }}
        .metric-value.negative {{ color: #0a9433; }}
        .table-wrapper {{ overflow-x: auto; }}
        table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
        th {{ background: #f8f9fa; padding: 10px 8px; text-align: left; border-bottom: 2px solid #eee; white-space: nowrap; }}
        td {{ padding: 8px; border-bottom: 1px solid #eee; white-space: nowrap; }}
        tr:hover {{ background: #fafafa; }}
        .section-title {{ font-size: 16px; font-weight: 600; color: #333; margin-bottom: 16px; border-left: 4px solid #e8243c; padding-left: 12px; }}
        .meta {{ text-align: center; color: #888; font-size: 13px; margin-bottom: 20px; }}
    </style>
</head>
<body>
<div class="container">
    <h1>{strategy_name}</h1>
    <div class="meta">回测区间: {start_time} 至 {end_time}</div>

    <div class="card">
        <div class="section-title">收益曲线</div>
        <div id="chart" class="chart-container"></div>
    </div>

    <div class="card">
        <div class="section-title">指标一览</div>
        <div class="metrics-grid">
            {metrics_html}
        </div>
    </div>

    <div class="card">
        <div class="section-title">交易明细 ({len(trades)} 条)</div>
        <div class="table-wrapper">
            {trades_table_html}
        </div>
    </div>

    <div class="card">
        <div class="section-title">每日持仓 ({len(holdings)} 条)</div>
        <div class="table-wrapper">
            {holdings_table_html}
        </div>
    </div>
</div>

<script>
var chart = echarts.init(document.getElementById('chart'));
var option = {chart_option};
chart.setOption(option);
window.addEventListener('resize', () => chart.resize());
</script>
</body>
</html>"""
    return template


def _build_metrics_cards(basic):
    cards = []
    metric_labels = {
        "total_return": "策略收益",
        "annualized_return": "年化收益",
        "excess_return": "超额收益",
        "benchmark_return": "基准收益",
        "alpha": "阿尔法",
        "beta": "贝塔",
        "sharpe_ratio": "夏普比率",
        "sortino_ratio": "索提诺比率",
        "info_ratio": "信息比率",
        "volatility": "波动率",
        "benchmark_volatility": "基准波动率",
        "max_drawdown": "最大回撤",
        "win_rate": "胜率",
        "profit_loss_ratio": "盈亏比",
    }
    pct_keys = {"total_return", "annualized_return", "excess_return", "benchmark_return", "volatility", "benchmark_volatility", "max_drawdown", "win_rate"}
    for key, label in metric_labels.items():
        value = basic.get(key)
        if value is not None:
            try:
                float_val = float(value)
                if key in pct_keys:
                    display_value = f"{float_val:.2f}%"
                else:
                    display_value = f"{float_val:.4f}"
                css_class = ""
                if key in pct_keys:
                    if float_val > 0:
                        css_class = "positive"
                    elif float_val < 0:
                        css_class = "negative"
            except (ValueError, TypeError):
                display_value = str(value)
                css_class = ""
            cards.append(f"""
        <div class="metric-card">
            <div class="metric-label">{label}</div>
            <div class="metric-value {css_class}">{display_value}</div>
        </div>""")
    return "\n".join(cards)


def _build_trades_table(trades):
    if not trades:
        return "<p>无交易记录</p>"
    rows = []
    for t in trades:
        rows.append(f"""<tr>
            <td>{t.get('date', '')}</td>
            <td>{t.get('symbol', '')}</td>
            <td>{t.get('name', '')}</td>
            <td>{t.get('side', '')}</td>
            <td>{t.get('amount', '')}</td>
            <td>{t.get('price', '')}</td>
            <td>{t.get('commission', '')}</td>
        </tr>""")
    return """<table>
        <thead><tr><th>日期</th><th>代码</th><th>名称</th><th>买卖</th><th>数量</th><th>价格</th><th>手续费</th></tr></thead>
        <tbody>""" + "".join(rows) + """</tbody>
    </table>"""


def _build_holdings_table(holdings):
    if not holdings:
        return "<p>无持仓记录</p>"
    rows = []
    for h in holdings:
        rows.append(f"""<tr>
            <td>{h.get('date', '')}</td>
            <td>{h.get('symbol', '')}</td>
            <td>{h.get('name', '')}</td>
            <td>{h.get('amount', '')}</td>
            <td>{h.get('cost', '')}</td>
            <td>{h.get('current_value', '')}</td>
        </tr>""")
    return """<table>
        <thead><tr><th>日期</th><th>代码</th><th>名称</th><th>持仓量</th><th>成本</th><th>当前市值</th></tr></thead>
        <tbody>""" + "".join(rows) + """</tbody>
    </table>"""


def _build_chart_option(dates, returns_pct, benchmark_returns_pct):
    series = [
        {
            "name": "策略收益",
            "type": "line",
            "data": returns_pct,
            "smooth": True,
            "symbol": "none",
            "lineStyle": {"width": 2, "color": "#e8243c"},
            "areaStyle": {"color": "rgba(232,36,60,0.1)"},
        }
    ]
    if benchmark_returns_pct:
        series.append({
            "name": "基准收益",
            "type": "line",
            "data": benchmark_returns_pct,
            "smooth": True,
            "symbol": "none",
            "lineStyle": {"width": 2, "color": "#6c757d", "type": "dashed"},
        })
    option = {
        "tooltip": {"trigger": "axis", "formatter": "{b}<br/>{a}: {c}%"},
        "legend": {"data": ["策略收益", "基准收益"] if benchmark_returns_pct else ["策略收益"]},
        "xAxis": {"type": "category", "data": dates, "boundaryGap": False},
        "yAxis": {"type": "value", "axisLabel": {"formatter": "{value}%"}},
        "series": series,
    }
    return json.dumps(option, ensure_ascii=False)