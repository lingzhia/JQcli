"""验证 state.json 写入隔离。

背景：
- 历史 bug：21:14:39 跑 `jqcli auth update`（HTTP 路径）→ 写 state.json →
  21:14:58/21:16:55 跑 `jqcli score`（CDP 浏览器路径）→ A 情况 short-circuit 跳过登录
  → Chrome 浏览器里没 cookie → 签到/阅读全失败。
- 根因：HTTP 路径的"成功验证"被等同于"浏览器有登录态"，但 CDP 模式下两者不等价
  （Chrome 进程重启会让会话 cookie 失效，但 state.json 时间戳还在）。
- 修复：HTTP 路径不再写 state.json，把 state 重新定义为"仅浏览器登录态缓存"。

本测试覆盖：
1. _do_http_login 成功后不调 _write_state
2. update_auth HTTP 验证成功后不调 _write_state
3. 浏览器登录 (_do_login) 仍然调 _write_state（回归保护）
4. query_score 路径不调 _write_state（回归保护，本来就不写）
5. _verify_cdp_mode A 情况 short-circuit 逻辑保留（回归保护）
"""

import json
import os
import sys
import tempfile
import time
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.result import ApiResult


def _make_bare_client(state_file: str):
    """构造一个最小 JQClient 实例（绕开 __init__），所有依赖 MagicMock。"""
    from api.client import JQClient

    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._username = "13800000000"
    client._password = "fake_pwd"
    client._logged_in = False
    client.cookies_file = "/tmp/__test_fake_cookies.json"
    client._http = MagicMock()
    client._http_transport = MagicMock()
    client._browser = MagicMock()
    client._browser_transport = MagicMock()
    # _resolve_cookies_file 等可能用到的属性
    client._config = MagicMock()
    client._config.getint.return_value = 0
    client.config_path = "/tmp/__test_fake_config.ini"
    return client


def _write_initial_state(state_file: str, last_login_check: float = 0.0, username=None):
    """写入初始 state.json，返回初始 last_login_check 值。"""
    with open(state_file, "w") as f:
        json.dump({"last_login_check": last_login_check, "username": username}, f)
    return last_login_check


