"""验证 TransportDispatcher 的 fallback 决策逻辑。

重点：
1. HTTP 失败时打印具体原因（不再只说"HTTP 失败"）
2. is_user_error=True 时跳过 fallback
3. FALLBACK_WHITELIST 内的操作在 non-user-error 失败时仍 fallback
4. 不在白名单的失败直接返回，不 fallback
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.transport.dispatcher import TransportDispatcher
from api.result import ApiResult


class FakeLog:
    """收集日志调用，便于断言"""

    def __init__(self):
        self.messages: list[str] = []

    def info(self, msg: str) -> None:
        self.messages.append(msg)


def make_dispatcher(mode: str = "hybrid") -> tuple[TransportDispatcher, FakeLog]:
    log = FakeLog()
    d = TransportDispatcher(http_transport=None, browser_transport=None, mode=mode, log=log)
    return d, log


def test_user_error_skips_fallback_in_hybrid():
    """用户输入错误（如密码错）→ 不 fallback 到浏览器"""
    d, log = make_dispatcher("hybrid")
    browser_called = {"v": False}

    def http_func():
        return ApiResult.err("密码错误", operation="login", is_user_error=True)

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("update_auth", http_func, browser_func)
    assert result.success is False, f"应失败但成功了: {result}"
    assert "密码错误" in (result.error or ""), f"error 应包含密码错误: {result.error}"
    assert browser_called["v"] is False, "用户错误不应 fallback 到浏览器"
    # 日志应包含具体原因
    assert any("密码错误" in m for m in log.messages), f"日志应包含失败原因: {log.messages}"
    assert any("用户输入错误" in m for m in log.messages), f"日志应说明用户错误: {log.messages}"
    print("  ✓ test_user_error_skips_fallback_in_hybrid")


def test_user_error_skips_fallback_in_http_mode():
    """http 模式下用户错误也直接返回（行为不变，只是确认没崩）"""
    d, _ = make_dispatcher("http")

    def http_func():
        return ApiResult.err("密码错误", is_user_error=True)

    def browser_func():
        raise AssertionError("http 模式不应调用 browser_func")

    result = d.dispatch("update_auth", http_func, browser_func)
    assert result.success is False
    assert "密码错误" in (result.error or "")
    print("  ✓ test_user_error_skips_fallback_in_http_mode")


def test_whitelisted_non_user_error_falls_back():
    """白名单内的非用户错误 → fallback 到浏览器"""
    d, log = make_dispatcher("hybrid")
    browser_called = {"v": False}

    def http_func():
        return ApiResult.err("网络超时", operation="login")  # 无 is_user_error

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("update_auth", http_func, browser_func)
    assert result.success is True
    assert browser_called["v"] is True, "白名单内非用户错误应 fallback"
    # 日志应包含具体原因
    assert any("网络超时" in m for m in log.messages), f"日志应包含网络超时: {log.messages}"
    print("  ✓ test_whitelisted_non_user_error_falls_back")


def test_non_whitelisted_failure_no_fallback():
    """非白名单操作失败 → 不 fallback"""
    d, _ = make_dispatcher("hybrid")
    browser_called = {"v": False}

    def http_func():
        return ApiResult.err("服务异常", operation="list_strategies")

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("list_strategies", http_func, browser_func)
    assert result.success is False
    assert browser_called["v"] is False, "非白名单操作不应 fallback"
    print("  ✓ test_non_whitelisted_failure_no_fallback")


def test_browser_only_skips_http(monkeypatch):
    """浏览器独占操作 → 不调 HTTP

    注：run_score_task 已改为 HTTP 优先（2026-11-28 移出 BROWSER_ONLY），
    因此这里用 monkeypatch 临时注入一个浏览器独占操作来守护调度逻辑本身。
    """
    from api.transport.dispatcher import TransportDispatcher

    monkeypatch.setattr(
        TransportDispatcher, "BROWSER_ONLY_OPERATIONS", {"run_score_task"}
    )
    d, log = make_dispatcher("hybrid")
    http_called = {"v": False}
    browser_called = {"v": False}

    def http_func():
        http_called["v"] = True
        return ApiResult.err("HTTP 不支持")

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("run_score_task", http_func, browser_func)
    assert result.success is True
    assert http_called["v"] is False
    assert browser_called["v"] is True
    print("  ✓ test_browser_only_skips_http")


def test_http_success_returns_directly():
    """HTTP 成功 → 直接返回，不走 browser"""
    d, _ = make_dispatcher("hybrid")
    browser_called = {"v": False}

    def http_func():
        return ApiResult.ok({"data": "from_http"})

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("update_auth", http_func, browser_func)
    assert result.success is True
    assert result.data == {"data": "from_http"}
    assert browser_called["v"] is False
    print("  ✓ test_http_success_returns_directly")


def test_http_unavailable_user_error_short_circuits():
    """http_func 抛 AttributeError（HTTP 不存在）→ 不走 user_error 路径，走 fallback 白名单"""
    d, log = make_dispatcher("hybrid")
    browser_called = {"v": False}

    def http_func():
        raise AttributeError("no such method")

    def browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    result = d.dispatch("update_auth", http_func, browser_func)
    assert result.success is True
    assert browser_called["v"] is True, "白名单内 http_unavailable 应 fallback"
    assert any("HTTP 没有该功能" in m for m in log.messages)
    print("  ✓ test_http_unavailable_user_error_short_circuits")


def test_do_http_login_metadata_propagation():
    """回归测试：_do_http_login 透传 metadata 时必须排除 operation 字段

    复现 commit 22acaf2 引入的 bug：login_with_password 返回 err 时
    metadata 含 operation="login"，_do_http_login 又显式传 operation="login"，
    触发 TypeError: got multiple values for keyword argument 'operation'
    """
    from unittest.mock import patch
    from api.client import JQClient

    fake_err = ApiResult.err(
        "用户不存在或密码错误",
        operation="login",           # ← 这里有 operation
        details={"code": 10000},
        is_user_error=True,
    )

    # 用临时 JQClient 实例 + mock login_with_password
    client = JQClient.__new__(JQClient)
    client._username = "13900000000"
    client._password = "wrong"
    client.cookies_file = "/tmp/__test_cookie_does_not_exist__.json"
    client._log = type("L", (), {"warning": lambda self, m: None, "info": lambda self, m: None})()

    with patch("api.transport.http_transport.HttpTransport") as MockTransport:
        MockTransport.return_value.login_with_password.return_value = fake_err
        result = client._do_http_login()

    # 不能抛 TypeError
    assert result.success is False, f"应失败但成功了: {result}"
    assert "用户不存在或密码错误" in (result.error or "")
    assert result.metadata.get("is_user_error") is True, "is_user_error 应被透传"
    assert result.metadata.get("operation") == "login", "operation 应为 login"
    assert result.metadata.get("details") == {"code": 10000}, "details 应被透传"
    print("  ✓ test_do_http_login_metadata_propagation")


def test_update_auth_wrong_password_no_fallback():
    """回归测试：update_auth 的 http_func 在密码错误时不走 fallback 路径

    直接模拟 update_auth 的 http_func 调用链，验证：
    1. _do_http_login 返回的 err 能正常透传（修复 TypeError bug）
    2. dispatcher.dispatch 看到 is_user_error=True 时直接返回，不调 browser_func
    """
    from api.transport.dispatcher import TransportDispatcher

    # 模拟 login_with_password 的返回（密码错）
    login_err = ApiResult.err(
        "用户不存在或密码错误",
        operation="login",
        details={"code": 10000},
        is_user_error=True,
    )

    # 模拟 _do_http_login（已经修复了 metadata 透传 bug）
    def mock_do_http_login():
        extra_meta = {k: v for k, v in (login_err.metadata or {}).items() if k != "operation"}
        return ApiResult.err(login_err.error, operation="login", **extra_meta)

    # 模拟 update_auth.http_func 的核心逻辑（提取出来测）
    def fake_update_auth_http_func():
        # 模拟 _ensure_http_client 失败（cookie 文件不存在）
        # 然后调用 _do_http_login
        login_result = mock_do_http_login()
        if login_result.success:
            return ApiResult.ok({"authenticated": True})
        extra_meta = {k: v for k, v in (login_result.metadata or {}).items() if k != "operation"}
        return ApiResult.err(
            login_result.error,
            operation="update_auth",
            **extra_meta,
        )

    browser_called = {"v": False}
    def fake_browser_func():
        browser_called["v"] = True
        return ApiResult.ok({"via": "browser"})

    log = FakeLog()
    disp = TransportDispatcher(None, None, "hybrid", log=log)
    result = disp.dispatch("update_auth", fake_update_auth_http_func, fake_browser_func)

    assert result.success is False, f"应失败: {result}"
    assert browser_called["v"] is False, "密码错时绝不能调用 browser_func"
    assert "用户不存在或密码错误" in (result.error or "")
    assert result.metadata.get("is_user_error") is True
    assert result.metadata.get("operation") == "update_auth"
    assert result.metadata.get("details") == {"code": 10000}
    print("  ✓ test_update_auth_wrong_password_no_fallback")


if __name__ == "__main__":
    print("=== Dispatcher Fallback 决策测试 ===")
    test_user_error_skips_fallback_in_hybrid()
    test_user_error_skips_fallback_in_http_mode()
    test_whitelisted_non_user_error_falls_back()
    test_non_whitelisted_failure_no_fallback()
    test_browser_only_skips_http()
    test_http_success_returns_directly()
    test_http_unavailable_user_error_short_circuits()
    test_do_http_login_metadata_propagation()
    test_update_auth_wrong_password_no_fallback()
    print("\n全部通过 ✓")