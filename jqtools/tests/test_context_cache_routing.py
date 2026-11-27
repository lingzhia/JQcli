"""验证 is_sim_trade / check_ths_jq_sync 都走 _default_ctx.context 缓存。

重构动机：这些函数之前都直接调 _find_context_from_stack() 兜底,绕过了
_resolve_runtime_context() 的缓存。改后统一走单一入口,保证缓存命中时
零栈扫描 + 单一决策路径。

测试方法：patch _find_context_from_stack 为 MagicMock,断言这些函数被调用时
_find_context_from_stack 调用次数为 0。
"""

import os
import sys
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade
from jqtools.jqtool import _default_ctx


def _make_ctx(run_type="sim_trade", pindex=0):
    """构造带 run_params 的 ctx,触发 is_sim_trade 的 hasattr 路径。"""
    return SimpleNamespace(
        run_params=SimpleNamespace(type=run_type, pindex=pindex),
        portfolio=SimpleNamespace(positions={}),
    )


def setup_function():
    """每个测试前重置 _default_ctx.context 到 None + 给 log 一个 MagicMock。

    import 阶段 jqtool.log 是 None,check_ths_jq_sync 等会调 log.debug,需要先 mock。
    """
    _default_ctx.context = None
    jqtool.log = MagicMock()


def teardown_function():
    _default_ctx.context = None


def test_is_sim_trade_uses_cached_context_not_stack_scan():
    """is_sim_trade() 应读 _default_ctx.context 缓存,不走 _find_context_from_stack。

    重构前:line 736 直接 _find_context_from_stack,绕过了 _resolve_runtime_context 的缓存层。
    重构后:统一走 _resolve_runtime_context(),缓存命中时 _find_context_from_stack 调用 0 次。
    """
    ctx = _make_ctx(run_type="sim_trade")
    _default_ctx.context = ctx

    mock_stack = MagicMock()
    with patch.object(jqtool, "_find_context_from_stack", new=mock_stack):
        result = jqtool.is_sim_trade()

    assert result is True
    mock_stack.assert_not_called()


def test_is_sim_trade_full_backtest():
    """回测环境 run_type=full_backtest,is_sim_trade 返回 False,且不扫栈。"""
    ctx = _make_ctx(run_type="full_backtest")
    _default_ctx.context = ctx

    mock_stack = MagicMock()
    with patch.object(jqtool, "_find_context_from_stack", new=mock_stack):
        result = jqtool.is_sim_trade()

    assert result is False
    mock_stack.assert_not_called()


def test_check_ths_jq_sync_uses_cached_context_not_stack_scan():
    """check_ths_jq_sync() 应读 _default_ctx.context 缓存,不走 _find_context_from_stack。

    重构前:line 1316 先看缓存,缓存为 None 才 _find_context_from_stack —— 此时虽然缓存
    命中的路径已经最优,但 fallback 路径没复用 _resolve_runtime_context 的钩子安装逻辑。
    重构后:统一走 _resolve_runtime_context(),语义一致 + 顺带保证钩子已安装。
    """
    ctx = _make_ctx(run_type="sim_trade")
    _default_ctx.context = ctx

    cm = ExitStack()
    cm.enter_context(patch.object(jqtrade, "ths_query_positions", return_value=[]))
    cm.enter_context(patch.object(jqtool, "_find_from_stack", return_value=None))
    mock_stack = MagicMock()
    cm.enter_context(patch.object(jqtool, "_find_context_from_stack", new=mock_stack))
    with cm:
        report = jqtrade.check_ths_jq_sync()

    # 一致返回 report,栈扫描不应被触发
    assert report["diffs"] == []
    mock_stack.assert_not_called()


def test_check_ths_jq_sync_fallback_to_stack_when_cache_miss():
    """_default_ctx.context 为 None 时,check_ths_jq_sync 仍应能通过 _resolve_runtime_context 拿到 ctx。

    _resolve_runtime_context 自身会调 _find_context_from_stack,所以这里 _find_context_from_stack
    调用次数 == 1(从 None 状态查到 ctx)。
    """
    ctx = _make_ctx(run_type="sim_trade")
    _default_ctx.context = None  # cache miss

    cm = ExitStack()
    cm.enter_context(patch.object(jqtrade, "ths_query_positions", return_value=[]))
    cm.enter_context(patch.object(jqtool, "_find_from_stack", return_value=None))
    # _resolve_runtime_context 走 _find_context_from_stack,模拟返回 ctx
    mock_stack = MagicMock(return_value=ctx)
    cm.enter_context(patch.object(jqtool, "_find_context_from_stack", new=mock_stack))
    with cm:
        report = jqtrade.check_ths_jq_sync()

    assert report["diffs"] == []
    mock_stack.assert_called_once()  # fallback 到栈扫描是允许的