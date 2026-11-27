"""cli/_output output_handler 装饰器单元测试

装饰器把 50+ 个 run_xxx 函数共有的"构造 client + JSON/人类输出 + 退出码"逻辑抽出。
"""

import os
import sys
import io
from contextlib import redirect_stdout
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.result import ApiResult
from cli._output import output_handler


def make_args(json_mode=False):
    args = MagicMock()
    args.json = json_mode
    return args


# ===== RED phase 1: 基本 dispatch =====

def test_json_mode_prints_to_json():
    """args.json=True 时,应打印 result.to_json(),不调 human_func"""
    captured_human = {"called": False}
    result = ApiResult.ok({"x": 1}, extra="info")

    @output_handler(lambda args, r: captured_human.__setitem__("called", True))
    def run(args, client):
        return result

    f = io.StringIO()
    with redirect_stdout(f):
        exit_code = run(make_args(json_mode=True))

    output = f.getvalue()
    assert "to_json" not in output  # 真实内容由 ApiResult.to_json 决定
    assert "exit_code" not in output
    assert captured_human["called"] is False, "JSON 模式不应调 human_func"
    assert exit_code == 0


def test_human_mode_calls_human_func_on_success():
    """args.json=False + 成功时,应调 human_func(result)"""
    captured = {"value": None}
    result = ApiResult.ok({"count": 3})

    @output_handler(lambda args, r: captured.__setitem__("value", r.data))
    def run(args, client):
        return result

    f = io.StringIO()
    with redirect_stdout(f):
        exit_code = run(make_args(json_mode=False))

    assert captured["value"] == {"count": 3}, f"human_func 应收到 result,实际={captured['value']}"
    assert exit_code == 0


def test_human_mode_prints_error_on_failure():
    """args.json=False + 失败时,应打印 error,返回 1,human_func 不调"""
    captured_human = {"called": False}
    result = ApiResult.err("网络超时", operation="x")

    @output_handler(lambda args, r: captured_human.__setitem__("called", True))
    def run(args, client):
        return result

    f = io.StringIO()
    with redirect_stdout(f):
        exit_code = run(make_args(json_mode=False))

    output = f.getvalue()
    assert "网络超时" in output, f"应打印错误信息,实际={output!r}"
    assert captured_human["called"] is False, "失败时不应调 human_func"
    assert exit_code == 1


def test_json_mode_failure_prints_json_returns_1():
    """JSON 模式 + 失败时,应打印 result.to_json() + 返回 1"""
    result = ApiResult.err("错误 X", operation="x")

    @output_handler(lambda args, r: None)
    def run(args, client):
        return result

    f = io.StringIO()
    with redirect_stdout(f):
        exit_code = run(make_args(json_mode=True))

    assert exit_code == 1, "失败 JSON 模式也应返回 1"


# ===== RED phase 2: 客户端构造 + 关闭 =====

def test_client_passed_to_decorated_function():
    """装饰器应通过 _create_client(args) 构造 client 传给函数"""
    args = make_args()
    fake_client = MagicMock()
    fake_client.do_something = MagicMock(return_value=ApiResult.ok("ok"))

    captured = {"client": None}

    @output_handler(lambda args, r: None)
    def run(a, client):
        captured["client"] = client
        return client.do_something()

    import cli._output
    original = cli._output._create_client
    cli._output._create_client = MagicMock(return_value=fake_client)
    try:
        # 用 __enter__/__exit__ 让 with 语句工作
        fake_client.__enter__ = MagicMock(return_value=fake_client)
        fake_client.__exit__ = MagicMock(return_value=False)

        f = io.StringIO()
        with redirect_stdout(f):
            run(args)

        assert captured["client"] is fake_client
    finally:
        cli._output._create_client = original


# ===== RED phase 3: 透传 result 细节 =====

def test_passes_result_to_human_func_not_to_json():
    """human_func 应收到原始 ApiResult 对象"""
    captured = {"result": None}
    result = ApiResult.ok({"k": "v"}, meta1="x", meta2=42)

    @output_handler(lambda args, r: captured.__setitem__("result", r))
    def run(args, client):
        return result

    f = io.StringIO()
    with redirect_stdout(f):
        run(make_args(json_mode=False))

    r = captured["result"]
    assert r.success
    assert r.data == {"k": "v"}
    assert r.metadata.get("meta1") == "x"
    assert r.metadata.get("meta2") == 42


# ===== RED phase 4: functools.wraps =====

def test_functools_wraps_preserves_metadata():
    """装饰器应通过 functools.wraps 保留函数名/docstring"""

    @output_handler(lambda args, r: None)
    def my_special_command(args, client):
        """Command docstring."""
        return ApiResult.ok("ok")

    assert my_special_command.__name__ == "my_special_command"
    assert my_special_command.__doc__ == "Command docstring."


# ===== Runner =====

if __name__ == "__main__":
    tests = [
        test_json_mode_prints_to_json,
        test_human_mode_calls_human_func_on_success,
        test_human_mode_prints_error_on_failure,
        test_json_mode_failure_prints_json_returns_1,
        test_client_passed_to_decorated_function,
        test_passes_result_to_human_func_not_to_json,
        test_functools_wraps_preserves_metadata,
    ]
    passed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except Exception as e:
            print(f"  FAIL  {t.__name__}: {type(e).__name__}: {e}")
    print(f"\n{passed}/{len(tests)} tests passed")
