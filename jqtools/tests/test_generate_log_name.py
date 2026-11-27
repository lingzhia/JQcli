"""验证 jqtool._generate_log_name 文件名生成规则。

格式:
  - sim 模式:     sim_{runtime}    (runtime = 首次启动 YYYYMMDD_HHMM,从 g.jqtool_log_name 缓存跨天复用)
  - backtest 模式: backtest_{runtime}_{start}_{end}_{cash}

sim 模式的 g 缓存机制:
  - JQ 模拟交易每天都自动重启,_default_ctx 内存丢失;但策略模块 globals 的 g 对象
    跨天持久化(sim_trade 由 JQ 引擎序列化保存)
  - 首次生成 sim 文件名时写入 g.jqtool_log_name;后续(无论是否同进程)从 g 读取复用
  - g 不可用时(测试场景):回退到模块级 _sim_log_name_cache,同进程内复用

backtest 模式不走 g 缓存(每次回测独立,文件名带 run_time 用于区分)。

历史格式:
  - 旧: sim_{start}_{end}_{cash}(无 run_time)
  - 旧更早: {mode}_{run_time}_{start}_{end}_{cash}(sim 模式也带 run_time,跨天复用差)
"""

import os
import re
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool


# ============================================================
# 测试夹具
# ============================================================

def _make_context(run_type="full_backtest",
                  start_date="2026-01-01",
                  end_date="2026-06-30",
                  starting_cash=100000):
    """构造一个具备 run_params / portfolio 属性的 fake context。"""
    run_params = SimpleNamespace(
        type=run_type,
        start_date=start_date,
        end_date=end_date,
    )
    portfolio = SimpleNamespace(starting_cash=starting_cash)
    return SimpleNamespace(run_params=run_params, portfolio=portfolio)


def _make_g(jqtool_log_name=None, jqtool_log_name_real=None):
    """构造一个 simple-namespace 风格 g 对象,可预设 jqtool_log_name 模拟跨天持久化。"""
    attrs = {}
    if jqtool_log_name:
        attrs["jqtool_log_name"] = jqtool_log_name
    if jqtool_log_name_real:
        attrs["jqtool_log_name_real"] = jqtool_log_name_real
    return SimpleNamespace(**attrs) if attrs else SimpleNamespace()


# ============================================================
# 测试用例:前缀
# ============================================================

class TestGenerateLogNamePrefix(unittest.TestCase):

    def _assert_prefix(self, name, expected):
        prefix = name.split("_", 1)[0]
        self.assertEqual(prefix, expected, f"expected '{expected}_' prefix, got {name!r}")

    def test_sim_trade_prefix_is_sim(self):
        ctx = _make_context(run_type="sim_trade")
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "sim")

    def test_full_backtest_prefix_is_backtest(self):
        ctx = _make_context(run_type="full_backtest")
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "backtest")

    def test_simple_backtest_prefix_is_backtest(self):
        ctx = _make_context(run_type="simple_backtest")
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "backtest")


# ============================================================
# 测试用例:整体格式
# ============================================================

