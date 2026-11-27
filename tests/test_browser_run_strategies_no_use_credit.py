"""回归测试：browser_func 不应把 use_credit 透传给 _browser_transport.run_strategies。

原因：浏览器模式不支持 use_credit（积分是 HTTP API 概念，浏览器/手动操作不扣积分）。
      透传 use_credit 会让 jqcli --browser strategies run 必爆 TypeError：
      "BrowserTransport.run_strategies() got an unexpected keyword argument 'use_credit'"

修复点：api/client.py:1669-1680 的 browser_func 内不传 use_credit。
        use_credit 仅在 http_func 传给 http_transport（HTTP 模式才支持积分消费）。
"""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient
from api.result import ApiResult


def make_client():
    """构造一个不连网络的 JQClient，注入 mock 传输层和调度层。

    关键：mock 掉 _dispatch_run_backtest 但让它真的调 browser_fn 并捕获，
    这样能验证 _browser_transport.run_strategies 收到的 kwargs。
    """
    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._http_transport = MagicMock()
    client._browser_transport = MagicMock()
    # 模拟浏览器模式实际调用浏览器方法
    client._browser_transport.run_strategies = MagicMock(
        return_value=("bt_id", {"basic": {}, "timestamps": {}}, {"basic": {}, "timestamps": {}}, None)
    )
    client._http_transport.run_strategies = MagicMock(
        return_value=("bt_id", {"basic": {}, "timestamps": {}}, {"basic": {}, "timestamps": {}}, None)
    )
    # 不连真实 cookie / 浏览器
    client._ensure_http_client = lambda: ApiResult.ok(None)
    client._ensure_browser = lambda: ApiResult.ok(None)
    # 跳过 _post_backtest_process 的文件写入
    client._post_backtest_process = MagicMock(return_value=MagicMock())
    return client


def test_browser_run_strategies_omits_use_credit():
    """RED 验证：浏览器路径的 browser_func 不应传 use_credit 给 _browser_transport.run_strategies。"""
    client = make_client()

    captured: dict = {}

    def fake_dispatch_run(http_fn, browser_fn):
        """模拟 dispatch_run_backtest 真的调 browser_fn（浏览器模式下走 browser）。"""
        captured["browser_fn"] = browser_fn
        # 模拟 _browser_transport.run_strategies 收到 use_credit 会爆 TypeError
        try:
            return browser_fn()
        except TypeError as e:
            captured["type_error"] = str(e)
            return None, None, None, f"TypeError: {e}"

    client._dispatch_run_backtest = fake_dispatch_run

    # 触发：use_credit=True 测试明确意图（修复前会爆 TypeError）
    client.run_strategies(name="my_strategy", use_credit=True)

    # 验证 browser_fn 被捕获（即走了浏览器模式）
    assert "browser_fn" in captured, "_dispatch_run_backtest 没被调用"

    # 关键断言 1：调 browser_fn 不应抛 TypeError
    assert "type_error" not in captured, (
        f"browser_func 抛了 TypeError（说明 use_credit 被错误透传）：{captured.get('type_error')}"
    )

    # 关键断言 2：_browser_transport.run_strategies 收到的 kwargs 不应包含 use_credit
    call_args = client._browser_transport.run_strategies.call_args
    assert call_args is not None, "_browser_transport.run_strategies 未被调用"
    args, kwargs = call_args
    assert "use_credit" not in kwargs, (
        f"_browser_transport.run_strategies 不应收到 use_credit，"
        f"实际 kwargs={kwargs}"
    )

    print("[OK] browser_func 不传 use_credit 给 browser_transport")


def test_http_run_strategies_still_passes_use_credit():
    """补充验证：HTTP 模式仍透传 use_credit（确保修复不破坏 HTTP 用 --use-credit）。"""
    client = make_client()

    captured: dict = {}

    def fake_dispatch_run(http_fn, browser_fn):
        captured["http_fn"] = http_fn
        captured["browser_fn"] = browser_fn
        # 模拟 HTTP 模式成功
        return http_fn()

    client._dispatch_run_backtest = fake_dispatch_run

    client.run_strategies(name="my_strategy", use_credit=True)

    # HTTP 模式：use_credit 应透传给 _http_transport.run_strategies
    http_call_args = client._http_transport.run_strategies.call_args
    _, http_kwargs = http_call_args
    assert http_kwargs.get("use_credit") is True, (
        f"HTTP 模式应透传 use_credit=True，实际 http_kwargs={http_kwargs}"
    )
    print("[OK] HTTP 模式透传 use_credit=True 未被破坏")


if __name__ == "__main__":
    test_browser_run_strategies_omits_use_credit()
    test_http_run_strategies_still_passes_use_credit()
    print("\nAll tests passed.")
