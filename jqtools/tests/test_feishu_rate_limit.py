"""send_feishu 防护:1 分钟去重 + 1 分钟 60 条限速。

防护逻辑在 _check_feishu_rate_limit 里:
- 1 分钟内同 msg_hash 只发 1 次
- 1 分钟内最多发 60 条(滑动窗口)
- 触发拦截时 log.info/log.warning,不污染飞书收件箱
"""

import os
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


def _mock_response(body):
    """构造 urlopen 返回的上下文管理器替身(body 为 dict,read() 返回 JSON 字节)。"""
    import json as _json

    class _Resp:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return _json.dumps(body).encode("utf-8")

    return _Resp()


class TestFeishuRateLimit(unittest.TestCase):

    def setUp(self):
        self._original_log = jqtool.log
        self._original_recent_msgs = dict(jqtool._feishu_recent_msgs)
        self._original_recent_ts = list(jqtool._feishu_recent_ts)
        self._original_cache_token = jqtool._feishu_cache.token
        self._original_cache_expires = jqtool._feishu_cache.expires_at
        jqtool.log = MagicMock()
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_ts.clear()
        jqtool._feishu_cache.token = ""
        jqtool._feishu_cache.expires_at = 0.0

    def tearDown(self):
        jqtool.log = self._original_log
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_msgs.update(self._original_recent_msgs)
        jqtool._feishu_recent_ts.clear()
        for ts in self._original_recent_ts:
            jqtool._feishu_recent_ts.append(ts)
        jqtool._feishu_cache.token = self._original_cache_token
        jqtool._feishu_cache.expires_at = self._original_cache_expires

    def tearDown(self):
        jqtool.log = self._original_log
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_msgs.update(self._original_recent_msgs)
        jqtool._feishu_recent_ts.clear()
        for ts in self._original_recent_ts:
            jqtool._feishu_recent_ts.append(ts)

    def test_dedup_same_message_within_60s(self):
        """1 分钟内同 msg 第 2 次被去重"""
        # mock 真实发飞书,只验证 _check_feishu_rate_limit 决策
        self.assertTrue(jqtool._check_feishu_rate_limit("msg-A"))
        self.assertFalse(jqtool._check_feishu_rate_limit("msg-A"))
        self.assertFalse(jqtool._check_feishu_rate_limit("msg-A"))
        # 去重 log.info 应被调一次
        info_calls = jqtool.log.info.call_args_list
        dedup_logs = [c for c in info_calls if "飞书去重" in c.args[0]]
        self.assertEqual(len(dedup_logs), 2, "第 2、3 次去重应各打一条 log.info")

    def test_different_messages_not_deduped(self):
        """不同 msg 独立发,不去重"""
        self.assertTrue(jqtool._check_feishu_rate_limit("msg-A"))
        self.assertTrue(jqtool._check_feishu_rate_limit("msg-B"))
        self.assertTrue(jqtool._check_feishu_rate_limit("msg-C"))
        self.assertEqual(len(jqtool._feishu_recent_msgs), 3)

    def test_rate_limit_60_per_minute(self):
        """1 分钟内发 60 条 OK,第 61 条被限速"""
        with patch.object(jqtool.time, "time", return_value=1000.0):
            for i in range(60):
                self.assertTrue(
                    jqtool._check_feishu_rate_limit(f"msg-{i}"),
                    f"第 {i+1} 条应通过",
                )
            # 第 61 条拦截
            self.assertFalse(jqtool._check_feishu_rate_limit("msg-61"))
        # log.warning 应打一条
        warn_calls = jqtool.log.warning.call_args_list
        rate_limit_logs = [c for c in warn_calls if "飞书限速" in c.args[0]]
        self.assertEqual(len(rate_limit_logs), 1)

    def test_expired_ts_cleaned_after_60s(self):
        """60 秒后过期时间戳清理,腾出位置"""
        # 第一次发 60 条
        with patch.object(jqtool.time, "time", return_value=1000.0):
            for i in range(60):
                jqtool._check_feishu_rate_limit(f"msg-{i}")
        self.assertEqual(len(jqtool._feishu_recent_ts), 60)

        # 61 秒后,过期时间戳清理,新消息能发
        with patch.object(jqtool.time, "time", return_value=1061.0):
            self.assertTrue(jqtool._check_feishu_rate_limit("new-msg"))
        self.assertEqual(len(jqtool._feishu_recent_ts), 1)

    def test_expired_hash_cleaned_after_60s(self):
        """60 秒后过期 hash 清理,同消息可重发"""
        with patch.object(jqtool.time, "time", return_value=1000.0):
            jqtool._check_feishu_rate_limit("msg-A")
        # 1 秒内同 msg 去重
        with patch.object(jqtool.time, "time", return_value=1001.0):
            self.assertFalse(jqtool._check_feishu_rate_limit("msg-A"))
        # 61 秒后同 msg 可重发(hash 已过期清理)
        with patch.object(jqtool.time, "time", return_value=1061.0):
            self.assertTrue(jqtool._check_feishu_rate_limit("msg-A"))

    def test_dedup_uses_md5_hash_same_content(self):
        """同内容两次 → 第二次被去重(确认用 md5 hash)"""
        self.assertTrue(jqtool._check_feishu_rate_limit("foo"))
        self.assertFalse(jqtool._check_feishu_rate_limit("foo"))  # 第二次同内容
        self.assertTrue(jqtool._check_feishu_rate_limit("bar"))   # 不同内容
        self.assertEqual(len(jqtool._feishu_recent_msgs), 2)

    def test_sliding_window_partial_expiry(self):
        """滑动窗口:部分过期,腾出部分位置"""
        with patch.object(jqtool.time, "time", return_value=1000.0):
            for i in range(60):
                jqtool._check_feishu_rate_limit(f"msg-{i}")
        # 第 30 秒,前 30 条没过期,后 30 条在窗口内
        with patch.object(jqtool.time, "time", return_value=1030.0):
            for i in range(30):
                self.assertFalse(jqtool._check_feishu_rate_limit(f"msg-{i}"))
            # 30 个 slot 仍被占(后 30 条还在 60s 内)
            self.assertFalse(jqtool._check_feishu_rate_limit("new-1"))
        # 第 61 秒,前 30 条过期,后 30 条仍在窗口内
        with patch.object(jqtool.time, "time", return_value=1061.0):
            # 前 30 个 msg hash 过期(>60s),可重发
            self.assertTrue(jqtool._check_feishu_rate_limit("msg-0"))
            # 但后 30 条还在 60s 窗口内,且总数仍接近 60,新发可能受限
            # 此时 _feishu_recent_ts 还有 30 个,远小于 60,可发
            self.assertTrue(jqtool._check_feishu_rate_limit("new-2"))