class TestGenerateLogNameFormat(unittest.TestCase):
    """verify 返回值整体格式。

    sim 模式:   sim_<YYYYMMDD_HHMM>                (runtime = 首次启动时间)
    backtest 模式: backtest_<YYYYMMDD_HHMM>_<start>_<end>_<cash>
    """

    def setUp(self):
        self._original_sim_cache = jqtool._sim_log_name_cache
        self._original_find_g = jqtool._find_from_stack

    def tearDown(self):
        jqtool._sim_log_name_cache = self._original_sim_cache
        jqtool._find_from_stack = self._original_find_g

    def test_sim_filename_structure(self):
        """sim 模式 -> sim_{YYYYMMDD_HHMM}。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None  # g 不可用,走模块级 fallback

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260714_0930"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260714_0930")

    def test_backtest_filename_structure(self):
        """backtest 模式 -> backtest_{YYYYMMDD_HHMM}_{start}_{end}_{cash}。"""
        ctx = _make_context(
            run_type="full_backtest",
            start_date="2026-01-01",
            end_date="2026-06-30",
            starting_cash=50000,
        )
        name = jqtool._generate_log_name(ctx)
        pattern = (
            r"^backtest_"
            r"\d{8}_\d{4}_"
            r"2026-01-01_"
            r"2026-06-30_"
            r"50000$"
        )
        self.assertRegex(name, pattern, f"unexpected format: {name!r}")


# ============================================================
# 测试用例:sim 模式跨天复用(g 对象缓存机制)
# ============================================================

class TestSimLogNameGCaching(unittest.TestCase):
    """sim 模式从 g.jqtool_log_name 读写,跨天自动重启也复用。

    JQ 模拟交易每天都自动重启,进程重启后 _default_ctx.log_name 是空,
    但策略模块 globals 的 g 对象由 JQ 引擎序列化保存 —— 第一次写入的
    log_name 在后续启动时仍能从 g 读出,实现跨天同文件。
    """

    def setUp(self):
        self._original_sim_cache = jqtool._sim_log_name_cache
        self._original_find_g = jqtool._find_from_stack

    def tearDown(self):
        jqtool._sim_log_name_cache = self._original_sim_cache
        jqtool._find_from_stack = self._original_find_g

    def test_first_call_writes_log_name_to_g(self):
        """首次生成 sim 文件名 → 写入 g.jqtool_log_name。"""
        jqtool._sim_log_name_cache = None
        g = _make_g()
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260714_0930"
            name = jqtool._generate_log_name(ctx)

        self.assertEqual(name, "sim_20260714_0930")
        self.assertEqual(g.jqtool_log_name, "sim_20260714_0930")

    def test_second_call_reads_from_g(self):
        """第二次调用 → 直接读 g.jqtool_log_name,不再用 datetime.now。"""
        g = _make_g(jqtool_log_name="sim_20260714_0930")
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="sim_trade")
        # 不 mock datetime:如果代码错误地重新生成,datetime.now 会被用上,生成不同值
        name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260714_0930",
                         f"应从 g 读取,而不是重新生成, got {name!r}")

    def test_g_cache_persists_across_default_ctx_reset(self):
        """模拟跨天重启:_default_ctx.log_name 清空、g.jqtool_log_name 保留 → 复用。

        JQ sim_trade 每天自动重启,新进程内 _default_ctx 是空的;
        但 g 是 JQ 引擎持久化的策略 globals,跨进程保留 jqtool_log_name。
        """
        # 跨天后:模块级 cache 清空(新进程),但 g 仍保留旧值
        jqtool._sim_log_name_cache = None
        g = _make_g(jqtool_log_name="sim_20260714_0930")
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="sim_trade")
        name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260714_0930")

    def test_g_cache_value_preserved_even_if_attrs_changed(self):
        """g.jqtool_log_name 已设 → 即使后续 context 字段变化也复用(不重新生成)。"""
        g = _make_g(jqtool_log_name="sim_20260714_0930")
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        # 不同 start_date/end_date/cash 的 context —— 不应影响文件名
        ctx = _make_context(
            run_type="sim_trade",
            start_date="2099-01-01",
            end_date="2099-12-31",
            starting_cash=999999,
        )
        name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260714_0930")

    def test_fallback_to_module_cache_when_no_g(self):
        """g 不可用 → 模块级 _sim_log_name_cache 兜底(测试场景)。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None  # g 找不到

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260714_0930"
            name1 = jqtool._generate_log_name(ctx)
        # 第二次调用:mock 不同时间,应返回缓存而非重新生成
        with patch("jqtools.jqtool.datetime") as mock_dt2:
            mock_dt2.now.return_value.strftime.return_value = "20260715_1000"
            name2 = jqtool._generate_log_name(ctx)

        self.assertEqual(name1, "sim_20260714_0930")
        self.assertEqual(name2, "sim_20260714_0930",
                         f"应复用模块级缓存,而不是用新 datetime, got {name2!r}")

    def test_g_takes_precedence_over_module_cache(self):
        """g 已有值 → 优先使用 g 而非模块级缓存(模拟从冷启动进程读到 g 的状态)。"""
        jqtool._sim_log_name_cache = "sim_20260101_0000"  # 模块级旧值
        g = _make_g(jqtool_log_name="sim_20260714_0930")  # g 新值(JQ 引擎持久化)
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="sim_trade")
        name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260714_0930",
                         "g 已有 jqtool_log_name 时应优先用 g,不用模块级缓存")


# ============================================================
# 测试用例:backtest 不走 g 缓存
# ============================================================

class TestBacktestDoesNotUseGCache(unittest.TestCase):
    """backtest 模式每次回测独立,不走 g 缓存机制。"""

    def setUp(self):
        self._original_sim_cache = jqtool._sim_log_name_cache
        self._original_find_g = jqtool._find_from_stack

    def tearDown(self):
        jqtool._sim_log_name_cache = self._original_sim_cache
        jqtool._find_from_stack = self._original_find_g

    def test_backtest_does_not_read_g_jqtool_log_name(self):
        """backtest 模式即使 g.jqtool_log_name 已设也忽略(不污染回测文件名)。"""
        jqtool._sim_log_name_cache = None
        g = _make_g(jqtool_log_name="sim_20260714_0930")
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="full_backtest")
        name = jqtool._generate_log_name(ctx)
        self.assertTrue(name.startswith("backtest_"),
                        f"backtest 不应被 g 影响, got {name!r}")
        self.assertNotIn("sim_20260714_0930", name)

    def test_backtest_does_not_write_to_g(self):
        """backtest 模式不应写 g.jqtool_log_name(避免污染跨次回测)。"""
        jqtool._sim_log_name_cache = None
        g = _make_g()
        jqtool._find_from_stack = lambda name: g if name == 'g' else None

        ctx = _make_context(run_type="full_backtest")
        jqtool._generate_log_name(ctx)
        self.assertFalse(hasattr(g, 'jqtool_log_name') and g.jqtool_log_name,
                         "backtest 不应写 g.jqtool_log_name")


