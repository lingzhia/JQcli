"""验证 jqtool.send_feishu 飞书 OpenAPI im/v1/messages 发送。

调用链:
1. POST /open-apis/auth/v3/tenant_access_token/internal   拿 token
2. POST /open-apis/im/v1/messages?receive_id_type=...     发消息

覆盖场景:
1. 未配置 APP_ID/APP_SECRET/RECEIVE_ID -> False
2. token 获取失败(网络/服务端) -> False
3. token 获取成功 + 消息发送成功 -> True
4. token 缓存:第二次调用不重新拿 token
5. 消息发送业务 code != 0 -> False
6. 中文/emoji payload 编码正确(ensure_ascii=False)
7. 显式参数覆盖模块常量(全部 4 个)
8. URL 含正确 receive_id_type
9. Authorization 头含 Bearer token
"""

import json
import os
import sys
import time
import unittest
from io import BytesIO
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


# 清防护缓存,避免不同测试间同 msg 被去重拦截
# (test_send_feishu.py 测的是 send_feishu 真实发飞书行为,不需要防护干扰)
def _clear_feishu_protection_state():
    jqtool._feishu_recent_msgs.clear()
    jqtool._feishu_recent_ts.clear()
    jqtool._feishu_cache.token = ""
    jqtool._feishu_cache.expires_at = 0.0


_clear_feishu_protection_state()


TOKEN_URL = "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
MSG_URL_PREFIX = "https://open.feishu.cn/open-apis/im/v1/messages"


def _mock_response(body_dict, status=200):
    resp = MagicMock()
    resp.read = MagicMock(return_value=json.dumps(body_dict).encode("utf-8"))
    resp.__enter__ = MagicMock(return_value=resp)
    resp.__exit__ = MagicMock(return_value=False)
    return resp


class _UrlRouter:
    """模拟飞书 OpenAPI:按 URL 路由到 token endpoint 或 message endpoint。"""

    def __init__(self,
                 token_response=None,
                 token_error=None,
                 msg_response=None,
                 msg_error=None):
        self.token_response = token_response or {"code": 0, "tenant_access_token": "t-1234", "expire": 7200}
        self.token_error = token_error
        self.msg_response = msg_response or {"code": 0, "msg_id": "om_test_001"}
        self.msg_error = msg_error
        self.calls = []  # 记录每次调用的 URL 和 payload

    def __call__(self, req, timeout=None):
        self.calls.append({
            "url": req.full_url,
            "data": req.data,
            "headers": dict(req.header_items()),
            "timeout": timeout,
        })
        if self.token_error:
            if req.full_url == TOKEN_URL:
                raise self.token_error
        if self.msg_error:
            if req.full_url.startswith(MSG_URL_PREFIX):
                raise self.msg_error
        if req.full_url == TOKEN_URL:
            return _mock_response(self.token_response)
        if req.full_url.startswith(MSG_URL_PREFIX):
            return _mock_response(self.msg_response)
        raise AssertionError(f"unexpected URL: {req.full_url}")


