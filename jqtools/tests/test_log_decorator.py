"""验证 jqtool._log_decorator 透传 *args, **kwargs 给原版 log 方法。

wrapper 改 *args, **kwargs 透传。**剥离 exc_info / stack_info**：这俩是
Python stdlib logging.exception() 内部塞的 kwarg，JQ 引擎的 log 对象不支持，
透传会 TypeError（实测见 _test_full_features 跑回测时的崩溃）。

覆盖场景：
1. 透传位置参数（单个 msg）
2. 透传关键字参数（extra=）
3. 剥离 exc_info= True（不传给原版，buffer 仍写 msg）
4. 剥离 stack_info= True
5. msg 仍然写到 buffer（不影响现有行为）
6. 多个参数 *args（聚宽 log 可能接的扩展）
7. log.exception 调用链（Python stdlib exception 内部塞 exc_info=True）
"""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


class TestLogDecoratorPassthrough(unittest.TestCase):

    def setUp(self):
        # 保存并替换 buffer 状态
        self._original_buffer = jqtool._default_ctx.buffer.copy()
        jqtool._default_ctx.buffer = []

    def tearDown(self):
        jqtool._default_ctx.buffer = self._original_buffer

    def test_wrapper_passes_positional_msg(self):
        """单个位置参数透传给原版 log 方法。"""
        original = MagicMock(return_value=None)
        wrapped = jqtool._log_decorator("info", original)
        wrapped("hello")

        original.assert_called_once_with("hello")
        # buffer 也写入了
        self.assertEqual(len(jqtool._default_ctx.buffer), 1)
        self.assertIn("hello", jqtool._default_ctx.buffer[0])

    def test_wrapper_passes_extra_kwarg(self):
        """extra= 这种 kwarg 必须透传给原版，不让 TypeError。"""
        original = MagicMock(return_value=None)
        wrapped = jqtool._log_decorator("info", original)
        wrapped("msg with extra", extra={"user_id": 123, "trace": "abc"})

        # 原版接收到完整 kwargs（不报错）
        original.assert_called_once_with("msg with extra", extra={"user_id": 123, "trace": "abc"})
        # buffer 仍然写入 msg
        self.assertEqual(len(jqtool._default_ctx.buffer), 1)
        self.assertIn("msg with extra", jqtool._default_ctx.buffer[0])

    def test_wrapper_strips_exc_info(self):
        """exc_info=True 必须从原版调用剥离（JQ log 不支持，会 TypeError），但 buffer 仍写 msg。

        触发场景：Python stdlib logging.exception() 内部会塞 exc_info=True。
        """
        original = MagicMock(return_value=None)
        wrapped = jqtool._log_decorator("warn", original)
        wrapped("出错了", exc_info=True)

        # 原版被调用但不带 exc_info（被剥离）
        original.assert_called_once_with("出错了")
        # buffer 仍然写入 msg
        self.assertEqual(len(jqtool._default_ctx.buffer), 1)
        self.assertIn("出错了", jqtool._default_ctx.buffer[0])

    def test_wrapper_strips_stack_info(self):
        """stack_info=True 同样要剥离。"""
        original = MagicMock(return_value=None)
        wrapped = jqtool._log_decorator("error", original)
        wrapped("error msg", stack_info=True)

        original.assert_called_once_with("error msg")

    def test_wrapper_passes_multiple_positional_args(self):
        """聚宽 log 偶尔接多个位置参数，透传。"""
        original = MagicMock(return_value=None)
        wrapped = jqtool._log_decorator("info", original)
        wrapped("msg", "arg1", "arg2")

        original.assert_called_once_with("msg", "arg1", "arg2")
        # buffer 仍然只写第一个参数作为 msg
        self.assertEqual(len(jqtool._default_ctx.buffer), 1)
        self.assertIn("msg", jqtool._default_ctx.buffer[0])

    def test_wrapper_simulates_exception_chain(self):
        """模拟 Python stdlib logging.exception 的内部调用链。

        log.exception(msg) → self.error(msg, exc_info=True)
        → error wrapper 调用原版 log.error(msg)
        （我们的 wrapper 已经把 exc_info 剥掉，所以原版只收到 msg）
        """
        # 模拟 JQ log.error 的真实签名（不接 exc_info）
        def fake_jq_error(msg, *args, **kwargs):
            if "exc_info" in kwargs:
                raise TypeError("log() got an unexpected keyword argument 'exc_info'")
            return None

        wrapped = jqtool._log_decorator("error", fake_jq_error)
        # 不应抛 TypeError
        try:
            wrapped("exception msg", exc_info=True)
        except TypeError as e:
            self.fail(f"wrapper 应剥离 exc_info，但仍抛 TypeError: {e}")

        # buffer 仍写入
        self.assertEqual(len(jqtool._default_ctx.buffer), 1)
        self.assertIn("exception msg", jqtool._default_ctx.buffer[0])


if __name__ == "__main__":
    unittest.main()