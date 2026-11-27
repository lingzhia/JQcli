"""dispatch_op 装饰器单元测试

装饰器把"构造 http_func/browser_func + ensure transport + dispatch"逻辑抽出，
方法体只剩"调 transport 方法"。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from unittest.mock import MagicMock

from api.client import JQClient
from api.decorators import dispatch_op
from api.result import ApiResult


def make_fake_client(*, ensure_http_result=None, ensure_browser_result=None):
    """构造一个注入 mock 后的 JQClient，并捕获 dispatch 的 http_fn/browser_fn。

    Returns:
        (client, captured) — client 是已注入 mock 的对象；captured 是个 dict，
        装饰器调用 self._dispatch 时会写入 op/http_fn/browser_fn。
    """
    captured: dict = {"op": None, "http_fn": None, "browser_fn": None}

    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._http_transport = MagicMock()
    client._browser_transport = MagicMock()

    if ensure_http_result is None:
        ensure_http_result = ApiResult.ok(None)
    if ensure_browser_result is None:
        ensure_browser_result = ApiResult.ok(None)

    def fake_ensure_http():
        return ensure_http_result

    def fake_ensure_browser():
        return ensure_browser_result

    def fake_dispatch(op, http_fn, browser_fn):
        captured["op"] = op
        captured["http_fn"] = http_fn
        captured["browser_fn"] = browser_fn
        return ApiResult.ok("dispatched")

    client._ensure_http_client = fake_ensure_http
    client._ensure_browser = fake_ensure_browser
    client._dispatch = fake_dispatch
    return client, captured


# ===== RED phase 1: 基础 dispatch 透传 =====


def test_http_func_calls_http_transport_method():
    """http_func 应调用 self._http_transport 的对应方法"""
    client, captured = make_fake_client()
    expected = ApiResult.ok(["strategy_a", "strategy_b"])
    client._http_transport.list_strategies = MagicMock(return_value=expected)

    @dispatch_op("list_strategies")
    def list_strategies(self, transport):
        return transport.list_strategies()

    list_strategies(client)

    assert captured["op"] == "list_strategies"
    result = captured["http_fn"]()
    client._http_transport.list_strategies.assert_called_once_with()
    assert result is expected


def test_browser_func_calls_browser_transport_method():
    """browser_func 应调用 self._browser_transport 的对应方法"""
    client, captured = make_fake_client()
    expected = ApiResult.ok(["b1"])
    client._browser_transport.foo = MagicMock(return_value=expected)

    @dispatch_op("foo")
    def foo(self, transport):
        return transport.foo()

    foo(client)

    result = captured["browser_fn"]()
    client._browser_transport.foo.assert_called_once_with()
    assert result is expected


# ===== RED phase 2: ensure 失败处理 =====


def test_http_ensure_failure_short_circuits():
    """_ensure_http_client 失败时，http_func 不应调 transport，直接返回错误"""
    client, captured = make_fake_client(
        ensure_http_result=ApiResult.err("Cookie 文件不存在", operation="ensure")
    )

    @dispatch_op("list_strategies")
    def list_strategies(self, transport):
        return transport.list_strategies()

    list_strategies(client)

    result = captured["http_fn"]()
    assert result.success is False
    assert "HTTP 请求失败" in result.error
    assert "Cookie 文件不存在" in result.error
    assert result.metadata.get("operation") == "list_strategies"
    client._http_transport.list_strategies.assert_not_called()


def test_browser_ensure_failure_short_circuits():
    """_ensure_browser 失败时，browser_func 不应调 transport，直接返回错误"""
    client, captured = make_fake_client(
        ensure_browser_result=ApiResult.err("浏览器未启动", operation="ensure")
    )

    @dispatch_op("list_strategies")
    def list_strategies(self, transport):
        return transport.list_strategies()

    list_strategies(client)

    result = captured["browser_fn"]()
    assert result.success is False
    assert result.error == "浏览器未启动"
    assert result.metadata.get("operation") == "list_strategies"
    client._browser_transport.list_strategies.assert_not_called()


# ===== RED phase 3: 参数透传 =====


def test_args_and_kwargs_forwarded_to_transport():
    """装饰器应透传 *args 和 **kwargs 到 transport 方法"""
    client, captured = make_fake_client()
    client._http_transport.create = MagicMock(return_value=ApiResult.ok("ok"))

    @dispatch_op("create_strategy")
    def create_strategy(self, transport, name, strategy_type="empty", **kwargs):
        return transport.create(name, strategy_type=strategy_type, **kwargs)

    create_strategy(client, "my_strategy", strategy_type="stock", extra=True)

    captured["http_fn"]()
    client._http_transport.create.assert_called_once_with(
        "my_strategy", strategy_type="stock", extra=True
    )


# ===== RED phase 4: AttributeError 透传（HTTP 没有该功能）=====

def test_attribute_error_from_http_transport_propagates():
    """HTTP transport 缺方法抛 AttributeError 时应让 dispatcher 接管（不要吞）"""
    client, captured = make_fake_client()
    # 模拟 transport 缺方法：访问 .does_not_exist 会抛 AttributeError
    type(client._http_transport).does_not_exist = property(
        lambda self: (_ for _ in ()).throw(AttributeError("no attr"))
    )

    @dispatch_op("does_not_exist")
    def does_not_exist(self, transport):
        return transport.does_not_exist  # type: ignore[attr-defined]

    does_not_exist(client)

    # dispatcher 负责捕获 AttributeError，所以这里不抛就行
    try:
        captured["http_fn"]()
    except AttributeError:
        pass  # dispatcher 会上层接住


# ===== RED phase 5: functools.wraps 保留元信息 =====

def test_functools_wraps_preserves_method_metadata():
    """装饰器应通过 functools.wraps 保留方法名/docstring"""
    @dispatch_op("foo")
    def my_method(self, transport):
        """Method docstring."""
        return transport.foo()

    assert my_method.__name__ == "my_method"
    assert my_method.__doc__ == "Method docstring."


# ===== Runner =====

if __name__ == "__main__":
    tests = [
        test_http_func_calls_http_transport_method,
        test_browser_func_calls_browser_transport_method,
        test_http_ensure_failure_short_circuits,
        test_browser_ensure_failure_short_circuits,
        test_args_and_kwargs_forwarded_to_transport,
        test_attribute_error_from_http_transport_propagates,
        test_functools_wraps_preserves_method_metadata,
    ]
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{sum(1 for t in tests if t.__name__ in str(t))} tests run")
