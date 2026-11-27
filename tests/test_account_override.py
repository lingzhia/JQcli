"""验证 --account 临时账号切换。

需求：--account N 临时切到指定账号执行本次命令，不污染默认账号缓存
      （不改 active_index、不改 .jqcli_state.json.username）。
账号信息仍从 config.ini 的 [account_N] 节读取。

覆盖：
1. _resolve_cookies_file 在 self.account 指定时返回对应账号的 cookies 文件
   - 索引（"1"）
   - 名称（"account2"）
   - 手机号（"15500000000"）
2. 显式 cookies_file 优先于 self.account
3. self.account=None 时走 active_index（回归保护）
4. _write_state 在 self.account 非空时跳过写入（避免污染默认账号缓存）
5. _write_state 在 self.account=None 时正常写入（回归保护）
6. _do_login 在 self.account 非空时不写 state（与正常账号对照）
"""

import json
import os
import sys
import tempfile
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from api.result import ApiResult


def _write_temp_config(accounts: dict[int, dict], tmpdir: str) -> str:
    """写临时 config.ini（active_index=0），返回 config_path。"""
    config_path = os.path.join(tmpdir, "config.ini")
    with open(config_path, "w") as f:
        f.write("[settings]\nactive_index = 0\n\n")
        for idx, info in accounts.items():
            f.write(f"[account_{idx}]\n")
            f.write(f"name = {info['name']}\n")
            f.write(f"username = {info['username']}\n")
            f.write(f"password = {info['password']}\n\n")
    return config_path


def _make_bare_client(config_path: str, state_file: str):
    """构造最小 JQClient 实例（绕开 __init__），所有依赖 MagicMock。"""
    from api.client import JQClient

    client = JQClient.__new__(JQClient)
    client._log = MagicMock()
    client._username = ""
    client._password = ""
    client._logged_in = False
    client.cookies_file = None
    client._http = MagicMock()
    client._http_transport = MagicMock()
    client._browser = MagicMock()
    client._browser_transport = MagicMock()
    client.config_path = config_path
    client.account = None
    return client


def _init_accounts(client):
    """手动加载 config + 账号（绕开 __init__ 里的 _load_account_config）。"""
    import configparser
    client._config = configparser.ConfigParser(interpolation=None)
    client._config.read(client.config_path, encoding="utf-8")
    client._load_account_config()


@pytest.fixture
def two_account_setup():
    """两账号测试装置：tmpdir + config + state 文件路径。"""
    tmpdir = tempfile.mkdtemp(prefix="jqcli_acct_test_")
    state_file = os.path.join(tmpdir, ".jqcli_state.json")
    config_path = _write_temp_config(
        {
            0: {"name": "account1", "username": "13800000000", "password": "p1"},
            1: {"name": "account2", "username": "15500000000", "password": "p2"},
        },
        tmpdir,
    )
    return config_path, state_file


# ===== 1. _resolve_cookies_file 三种入参格式 =====

def test_resolve_cookies_file_by_index(two_account_setup):
    """self.account='1'（索引）→ 返回 account_1 cookies, _username=15500000000"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = "1"
    _init_accounts(client)

    resolved = client._resolve_cookies_file()
    expected = os.path.join(
        os.path.expanduser("~/.jqcli"), "joinquant_cookies_account_1.json"
    )
    assert resolved == expected, f"应解析为 account_1 cookies，实际 {resolved}"
    assert client._username == "15500000000", (
        f"_username 应切到 account2(15500000000)，实际 {client._username}"
    )


def test_resolve_cookies_file_by_name(two_account_setup):
    """self.account='account2'（名称）→ 返回 account_1 cookies（按 section index 算桶名）"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = "account2"
    _init_accounts(client)

    resolved = client._resolve_cookies_file()
    expected = os.path.join(
        os.path.expanduser("~/.jqcli"), "joinquant_cookies_account_1.json"
    )
    assert resolved == expected, (
        f"应解析为 account_1 cookies，实际 {resolved}"
    )
    assert client._username == "15500000000"


