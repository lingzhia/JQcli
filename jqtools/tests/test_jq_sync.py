"""验证 jqtrade.check_ths_jq_sync 的对账通知逻辑。

check_ths_jq_sync 只比对持仓股票集合（set 比对），不比对数量。
数量差异是正常调仓副作用，不应触发告警。

覆盖场景：
1. 完全一致：JQ 与同花顺持仓股票相同 → 不发
2. 同股不同量：相同股票不同数量 → 不发（数量差异不触发）
3. JQ-only：JQ 有但同花顺没有 → 发
4. THS-only：同花顺有但 JQ 没有 → 发
5. 多只混合：jq_only + ths_only → 一行拼接
6. 字符截断：> 180 字符 → 截断为 `...共N只`
7. 同花顺接口失败 → errors 不为空，不发
8. .BJ 北交所标的 → 跳过，不进入 diffs
9. lock-in：同花顺字段是 stock_code
"""

import os
import sys
from contextlib import ExitStack
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade


_original_log = None


def setup_function():
    global _original_log
    _original_log = jqtool.log
    jqtool.log = MagicMock()


def teardown_function():
    jqtool.log = _original_log


def test_public_api_all_excludes_internal_helpers():
    """from jqtool import * 只暴露策略应直接调用的公开 API。

    2026-07-13 改造 trade_mode 三态:setup_quant 从 __all__ 移除(策略不再 import/调用),
    新增 enable_trade_mode 作为策略侧唯一的 trade_mode 切换入口。
    """
    # 线上形态是「基础库 jqtool.py + 交易桥 jqtrade.py 一起上传」,桥的 __all__
    # 由基础库 import 时注入;测试环境没有 jqtrade.py,手动挂上再注入一次。
    with patch.object(jqtool, "_trade", jqtrade):
        jqtool._inject_trade_api(jqtrade)
    assert jqtool.__all__ == [
        "enable_trade_mode", "send_feishu",
        "get_asset", "get_positions", "get_orders", "get_trades",
        "check_ths_jq_sync", "check_qmt_jq_sync",
        "ths_send_signal", "ths_health", "ths_preheat",
    ]
    for name in ["setup_quant", "force_flush_log", "is_sim_trade", "push_order", "push_order_value", "push_send_message"]:
        assert name not in jqtool.__all__


# ============================================================
# 测试夹具
# ============================================================

class FakePosition:
    """模拟 JQ context.portfolio.positions[name]"""

    def __init__(self, total_amount):
        self.total_amount = total_amount


class FakePositions:
    """模拟 context.portfolio.positions（支持 .keys / [] / items）"""

    def __init__(self, mapping):
        self._m = {k: FakePosition(v) for k, v in mapping.items()}

    def keys(self):
        return list(self._m.keys())

    def __getitem__(self, k):
        return self._m[k]

    def __contains__(self, k):
        return k in self._m

    def items(self):
        return self._m.items()


def make_context(position_map, current_dt_str='2026-07-02', run_type='sim_trade'):
    """构造 mock context。run_type 默认 sim_trade（模拟交易），覆盖为 simple_backtest / full_backtest 验证跳过路径。"""
    y, m, d = map(int, current_dt_str.split('-'))
    return SimpleNamespace(
        portfolio=SimpleNamespace(positions=FakePositions(position_map)),
        current_dt=datetime(y, m, d),
        run_params=SimpleNamespace(type=run_type),
    )


def _patched_caller_send(context=None):
    """三件套 ExitStack：替换 ths_query_positions + _context + _find_from_stack。

    check_ths_jq_sync 现在走 setup_quant 设置的 _context 全局（不再接 context 参数），
    所以测试要把 _context 也 patch 成目标 ctx。

    返回 (cm, (mock_query, mock_send))；用法：
        cm, (mock_query, mock_send) = _patched_caller_send(ctx)
        mock_query.return_value = qmt
        with cm:
            report = jqtrade.check_ths_jq_sync()
    """
    mock_query = MagicMock()
    mock_send = MagicMock()
    cm = ExitStack()
    cm.enter_context(patch.object(jqtrade, 'ths_query_positions', new=mock_query))
    cm.enter_context(patch.object(jqtool, '_find_from_stack', return_value=mock_send))
    if context is not None:
        cm.enter_context(patch.object(jqtool._default_ctx, 'context', new=context))
    return cm, (mock_query, mock_send)


