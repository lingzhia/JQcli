"""验证运行期钩子与交易模式各自独立的安装决策。

- on_strategy_end：首次取得 context 后无条件包装
- send_message：仅 sim_trade 包装，与 trade_mode 无关
- order_*：仅由 enable_trade_mode 决定是否包装
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade
from jqtools.jqtrade_ths import push_send_message


class TestPushSendMessage(unittest.TestCase):

    def setUp(self):
        self._original_trade_mode = jqtool._default_ctx.trade_mode
        self._original_runtime_hooks_installed = getattr(
            jqtool._default_ctx, "runtime_hooks_installed", False
        )
        self._original_log = jqtool.log
        jqtool.log = MagicMock()
        jqtool._default_ctx.trade_mode = "off"
        jqtool._default_ctx.runtime_hooks_installed = False

    def tearDown(self):
        jqtool.log = self._original_log
        jqtool._default_ctx.trade_mode = self._original_trade_mode
        jqtool._default_ctx.runtime_hooks_installed = self._original_runtime_hooks_installed

    def test_call_order_original_then_feishu(self):
        calls = []

        def fake_send_message(msg, *args, **kwargs):
            calls.append(("original", msg))
            return "wechat-ok"

        with patch("jqtools.jqtool.send_feishu", side_effect=lambda m: calls.append(("feishu", m)) or True):
            result = push_send_message(fake_send_message)("hello")

        self.assertEqual(result, "wechat-ok")
        self.assertEqual(calls, [("original", "hello"), ("feishu", "hello")])

    def test_original_return_value_passthrough(self):
        def fake_send_message(msg, *args, **kwargs):
            return {"channel": "wechat", "msg_id": "abc123"}

        with patch("jqtools.jqtool.send_feishu", return_value=True):
            result = push_send_message(fake_send_message)("test")

        self.assertEqual(result, {"channel": "wechat", "msg_id": "abc123"})

    def test_original_exception_still_triggers_feishu(self):
        def fake_send_message(msg, *args, **kwargs):
            raise RuntimeError("wechat api down")

        with patch("jqtools.jqtool.send_feishu", return_value=True) as mock_feishu:
            result = push_send_message(fake_send_message)("alert text")

        self.assertIsNone(result)
        mock_feishu.assert_called_once_with("alert text")

    def test_feishu_exception_returns_original_result(self):
        def fake_send_message(msg, *args, **kwargs):
            return "wechat-success"

        with patch("jqtools.jqtool.send_feishu", side_effect=RuntimeError("feishu api down")):
            result = push_send_message(fake_send_message)("alert text")

        self.assertEqual(result, "wechat-success")

    def test_idempotent_double_wrap(self):
        wrapped_once = push_send_message(_make_fake_send_message())
        self.assertIs(wrapped_once, push_send_message(wrapped_once))

    def test_wrapper_has_push_send_message_wrapped_flag(self):
        wrapped = push_send_message(_make_fake_send_message())
        self.assertTrue(getattr(wrapped, "_push_send_message_wrapped", False))

    def _run_runtime_hooks(self, fake_globals, run_type):
        context = SimpleNamespace(run_params=SimpleNamespace(type=run_type))
        with patch(
            "jqtools.jqtool._walk_caller_frames",
            side_effect=lambda g=fake_globals: iter([(g, g["__name__"])]),
        ), patch(
            # send_message 的包装委托给交易桥 push_send_message,测试里手动挂桥
            "jqtools.jqtool._trade", jqtrade
        ):
            jqtool._default_ctx.runtime_hooks_installed = False
            jqtool._install_runtime_hooks(context)

    def test_runtime_hooks_always_wrap_on_strategy_end_in_backtest(self):
        calls = []

        def original_on_strategy_end(context):
            calls.append(("original", context))

        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(
            _make_fake_order(), fake_send_message, original_on_strategy_end
        )

        self._run_runtime_hooks(fake_globals, "full_backtest")
        context = SimpleNamespace(run_params=SimpleNamespace(type="full_backtest"))
        with patch("jqtools.jqtool.force_flush_log") as mock_flush:
            fake_globals["on_strategy_end"](context)

        self.assertEqual(calls, [("original", context)])
        mock_flush.assert_called_once_with()
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_runtime_hooks_wrap_send_message_only_in_sim_trade(self):
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(_make_fake_order(), fake_send_message)

        self._run_runtime_hooks(fake_globals, "sim_trade")

        self.assertTrue(
            getattr(fake_globals["send_message"], "_push_send_message_wrapped", False)
        )
        self.assertTrue(
            getattr(fake_globals["on_strategy_end"], "_jq_log_flush_wrapped", False)
        )

    def test_runtime_hooks_wait_until_strategy_module_is_loaded(self):
        fake_send_message = _make_fake_send_message()
        fake_globals = {
            "order": _make_fake_order(),
            "send_message": fake_send_message,
            "__name__": "fake_strategy",
        }
        context = SimpleNamespace(run_params=SimpleNamespace(type="sim_trade"))

        with patch(
            "jqtools.jqtool._walk_caller_frames",
            side_effect=lambda g=fake_globals: iter([(g, g["__name__"])]),
        ):
            jqtool._install_runtime_hooks(context)

        # 栈扫描没找到带 initialize 的 globals_dict → 任何 hook 都不装
        self.assertNotIn("on_strategy_end", fake_globals)
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_runtime_hooks_are_idempotent(self):
        fake_globals = _fake_strategy_globals(_make_fake_order(), _make_fake_send_message())

        self._run_runtime_hooks(fake_globals, "sim_trade")
        wrapped_message = fake_globals["send_message"]
        wrapped_end = fake_globals["on_strategy_end"]
        self._run_runtime_hooks(fake_globals, "sim_trade")

        self.assertIs(fake_globals["send_message"], wrapped_message)
        self.assertIs(fake_globals["on_strategy_end"], wrapped_end)

    def _reset_state(self):
        jqtool._default_ctx.initialized = True
        jqtool._default_ctx.trade_mode = "off"
        jqtool._default_ctx.captured_methods = {}
        jqtool._default_ctx.context = None

    def _run_enable_trade_mode(self, fake_globals, mode, *, context=None, is_sim=False):
        mock_dispatch = MagicMock()
        with patch(
            "jqtools.jqtool._walk_caller_frames",
            side_effect=lambda g=fake_globals: iter([(g, g["__name__"])]),
        ), patch(
            "jqtools.jqtool._resolve_runtime_context", return_value=context
        ) as mock_resolve, patch(
            "jqtools.jqtool.is_sim_trade", return_value=is_sim
        ) as mock_is_sim, patch(
            "jqtools.jqtrade_ths._dispatch_to_ths", new=mock_dispatch
        ), patch(
            # 测试环境没有 jqtrade.py(仓库里叫 jqtrade_ths.py),手动挂上桥,
            # 模拟「策略同时上传了基础库 + 交易桥」的线上形态
            "jqtools.jqtool._trade", jqtrade
        ):
            self._reset_state()
            jqtool.enable_trade_mode(mode)
        return mock_resolve, mock_is_sim, mock_dispatch

    def test_default_trade_mode_is_off(self):
        self.assertEqual(jqtool.TRADE_MODE, "off")
        self.assertEqual(jqtool._default_ctx.trade_mode, "off")

    def test_off_does_not_read_context_or_install(self):
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)

        mock_resolve, mock_is_sim, mock_dispatch = self._run_enable_trade_mode(fake_globals, "off")

        mock_resolve.assert_not_called()
        mock_is_sim.assert_not_called()
        mock_dispatch.assert_not_called()
        self.assertIs(fake_globals["order"], fake_order)
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_test_mode_in_backtest_reads_context_and_installs_only_orders(self):
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)
        context = SimpleNamespace(run_params=SimpleNamespace(type="full_backtest"))

        mock_resolve, mock_is_sim, mock_dispatch = self._run_enable_trade_mode(
            fake_globals, "test", context=context, is_sim=False
        )

        # 统一中信语义后:test 也要读 context,才知道自己是回测(真转发)还是模拟盘(降级 off)
        mock_resolve.assert_called_once_with()
        mock_is_sim.assert_called_once_with(context)
        # enable 阶段只装装饰器，不向跟单桥发任何信号
        mock_dispatch.assert_not_called()
        self.assertTrue(getattr(fake_globals["order"], "_push_order_wrapped", False))
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_test_mode_in_sim_trade_degrades_to_off_without_installing(self):
        """模拟盘里调 test:降级回 off,一个装饰器都不装(否则回测信号会打到真账户)。"""
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)
        context = SimpleNamespace(run_params=SimpleNamespace(type="sim_trade"))

        self._run_enable_trade_mode(fake_globals, "test", context=context, is_sim=True)

        self.assertEqual(jqtool._default_ctx.trade_mode, "off")
        self.assertIs(fake_globals["order"], fake_order)
        self.assertFalse(getattr(fake_globals["order"], "_push_order_wrapped", False))

    def test_live_sim_trade_reads_context_and_installs_only_orders(self):
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)
        context = SimpleNamespace(run_params=SimpleNamespace(type="sim_trade"))

        mock_resolve, mock_is_sim, mock_dispatch = self._run_enable_trade_mode(
            fake_globals, "live", context=context, is_sim=True
        )

        mock_resolve.assert_called_once_with()
        mock_is_sim.assert_called_once_with(context)
        mock_dispatch.assert_not_called()
        self.assertTrue(getattr(fake_globals["order"], "_push_order_wrapped", False))
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_live_backtest_reads_context_and_does_not_install(self):
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)
        context = SimpleNamespace(run_params=SimpleNamespace(type="full_backtest"))

        mock_resolve, mock_is_sim, mock_dispatch = self._run_enable_trade_mode(
            fake_globals, "live", context=context, is_sim=False
        )

        mock_resolve.assert_called_once_with()
        mock_is_sim.assert_called_once_with(context)
        mock_dispatch.assert_not_called()
        self.assertIs(fake_globals["order"], fake_order)
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_live_without_context_does_not_install(self):
        fake_order = _make_fake_order()
        fake_send_message = _make_fake_send_message()
        fake_globals = _fake_strategy_globals(fake_order, fake_send_message)

        mock_resolve, mock_is_sim, _ = self._run_enable_trade_mode(
            fake_globals, "live", context=None
        )

        mock_resolve.assert_called_once_with()
        mock_is_sim.assert_not_called()
        self.assertIs(fake_globals["order"], fake_order)
        self.assertIs(fake_globals["send_message"], fake_send_message)

    def test_enable_trade_mode_order_install_is_idempotent(self):
        fake_globals = _fake_strategy_globals(_make_fake_order(), _make_fake_send_message())

        self._run_enable_trade_mode(fake_globals, "test")
        wrapped_order = fake_globals["order"]
        original_message = fake_globals["send_message"]
        self._run_enable_trade_mode(fake_globals, "test")

        self.assertIs(fake_globals["order"], wrapped_order)
        self.assertIs(fake_globals["send_message"], original_message)


class TestSendMessageEntry(unittest.TestCase):
    """jqtool 模块级 send_message 函数:统一发消息入口,从策略 globals 找 send_message 转发。"""

    def setUp(self):
        self._original_log = jqtool.log
        jqtool.log = MagicMock()

    def tearDown(self):
        jqtool.log = self._original_log

    def test_globals_send_message_called_returns_true(self):
        """_find_from_stack 拿到 send_message → 调它 + 返回 True。"""
        mock_send = MagicMock()
        with patch.object(jqtool, '_find_from_stack', return_value=mock_send):
            result = jqtool.send_message("hello", channel='weixin')

        self.assertTrue(result)
        mock_send.assert_called_once_with("hello", channel='weixin')

    def test_globals_missing_returns_false(self):
        """_find_from_stack 拿不到 send_message → 返回 False + log.debug。"""
        with patch.object(jqtool, '_find_from_stack', return_value=None):
            result = jqtool.send_message("hello", channel='weixin')

        self.assertFalse(result)
        jqtool.log.debug.assert_called_once()
        self.assertIn("[send_message]", jqtool.log.debug.call_args.args[0])
        self.assertIn("不可用", jqtool.log.debug.call_args.args[0])

    def test_globals_send_message_raises_returns_false(self):
        """send_message 抛异常 → 返回 False + log.warning,异常不外传。

        用 warning 不用 debug:消息没发出去是真故障,走 debug 等于静默丢告警
        （这条是拆库回灌 zx 版改进时改的）。
        """
        mock_send = MagicMock(side_effect=RuntimeError("wechat api down"))
        with patch.object(jqtool, '_find_from_stack', return_value=mock_send):
            result = jqtool.send_message("hello", channel='weixin')

        self.assertFalse(result)
        jqtool.log.warning.assert_called_once()
        self.assertIn("[send_message]", jqtool.log.warning.call_args.args[0])
        self.assertIn("wechat api down", jqtool.log.warning.call_args.args[0])

    def test_call_with_extra_kwargs_passed_through(self):
        """额外 kwargs 原样透传给策略 globals 里的 send_message。"""
        mock_send = MagicMock()
        with patch.object(jqtool, '_find_from_stack', return_value=mock_send):
            jqtool.send_message("msg", channel='weixin', extra1='x', extra2=42)

        mock_send.assert_called_once_with("msg", channel='weixin', extra1='x', extra2=42)

    def test_call_with_only_msg_no_args(self):
        """只传 msg(不传 channel 等)也能调通,默认走策略侧 send_message 的默认参数。"""
        mock_send = MagicMock()
        with patch.object(jqtool, '_find_from_stack', return_value=mock_send):
            result = jqtool.send_message("hi")

        self.assertTrue(result)
        mock_send.assert_called_once_with("hi")

    def test_recursion_defense_skips_jqtool_self(self):
        """_find_from_stack 命中本模块的 send_message(自己) → 触发重扫栈逻辑。

        验证:fn is send_message 命中 → 内部用 sys._getframe 跳过本模块所有 frame
        重扫栈,直到找到非 jqtool 模块的 send_message(测试环境没有策略模块 globals
        → 重扫后 fn=None → 视为不可用,返回 False)。

        单元测试中不会真触发栈溢出,仅验证 fn is send_message 分支被走到。
        """
        with patch.object(jqtool, '_find_from_stack', return_value=jqtool.send_message):
            result = jqtool.send_message("hi", channel='weixin')

        # 重扫栈找不到非 jqtool 模块的 send_message → 不可用
        self.assertFalse(result, "fn 是自己时重扫栈应找不到策略 send_message,返回 False")
        jqtool.log.debug.assert_called_once()
        self.assertIn("不可用", jqtool.log.debug.call_args.args[0])


def _make_fake_order():
    def fake_order(*args, **kwargs):
        return "order-ok"
    return fake_order


def _make_fake_send_message():
    def fake_send_message(*args, **kwargs):
        return "message-ok"
    return fake_send_message


def _fake_strategy_globals(order, send_message, on_strategy_end=None):
    globals_dict = {
        "order": order,
        "send_message": send_message,
        "initialize": lambda context: None,
        "__name__": "fake_strategy",
    }
    if on_strategy_end is not None:
        globals_dict["on_strategy_end"] = on_strategy_end
    return globals_dict


if __name__ == "__main__":
    unittest.main()