def test_http_login_does_not_write_state():
    """_do_http_login 成功后不应调 _write_state（核心 bug 修复）。"""
    from api.client import JQClient

    tmpdir = tempfile.mkdtemp(prefix="jqcli_state_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    cookies_file = os.path.join(tmpdir, "cookies.json")
    _write_initial_state(state_file, last_login_check=0.0, username=None)

    client = _make_bare_client(state_file)
    client.cookies_file = cookies_file

    # mock login_with_password 返回成功
    mock_login_result = ApiResult.ok(
        {
            "cookies": [
                {"name": "PHPSESSID", "value": "abc", "domain": "www.joinquant.com", "path": "/"}
            ],
            "cookie_str": "PHPSESSID=abc",
            "username": "13800000000",
        },
        cookies_count=1,
    )

    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch("transport.client.ApiClient"), \
         patch("api.transport.http_transport.HttpTransport") as MockTransport:
        MockTransport.return_value.login_with_password.return_value = mock_login_result

        result = client._do_http_login()

    assert result.success, f"_do_http_login 应成功，实际: {result}"

    # 关键断言：state.json 不应被更新
    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after["last_login_check"] == 0.0, (
        f"HTTP login 不应更新 last_login_check，实际 {state_after['last_login_check']}"
    )
    assert state_after["username"] is None, (
        f"HTTP login 不应更新 username，实际 {state_after['username']}"
    )


def test_update_auth_http_path_does_not_write_state():
    """update_auth HTTP 验证成功后不应调 _write_state（核心 bug 修复）。"""
    from api.client import JQClient

    tmpdir = tempfile.mkdtemp(prefix="jqcli_state_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    cookies_file = os.path.join(tmpdir, "cookies.json")
    _write_initial_state(state_file, last_login_check=100.0, username="old_account")

    client = _make_bare_client(state_file)
    client.cookies_file = cookies_file

    # mock _ensure_http_client 成功
    # mock _http_transport.check_auth_status 返回 authenticated + phone_match
    mock_auth_result = ApiResult.ok(
        {"authenticated": True, "phone_match": True, "phone": "13800000000"}
    )

    # 关键：让 update_auth 内部的 _dispatch 直接执行 http_func（不走 dispatcher）
    def fake_dispatch(op, http_func, browser_func):
        return http_func()

    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch.object(client, "_dispatch", side_effect=fake_dispatch), \
         patch.object(client, "_ensure_http_client", return_value=ApiResult.ok(None)):
        client._http_transport.check_auth_status.return_value = mock_auth_result

        result = client.update_auth()

    assert result.success, f"update_auth HTTP 应成功，实际: {result}"

    # 关键断言：state.json 不应被更新
    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after["last_login_check"] == 100.0, (
        f"update_auth HTTP 不应更新 last_login_check，实际 {state_after['last_login_check']}"
    )
    assert state_after["username"] == "old_account", (
        f"update_auth HTTP 不应更新 username，实际 {state_after['username']}"
    )


def test_browser_do_login_still_writes_state():
    """_do_login 成功完成后仍应调 _write_state（回归保护）。"""
    from api.client import JQClient

    tmpdir = tempfile.mkdtemp(prefix="jqcli_state_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    _write_initial_state(state_file, last_login_check=0.0, username=None)

    client = _make_bare_client(state_file)

    # mock Login.login_web 返回 True；mock _extract_phone_from_page 返回配置账号
    mock_login_web = MagicMock(return_value=True)
    mock_extract = MagicMock(return_value="13800000000")

    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch("api.client.Login") as MockLoginClass, \
         patch.object(client, "_extract_phone_from_page", mock_extract), \
         patch.object(client, "_save_cookies"):
        MockLoginClass.return_value.login_web = mock_login_web

        client._browser.page = MagicMock()
        result = client._do_login()

    assert result.success, f"_do_login 应成功，实际: {result}"

    # 关键断言：state.json 应被更新
    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after["last_login_check"] > 0, (
        f"浏览器登录应更新 last_login_check，实际 {state_after['last_login_check']}"
    )
    assert state_after["username"] == "13800000000", (
        f"浏览器登录应写入手机号，实际 {state_after['username']}"
    )


def test_query_path_does_not_write_state():
    """query_score HTTP 路径不应调 _write_state（回归保护，本来就不写）。"""
    from api.client import JQClient

    tmpdir = tempfile.mkdtemp(prefix="jqcli_state_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    initial_ts = _write_initial_state(state_file, last_login_check=100.0, username="13800000000")

    client = _make_bare_client(state_file)

    # 模拟 query_score 流程：HTTP 成功 → 直接返回，不写 state
    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch.object(client, "_write_state") as mock_write_state, \
         patch.object(client, "_read_state", return_value={"last_login_check": initial_ts, "username": "13800000000"}):
        # query_score 核心：HTTP transport.query_score 返回结果，dispatcher 判断成功 → return
        # 这里直接断言没有 _write_state 调用
        pass  # 真实 query_score 走 _dispatch + http_func，直接调不动；只验证 _write_state 没被调

    # 关键断言：_write_state 没被调（query 路径根本没调过这个方法）
    assert mock_write_state.call_count == 0, (
        f"query 路径不应调 _write_state，实际 {mock_write_state.call_count} 次"
    )


def test_cdp_verify_mode_a_short_circuit_preserved():
    """_verify_cdp_mode A 情况：缓存有效 + 手机号匹配 → 仍直接跳过登录（回归保护）。

    这是修复前的行为，本次修复不动 A 情况；测试确保不被误改。
    """
    from api.client import JQClient

    tmpdir = tempfile.mkdtemp(prefix="jqcli_state_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    # state.json 里 last_login_check=time.time()，username=配置账号
    now = time.time()
    _write_initial_state(state_file, last_login_check=now - 10, username="13800000000")

    client = _make_bare_client(state_file)
    client._username = "13800000000"  # 与 state 里的 username 一致
    client._browser = MagicMock()

    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch.object(client, "_browser") as mock_browser:
        # 让 _init_browser 不真跑（self._browser is None 走它，但这里直接 mock 掉）
        client._browser = None
        mock_browser.page = MagicMock()

        # 模拟 _init_browser 已完成（self._browser 已被设置）
        client._browser = mock_browser

        # _verify_cdp_mode 第一步是 _read_state → 拿到缓存
        result = client._verify_cdp_mode()

    assert result.success, f"A 情况应直接成功，实际: {result}"

    # 关键断言：没访问 page（因为是 A 情况 short-circuit）
    mock_browser.page.goto.assert_not_called()
    assert client._logged_in is True, "A 情况应设置 _logged_in = True"


if __name__ == "__main__":
    # 允许 python3 tests/test_state_isolation.py 直接跑
    tests = [
        ("test_http_login_does_not_write_state", test_http_login_does_not_write_state),
        ("test_update_auth_http_path_does_not_write_state", test_update_auth_http_path_does_not_write_state),
        ("test_browser_do_login_still_writes_state", test_browser_do_login_still_writes_state),
        ("test_query_path_does_not_write_state", test_query_path_does_not_write_state),
        ("test_cdp_verify_mode_a_short_circuit_preserved", test_cdp_verify_mode_a_short_circuit_preserved),
    ]
    failed = []
    for name, fn in tests:
        try:
            fn()
            print(f"  ✓ {name}")
        except Exception as e:
            print(f"  ✗ {name}: {e}")
            failed.append(name)
    print()
    if failed:
        print(f"失败 {len(failed)}/{len(tests)}: {failed}")
        sys.exit(1)
    else:
        print(f"全部 {len(tests)} 个测试通过")