# ============================================================
# 场景测试
# ============================================================

def test_consistent_no_notify():
    """完全一致（同股同量）→ 不发"""
    ctx = make_context({'301236.XSHE': 100, '600519.XSHG': 50})
    qmt = [
        {'stock_code': '301236.SZ', 'volume': 100},
        {'stock_code': '600519.SH', 'volume': 50},
    ]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert report['diffs'] == [], f"应有 0 差异，实际: {report['diffs']}"
    assert report['sent'] is False, f"一致不应发送，实际 sent={report['sent']}"
    assert mock_send.call_count == 0


def test_volume_diff_no_longer_triggers():
    """同股不同量 → 不发（数量差异是调仓副作用，不告警）。

    行为变更：旧版本按 |jq_vol - qmt_vol| >= threshold 触发；
    新版本只比对股票代码集合，集合一致即不触发。
    """
    ctx = make_context({'301236.XSHE': 100})
    qmt = [{'stock_code': '301236.SZ', 'volume': 9999}]  # 数量差异巨大但股票相同
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert report['diffs'] == [], f"同股不同量不应触发，实际: {report['diffs']}"
    assert report['sent'] is False
    assert mock_send.call_count == 0


def test_jq_only_position():
    """JQ 有但同花顺没有 → 消息只在 JQ 持仓 行显示这只"""
    ctx = make_context({'301236.XSHE': 100})
    qmt = []  # 同花顺 没有这只
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 1
    assert report['diffs'][0] == {'code': '301236.XSHE', 'side': 'jq_only'}
    assert report['sent'] is True
    msg = mock_send.call_args[0][0]
    assert '301236.XSHE' in msg
    # 新格式：仅 JQ 持仓 行（无 同花顺持仓 行；用 `同花顺持仓：` 含冒号避开标题里的 `同花顺持仓`）
    assert '同花顺持仓：' not in msg
    assert 'JQ持仓：' in msg


def test_ths_only_position():
    """同花顺有但 JQ 没有 → 消息只在 同花顺持仓 行显示这只"""
    ctx = make_context({})
    qmt = [{'stock_code': '301236.SZ', 'volume': 100}]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 1
    assert report['diffs'][0] == {'code': '301236.XSHE', 'side': 'ths_only'}
    assert report['sent'] is True
    msg = mock_send.call_args[0][0]
    assert '301236.XSHE' in msg
    # 新格式：仅 同花顺持仓 行（无 JQ 持仓 行）
    assert 'JQ持仓：' not in msg
    assert '同花顺持仓：' in msg


def test_three_line_format_with_chinese_separator():
    """jq_only + ths_only 混合 → 3 行分组（标题 + 两组 section）

    格式：
        警告：同花顺持仓与JQ不一致
        同花顺持仓：600519.XSHG（共1只）
        JQ持仓：301236.XSHE、000001.XSHE（共2只）
    """
    ctx = make_context({
        '301236.XSHE': 100,  # jq_only
        '000001.XSHE': 300,  # jq_only
    })
    qmt = [
        {'stock_code': '600519.SH', 'volume': 200},  # ths_only
    ]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    # 301236 / 000001 jq_only + 600519 ths_only → 3 diffs
    assert len(report['diffs']) == 3
    assert report['sent'] is True
    msg = mock_send.call_args[0][0]
    lines = msg.split('\n')
    # 第 1 行：固定标题
    assert lines[0] == '警告：同花顺持仓与JQ不一致', f"标题错误: {lines[0]!r}"
    # 有 同花顺持仓 行（1 只 ths_only：600519.XSHG）
    assert any(l.startswith('同花顺持仓：') for l in lines), f"应有 同花顺持仓 行: {lines}"
    assert any('600519.XSHG' in l and '600519.XSHG' in l for l in lines), "600519 应在 同花顺持仓 行"
    # 有 JQ 持仓 行（2 只 jq_only，用顿号分隔）
    jq_line = next((l for l in lines if l.startswith('JQ持仓：')), None)
    assert jq_line is not None, f"应有 JQ持仓 行: {lines}"
    assert '、' in jq_line, f"JQ 持仓行应使用顿号分隔: {jq_line!r}"
    assert '301236.XSHE' in jq_line and '000001.XSHE' in jq_line
    # 计数
    assert '（共2只）' in jq_line, f"应有计数: {jq_line!r}"
    assert '（共1只）' in next(l for l in lines if l.startswith('同花顺持仓：'))