# ============================================================
# 测试用例:trade_mode × run_type 命名矩阵(2026-07-18 立)
# ============================================================

class TestNamingMatrix(unittest.TestCase):
    """验证 2 环境 × 3 trade_mode 命名矩阵(共 6 组合)。

    矩阵:
      - 回测 + off/live:  backtest_{runtime}_{start}_{end}_{cash}
      - 回测 + test:      test_{runtime}_{start}_{end}_{cash}
      - 模拟 + off/test:  sim_{runtime}     (g.jqtool_log_name 缓存)
      - 模拟 + live:      simreal_{runtime} (g.jqtool_log_name_real 缓存)
    """

    def setUp(self):
        self._original_sim_cache = jqtool._sim_log_name_cache
        self._original_find_g = jqtool._find_from_stack
        self._original_trade_mode = jqtool._default_ctx.trade_mode

    def tearDown(self):
        jqtool._sim_log_name_cache = self._original_sim_cache
        if hasattr(jqtool, '_simreal_log_name_cache'):
            jqtool._simreal_log_name_cache = None
        jqtool._find_from_stack = self._original_find_g
        jqtool._default_ctx.trade_mode = self._original_trade_mode

    def _assert_prefix(self, name, expected):
        prefix = name.split("_", 1)[0]
        self.assertEqual(prefix, expected, f"expected '{expected}_' prefix, got {name!r}")

    # --- 回测 + off/live → backtest_* ---

    def test_backtest_off_uses_backtest_prefix(self):
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "off"

        ctx = _make_context(run_type="full_backtest", start_date="2026-01-01",
                            end_date="2026-06-30", starting_cash=100000)
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "backtest")
        self.assertIn("2026-01-01_2026-06-30_100000", name)

    def test_backtest_live_uses_backtest_prefix(self):
        """回测 + live(no-op) → 仍 backtest_*(回归:enable_trade_mode('live') 在回测环境不装饰不装)。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "live"

        ctx = _make_context(run_type="full_backtest", start_date="2026-01-01",
                            end_date="2026-06-30", starting_cash=100000)
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "backtest")
        self.assertIn("2026-01-01_2026-06-30_100000", name)

    # --- 回测 + test → test_*(2026-07-18 立,新前缀,每次回测独立) ---

    def test_backtest_test_uses_test_prefix(self):
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "test"

        ctx = _make_context(run_type="full_backtest", start_date="2026-01-01",
                            end_date="2026-06-30", starting_cash=100000)
        name = jqtool._generate_log_name(ctx)
        self._assert_prefix(name, "test")
        self.assertIn("2026-01-01_2026-06-30_100000", name)

    def test_backtest_test_filename_structure(self):
        """test_{runtime}_{start}_{end}_{cash} 完整格式。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "test"

        ctx = _make_context(
            run_type="simple_backtest",
            start_date="2026-05-01",
            end_date="2026-05-03",
            starting_cash=50000,
        )
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1200"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "test_20260718_1200_2026-05-01_2026-05-03_50000")

    def test_backtest_test_does_not_read_g(self):
        """回测 + test 不读 g.jqtool_log_name(避免污染)。"""
        jqtool._sim_log_name_cache = None
        g = _make_g(jqtool_log_name="sim_20260714_0930")
        jqtool._find_from_stack = lambda name: g if name == 'g' else None
        jqtool._default_ctx.trade_mode = "test"

        ctx = _make_context(run_type="full_backtest")
        name = jqtool._generate_log_name(ctx)
        self.assertTrue(name.startswith("test_"),
                        f"回测+test 不应受 g 影响, got {name!r}")
        self.assertNotIn("sim_20260714_0930", name)

    def test_backtest_test_does_not_write_g(self):
        """回测 + test 不写 g.jqtool_log_name(每次回测独立,无跨次复用)。"""
        jqtool._sim_log_name_cache = None
        g = _make_g()
        jqtool._find_from_stack = lambda name: g if name == 'g' else None
        jqtool._default_ctx.trade_mode = "test"

        ctx = _make_context(run_type="full_backtest")
        jqtool._generate_log_name(ctx)
        self.assertFalse(hasattr(g, 'jqtool_log_name') and g.jqtool_log_name,
                         "回测+test 不应写 g.jqtool_log_name")

    # --- 模拟 + off/test → sim_*(回归) ---

    def test_sim_off_uses_sim_prefix(self):
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "off"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1049"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260718_1049")

    def test_sim_test_uses_sim_prefix(self):
        """模拟 + test → 仍 sim_{runtime}(回归保护)。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "test"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1049"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260718_1049")

    # --- 模拟 + live → simreal_*(新,2026-07-18 立) ---

    def test_sim_live_uses_simreal_prefix(self):
        """模拟 + live → simreal_{runtime}(真盘/正常 sim 实盘,区别于 test/off 的 sim_ 复用)。"""
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "live"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1049"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "simreal_20260718_1049")


# ============================================================
# 测试用例:simreal 模式 g 缓存机制
# ============================================================

class TestSimrealLogNameGCaching(unittest.TestCase):
    """sim + live 模式从 g.jqtool_log_name_real 读写,跨天复用。

    与 sim 模式行为对齐,但用独立 g 属性避免与 sim off/test 的 g.jqtool_log_name 互相污染。
    """

    def setUp(self):
        self._original_sim_cache = jqtool._sim_log_name_cache
        self._original_find_g = jqtool._find_from_stack
        self._original_trade_mode = jqtool._default_ctx.trade_mode

    def tearDown(self):
        jqtool._sim_log_name_cache = self._original_sim_cache
        if hasattr(jqtool, '_simreal_log_name_cache'):
            jqtool._simreal_log_name_cache = None
        jqtool._find_from_stack = self._original_find_g
        jqtool._default_ctx.trade_mode = self._original_trade_mode

    def test_first_call_writes_to_g_real(self):
        """首次生成 simreal 文件名 → 写入 g.jqtool_log_name_real。"""
        jqtool._sim_log_name_cache = None
        g = _make_g()
        jqtool._find_from_stack = lambda name: g if name == 'g' else None
        jqtool._default_ctx.trade_mode = "live"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_0930"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "simreal_20260718_0930")
        self.assertEqual(g.jqtool_log_name_real, "simreal_20260718_0930")
        # 不应污染 sim 的 g 字段
        self.assertFalse(hasattr(g, 'jqtool_log_name') and g.jqtool_log_name,
                         "simreal 不应写 g.jqtool_log_name")

    def test_second_call_reads_from_g_real(self):
        """第二次调用 → 读 g.jqtool_log_name_real,不再生成。"""
        g = _make_g(jqtool_log_name_real="simreal_20260718_0930")
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: g if name == 'g' else None
        jqtool._default_ctx.trade_mode = "live"

        ctx = _make_context(run_type="sim_trade")
        name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "simreal_20260718_0930")

    def test_simreal_independent_from_sim_cache(self):
        """simreal 缓存与 sim 缓存完全独立:sim cache 已有值不影响 simreal。"""
        jqtool._sim_log_name_cache = "sim_20260101_0000"  # sim cache 有值
        jqtool._find_from_stack = lambda name: None
        jqtool._default_ctx.trade_mode = "live"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1049"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "simreal_20260718_1049",
                         "simreal 必须独立,不读 sim cache")

    def test_sim_does_not_read_simreal_g_attr(self):
        """sim 模式只读 g.jqtool_log_name,不会误读 g.jqtool_log_name_real。"""
        g = _make_g(jqtool_log_name_real="simreal_20260718_0930")  # g 上只有 simreal
        jqtool._sim_log_name_cache = None
        jqtool._find_from_stack = lambda name: g if name == 'g' else None
        jqtool._default_ctx.trade_mode = "off"

        ctx = _make_context(run_type="sim_trade")
        with patch("jqtools.jqtool.datetime") as mock_dt:
            mock_dt.now.return_value.strftime.return_value = "20260718_1200"
            name = jqtool._generate_log_name(ctx)
        self.assertEqual(name, "sim_20260718_1200",
                         "sim 模式不应误读 g.jqtool_log_name_real")


# ============================================================
# 测试用例:_format_log_filename 子函数
# ============================================================

class TestFormatLogFilename(unittest.TestCase):
    """_format_log_filename 集中处理 backtest 模式的拼接(纯函数,不依赖 g/cache)。

    sim 模式不再走此函数(改用 _get_or_create_sim_log_name),仅保留 backtest 路径测试。
    """

    def test_backtest_mode_includes_run_time(self):
        result = jqtool._format_log_filename(
            mode="backtest",
            run_time="20260714_0930",
            start_date="2026-01-01",
            end_date="2026-06-30",
            starting_cash=100000,
        )
        self.assertEqual(result, "backtest_20260714_0930_2026-01-01_2026-06-30_100000")


if __name__ == "__main__":
    unittest.main()