def test_resolve_cookies_file_by_username(two_account_setup):
    """self.account='15500000000'（手机号）→ 返回 account_1 cookies"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = "15500000000"
    _init_accounts(client)

    resolved = client._resolve_cookies_file()
    expected = os.path.join(
        os.path.expanduser("~/.jqcli"), "joinquant_cookies_account_1.json"
    )
    assert resolved == expected, f"应解析为 account_1 cookies，实际 {resolved}"
    assert client._username == "15500000000"


def test_resolve_cookies_file_invalid_account_falls_back(two_account_setup):
    """self.account='unknown' → 找不到，回退到 active_index=0 的账号"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = "unknown"
    _init_accounts(client)

    resolved = client._resolve_cookies_file()
    expected = os.path.join(
        os.path.expanduser("~/.jqcli"), "joinquant_cookies_account_0.json"
    )
    assert resolved == expected, (
        f"应回退到 account_0 cookies，实际 {resolved}"
    )
    assert client._username == "13800000000"


# ===== 2. 显式 cookies_file 优先 =====

def test_explicit_cookies_file_overrides_account(two_account_setup):
    """显式传 cookies_file 时优先于 self.account"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = "1"
    _init_accounts(client)

    explicit = "/tmp/my_custom_cookies.json"
    resolved = client._resolve_cookies_file(cookies_file=explicit)
    assert resolved == os.path.abspath(explicit), (
        f"显式 cookies_file 应优先，实际 {resolved}"
    )


# ===== 3. self.account=None 走 active_index（回归保护）=====

def test_account_none_uses_active_index(two_account_setup):
    """self.account=None 时按 active_index=0 解析"""
    config_path, state_file = two_account_setup
    client = _make_bare_client(config_path, state_file)
    client.account = None
    _init_accounts(client)

    resolved = client._resolve_cookies_file()
    expected = os.path.join(
        os.path.expanduser("~/.jqcli"), "joinquant_cookies_account_0.json"
    )
    assert resolved == expected
    assert client._username == "13800000000"


# ===== 4. _write_state 临时账号跳过 =====

def test_write_state_skipped_for_temp_account(two_account_setup):
    """self.account 非空时 _write_state 不写文件"""
    from api.client import JQClient

    config_path, state_file = two_account_setup
    initial = {"last_login_check": 100.0, "username": "default_user"}
    with open(state_file, "w") as f:
        json.dump(initial, f)

    client = _make_bare_client(config_path, state_file)
    client.account = "1"  # 临时账号模式

    with patch.object(JQClient, "STATE_FILE", state_file):
        client._write_state({"last_login_check": 999.0, "username": "temp_account"})

    # state.json 不应被改写
    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after == initial, (
        f"临时账号模式不应写 state.json，实际 {state_after}"
    )


# ===== 5. _write_state 默认账号正常写入（回归保护）=====

def test_write_state_normal_for_default_account(two_account_setup):
    """self.account=None 时 _write_state 正常写文件"""
    from api.client import JQClient

    config_path, state_file = two_account_setup
    with open(state_file, "w") as f:
        json.dump({"last_login_check": 0.0, "username": None}, f)

    client = _make_bare_client(config_path, state_file)
    client.account = None  # 默认账号

    with patch.object(JQClient, "STATE_FILE", state_file):
        client._write_state({"last_login_check": 200.0, "username": "13800000000"})

    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after["last_login_check"] == 200.0
    assert state_after["username"] == "13800000000"


# ===== 6. _do_login 临时账号不写 state =====

def test_do_login_temp_account_does_not_write_state(two_account_setup):
    """_do_login 在 self.account 非空时不写 state.json（防污染默认账号缓存）"""
    from api.client import JQClient

    config_path, state_file = two_account_setup
    initial = {"last_login_check": 100.0, "username": "13800000000"}
    with open(state_file, "w") as f:
        json.dump(initial, f)

    client = _make_bare_client(config_path, state_file)
    client.account = "1"  # 临时切到 account2
    client._username = "15500000000"
    client._password = "p2"

    mock_login_web = MagicMock(return_value=True)
    mock_extract = MagicMock(return_value="15500000000")

    with patch.object(JQClient, "STATE_FILE", state_file), \
         patch("api.client.Login") as MockLoginClass, \
         patch.object(client, "_extract_phone_from_page", mock_extract), \
         patch.object(client, "_save_cookies"):
        MockLoginClass.return_value.login_web = mock_login_web
        client._browser.page = MagicMock()
        result = client._do_login()

    assert result.success, f"_do_login 应成功，实际: {result}"

    # 关键断言：state.json 不应被改写（仍是默认账号缓存）
    with open(state_file) as f:
        state_after = json.load(f)
    assert state_after == initial, (
        f"临时账号 _do_login 不应写 state.json，实际 {state_after}"
    )