"""验证 _resolve_runtime_context 懒生成 log_name。

setup_quant 阶段栈里还没有 initialize(context) 的栈帧,
_default_ctx.context=None + log_name=""。
策略 initialize 里第一行 log.info(或 print)时,
_resolve_runtime_context 应自动抓 context + 生成 log_name。
"""

import os
import sys
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools.jqtool import _default_ctx


def _make_backtest_ctx():
    """构造一个带完整 run_params 的回测 context,模拟 initialize 拿到的真实 ctx。

    真实场景下 current_dt 是 datetime,这里不设这个属性,_get_timestamp 的
    hasattr(ctx, 'current_dt') 分支会判定为 False 退回 datetime.now(),
    避免 strftime(None) AttributeError 干扰测试焦点(方案 A 是 filename,
    不是 timestamp)。
    """
    return SimpleNamespace(
        run_params=SimpleNamespace(
            type="full_backtest",
            start_date="2026-01-01",
            end_date="2026-06-30",
        ),
        portfolio=SimpleNamespace(starting_cash=100000),
    )


def test_resolve_picks_up_initialize_context_and_generates_log_name():
    """模拟策略 initialize 栈帧：栈里有带 run_params 的 context,
    _resolve_runtime_context 应该缓存 context 并生成 log_name。"""
    _default_ctx.context = None
    _default_ctx.log_name = ""  # setup_quant 阶段留空

    expected = _make_backtest_ctx()

    def setup_like_call():
        return jqtool._resolve_runtime_context()

    def initialize(context):
        return setup_like_call()

    result = initialize(expected)

    assert result is expected
    assert _default_ctx.context is expected
    assert _default_ctx.log_name != "", "log_name 应已生成"
    assert "init_init_init" not in _default_ctx.log_name
    assert "2026-01-01" in _default_ctx.log_name
    assert "2026-06-30" in _default_ctx.log_name
    assert "100000" in _default_ctx.log_name
    assert _default_ctx.log_name.startswith("backtest_")


def test_resolve_installs_runtime_hooks_when_context_first_appears():
    """首次取得 context 时安装日志生命周期与消息环境钩子。"""
    _default_ctx.context = None
    _default_ctx.log_name = ""
    expected = _make_backtest_ctx()

    def initialize(context):
        return jqtool._resolve_runtime_context()

    with patch("jqtools.jqtool._install_runtime_hooks") as mock_install:
        result = initialize(expected)

    assert result is expected
    mock_install.assert_called_once_with(expected)


def test_resolve_returns_none_when_no_context_in_stack():
    """栈里没有 context 时,_resolve_runtime_context 返回 None,
    log_name 保持空字符串(不抛异常)。"""
    _default_ctx.context = None
    _default_ctx.log_name = ""

    def top_level_call():
        return jqtool._resolve_runtime_context()

    result = top_level_call()

    assert result is None
    assert _default_ctx.context is None
    assert _default_ctx.log_name == ""


def test_resolve_idempotent_when_context_already_cached():
    """context 已缓存时,直接返回缓存,不再查栈,不动 log_name。"""
    sentinel = SimpleNamespace(
        run_params=SimpleNamespace(type="full_backtest"),
        current_dt=None,
    )
    _default_ctx.context = sentinel
    _default_ctx.log_name = "backtest_20260101_120000_2026-01-01_2026-06-30_100000"

    result = jqtool._resolve_runtime_context()

    assert result is sentinel
    assert _default_ctx.log_name == "backtest_20260101_120000_2026-01-01_2026-06-30_100000"


def test_resolve_does_not_overwrite_existing_log_name():
    """context 已缓存但 log_name 已生成 → 再次调用 _resolve_runtime_context 不重算。"""
    sentinel = _make_backtest_ctx()
    _default_ctx.context = sentinel
    _default_ctx.log_name = "backtest_20260101_120000_2026-01-01_2026-06-30_100000"

    result = jqtool._resolve_runtime_context()

    assert result is sentinel
    assert _default_ctx.log_name == "backtest_20260101_120000_2026-01-01_2026-06-30_100000"


def test_get_timestamp_triggers_resolve_on_first_call():
    """验证 _get_timestamp 是 _resolve_runtime_context 的调用入口:
    import 阶段 context=None 时调 _get_timestamp,第一次 initialize 栈帧下
    就能拿到完整 context 并生成 log_name。"""
    _default_ctx.context = None
    _default_ctx.log_name = ""

    expected = _make_backtest_ctx()

    def setup_like_call():
        return jqtool._get_timestamp()

    def initialize(context):
        return setup_like_call()

    ts = initialize(expected)

    assert _default_ctx.context is expected
    assert _default_ctx.log_name != ""
    assert "init_init_init" not in _default_ctx.log_name
    # 时间戳格式 YYYY-MM-DD HH:MM:SS,ctx.current_dt=None 时退到 datetime.now()
    import re
    assert re.match(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", ts), ts