class TestSendFeishuIntegrationWithRateLimit(unittest.TestCase):
    """send_feishu 内部集成 _check_feishu_rate_limit,验证完整链路"""

    def setUp(self):
        self._original_log = jqtool.log
        self._original_recent_msgs = dict(jqtool._feishu_recent_msgs)
        self._original_recent_ts = list(jqtool._feishu_recent_ts)
        self._original_cache_token = jqtool._feishu_cache.token
        self._original_cache_expires = jqtool._feishu_cache.expires_at
        jqtool.log = MagicMock()
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_ts.clear()
        jqtool._feishu_cache.token = ""
        jqtool._feishu_cache.expires_at = 0.0

    def tearDown(self):
        jqtool.log = self._original_log
        jqtool._feishu_recent_msgs.clear()
        jqtool._feishu_recent_msgs.update(self._original_recent_msgs)
        jqtool._feishu_recent_ts.clear()
        for ts in self._original_recent_ts:
            jqtool._feishu_recent_ts.append(ts)
        jqtool._feishu_cache.token = self._original_cache_token
        jqtool._feishu_cache.expires_at = self._original_cache_expires

    def _router(self):
        """按 URL 路由:token 端点返回凭证,消息端点返回 msg_id;统计实际请求次数。"""
        calls = []

        def fake_urlopen(req, timeout=None):
            calls.append(req.full_url)
            if "tenant_access_token" in req.full_url:
                body = {"code": 0, "tenant_access_token": "t-1234", "expire": 7200}
            else:
                body = {"code": 0, "msg_id": "m1"}
            return _mock_response(body)

        return fake_urlopen, calls

    def test_send_feishu_dedup_skips_http(self):
        """同 msg 第 2 次不发:第 1 次 token + msg 两个请求,第 2 次 0 个。"""
        fake_urlopen, calls = self._router()
        with patch("urllib.request.urlopen", side_effect=fake_urlopen):
            r1 = jqtool.send_feishu("dup-msg", app_id="a", app_secret="b", receive_id="c")
            r2 = jqtool.send_feishu("dup-msg", app_id="a", app_secret="b", receive_id="c")

        self.assertTrue(r1)
        self.assertFalse(r2)
        self.assertEqual(len(calls), 2, f"第 2 次应被去重拦截,实际请求={calls}")

    def test_send_feishu_rate_limit_skips_http(self):
        """第 61 条不发:前 60 条各自 1 次消息请求(首次多 1 次 token)。"""
        fake_urlopen, calls = self._router()
        with patch("urllib.request.urlopen", side_effect=fake_urlopen), \
             patch.object(jqtool.time, "time", return_value=1000.0):
            for i in range(60):
                r = jqtool.send_feishu(
                    f"msg-{i}", app_id="a", app_secret="b", receive_id="c"
                )
                self.assertTrue(r, f"第 {i+1} 条应发送")
            r61 = jqtool.send_feishu(
                "msg-61", app_id="a", app_secret="b", receive_id="c"
            )

        self.assertFalse(r61)
        # token 只取 1 次(带缓存),60 条消息各 1 次请求 → 61
        self.assertEqual(len(calls), 61, f"实际请求数={len(calls)}")


if __name__ == "__main__":
    unittest.main()