def test_message_skips_qmt_section_when_no_ths_only():
    """只有 jq_only → 不显示 同花顺持仓 行

    格式（2 行）：
        警告：同花顺持仓与JQ不一致
        JQ持仓：301236.XSHE、000833.XSHE（共2只）
    """
    ctx = make_context({'301236.XSHE': 100, '000833.XSHE': 50})
    qmt = []
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 2
    msg = mock_send.call_args[0][0]
    # `同花顺持仓：` 含冒号避开标题里的 `同花顺持仓` 子串
    assert '同花顺持仓：' not in msg, f"不应有 同花顺持仓 行: {msg!r}"
    assert 'JQ持仓：' in msg
    lines = msg.split('\n')
    assert len(lines) == 2, f"应只有 2 行（标题 + JQ 行），实际: {lines}"


def test_message_skips_jq_section_when_no_jq_only():
    """只有 ths_only → 不显示 JQ 持仓 行"""
    ctx = make_context({})
    qmt = [
        {'stock_code': '600519.SH', 'volume': 200},
        {'stock_code': '000001.SZ', 'volume': 100},
    ]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 2
    msg = mock_send.call_args[0][0]
    assert 'JQ持仓：' not in msg, f"不应有 JQ持仓 行: {msg!r}"
    assert '同花顺持仓：' in msg
    lines = msg.split('\n')
    assert len(lines) == 2, f"应只有 2 行（标题 + 同花顺 行），实际: {lines}"


def test_message_under_200_chars_no_truncation():
    """10 只 jq_only（不超限）→ 完整代码列表 + 计数，不裁剪"""
    jq_positions = {f'{i:06d}.XSHE': 100 for i in range(300000, 300010)}
    qmt = []
    ctx = make_context(jq_positions)
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 10
    msg = mock_send.call_args[0][0]
    assert len(msg) <= 200, f"消息应 ≤ 200 字符，实际 {len(msg)}: {msg}"
    # 不截断：所有代码都在消息里
    assert all(f'{i:06d}.XSHE' in msg for i in range(300000, 300010))
    assert '（共10只）' in msg
    # 不应有截断标记
    assert '共10只）' in msg  # 在计数括号里


def test_message_truncated_to_summary_when_over_200_chars():
    """20 只 jq_only（单 section 超 150 字符）→ 退化为 `...等N只` 摘要"""
    jq_positions = {f'{i:06d}.XSHE': 100 for i in range(300000, 300020)}  # 20 只
    qmt = []
    ctx = make_context(jq_positions)
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert len(report['diffs']) == 20
    msg = mock_send.call_args[0][0]
    assert len(msg) <= 200, f"超长应被截断 ≤ 200 字符，实际 {len(msg)}: {msg}"
    # 单 section 行被截断为 `...等20只`
    assert '等20只' in msg, f"应含 `...等20只` 摘要: {msg!r}"
    # 截断后具体代码不应出现
    assert '300000.XSHE' not in msg, f"截断后不应包含具体代码: {msg!r}"


def test_qmt_query_failure():
    """同花顺接口失败（返回 None）→ errors 不为空，不发"""
    ctx = make_context({'301236.XSHE': 100})
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = None
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert report['sent'] is False
    assert len(report['errors']) > 0, "应有 errors 记录"
    assert mock_send.call_count == 0


