"""HTTP cancel_backtest 单元测试。

实测抓到的真实请求结构（2026-07-06 trace）：
  POST /algorithm/index/cancel?ajax=1
  Referer: https://www.joinquant.com/algorithm/backtest/detail?backtestId=<id>
  X-Requested-With: XMLHttpRequest
  body: backtestId=<id>&ajax=1&token=<96 hex>

token 来源：detail 页 HTML 里 window.tokenData.value，每个 detail 页独立生成。
所以 cancel_backtest_via_http 必须先 GET detail 页 parse token，再 POST cancel。

测试覆盖：
1. 解析 detail 页 HTML 里的 window.tokenData.value（多种格式：单引号/双引号/带空格）
2. token 缺失时返回 ApiError
3. POST 取消请求结构正确（URL + body + headers）
4. 端到端 mock：mock client.get_text 返回 detail HTML，mock client.post 接收请求，返回成功
"""
import os
import re
import sys
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from transport.backtest import cancel_backtest_via_http
from transport.client import ApiClient
from transport.errors import ApiError


SAMPLE_DETAIL_HTML = """
<html><head>
<script>
window.tokenData = {
    name: "token",
    value: "8095b3dca5f2773d96952c2f7f3c74a1e6e12c7e10b16577695ffdf975fb59382e21f592f93c54a1"
};
</script>
</head><body>...</body></html>
"""


def make_mock_client(get_text_return=None, post_return=None):
    """构造 mock ApiClient，捕获 get_text / post 调用。"""
    client = MagicMock(spec=ApiClient)
    client.api_base = "https://www.joinquant.com"
    client.get_text = MagicMock(return_value=get_text_return or SAMPLE_DETAIL_HTML)
    client.post = MagicMock(return_value=post_return or {"data": {"code": 200, "msg": "ok"}})
    return client


def test_cancel_via_http_returns_token_from_window_token_data():
    """正向：从 detail HTML 解析 window.tokenData.value 拿到 token。"""
    # 通过 mock client 走完整流程
    client = make_mock_client()
    # 注：cancel_backtest_via_http 不直接返回 token，但调用 client.post 时会用到
    cancel_backtest_via_http(client, "abcdef1234567890abcdef1234567890")

    # 验证 client.get_text 被调（拿 detail 页）
    client.get_text.assert_called_once()
    args, kwargs = client.get_text.call_args
    assert "/algorithm/backtest/detail" in args[0]
    assert kwargs.get("params", {}).get("backtestId") == "abcdef1234567890abcdef1234567890"


def test_cancel_via_http_post_correct_url_and_body():
    """POST 请求 URL + body 格式对齐实测抓到的真实请求。"""
    client = make_mock_client()
    cancel_backtest_via_http(client, "c1b9c7eab8267c742f88fc75070fdeac")

    # 验证 client.post 被调
    client.post.assert_called_once()
    args, kwargs = client.post.call_args

    # URL: /algorithm/index/cancel + ajax=1 query
    url = args[0]
    assert url == "/algorithm/index/cancel", f"URL 应为 /algorithm/index/cancel，实际 {url}"

    # body 字段
    body = kwargs.get("data", {})
    assert body.get("backtestId") == "c1b9c7eab8267c742f88fc75070fdeac"
    assert body.get("ajax") == "1"
    # token 是 80 字符 hex（实测：window.tokenData.value 在 detail 页是 80 hex）
    token = body.get("token", "")
    assert re.match(r'^[a-f0-9]{32,128}$', token), f"token 应为 32-128 hex，实际 {token!r}"

    # headers
    headers = kwargs.get("headers", {})
    assert "Referer" in headers
    assert "backtestId=c1b9c7eab8267c742f88fc75070fdeac" in headers["Referer"]
    assert headers.get("X-Requested-With") == "XMLHttpRequest"


def test_cancel_via_http_raises_when_token_missing():
    """detail 页 HTML 不含 window.tokenData → ApiError。"""
    html_no_token = "<html><body>no token here</body></html>"
    client = make_mock_client(get_text_return=html_no_token)
    try:
        cancel_backtest_via_http(client, "abcdef1234567890abcdef1234567890")
        assert False, "应抛 ApiError"
    except ApiError as e:
        assert "token" in str(e).lower() or "tokenData" in str(e), f"错误消息应提及 token，实际 {e}"
    # 不应调 post
    client.post.assert_not_called()


def test_cancel_via_http_handles_single_quote_token_data():
    """变体：tokenData value 用单引号（实测多见）。"""
    # 80 hex 字符
    token_val = "a" * 80
    html_single_quote = f"""<script>
window.tokenData = {{
    name: 'token',
    value: '{token_val}'
}};
</script>"""
    client = make_mock_client(get_text_return=html_single_quote)
    cancel_backtest_via_http(client, "abcdef1234567890abcdef1234567890")
    client.post.assert_called_once()
    body = client.post.call_args.kwargs.get("data", {})
    assert body.get("token") == token_val


def test_cancel_via_http_handles_har_token_format():
    """兼容：HAR trace 抓到的 token 格式（80 hex 紧凑无空格）。"""
    har_token = "a592c6c6a017027a739393d35b2d3280610a5aae197bfd9c7b83fa0d58ae096e26ade1d2aba70a40"
    html = f"""<script>
window.tokenData = {{name: "token", value: "{har_token}"}};
</script>"""
    client = make_mock_client(get_text_return=html)
    cancel_backtest_via_http(client, "abcdef1234567890abcdef1234567890")
    body = client.post.call_args.kwargs.get("data", {})
    assert body.get("token") == har_token
    assert re.match(r'^[a-f0-9]{80}$', body.get("token", ""))


if __name__ == "__main__":
    test_cancel_via_http_returns_token_from_window_token_data()
    test_cancel_via_http_post_correct_url_and_body()
    test_cancel_via_http_raises_when_token_missing()
    test_cancel_via_http_handles_single_quote_token_data()
    test_cancel_via_http_handles_har_token_format()
    print("\nAll tests passed.")
