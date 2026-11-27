"""验证 enable_trade_mode 从 off 切到 test 时作废旧 log_name。

背景:之前 log_name 在第一次 log.info 时按 trade_mode='off' 设为
backtest_20260714_1707_... 格式,后续 enable_trade_mode('test') 改 trade_mode
但 log_name 不重生成,导致 test 模式却写 backtest_*.log 文件。

修复:enable_trade_mode 从 'off' 切到 'test'/'live' 时,作废 _default_ctx.log_name,
下次 flush 时按新 mode 重新生成。
"""

import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools import jqtrade_ths as jqtrade


class TestLogNameRegenOnTradeModeChange(unittest.TestCase):

    def setUp(self):
        # 备份 _default_ctx 状态
        self._original_trade_mode = jqtool._default_ctx.trade_mode
        self._original_log_name = jqtool._default_ctx.log_name
        self._original_context = jqtool._default_ctx.context
        self._original_log = jqtool.log
        # log 在 import 阶段是 None,enable_trade_mode 会调 log.debug
        from unittest.mock import MagicMock
        jqtool.log = MagicMock()

    def tearDown(self):
        jqtool._default_ctx.trade_mode = self._original_trade_mode
        jqtool._default_ctx.log_name = self._original_log_name
        jqtool._default_ctx.context = self._original_context
        jqtool.log = self._original_log

    def _make_ctx(self, run_type="full_backtest"):
        run_params = SimpleNamespace(
            type=run_type,
            start_date="2026-01-01",
            end_date="2026-06-30",
        )
        portfolio = SimpleNamespace(starting_cash=100000)
        return SimpleNamespace(run_params=run_params, portfolio=portfolio)

    def test_off_to_test_invalidates_log_name(self):
        """off → test 时清空 log_name,让下次 flush 按 test 模式重新生成。"""
        jqtool._default_ctx.trade_mode = "off"
        jqtool._default_ctx.log_name = "backtest_20260712_1430_2026-01-01_2026-06-30_100000"

        with patch("jqtools.jqtrade_ths._install_order_decorators"):
            jqtool.enable_trade_mode("test")

        self.assertEqual(jqtool._default_ctx.trade_mode, "test")
        self.assertEqual(
            jqtool._default_ctx.log_name, "",
            f"off→test 应清空 log_name,实际:{jqtool._default_ctx.log_name!r}",
        )

    def test_off_to_live_invalidates_log_name(self):
        """off → live 时也清空 log_name(同 test)。"""
        jqtool._default_ctx.trade_mode = "off"
        jqtool._default_ctx.log_name = "backtest_20260712_1430_init_init_init"

        with patch("jqtools.jqtrade_ths._install_order_decorators"):
            jqtool.enable_trade_mode("live")

        self.assertEqual(jqtool._default_ctx.trade_mode, "live")
        self.assertEqual(jqtool._default_ctx.log_name, "")

    def test_test_to_off_keeps_log_name(self):
        """test → off 不动 log_name(没在切到非 off,清空无意义)。"""
        jqtool._default_ctx.trade_mode = "test"
        jqtool._default_ctx.log_name = "sim_20260714_1707"

        jqtool.enable_trade_mode("off")

        self.assertEqual(jqtool._default_ctx.trade_mode, "off")
        # log_name 保持(不强制清空)
        self.assertEqual(jqtool._default_ctx.log_name, "sim_20260714_1707")

    def test_test_to_test_keeps_log_name(self):
        """test → test 不动 log_name。"""
        jqtool._default_ctx.trade_mode = "test"
        jqtool._default_ctx.log_name = "sim_20260714_1707"

        with patch("jqtools.jqtrade_ths._install_order_decorators"):
            jqtool.enable_trade_mode("test")

        self.assertEqual(jqtool._default_ctx.log_name, "sim_20260714_1707")

    def test_no_log_name_no_op(self):
        """log_name 已是空,off → test 不出错。"""
        jqtool._default_ctx.trade_mode = "off"
        jqtool._default_ctx.log_name = ""

        with patch("jqtools.jqtrade_ths._install_order_decorators"):
            jqtool.enable_trade_mode("test")

        self.assertEqual(jqtool._default_ctx.trade_mode, "test")
        self.assertEqual(jqtool._default_ctx.log_name, "")


if __name__ == "__main__":
    unittest.main()