"""
cli._output - CLI 输出装饰器

output_handler: 把"构造 client + JSON/人类输出 + 退出码"逻辑抽出。
方法签名:`def run(args, client) -> ApiResult`,装饰器负责 context manager / 打印 / 退出码。
"""

import functools


def _create_client(args):
    """构造 JQClient。委托给 cli.__main__ 的同名函数（保持向后兼容）。"""
    from cli.__main__ import _create_client as _orig
    return _orig(args)


def output_handler(human_func):
    """装饰 CLI run_xxx 函数,把样板抽出。

    装饰前:
        def run_score(args):
            with _create_client(args) as client:
                result = client.run_score_task()
            if args.json:
                print(result.to_json())
                return 0 if result.success else 1
            if result.success:
                print(f"积分: {result.data.total_score}")
            else:
                print(f"失败: {result.error}")
                return 1
            return 0

    装饰后:
        @output_handler(lambda r: print(f"积分: {r.data.total_score}"))
        def run_score(args, client):
            return client.run_score_task()
    """
    def decorator(method):
        @functools.wraps(method)
        def wrapper(args):
            with _create_client(args) as client:
                result = method(args, client)
            if args.json:
                print(result.to_json())
            elif not result.success:
                print(f"\n{result.error}")
                return 1
            else:
                human_func(args, result)
            return 0 if result.success else 1
        return wrapper
    return decorator