def test_bj_market_skipped():
    """.BJ 北交所标的 → 跳过，不进入 diffs

    场景：JQ 有 301236，同花顺 有 301236（同股）+ .BJ（跳过）+ 600519（ths_only）
    期望 diffs 只有 1 条（600519 ths_only），.BJ 不出现。
    """
    ctx = make_context({'301236.XSHE': 100})
    qmt = [
        {'stock_code': '301236.SZ', 'volume': 100},  # 同股，跳过
        {'stock_code': '830799.BJ', 'volume': 100},  # .BJ 跳过
        {'stock_code': '600519.SH', 'volume': 200},  # ths_only
    ]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    # 只有 600519 ths_only 一条；.BJ 不在；301236 因同股跳过
    assert len(report['diffs']) == 1
    assert report['diffs'][0] == {'code': '600519.XSHG', 'side': 'ths_only'}
    # 消息中不应出现 .BJ 代码
    msg = mock_send.call_args[0][0]
    assert '830799' not in msg


def test_canonical_field_is_stock_code():
    """lock-in 测试：同花顺 返回字段是 stock_code，不是 instrument_id。

    依据 同花顺Bridge docs/USAGE.md:309-318：
        for pos in positions:
            print(f"股票代码: {pos.stock_code}")  # ← 规范字段
    同花顺Bridge 严格透传上游 xtquant SDK，字段名由 SDK 决定。
    """
    ctx = make_context({'301236.XSHE': 100})
    # 故意把字段名写成 stock_code，模拟真实 xtquant SDK 返回
    qmt = [{'stock_code': '301236.SZ', 'volume': 100}]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    # 一致 → 不发
    assert report['diffs'] == [], f"应无差异，实际: {report['diffs']}"
    assert report['sent'] is False


def test_runs_in_simple_backtest_mode():
    """simple_backtest 模式 → 走完整流程，调 同花顺、按 diffs 决定是否发送。

    行为变更：旧版本仅 sim_trade 才执行对账，simple_backtest 直接 return；
    现在所有 run_type 都执行，让 test 模式 + 回测场景可核对 JQ 模拟持仓与 同花顺 真实持仓。
    """
    ctx = make_context({'301236.XSHE': 100}, run_type='simple_backtest')
    # 故意制造差异（与 301236 不重叠的 stock）；断言对账路径真的走到告警分支
    qmt = [{'stock_code': '600519.SH', 'volume': 9999}]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    # 关键断言：simple_backtest 现在也走完整流程
    assert mock_query.call_count == 1, "simple_backtest 现在应调 同花顺"
    assert mock_send.call_count == 1, "发现 diffs 应发消息"
    assert any(d['code'] == '600519.XSHG' for d in report['diffs'])
    assert report['sent'] is True


def test_runs_in_full_backtest_mode():
    """full_backtest 模式 → 走完整流程，调 同花顺、按 diffs 决定是否发送。"""
    ctx = make_context({'301236.XSHE': 100}, run_type='full_backtest')
    qmt = [{'stock_code': '600519.SH', 'volume': 9999}]
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert mock_query.call_count == 1
    assert mock_send.call_count == 1
    assert any(d['code'] == '600519.XSHG' for d in report['diffs'])
    assert report['sent'] is True


def test_consistent_in_backtest_mode_no_notify():
    """回测环境 + 持仓完全一致 → 不发消息（无 diffs 不触发通知）。

    验证 simple_backtest 模式下函数确实跑了完整比对流程，只是不发而已。
    """
    ctx = make_context({'301236.XSHE': 100}, run_type='simple_backtest')
    qmt = [{'stock_code': '301236.SZ', 'volume': 100}]  # 同股
    patches, (mock_query, mock_send) = _patched_caller_send(ctx)
    mock_query.return_value = qmt
    with patches:
        report = jqtrade.check_ths_jq_sync()

    assert mock_query.call_count == 1, "应真的调 同花顺 拉持仓"
    assert mock_send.call_count == 0, "一致不应发消息"
    assert report['diffs'] == []
    assert report['sent'] is False


# ============================================================
# is_sim_trade(context) — 接受 context 参数后的行为
# ============================================================
# 设计动机：check_ths_jq_sync 已持有 context 对象，stack 检测是脆弱的间接路径；
# 让 is_sim_trade 接受 context 参数，check_ths_jq_sync 就能走直接路径，
# 装饰器场景（push_order / push_order_value）继续走 stack 检测 fallback。

def test_is_sim_trade_with_sim_trade_context():
    """is_sim_trade(ctx) + sim_trade ctx → True"""
    ctx = make_context({'301236.XSHE': 100}, run_type='sim_trade')
    assert jqtool.is_sim_trade(ctx) is True


