"""验证 jqtool 内部诊断日志走 log.debug + trade_mode 默认 off 不装装饰器。"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


class TestInternalLogDebug(unittest.TestCase):

    def test_log_relay_removed(self):
        self.assertFalse(hasattr(jqtool, "_log_relay"))

    def test_setup_quant_binds_module_log_and_uses_debug(self):
        """setup_quant 调一次后:log 被绑定 + trade_mode=off 标记存在 + 日志走 log.debug。

        新架构:setup_quant 默认 trade_mode=off,只装日志同步,不装 order_* 装饰器;
        order_* 装饰器要等 enable_trade_mode("test"/"live") 主动调用后才装。
        """
        original_state = (
            jqtool._default_ctx.initialized,
            jqtool._default_ctx.log_obj,
            jqtool._default_ctx.write_func,
            jqtool._default_ctx.log_name,
            jqtool.log,
        )
        fake_log = MagicMock()
        original_debug = fake_log.debug
        fake_write = MagicMock()
        strategy_globals = {
            "order": lambda *args, **kwargs: None,
            "send_message": lambda msg, *args, **kwargs: None,
        }
        try:
            jqtool._default_ctx.initialized = False
            with patch("jqtools.jqtool._find_from_stack", side_effect=lambda name, skip_self=False: fake_log if name == "log" else fake_write), \
                 patch("jqtools.jqtool._walk_caller_frames", side_effect=[[(strategy_globals, "user_code")], [(strategy_globals, "user_code")], [(strategy_globals, "user_code")]]), \
                 patch("atexit.register"):
                jqtool.setup_quant(capture_print=False)

            self.assertIs(jqtool.log, fake_log)
            debug_messages = [call.args[0] for call in original_debug.call_args_list]
            self.assertIn("[jqtool] 日志同步已启用", debug_messages)
            # trade_mode 默认 off 时不装 order_* 装饰器,但会写一条状态标记
            self.assertTrue(
                any("trade_mode='off'" in msg or 'trade_mode="off"' in msg for msg in debug_messages),
                debug_messages
            )
            # 确认 setup_quant 没有装装饰器(order_* 已包装 这条日志不应出现)
            self.assertFalse(any("order_* 已包装" in msg for msg in debug_messages), debug_messages)
        finally:
            (
                jqtool._default_ctx.initialized,
                jqtool._default_ctx.log_obj,
                jqtool._default_ctx.write_func,
                jqtool._default_ctx.log_name,
                jqtool.log,
            ) = original_state

    def test_setup_quant_does_not_touch_remote_bridge(self):
        """setup_quant 只读本地配置：import 阶段零跟单桥/飞书请求。"""
        fake_log = MagicMock()
        fake_write = MagicMock()
        strategy_globals = {
            "order": lambda *args, **kwargs: None,
            "send_message": lambda msg, *args, **kwargs: None,
        }
        jqtool._default_ctx.initialized = False
        try:
            with patch("jqtools.jqtool._find_from_stack", side_effect=lambda name, skip_self=False: fake_log if name == "log" else fake_write), \
                 patch("jqtools.jqtool._walk_caller_frames", side_effect=[[(strategy_globals, "user_code")], [(strategy_globals, "user_code")], [(strategy_globals, "user_code")]]), \
                 patch("jqtools.jqtool._http_post") as mock_http, \
                 patch("atexit.register"):
                jqtool.setup_quant(capture_print=False)
            mock_http.assert_not_called()
        finally:
            jqtool._default_ctx.initialized = False

    def test_enable_trade_mode_live_sim_trade_logs_order_install(self):
        """live + sim_trade 后：只安装 order 装饰器。"""
        original_state = (
            jqtool._default_ctx.initialized,
            jqtool._default_ctx.trade_mode,
            jqtool.log,
        )
        fake_log = MagicMock()
        original_debug = fake_log.debug
        fake_send_message = lambda msg, *args, **kwargs: None  # 无 _push_send_message_wrapped 属性
        strategy_globals = {
            "order": lambda *args, **kwargs: None,
            "send_message": fake_send_message,
            "__name__": "user_code",
        }
        try:
            jqtool._default_ctx.initialized = True  # 假装 setup_quant 已跑
            jqtool._default_ctx.trade_mode = "off"
            jqtool.log = fake_log

            context = SimpleNamespace(run_params=SimpleNamespace(type="sim_trade"))
            # spec 掉 enable_trade_mode:真实四桥里只有 ths/zx 提供它,
            # 裸 MagicMock 会让基础库以为桥接管了模式判断,从而不装装饰器
            fake_bridge = MagicMock(spec=["_install_order_decorators", "push_send_message"])
            with patch("jqtools.jqtool._walk_caller_frames",
                       side_effect=lambda g=strategy_globals: iter([(g, g['__name__'])])), \
                 patch("jqtools.jqtool._resolve_runtime_context", return_value=context), \
                 patch("jqtools.jqtool.is_sim_trade", return_value=True), \
                 patch("jqtools.jqtool._trade", fake_bridge):
                jqtool.enable_trade_mode("live")

            # 装饰器安装必须委托给交易桥
            fake_bridge._install_order_decorators.assert_called_once()
            # live + sim_trade 下不包装 send_message(那是 test/sim 双通道的事)
            fake_bridge.push_send_message.assert_not_called()
            debug_messages = [call.args[0] for call in original_debug.call_args_list]
            self.assertTrue(any("sim_trade" in msg for msg in debug_messages), debug_messages)
        finally:
            (
                jqtool._default_ctx.initialized,
                jqtool._default_ctx.trade_mode,
                jqtool.log,
            ) = original_state


if __name__ == "__main__":
    unittest.main()