class TestSendFeishuMsg(unittest.TestCase):

    def setUp(self):
        self._original_log = jqtool.log
        jqtool.log = MagicMock()
        self._original_app_id = jqtool.FEISHU_APP_ID
        self._original_app_secret = jqtool.FEISHU_APP_SECRET
        self._original_receive_id = jqtool.FEISHU_RECEIVE_ID
        self._original_receive_id_type = jqtool.FEISHU_RECEIVE_ID_TYPE
        self._original_token = jqtool._feishu_cache.token
        self._original_token_expires = jqtool._feishu_cache.expires_at
        self._original_recent_msgs = dict(jqtool._feishu_recent_msgs)
        self._original_recent_ts = list(jqtool._feishu_recent_ts)
        # 默认有完整配置 + token 缓存清空 + 防护缓存清空(避免同 msg 跨测试被去重)
        jqtool.FEISHU_APP_ID = "cli_test_app_id"
        jqtool.FEISHU_APP_SECRET = "test_app_secret"
        jqtool.FEISHU_RECEIVE_ID = "ou_test_receive"
        jqtool.FEISHU_RECEIVE_ID_TYPE = "open_id"
        jqtool._feishu_cache.token = ""
        jqtool._feishu_cache.expires_at = 0.0
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_ts.clear()

    def tearDown(self):
        jqtool.log = self._original_log
        jqtool.FEISHU_APP_ID = self._original_app_id
        jqtool.FEISHU_APP_SECRET = self._original_app_secret
        jqtool.FEISHU_RECEIVE_ID = self._original_receive_id
        jqtool.FEISHU_RECEIVE_ID_TYPE = self._original_receive_id_type
        jqtool._feishu_cache.token = self._original_token
        jqtool._feishu_cache.expires_at = self._original_token_expires
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_msgs.update(self._original_recent_msgs)
        jqtool._feishu_recent_ts.clear()
        for ts in self._original_recent_ts:
            jqtool._feishu_recent_ts.append(ts)

    # --- 1. 配置缺失 ---
    def test_missing_app_id_returns_false(self):
        jqtool.FEISHU_APP_ID = ""
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        self.assertEqual(router.calls, [])

    def test_missing_app_secret_returns_false(self):
        jqtool.FEISHU_APP_SECRET = ""
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        self.assertEqual(router.calls, [])

    def test_missing_receive_id_returns_false(self):
        jqtool.FEISHU_RECEIVE_ID = ""
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        self.assertEqual(router.calls, [])

    # --- 2. token 获取失败 ---
    def test_token_fetch_failure_returns_false(self):
        from urllib.error import URLError
        router = _UrlRouter(token_error=URLError("network down"))
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        # 只调用了 token endpoint,没调 message
        self.assertEqual(len(router.calls), 1)
        self.assertEqual(router.calls[0]["url"], TOKEN_URL)

    def test_token_response_code_nonzero_returns_false(self):
        router = _UrlRouter(token_response={"code": 10003, "msg": "invalid app secret"})
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        self.assertEqual(len(router.calls), 1)
        self.assertEqual(router.calls[0]["url"], TOKEN_URL)

    # --- 3. token + 消息全成功 ---
    def test_success_returns_true(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hello")
        self.assertTrue(result)
        self.assertEqual(len(router.calls), 2)
        self.assertEqual(router.calls[0]["url"], TOKEN_URL)
        self.assertTrue(router.calls[1]["url"].startswith(MSG_URL_PREFIX))

    # --- 4. token 缓存:第二次调用不重新拿 token ---
    def test_token_is_cached_across_calls(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            jqtool.send_feishu("first")
            jqtool.send_feishu("second")
        # 3 次调用:第一次拿 token + 发消息,第二次只发消息
        self.assertEqual(len(router.calls), 3)
        self.assertEqual(router.calls[0]["url"], TOKEN_URL)
        self.assertTrue(router.calls[1]["url"].startswith(MSG_URL_PREFIX))
        self.assertTrue(router.calls[2]["url"].startswith(MSG_URL_PREFIX))

    def test_token_refreshed_when_expired(self):
        # 模拟 token 已过期
        jqtool._feishu_cache.token = "t-old-expired"
        jqtool._feishu_cache.expires_at = time.time() - 100
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            jqtool.send_feishu("hi")
        # 应该重新拿 token
        self.assertEqual(router.calls[0]["url"], TOKEN_URL)

    # --- 5. 消息业务失败 ---
    def test_message_business_failure_returns_false(self):
        router = _UrlRouter(msg_response={"code": 230020, "msg": "receive_id invalid"})
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)

    def test_message_send_network_error_returns_false(self):
        from urllib.error import HTTPError
        router = _UrlRouter(msg_error=HTTPError(
            "http://x", 500, "Internal Server Error", {}, BytesIO(b"err")
        ))
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)

    # --- 6. 中文/emoji 编码 ---
    def test_chinese_emoji_payload_uses_ensure_ascii_false(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu("测试 🚀 emoji")
        self.assertTrue(result)
        # 取 message endpoint 的 payload
        msg_call = router.calls[1]
        decoded = msg_call["data"].decode("utf-8")
        # 确保不是 \u 转义
        self.assertIn("测试", decoded)
        self.assertIn("🚀", decoded)
        payload = json.loads(decoded)
        self.assertEqual(payload["msg_type"], "text")
        # content 是 JSON 字符串,里面才是 text
        self.assertEqual(json.loads(payload["content"])["text"], "测试 🚀 emoji")
        self.assertEqual(payload["receive_id"], "ou_test_receive")
        self.assertIn("uuid", payload)

    # --- 7. 显式参数覆盖 ---
    def test_explicit_args_override_constants(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            result = jqtool.send_feishu(
                "hi",
                app_id="cli_explicit",
                app_secret="explicit_secret",
                receive_id="oc_explicit_chat",
                receive_id_type="chat_id",
            )
        self.assertTrue(result)
        # token 请求用显式 app_id/secret
        token_payload = json.loads(router.calls[0]["data"].decode("utf-8"))
        self.assertEqual(token_payload["app_id"], "cli_explicit")
        self.assertEqual(token_payload["app_secret"], "explicit_secret")
        # 消息请求用显式 receive_id + chat_id 类型
        msg_url = router.calls[1]["url"]
        self.assertIn("receive_id_type=chat_id", msg_url)
        msg_payload = json.loads(router.calls[1]["data"].decode("utf-8"))
        self.assertEqual(msg_payload["receive_id"], "oc_explicit_chat")

    # --- 8. URL 含正确 receive_id_type ---
    def test_url_includes_receive_id_type(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            jqtool.send_feishu("hi")
        msg_url = router.calls[1]["url"]
        self.assertIn("receive_id_type=open_id", msg_url)

    # --- 9. Authorization 头 ---
    def test_authorization_header_has_bearer_token(self):
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router):
            jqtool.send_feishu("hi")
        msg_headers = router.calls[1]["headers"]
        self.assertEqual(msg_headers.get("Authorization"), "Bearer t-1234")

    # --- 10. 失败日志走 log.debug ---

    def test_configuration_missing_logs_via_relay(self):
        """配置缺失时,失败原因通过 log.debug 写日志。"""
        jqtool.FEISHU_APP_ID = ""
        router = _UrlRouter()
        with patch("urllib.request.urlopen", side_effect=router), \
             patch("jqtools.jqtool.log") as mock_log:
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        mock_log.debug.assert_called_once()
        self.assertIn("[feishu]", mock_log.debug.call_args.args[0])
        self.assertIn("配置缺失", mock_log.debug.call_args.args[0])

    def test_token_fetch_network_error_logs_via_relay(self):
        """token 获取网络异常时,通过 _http_post 内部 log.debug 写日志。"""
        from urllib.error import URLError
        router = _UrlRouter(token_error=URLError("network down"))
        with patch("urllib.request.urlopen", side_effect=router), \
             patch("jqtools.jqtool.log") as mock_log:
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        mock_log.debug.assert_called_once()
        # _http_post 的 detail 格式: "[HTTP异常] POST <url> 异常: <e>"
        self.assertIn("异常:", mock_log.debug.call_args.args[0])
        self.assertIn("network down", mock_log.debug.call_args.args[0])

    def test_token_response_code_nonzero_logs_via_relay(self):
        """token 服务端 code 非 0 时,通过 _http_post 内部 log.debug 写日志。"""
        router = _UrlRouter(token_response={"code": 10003, "msg": "invalid app secret"})
        with patch("urllib.request.urlopen", side_effect=router), \
             patch("jqtools.jqtool.log") as mock_log:
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        mock_log.debug.assert_called_once()
        self.assertIn("HTTP业务拒绝", mock_log.debug.call_args.args[0])
        self.assertIn("10003", mock_log.debug.call_args.args[0])

    def test_message_send_failure_logs_via_relay(self):
        """消息发送服务端拒绝时,通过 _http_post 内部 log.debug 写日志。"""
        router = _UrlRouter(msg_response={"code": 230020, "msg": "receive_id invalid"})
        with patch("urllib.request.urlopen", side_effect=router), \
             patch("jqtools.jqtool.log") as mock_log:
            result = jqtool.send_feishu("hi")
        self.assertFalse(result)
        mock_log.debug.assert_called_once()
        self.assertIn("HTTP业务拒绝", mock_log.debug.call_args.args[0])
        self.assertIn("230020", mock_log.debug.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
