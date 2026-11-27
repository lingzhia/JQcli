"""
api.decorators - JQClient 装饰器

dispatch_op: 把"构造 http_func/browser_func + ensure transport + dispatch"逻辑抽出，
方法体只剩"调 transport 方法"。AttributeError 透传给上层 dispatcher（与原行为一致）。
"""

import functools

from api.result import ApiResult


def dispatch_op(op_name: str):
    """装饰 JQClient 方法，自动包装 dispatch 模板。

    装饰前：
        def list_strategies(self) -> ApiResult[list[StrategyInfo]]:
            def http_func():
                r = self._ensure_http_client()
                if not r.success:
                    return ApiResult.err(f"HTTP 请求失败: {r.error}", operation="list_strategies")
                return self._http_transport.list_strategies()
            def browser_func():
                r = self._ensure_browser()
                if not r.success:
                    return ApiResult.err(r.error, operation="list_strategies")
                return self._browser_transport.list_strategies()
            return self._dispatch("list_strategies", http_func, browser_func)

    装饰后：
        @dispatch_op("list_strategies")
        def list_strategies(self, transport) -> ApiResult[list[StrategyInfo]]:
            return transport.list_strategies()
    """
    def decorator(method):
        @functools.wraps(method)
        def wrapper(self, *args, **kwargs):
            def http_func():
                r = self._ensure_http_client()
                if not r.success:
                    return ApiResult.err(
                        f"HTTP 请求失败: {r.error}", operation=op_name,
                    )
                return method(self, self._http_transport, *args, **kwargs)

            def browser_func():
                r = self._ensure_browser()
                if not r.success:
                    return ApiResult.err(r.error, operation=op_name)
                return method(self, self._browser_transport, *args, **kwargs)

            return self._dispatch(op_name, http_func, browser_func)

        return wrapper

    return decorator
