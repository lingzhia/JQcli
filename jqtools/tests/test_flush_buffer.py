"""验证 jqtool._flush_buffer 在写入失败时保留 buffer 不丢内容。

修复前:_flush_buffer 写入失败时静默吞异常 + _buffer 在 try 之前清空,
导致日志永久丢失且无任何线索。
修复后:写入失败时 _buffer 保留(下次 flush / _add_to_buffer 阈值可重试),
同时 log.debug 一行警告让用户能看到失败原因。

覆盖场景:
1. 写入失败:buffer 不被清空,log.debug 被调且内容含异常信息
2. 写入成功:buffer 被清空,行为不变
3. _buffer 为空 / _write_func 为空:直接 return,不调 write_func
"""

import os
import sys
import threading
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


class _RecordingLock:
    def __init__(self):
        self.enter_count = 0

    def __enter__(self):
        self.enter_count += 1
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class TestFlushBufferFailure(unittest.TestCase):

    def setUp(self):
        # 保存并替换全局状态
        self._original_buffer = jqtool._default_ctx.buffer.copy()
        self._original_write_func = jqtool._default_ctx.write_func
        self._original_log_name = jqtool._default_ctx.log_name
        self._original_buffer_size = jqtool._default_ctx.buffer_size
        self._original_buffer_size_bytes = jqtool._default_ctx.buffer_size_bytes
        self._original_buffer_bytes = getattr(jqtool._default_ctx, "buffer_bytes", None)
        self._original_buffer_lock = getattr(jqtool._default_ctx, "buffer_lock", None)

    def tearDown(self):
        jqtool._default_ctx.buffer = self._original_buffer
        jqtool._default_ctx.write_func = self._original_write_func
        jqtool._default_ctx.log_name = self._original_log_name
        jqtool._default_ctx.buffer_size = self._original_buffer_size
        jqtool._default_ctx.buffer_size_bytes = self._original_buffer_size_bytes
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

    def test_flush_failure_preserves_buffer_for_retry(self):
        """_write_func 抛异常时,_buffer 不应被清空,等下次 flush 重试。"""
        jqtool._default_ctx.buffer = ["entry1\n", "entry2\n"]
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(side_effect=RuntimeError("write failed"))

        with patch("jqtools.jqtool.log") as mock_log:
            jqtool._flush_buffer()

        # write_func 被尝试调(尽管失败)
        jqtool._default_ctx.write_func.assert_called_once()
        # buffer 没被清空,等下次 flush 重试
        self.assertEqual(jqtool._default_ctx.buffer, ["entry1\n", "entry2\n"])
        # log.debug 被调,内容含失败原因
        mock_log.debug.assert_called_once()
        detail = mock_log.debug.call_args.args[0]
        self.assertIn("write failed", detail)

    def test_flush_success_clears_buffer(self):
        """成功路径:write 成功后清空 buffer,行为不变。"""
        jqtool._default_ctx.buffer = ["entry1\n"]
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._flush_buffer()

        jqtool._default_ctx.write_func.assert_called_once()
        # buffer 被清空
        self.assertEqual(jqtool._default_ctx.buffer, [])

    def test_empty_buffer_noop(self):
        """_buffer 为空时不调 write_func。"""
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._flush_buffer()

        jqtool._default_ctx.write_func.assert_not_called()

    def test_no_write_func_noop(self):
        """_write_func 为 None(setup_quant 未调用)时不调 write_func。"""
        jqtool._default_ctx.buffer = ["entry1\n"]
        jqtool._default_ctx.write_func = None

        jqtool._flush_buffer()

        # 不报错,buffer 也不动
        self.assertEqual(jqtool._default_ctx.buffer, ["entry1\n"])

    def test_flush_failure_keeps_buffer_across_multiple_attempts(self):
        """连续多次 flush 失败时,buffer 内容累积(保留之前所有 entry)而非被覆盖。"""
        jqtool._default_ctx.buffer = ["entry1\n"]
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(side_effect=RuntimeError("network down"))

        with patch("jqtools.jqtool.log"):
            # 模拟两次失败 flush
            jqtool._flush_buffer()
            self.assertEqual(jqtool._default_ctx.buffer, ["entry1\n"])
            # 这段时间 _add_to_buffer 又加了新 entry
            jqtool._default_ctx.buffer.append("entry2_during_retry\n")
            jqtool._flush_buffer()

        # 两次失败后 buffer 累积了两个 entry
        self.assertEqual(jqtool._default_ctx.buffer, ["entry1\n", "entry2_during_retry\n"])
        # write_func 被调 2 次
        self.assertEqual(jqtool._default_ctx.write_func.call_count, 2)

    def test_log_context_has_buffer_lock_and_byte_counter(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_lock"))
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_bytes"))
        self.assertIsInstance(jqtool._default_ctx.buffer_lock, type(threading.Lock()))
        self.assertIsInstance(jqtool._default_ctx.buffer_bytes, int)

    def test_add_to_buffer_updates_cached_byte_counter(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_bytes"))
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.buffer_size = 100
        jqtool._default_ctx.buffer_size_bytes = 100
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._add_to_buffer("abc\n")

        self.assertEqual(jqtool._default_ctx.buffer, ["abc\n"])
        self.assertEqual(jqtool._default_ctx.buffer_bytes, 4)
        jqtool._default_ctx.write_func.assert_not_called()

    def test_flush_resets_cached_byte_counter(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_bytes"))
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.buffer_size = 100
        jqtool._default_ctx.buffer_size_bytes = 5
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._add_to_buffer("abc")
        jqtool._add_to_buffer("de")

        jqtool._default_ctx.write_func.assert_called_once()
        self.assertEqual(jqtool._default_ctx.buffer, [])
        self.assertEqual(jqtool._default_ctx.buffer_bytes, 0)

    def test_flush_failure_preserves_cached_byte_counter(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_bytes"))
        jqtool._default_ctx.buffer = ["entry1\n"]
        jqtool._default_ctx.buffer_bytes = len("entry1\n")
        jqtool._default_ctx.log_name = "test_strategy_xxx"
        jqtool._default_ctx.write_func = MagicMock(side_effect=RuntimeError("write failed"))

        with patch("jqtools.jqtool.log"):
            jqtool._flush_buffer()

        self.assertEqual(jqtool._default_ctx.buffer, ["entry1\n"])
        self.assertEqual(jqtool._default_ctx.buffer_bytes, len("entry1\n"))

    def test_add_to_buffer_acquires_buffer_lock(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_lock"))
        lock = _RecordingLock()
        jqtool._default_ctx.buffer_lock = lock
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.buffer_size = 100
        jqtool._default_ctx.buffer_size_bytes = 100
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._add_to_buffer("entry\n")

        self.assertEqual(lock.enter_count, 1)

    def test_flush_buffer_acquires_buffer_lock(self):
        self.assertTrue(hasattr(jqtool._default_ctx, "buffer_lock"))
        lock = _RecordingLock()
        jqtool._default_ctx.buffer_lock = lock
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.write_func = MagicMock(return_value=None)

        jqtool._flush_buffer()

        self.assertEqual(lock.enter_count, 1)


# ============================================================
# log_name 懒生成:setup_quant 不再预生成占位符,首次 flush 时才生成
# ============================================================

class TestFlushBufferLazyLogName(unittest.TestCase):
    """log_name 在 setup_quant 阶段保持空字符串,首次 flush 时懒生成。

    旧实现:setup_quant 生成 'backtest_<run_time>_init_init_init' 占位,
            flush 时检测占位符再重算(占位从未被使用,纯属浪费)。
    新实现:setup_quant 不生成;首次 flush 时:
      - 能拿 context → 生成 log_name + 写入
      - 拿不到 → 持有 buffer 等下次 flush
    """

    def setUp(self):
        self._original_buffer = jqtool._default_ctx.buffer.copy() if hasattr(jqtool._default_ctx, "buffer") else []
        self._original_write_func = jqtool._default_ctx.write_func
        self._original_log_name = jqtool._default_ctx.log_name
        self._original_context = jqtool._default_ctx.context
        self._original_buffer_bytes = getattr(jqtool._default_ctx, "buffer_bytes", None)
        self._original_find = jqtool._find_context_from_stack

    def tearDown(self):
        jqtool._default_ctx.buffer = self._original_buffer
        jqtool._default_ctx.write_func = self._original_write_func
        jqtool._default_ctx.log_name = self._original_log_name
        jqtool._default_ctx.context = self._original_context
        if self._original_buffer_bytes is None:
            if hasattr(jqtool._default_ctx, "buffer_bytes"):
                delattr(jqtool._default_ctx, "buffer_bytes")
        else:
            jqtool._default_ctx.buffer_bytes = self._original_buffer_bytes
        jqtool._find_context_from_stack = self._original_find

    def test_first_flush_generates_log_name_when_context_available(self):
        """log_name 为空 + 栈能拿 context → 首次 flush 生成 log_name 并写入。"""
        from types import SimpleNamespace

        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.log_name = ""  # setup_quant 阶段留空
        jqtool._default_ctx.context = None
        write_func = MagicMock(return_value=None)
        jqtool._default_ctx.write_func = write_func

        ctx = SimpleNamespace(
            run_params=SimpleNamespace(
                type="full_backtest",
                start_date="2026-07-01",
                end_date="2026-07-03",
            ),
            portfolio=SimpleNamespace(starting_cash=10000),
        )
        jqtool._find_context_from_stack = lambda: ctx

        jqtool._default_ctx.buffer.append("[2026-07-12 15:56:51] [jq_quant] 日志同步已启用\n")
        jqtool._default_ctx.buffer_bytes += len(jqtool._default_ctx.buffer[0])

        jqtool._flush_buffer()

        write_func.assert_called_once()
        filename = write_func.call_args[0][0]
        self.assertIn("2026-07-01_2026-07-03_10000", filename)
        self.assertNotIn("init", filename, f"filename 含 init 占位: {filename}")
        self.assertTrue(jqtool._default_ctx.log_name.startswith("backtest_"),
                        f"log_name 未生成: {jqtool._default_ctx.log_name!r}")
        self.assertIs(jqtool._default_ctx.context, ctx)

    def test_first_flush_holds_buffer_when_no_context(self):
        """log_name 为空 + 拿不到 context → 持有 buffer 不写入（等下次 flush）。"""
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.log_name = ""
        jqtool._default_ctx.context = None
        write_func = MagicMock(return_value=None)
        jqtool._default_ctx.write_func = write_func
        jqtool._find_context_from_stack = lambda: None

        jqtool._default_ctx.buffer.append("[2026-07-12 15:56:51] [jq_quant] 日志同步已启用\n")
        jqtool._default_ctx.buffer_bytes += len(jqtool._default_ctx.buffer[0])

        jqtool._flush_buffer()

        # 没有 context 时不写盘,持有 buffer
        write_func.assert_not_called()
        self.assertEqual(jqtool._default_ctx.buffer,
                         ["[2026-07-12 15:56:51] [jq_quant] 日志同步已启用\n"])
        self.assertEqual(jqtool._default_ctx.log_name, "")

    def test_first_flush_uses_cached_context(self):
        """log_name 为空 + _default_ctx.context 已缓存 → 用缓存而非重查栈。

        sim 模式下文件名格式为 sim_{runtime}（首次启动时间）,
        runtime 与 context.start/end/cash 无关。
        """
        from types import SimpleNamespace

        cached_ctx = SimpleNamespace(
            run_params=SimpleNamespace(
                type="sim_trade",
                start_date="2026-07-14",
                end_date="2099-12-31",
            ),
            portfolio=SimpleNamespace(starting_cash=100000),
        )
        # 重置模块级 sim 缓存避免被其它测试污染
        jqtool._sim_log_name_cache = None
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.log_name = ""
        jqtool._default_ctx.context = cached_ctx
        write_func = MagicMock(return_value=None)
        jqtool._default_ctx.write_func = write_func

        # 即使 _find_context_from_stack 返回 None,_flush_buffer 也应用缓存
        jqtool._find_context_from_stack = lambda: None

        jqtool._default_ctx.buffer.append("[2026-07-14 09:30:00] [INFO] 测试\n")
        jqtool._default_ctx.buffer_bytes += len(jqtool._default_ctx.buffer[0])

        jqtool._flush_buffer()

        write_func.assert_called_once()
        filename = write_func.call_args[0][0]
        # sim 模式新格式:sim_{runtime},不依赖 start/end/cash
        self.assertTrue(jqtool._default_ctx.log_name.startswith("sim_"),
                        f"sim 模式未生效: {jqtool._default_ctx.log_name!r}")
        self.assertRegex(jqtool._default_ctx.log_name, r"^sim_\d{8}_\d{4}$",
                         f"sim 文件名应为 sim_YYYYMMDD_HHMM: {jqtool._default_ctx.log_name!r}")

    def test_stable_log_name_flush_unchanged(self):
        """log_name 已是真名 → flush 行为不变（回归保护）。"""
        jqtool._default_ctx.buffer = []
        jqtool._default_ctx.buffer_bytes = 0
        jqtool._default_ctx.log_name = "backtest_20260712_1556_2026-07-01_2026-07-03_10000"
        jqtool._default_ctx.context = MagicMock()
        write_func = MagicMock(return_value=None)
        jqtool._default_ctx.write_func = write_func

        jqtool._default_ctx.buffer.append("[2026-07-01 09:31:00] [INFO] 测试日志\n")
        jqtool._default_ctx.buffer_bytes += len(jqtool._default_ctx.buffer[0])

        jqtool._flush_buffer()

        write_func.assert_called_once()
        content = write_func.call_args[0][1]
        self.assertNotIn("日志文件:", content)
        # log_name 不变
        self.assertEqual(jqtool._default_ctx.log_name,
                         "backtest_20260712_1556_2026-07-01_2026-07-03_10000")


if __name__ == "__main__":
    unittest.main()
