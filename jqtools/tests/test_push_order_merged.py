"""验证 push_order 合并后能处理 6 种 order_* 函数。

合并动机:
- 旧版 push_order (order/order_target/..._value/order_shares/cancel_order)
  与 push_order_value (order_value) 结构高度同构,差异仅在 args[1] 语义
  与是否走 order_target 持仓差额计算。
- 合并后 push_order 按 func.__name__ 分支:
  - 'order_value': args[1] 是元,换算 amount = int(abs(value)/actual_price)
  - 'order_target'/'order_target_value': 走持仓差额计算
  - 其他: args[1] 直接当 amount,正数买/负数卖

P5A: 单一 push_order 覆盖 6 种 order_* 函数。
"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade


def setup_function():
    """import 阶段 jqtool.log 是 None,装饰器 wrapper 内会调 log.debug。

    同时隔离 send_feishu 为 MagicMock,避免 _dispatch_to_ths mock 未设 return_value
    时触发 _notify_ths_order_success 真发飞书(_format_ths_success_message 也会在
    MagicMock truthy 路径走成功分支,污染生产告警通道)。
    """
    jqtool.log = MagicMock()
    jqtool._test_original_send_feishu = jqtool.send_feishu
    jqtool.send_feishu = MagicMock()


def teardown_function():
    jqtool.log = None
    if hasattr(jqtool, "_test_original_send_feishu"):
        jqtool.send_feishu = jqtool._test_original_send_feishu


# ============================================================
# order_value 路径: args[1] 是元,换算成 amount
# ============================================================

def test_push_order_value_func_converts_value_to_amount():
    """push_order 包装 __name__=='order_value' 的函数 → 元换算成股数

    500 元 / 10 元/股 = 50 股
    """
    def fake_func(*args, **kwargs):
        return "jq-order-value-ok"
    fake_func.__name__ = "order_value"

    with patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        result = wrapped("000001.XSHE", 500, 10.0)

    assert result == "jq-order-value-ok"
    mock_dispatch.assert_called_once()
    args = mock_dispatch.call_args.args
    assert args[0] == "000001.XSHE"
    assert args[1] == "buy"
    assert args[2] == 50  # 关键:换算后是 50 股


def test_push_order_value_sell_negative_value():
    """order_value(value=-500) → action='sell', amount=50 (abs 换算)"""
    def fake_func(*args, **kwargs):
        return "jq-order-value-ok"
    fake_func.__name__ = "order_value"

    with patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        wrapped("000001.XSHE", -500, 10.0)

    args = mock_dispatch.call_args.args
    assert args[1] == "sell"
    assert args[2] == 50  # abs(-500)/10


# ============================================================
# order_target 路径: 走持仓差额计算
# ============================================================

def _make_ctx(position_map):
    """构造带 portfolio.positions 的 mock context。"""
    positions = {
        code: SimpleNamespace(total_amount=amt)
        for code, amt in position_map.items()
    }
    return SimpleNamespace(portfolio=SimpleNamespace(positions=positions))


def test_push_order_target_buy_more():
    """order_target(100), 当前持仓 30 → 实际 buy 70 股"""
    def fake_func(*args, **kwargs):
        return "jq-order-target-ok"
    fake_func.__name__ = "order_target"

    ctx = _make_ctx({"000001.XSHE": 30})

    with patch("jqtools.jqtool._find_context_from_stack", return_value=ctx), \
         patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        wrapped("000001.XSHE", 100, 10.0)

    args = mock_dispatch.call_args.args
    assert args[0] == "000001.XSHE"
    assert args[1] == "buy"
    assert args[2] == 70  # 100 - 30


def test_push_order_target_sell_some():
    """order_target(30), 当前持仓 100 → 实际 sell 70 股"""
    def fake_func(*args, **kwargs):
        return "jq-order-target-ok"
    fake_func.__name__ = "order_target"

    ctx = _make_ctx({"000001.XSHE": 100})

    with patch("jqtools.jqtool._find_context_from_stack", return_value=ctx), \
         patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        wrapped("000001.XSHE", 30, 10.0)

    args = mock_dispatch.call_args.args
    assert args[1] == "sell"
    assert args[2] == 70


def test_push_order_target_zero_sells_all():
    """order_target(0), 当前持仓 100 → 全卖 100 股"""
    def fake_func(*args, **kwargs):
        return "jq-order-target-ok"
    fake_func.__name__ = "order_target"

    ctx = _make_ctx({"000001.XSHE": 100})

    with patch("jqtools.jqtool._find_context_from_stack", return_value=ctx), \
         patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        wrapped("000001.XSHE", 0, 10.0)

    args = mock_dispatch.call_args.args
    assert args[1] == "sell"
    assert args[2] == 100


def test_push_order_target_no_position_buys_full():
    """order_target(50), 当前无持仓 → 全买 50 股"""
    def fake_func(*args, **kwargs):
        return "jq-order-target-ok"
    fake_func.__name__ = "order_target"

    ctx = _make_ctx({})  # 空持仓

    with patch("jqtools.jqtool._find_context_from_stack", return_value=ctx), \
         patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_func)
        wrapped("000001.XSHE", 50, 10.0)

    args = mock_dispatch.call_args.args
    assert args[1] == "buy"
    assert args[2] == 50


# ============================================================
# 普通 order 路径: args[1] 直接当 amount
# ============================================================

def test_push_order_simple_order_passes_amount_directly():
    """push_order 包装普通 order/order_shares/cancel_order → amount 直传"""
    def fake_order(*args, **kwargs):
        return "jq-order-ok"

    with patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_order)
        wrapped("000001.XSHE", 100, 10.0)

    args = mock_dispatch.call_args.args
    assert args[0] == "000001.XSHE"
    assert args[1] == "buy"
    assert args[2] == 100


def test_push_order_simple_order_negative_sells():
    """order(security, -50) → sell 50 股 (合并后 amount 应已是 abs 值)"""
    def fake_order(*args, **kwargs):
        return "jq-order-ok"

    with patch("jqtools.jqtrade_ths._dispatch_to_ths") as mock_dispatch:
        wrapped = jqtrade.push_order(fake_order)
        wrapped("000001.XSHE", -50, 10.0)

    args = mock_dispatch.call_args.args
    assert args[1] == "sell"
    assert args[2] == 50  # 合并后应已是 abs(50)
