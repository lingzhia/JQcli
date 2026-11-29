"""cookie 规整与 query 输出。

背景（2026-11-29 真机）：HTTP 侧用 httpx 的 cookie jar 落盘，会话 cookie 的
`expires` 写成 `null`。浏览器模式把它原样喂给 Playwright 的 `add_cookies`，
报 `BrowserContext.add_cookies: cookies[1].expires: expected float, got object`，
**整批 cookie 加载失败**——浏览器模式下等于完全没登录，`query` 返回 0/0。
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.playwright_manager import normalize_cookie_for_playwright  # noqa: E402


def test_session_cookie_expires_none_becomes_minus_one():
    cookie = {"name": "token", "value": "abc", "domain": "www.joinquant.com", "expires": None}
    assert normalize_cookie_for_playwright(cookie)["expires"] == -1


def test_numeric_expires_is_kept():
    cookie = {"name": "acw_tc", "value": "abc", "expires": 1795878213}
    assert normalize_cookie_for_playwright(cookie)["expires"] == 1795878213


def test_bool_expires_is_not_treated_as_timestamp():
    # bool 是 int 的子类，True 会被当成时间戳 1（1970 年，等同已过期）
    cookie = {"name": "x", "value": "y", "expires": True}
    assert normalize_cookie_for_playwright(cookie)["expires"] == -1


def test_string_expires_is_discarded():
    cookie = {"name": "x", "value": "y", "expires": "1795878213"}
    assert normalize_cookie_for_playwright(cookie)["expires"] == -1


def test_missing_expires_becomes_session_cookie():
    assert normalize_cookie_for_playwright({"name": "x", "value": "y"})["expires"] == -1


def test_boolean_flags_are_coerced():
    cookie = {"name": "x", "value": "y", "httpOnly": 1, "secure": 0}
    out = normalize_cookie_for_playwright(cookie)
    assert out["httpOnly"] is True
    assert out["secure"] is False


def test_original_dict_is_not_mutated():
    cookie = {"name": "token", "value": "abc", "expires": None}
    normalize_cookie_for_playwright(cookie)
    assert cookie["expires"] is None


def test_other_fields_pass_through():
    cookie = {
        "name": "token", "value": "abc", "domain": "www.joinquant.com",
        "path": "/", "sameSite": "Lax",
    }
    out = normalize_cookie_for_playwright(cookie)
    assert out["domain"] == "www.joinquant.com"
    assert out["sameSite"] == "Lax"
    assert out["path"] == "/"


def test_query_output_omits_total_when_absent(capsys):
    """浏览器路径只抓得到可用积分，没有 total 时不要打印一个假的「当前总积分」。"""
    from api.result import ApiResult
    from cli.commands.score import _print_query

    _print_query(None, ApiResult.ok(74, score=74))
    out = capsys.readouterr().out
    assert "当前可用积分: 74" in out
    assert "当前总积分" not in out


def test_query_output_prints_total_when_present(capsys):
    from api.result import ApiResult
    from cli.commands.score import _print_query

    _print_query(None, ApiResult.ok(74, score=74, total=84))
    out = capsys.readouterr().out
    assert "当前可用积分: 74" in out
    assert "当前总积分: 84" in out
