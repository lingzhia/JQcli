"""cancel_backtest 调度层测试。

验证：
1. client.cancel_backtest 通过 dispatch_op("cancel_backtest") 调度
2. HTTP 模式：调 HttpTransport.cancel_backtest
3. Browser 模式：调 BrowserTransport.cancel_backtest
4. HTTP 模式失败时不 fallback（cancel 是浏览器独占 + HTTP 直接返 err，参考 BROWSER_ONLY_OPERATIONS 模式）

按 JQCLI 现有原则：
- 新方法默认纯 HTTP，HTTP 失败直接报错
- 浏览器独占操作在 BROWSER_ONLY_OPERATIONS 注册
- cancel_backtest 应在 BROWSER_ONLY_OPERATIONS（HTTP 没有取消端点）
"""
import sys
import os
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.client import JQClient
from api.result import ApiResult
from api.transport.dispatcher import TransportDispatcher


def make_fake_client():
    """构造注入 mock 的 JQClient，捕获 dispatch 的 op/http_fn/browser_fn。"""
    captured: dict = {"op": None, "http_fn": None, "browser_fn": None}
    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._http_transport = MagicMock()
    client._browser_transport = MagicMock()
    client._ensure_http_client = lambda: ApiResult.ok(None)
    client._ensure_browser = lambda: ApiResult.ok(None)

    def fake_dispatch(op, http_fn, browser_fn):
        captured["op"] = op
        captured["http_fn"] = http_fn
        captured["browser_fn"] = browser_fn
        # 不真的调，只存 callable 让测试手动调
        return ApiResult.ok("dispatched (not really called)")

    client._dispatch = fake_dispatch
    return client, captured


def test_cancel_backtest_dispatches_to_both_transports():
    """cancel_backtest 应同时定义 http_func 和 browser_func（dispatcher 需要）。"""
    client, captured = make_fake_client()
    expected_http = ApiResult.err("HTTP 模式暂不支持取消回测，请使用 --browser 模式",
                                  operation="cancel_backtest")
    expected_browser = ApiResult.ok({"status": "已取消"}, backtest_id="bt_123", status="已取消")
    client._http_transport.cancel_backtest = MagicMock(return_value=expected_http)
    client._browser_transport.cancel_backtest = MagicMock(return_value=expected_browser)

    from api.decorators import dispatch_op

    @dispatch_op("cancel_backtest")
    def cancel_backtest(self, transport, /, backtest_id: str) -> ApiResult:
        return transport.cancel_backtest(backtest_id)

    cancel_backtest(client, backtest_id="bt_123")

    # 验证 dispatch_op 用了正确的 op name
    assert captured["op"] == "cancel_backtest"

    # 验证 http_func 调了 _http_transport.cancel_backtest
    http_result = captured["http_fn"]()
    client._http_transport.cancel_backtest.assert_called_once_with("bt_123")
    assert http_result is expected_http

    # 验证 browser_func 调了 _browser_transport.cancel_backtest
    browser_result = captured["browser_fn"]()
    client._browser_transport.cancel_backtest.assert_called_once_with("bt_123")
    assert browser_result is expected_browser

    print("[OK] cancel_backtest 调度 http + browser 两路都通")


def test_cancel_backtest_removed_from_browser_only_operations():
    """cancel_backtest 已从 BROWSER_ONLY_OPERATIONS 移除（HTTP 版也支持取消，2026-07-06 trace 后实施）。

    hybrid 模式：HTTP 优先走，HTTP 失败才可能考虑 fallback（但 cancel_backtest 不在 FALLBACK_WHITELIST），
    实际上 HTTP 失败直接返回错误，不 fallback 到浏览器。
    """
    assert "cancel_backtest" not in TransportDispatcher.BROWSER_ONLY_OPERATIONS, (
        "cancel_backtest 已在 HTTP 版实现，不应留在 BROWSER_ONLY_OPERATIONS"
    )
    print("[OK] cancel_backtest 不在 BROWSER_ONLY_OPERATIONS（HTTP 模式也支持）")


def test_cancel_backtest_hybrid_uses_http():
    """hybrid 模式 + cancel_backtest 不在 FALLBACK_WHITELIST：HTTP 失败不 fallback。"""
    captured: dict = {"http_called": False, "browser_called": False}

    def fake_http():
        captured["http_called"] = True
        return ApiResult.err("HTTP 失败")

    def fake_browser():
        captured["browser_called"] = True
        return ApiResult.ok({"status": "已取消"})

    d = TransportDispatcher(http_transport=MagicMock(), browser_transport=MagicMock(), mode="hybrid")
    result = d.dispatch("cancel_backtest", fake_http, fake_browser)

    # cancel_backtest 不在 FALLBACK_WHITELIST：HTTP 失败直接返，不调 browser
    assert captured["http_called"] is True, "应调 http_func"
    assert captured["browser_called"] is False, "HTTP 失败不 fallback 到 browser_func（不在 FALLBACK_WHITELIST）"
    assert not result.success
    print("[OK] hybrid 模式 cancel_backtest HTTP 失败不 fallback")


if __name__ == "__main__":
    test_cancel_backtest_dispatches_to_both_transports()
    test_cancel_backtest_removed_from_browser_only_operations()
    test_cancel_backtest_hybrid_uses_http()
    print("\nAll tests passed.")