def test_is_sim_trade_with_simple_backtest_context():
    """is_sim_trade(ctx) + simple_backtest ctx → False"""
    ctx = make_context({'301236.XSHE': 100}, run_type='simple_backtest')
    assert jqtool.is_sim_trade(ctx) is False


def test_is_sim_trade_with_full_backtest_context():
    """is_sim_trade(ctx) + full_backtest ctx → False"""
    ctx = make_context({'301236.XSHE': 100}, run_type='full_backtest')
    assert jqtool.is_sim_trade(ctx) is False


def test_is_sim_trade_context_arg_takes_precedence_over_stack():
    """传 context 时走直接路径，不调 _find_context_from_stack

    校验：传 ctx + 把 stack mock 成"找不到"，结果应仍由 context 决定。
    """
    ctx = make_context({'301236.XSHE': 100}, run_type='sim_trade')
    with patch.object(jqtool, '_find_context_from_stack', return_value=None) as mock_stack:
        assert jqtool.is_sim_trade(ctx) is True
        assert mock_stack.call_count == 0, "传 context 时不应走 stack 检测"


def test_is_sim_trade_no_arg_falls_back_to_stack_detection():
    """不传 context → 走原 stack 检测路径（兼容 push_order / push_order_value）

    重构后 is_sim_trade 走 _resolve_runtime_context(_default_ctx.context 缓存 + 兜底
    _find_context_from_stack),所以测试要确保 _default_ctx.context=None,否则缓存命中。
    """
    ctx = make_context({'301236.XSHE': 100}, run_type='sim_trade')
    with patch.object(jqtool._default_ctx, 'context', new=None):
        with patch.object(jqtool, '_find_context_from_stack', return_value=ctx) as mock_stack:
            assert jqtool.is_sim_trade() is True
            assert mock_stack.call_count == 1


def test_is_sim_trade_no_arg_returns_false_when_stack_empty():
    """不传 context + stack 找不到 ctx → False

    _default_ctx.context 必须清零,否则 is_sim_trade 走缓存不会扫栈。
    """
    with patch.object(jqtool._default_ctx, 'context', new=None):
        with patch.object(jqtool, '_find_context_from_stack', return_value=None):
            assert jqtool.is_sim_trade() is False


def test_check_ths_jq_sync_uses_is_sim_trade_helper():
    """保留 is_sim_trade 公共契约测试（与 check_ths_jq_sync 守卫解耦后）。

    原职责：check_ths_jq_sync 通过 is_sim_trade 决定是否跳过。
    新职责：check_ths_jq_sync 已不再查 is_sim_trade，函数本身走完整流程；
    is_sim_trade 仅作为公共 helper 供其他模块使用，本测试聚焦 helper 本身。
    这里仅校验 helper 在不同 run_type 下的返回值，不与 check_ths_jq_sync 守卫耦合。
    """
    ctx_sim = make_context({}, run_type='sim_trade')
    ctx_back = make_context({}, run_type='simple_backtest')
    with patch.object(jqtool._default_ctx, 'context', new=None):
        assert jqtool.is_sim_trade(ctx_sim) is True
        assert jqtool.is_sim_trade(ctx_back) is False


def test_check_ths_jq_sync_errors_when_context_uninitialized():
    """_context 为 None（setup_quant 未调用）→ 报错且不发 同花顺

    防止误用：check_ths_jq_sync 不接参数，依赖 setup_quant 设置的 _context 全局。
    未初始化时不能默默跑（会 AttributeError），要清晰报错。
    """
    mock_query = MagicMock()
    mock_send = MagicMock()
    with patch.object(jqtrade, 'ths_query_positions', new=mock_query), \
         patch.object(jqtool._default_ctx, 'context', new=None):
        report = jqtrade.check_ths_jq_sync()

    assert mock_query.call_count == 0, "未初始化时不应调 同花顺"
    assert mock_send.call_count == 0
    assert report['sent'] is False
    assert any('setup_quant' in e or '_context' in e for e in report['errors']), \
        f"errors 应提示 setup_quant 未调用，实际: {report['errors']}"