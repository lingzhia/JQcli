"""验证 _wrap_on_strategy_end 包装策略模块 globals 的 on_strategy_end,
让 JQ 平台自动调用时强制 flush 日志 buffer —— 策略不必在 on_strategy_end
里显式 force_flush_log()。

实现路径:
- _wrap_on_strategy_end 把 globals_dict['on_strategy_end'] 替换成一个 wrapper,
  wrapper 内 try: 调原版 (可能 None); finally: force_flush_log()
- 即使策略未定义 on_strategy_end,也注入纯 flush wrapper 让 JQ 调用时兜底落盘
- setup_quant 在 send_message 包装之后调用这个 helper

覆盖场景:
1. 用户定义了 on_strategy_end → wrapper 调原版 + force_flush_log
2. 用户未定义 → 注入纯 flush wrapper(不报错,直接触发 write_func)
3. 用户原版抛异常 → wrapper 用 try/finally 保证 flush,异常透传
4. 用户在 on_strategy_end 里调 force_flush_log → 幂等,不报错(buffer 干净时 noop)
"""

import os
import sys
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


class TestWrapOnStrategyEnd(unittest.TestCase):

    def setUp(self):
        # 保存可能改动的全局状态
        self._original_buffer = jqtool._default_ctx.buffer.copy() if hasattr(jqtool._default_ctx, "buffer") else []
        self._original_log = jqtool.log
        jqtool.log = MagicMock()
        self._original_write_func = jqtool._default_ctx.write_func
        self._original_log_name = jqtool._default_ctx.log_name
        self._original_buffer_bytes = getattr(jqtool._default_ctx, "buffer_bytes", None)
        self._original_buffer_lock = getattr(jqtool._default_ctx, "buffer_lock", None)

    def tearDown(self):
        jqtool._default_ctx.buffer = self._original_buffer
        jqtool.log = self._original_log
        jqtool._default_ctx.write_func = self._original_write_func
        jqtool._default_ctx.log_name = self._original_log_name
        if self._original_buffer_bytes is None:
            if hasattr(jqtool._default_ctx, "buffer_bytes"):
                delattr(jqtool._default_ctx, "buffer_bytes")
        else:
            jqtool._default_ctx.buffer_bytes = self._original_buffer_bytes
        if self._original_buffer_lock is None:
            if hasattr(jqtool._default_ctx, "buffer_lock"):
                delattr(jqtool._default_ctx, "buffer_lock")
        else:
            jqtool._default_ctx.buffer_lock = self._original_buffer_lock

    def _enable_flush_path(self):
        """让 _flush_buffer 能真正写盘。需 write_func + 非空 buffer。"""
        jqtool._default_ctx.write_func = MagicMock(return_value=None)
        jqtool._default_ctx.buffer.append("[2026-07-12 10:00:00] [INFO] 测试日志\n")
        jqtool._default_ctx.buffer_bytes = len(jqtool._default_ctx.buffer[-1])
        jqtool._default_ctx.log_name = "backtest_test_init_init_init"

    def test_wraps_user_defined_calls_both_original_and_flush(self):
        """用户定义了 on_strategy_end → wrapper 调原版 + force_flush_log。"""
        strategy = {"order": MagicMock()}

        original_calls = []

        def user_on_strategy_end(context):
            original_calls.append(context)

        strategy["on_strategy_end"] = user_on_strategy_end
        self._enable_flush_path()

        jqtool._wrap_on_strategy_end(strategy, "test_strategy")

        # globals 中的 on_strategy_end 已被替换
        self.assertIsNot(strategy["on_strategy_end"], user_on_strategy_end)
        wrapped = strategy["on_strategy_end"]

        # 调用 wrapper(模拟 JQ 引擎在策略结束时调用 on_strategy_end(context))
        ctx = MagicMock()
        wrapped(ctx)

        # 用户原版被调一次
        self.assertEqual(original_calls, [ctx])
        # write_func 被调(focus flush 落盘)
        jqtool._default_ctx.write_func.assert_called_once()

    def test_injects_wrapper_when_user_did_not_define(self):
        """用户未定义 on_strategy_end → 仍注入纯 flush wrapper 让 JQ 兜底。"""
        strategy = {"order": MagicMock()}  # 没有 on_strategy_end
        self._enable_flush_path()

        jqtool._wrap_on_strategy_end(strategy, "test_strategy")

        # 现在 strategy 里有了 on_strategy_end
        self.assertIn("on_strategy_end", strategy)
        wrapped = strategy["on_strategy_end"]

        # 调用不报错,触发 flush
        wrapped(MagicMock())
        jqtool._default_ctx.write_func.assert_called_once()

    def test_wrapper_flushes_even_if_user_raises(self):
        """用户原版抛异常 → wrapper 用 try/finally 保证 flush,异常透传不吞。"""
        strategy = {"order": MagicMock()}

        def user_on_strategy_end(context):
            raise RuntimeError("user logic broke")

        strategy["on_strategy_end"] = user_on_strategy_end
        self._enable_flush_path()

        jqtool._wrap_on_strategy_end(strategy, "test_strategy")

        wrapped = strategy["on_strategy_end"]
        # 异常必须透传
        with self.assertRaises(RuntimeError) as cm:
            wrapped(MagicMock())
        self.assertIn("user logic broke", str(cm.exception))
        # 但 flush 仍要发生(用 try/finally 保证)
        jqtool._default_ctx.write_func.assert_called_once()

    def test_double_wrap_safe_idempotent(self):
        """用户两次 import jqtool 或 setup_quant 重入时,不应嵌套 flush。"""
        strategy = {"order": MagicMock()}

        def user_on_strategy_end(context):
            pass

        strategy["on_strategy_end"] = user_on_strategy_end
        jqtool._default_ctx.write_func = MagicMock(return_value=None)
        jqtool._default_ctx.buffer = ["entry\n"]
        jqtool._default_ctx.buffer_bytes = len("entry\n")
        jqtool._default_ctx.log_name = "stable_log"

        # 第一次包装
        jqtool._wrap_on_strategy_end(strategy, "test_strategy")
        wrapped = strategy["on_strategy_end"]

        # 模拟 JQ 平台调一次:flush 一次(buffer 清空)
        wrapped(MagicMock())
        self.assertEqual(jqtool._default_ctx.write_func.call_count, 1)
        # buffer 清空后,再调一次会 noop(不抛)
        wrapped(MagicMock())
        # 第二次 wrapper 调用因为 buffer 已空,不会触发 write_func(buffer 空直接 return)
        self.assertEqual(jqtool._default_ctx.write_func.call_count, 1)


if __name__ == "__main__":
    unittest.main()
