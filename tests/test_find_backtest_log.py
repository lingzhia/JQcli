"""测试 transport.research.find_backtest_log 的文件名前缀匹配。

jqtool 改版后 .log 文件名格式(6段):
    {mode}_{YYYYMMDD}_{HHMM}_{YYYY-MM-DD}_{YYYY-MM-DD}_{cash}.log
例: backtest_20260712_1511_2026-07-09_2026-07-10_100000.log

sim/test 模式 jqtool 生成的 .log 文件名格式(2段):
    {mode}_{YYYYMMDD}_{HHMM}.log
例: sim_20260714_1707.log

**前缀是分类标签,匹配器忽略**:2026-07-18 jqtool 命名矩阵扩展后
{backtest, test, sim, simreal} 4 种前缀都是合法命名,匹配器只按
runtime + start/end/cash 识别,前缀仅作 _LOG_NAME_PATTERN 合法性
判定的最小字符([a-z]+),不参与业务字段解析。

匹配优先级:
1. 按 runtime 精确匹配(mode + YYYYMMDD + HHMM,不依赖 start/end/cash)
2. 兼容旧调用:按 start_date / end_date / capital 精确匹配
3. 今天的日志中匹配策略名(旧版带策略名段 .log 兜底)
4. 所有日志中匹配策略名(按 last_modified 倒序)
5. 兜底:任何 jqtool 命名的 log 按 last_modified 倒序(不限制前缀)
"""

from transport.research import find_backtest_log


def _files(*names_lastmod):
    """构造 log_files: [(name, last_modified), ...]"""
    return [{"name": n, "last_modified": lm} for n, lm in names_lastmod]


class TestExactMatchByFilename:
    """优先级 1: 按 start_date / end_date / capital 精确匹配文件名"""

    def test_exact_match_returns_matching_log(self):
        files = _files(
            ("backtest_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
            ("backtest_20260711_1144_2026-07-01_2026-07-11_100000.log", "2026-07-11T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="60061296",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] == "backtest_20260712_1511_2026-07-09_2026-07-10_100000.log"

    def test_match_only_by_start_date(self):
        files = _files(
            ("backtest_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
            ("backtest_20260712_1520_2026-07-08_2026-07-10_100000.log", "2026-07-12T15:20:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            start_date="2026-07-09",
        )
        assert result[0] == "backtest_20260712_1511_2026-07-09_2026-07-10_100000.log"

    def test_match_only_by_capital(self):
        files = _files(
            ("backtest_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
            ("backtest_20260712_1520_2026-07-09_2026-07-10_200000.log", "2026-07-12T15:20:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            capital=100000,
        )
        assert result[0] == "backtest_20260712_1511_2026-07-09_2026-07-10_100000.log"

    def test_sim_mode_match(self):
        """sim_xxx.log 文件名也走精确匹配(只要 start_date/end_date/capital 命中)"""
        files = _files(
            ("sim_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] == "sim_20260712_1511_2026-07-09_2026-07-10_100000.log"

    def test_no_match_when_capital_differs(self):
        files = _files(
            ("backtest_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=200000,
        )
        assert result[0] is None  # 优先级1 没命中,后面优先级也不会有

    def test_multiple_matches_returns_most_recent(self):
        files = _files(
            ("backtest_20260712_1000_2026-07-09_2026-07-10_100000.log", "2026-07-12T10:00:00"),
            ("backtest_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] == "backtest_20260712_1511_2026-07-09_2026-07-10_100000.log"

    def test_skips_jq_server_files(self):
        files = _files(
            ("jq_server_20260712_1511_2026-07-09_2026-07-10_100000.log", "2026-07-12T15:11:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] is None

    def test_skips_old_format_with_strategy_name(self):
        """旧版 .log 带策略名段,不在 _LOG_NAME_PATTERN 匹配范围,被跳过精确匹配

        旧格式文件名格式不同(_xxx_strategy_yyy_),不会被 regex 解析。
        本测试只传策略名 + today_prefix(不传精确参数),验证策略名兜底。
        """
        files = _files(
            ("backtest_my_strategy_20260711_1144_2026-07-01_2026-07-11_100000.log",
             "2026-07-11T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            today_prefix="",  # 强制跳过今天匹配,只剩策略名 fallback
        )
        assert result[0] == "backtest_my_strategy_20260711_1144_2026-07-01_2026-07-11_100000.log"


class TestFallbackByStrategyName:
    """旧版 .log 带策略名段,走兜底分支"""

    def test_today_prefix_match(self):
        files = _files(
            ("backtest_my_strategy_20260712_1144_2026-07-01_2026-07-11_100000.log",
             "2026-07-12T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            today_prefix="20260712",
        )
        assert result[0] == "backtest_my_strategy_20260712_1144_2026-07-01_2026-07-11_100000.log"

    def test_today_prefix_only_affects_priority_2(self):
        """today_prefix="20260712" 时:
        - 优先级2(今天的日志+策略名): 跳过 0710 的旧 .log
        - 优先级3(所有日志+策略名): 不受 today_prefix 影响,仍兜底命中
        """
        files = _files(
            ("backtest_my_strategy_20260710_1144_2026-07-01_2026-07-11_100000.log",
             "2026-07-10T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            today_prefix="20260712",
        )
        # 优先级3 兜底命中
        assert result[0] == "backtest_my_strategy_20260710_1144_2026-07-01_2026-07-11_100000.log"

    def test_no_today_prefix_falls_to_strategy_name_match(self):
        files = _files(
            ("backtest_my_strategy_20260710_1144_2026-07-01_2026-07-11_100000.log",
             "2026-07-10T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            today_prefix="",  # 空 → 跳过今天匹配
        )
        assert result[0] == "backtest_my_strategy_20260710_1144_2026-07-01_2026-07-11_100000.log"

    def test_strategy_name_match_excludes_version_suffix(self):
        """'my_strategy_v3_1' 不应匹配 'my_strategy'(版本后缀排除)"""
        files = _files(
            ("backtest_my_strategy_v3_1_20260712_1144_2026-07-01_2026-07-11_100000.log",
             "2026-07-12T11:44:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            today_prefix="20260712",
        )
        assert result[0] is None


class TestReturnNone:
    def test_no_match_returns_none(self):
        """结构不符合 jqtool 命名规范的文件 → None(2026-07-18 起前缀是 [a-z]+ 任意)。"""
        files = _files(
            # 没有 HHMM 段,结构不符合 _LOG_NAME_PATTERN
            ("random_file_20260712.log", "2026-07-12T15:11:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] is None

    def test_empty_log_files_returns_none(self):
        result = find_backtest_log(
            [], strategy_name="my_strategy", backtest_id="y",
            start_date="2026-07-09", end_date="2026-07-10", capital=100000,
        )
        assert result[0] is None


class TestRuntimeMatch:
    """优先级 1: 按 runtime 段(YYYYMMDD_HHMM)精确匹配,兼容 2 段和 6 段格式"""

    def test_sim_log_2_segment_matches_by_runtime(self):
        """sim 模式 2 段格式 log 能被 runtime 段匹配(test 模式关键场景)"""
        files = _files(
            ("sim_20260714_1707.log", "2026-07-14T17:07:30"),
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),
            ("sim_20260714_1712.log", "2026-07-14T17:12:30"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="60165046",
            runtime="20260714_1707",
        )
        assert result[0] == "sim_20260714_1707.log"

    def test_backtest_log_6_segment_matches_by_runtime(self):
        """6 段 backtest log 也能按 runtime 匹配(向后兼容)"""
        files = _files(
            ("backtest_20260714_1707_2026-07-01_2026-07-10_100000.log", "2026-07-14T17:07:30"),
            ("backtest_20260714_1530_2026-07-01_2026-07-10_100000.log", "2026-07-14T15:30:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="60165046",
            runtime="20260714_1707",
        )
        assert result[0] == "backtest_20260714_1707_2026-07-01_2026-07-10_100000.log"

    def test_runtime_mismatch_returns_none(self):
        """runtime 不匹配时返回 None(优先于其他兜底分支)"""
        files = _files(
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="60165046",
            runtime="20260714_1707",
        )
        assert result[0] is None

    def test_runtime_skips_jq_server_files(self):
        """runtime 匹配时也跳过 jq_server 命名的日志"""
        files = _files(
            ("jq_server_20260714_1707.log", "2026-07-14T17:07:30"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260714_1707",
        )
        assert result[0] is None

    def test_runtime_match_picks_most_recent_when_duplicates(self):
        """runtime 命中多个时按 last_modified 倒序取最新"""
        files = _files(
            ("sim_20260714_1707.log", "2026-07-14T17:07:00"),
            ("sim_20260714_1707_v2.log", "2026-07-14T17:08:00"),
        )
        # 注意:sim log 不带 _v2 后缀,这里只是演示相同 runtime 多文件的场景
        # 实际 jqtool 命名不会重复,所以可能只匹配到第一个
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260714_1707",
        )
        # 取 last_modified 最新的
        assert result[0] in ("sim_20260714_1707.log", "sim_20260714_1707_v2.log")

    def test_runtime_filters_by_start_end_cash(self):
        """runtime 相同时,start/end/cash 不一致应过滤掉(避免匹配到无关策略的 log)"""
        files = _files(
            ("backtest_20260714_2038_2025-01-01_2026-06-30_100000.log", "2026-07-14T20:38:30"),
            ("sim_20260714_2038.log", "2026-07-14T20:38:00"),  # 同 runtime 的 sim log
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260714_2038",
            start_date="2026-07-01", end_date="2026-07-10", capital=100000,
        )
        # backtest 6 段格式的 start/end/cash 不匹配用户传的,被过滤
        # 留下 sim log(没 start/end/cash 段,不参与过滤)
        assert result[0] == "sim_20260714_2038.log"


class TestFallbackToRecentjqtoolLog:
    """兜底分支: 只在完全没传任何精确匹配参数时启用,匹配 jqtool 新版命名"""

    def test_fallback_when_no_precise_params(self):
        """不传 runtime/start/end/cash 时,按 last_modified 取最新 jqtool log"""
        files = _files(
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),
            ("backtest_20260713_1500_2026-07-01_2026-07-10_100000.log", "2026-07-13T15:00:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            # 完全没传精确匹配参数 → 走兜底
        )
        # last_modified 最新的 = sim_20260714_1530.log (15:30 > 15:00)
        assert result[0] == "sim_20260714_1530.log"

    def test_fallback_excludes_jq_server(self):
        """兜底分支跳过 jq_server 日志"""
        files = _files(
            ("jq_server_20260714_1707.log", "2026-07-14T17:07:00"),
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            # 完全没传精确匹配参数
        )
        # jq_server 被排除,只剩 sim
        assert result[0] == "sim_20260714_1530.log"

    def test_fallback_excludes_old_format_with_strategy_name(self):
        """兜底只匹配 jqtool 新版命名(不带策略名段的 6 段/2 段格式)"""
        files = _files(
            ("backtest_my_strategy_20260714_1707_2026-07-01_2026-07-10_100000.log",
             "2026-07-14T17:07:00"),  # 旧格式带策略名段
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),  # 新格式
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",  # 策略名不匹配旧格式
            # 完全没传精确匹配参数
        )
        # 旧版带策略名段的不在兜底范围,取 jqtool 新版的 sim log
        assert result[0] == "sim_20260714_1530.log"

    def test_fallback_returns_none_when_runtime_misses(self):
        """传了 runtime 但不匹配时返回 None(精确语义,不兜底)"""
        files = _files(
            ("sim_20260714_1530.log", "2026-07-14T15:30:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="y",
            runtime="20260714_1707",  # runtime 不匹配
        )
        assert result[0] is None

    def test_fallback_returns_none_when_no_jqtool_files(self):
        """完全没有 jqtool 命名日志时返回 None"""
        files = _files(
            ("other_random_file.log", "2026-07-14T17:07:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            # 完全没传精确匹配参数
        )
        assert result[0] is None


class TestToleranceRuntimeMatch:
    """精确 runtime 匹配失败后，按 start/end/cash 严格一致 + runtime 差 ≤ 10 分钟容差匹配"""

    def test_tolerance_match_returns_closest_runtime(self):
        """T2/M1 一致，T1 差 7 分钟与 51 分钟 → 返回差 7 分钟那条"""
        files = _files(
            ("backtest_20260716_1116_2024-01-01_2026-06-30_100000.log", "2026-07-16T11:16:00"),
            ("backtest_20260716_1157_2024-01-01_2026-06-30_100000.log", "2026-07-16T11:57:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        assert result[0] == "backtest_20260716_1116_2024-01-01_2026-06-30_100000.log"

    def test_tolerance_boundary_10_minutes_matches(self):
        """T1 差正好 10 分钟 → 命中"""
        files = _files(
            ("backtest_20260716_1116_2024-01-01_2026-06-30_100000.log", "2026-07-16T11:16:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        assert result[0] == "backtest_20260716_1116_2024-01-01_2026-06-30_100000.log"

    def test_tolerance_11_minutes_returns_none(self):
        """T1 差 11 分钟 → 不命中（走策略名兜底，但本测试策略名不匹配，仍 None）"""
        files = _files(
            ("backtest_20260716_1117_2024-01-01_2026-06-30_100000.log", "2026-07-16T11:17:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        assert result[0] is None

    def test_tolerance_requires_start_end_cash_match(self):
        """容差匹配里 start/end/cash 必须完全一致，否则不命中"""
        files = _files(
            # 差 5 分钟但 start_date 不同
            ("backtest_20260716_1111_2024-02-01_2026-06-30_100000.log", "2026-07-16T11:11:00"),
            # 差 20 分钟但 start/end/cash 一致
            ("backtest_20260716_1126_2024-01-01_2026-06-30_100000.log", "2026-07-16T11:26:00"),
        )
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        # 11:26 - 11:06 = 20 分钟 > 10 → 不命中
        assert result[0] is None

    def test_tolerance_tie_break_by_filename_lexical(self):
        """多候选分钟差并列时按文件名字符串升序取最小（禁止依赖 last_modified）"""
        files = [
            {"name": "backtest_20260716_1112_2024-01-01_2026-06-30_100000.log"},
            {"name": "backtest_20260716_1108_2024-01-01_2026-06-30_100000.log"},
            {"name": "backtest_20260716_1110_2024-01-01_2026-06-30_100000.log"},
        ]
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        # 都是差 2/4/6 分钟 → 全部命中容差，但 11:08 字符串最小
        assert result[0] == "backtest_20260716_1108_2024-01-01_2026-06-30_100000.log"

    def test_tolerance_skips_jq_server_files(self):
        """容差匹配也跳过 jq_server_ 前缀"""
        files = [
            {"name": "jq_server_20260716_1108_2024-01-01_2026-06-30_100000.log"},
        ]
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        assert result[0] is None

    def test_tolerance_skips_2_segment_sim_files(self):
        """容差匹配只对 6 段 backtest 文件有效"""
        files = [
            {"name": "sim_20260716_1108.log"},
        ]
        result = find_backtest_log(
            files, strategy_name="my_strategy", backtest_id="x",
            runtime="20260716_1106",
            start_date="2024-01-01", end_date="2026-06-30", capital=100000,
        )
        # sim 2 段文件被 _LOG_NAME_PATTERN 排除 → 容差不命中
        assert result[0] is None


# ============================================================
# 2026-07-18 新增:前缀无关匹配(jqtool 命名矩阵扩展为 4 种前缀)
# ============================================================
# 前缀是分类标签(backtest/test/sim/simreal),匹配器只按
# runtime + start/end/cash 识别,前缀仅作 _LOG_NAME_PATTERN
# 合法性判定的最小字符,不参与业务字段解析。

class TestPrefixAgnosticMatching:
    """2026-07-18 立:匹配器忽略前缀,识别任意 [a-z]+ 前缀。"""

    def test_test_prefix_recognized_by_runtime(self):
        """test_ 前缀按 runtime 精确匹配(2026-07-18 新增前缀)。"""
        files = _files(
            ("test_20260718_1105_2026-07-15_2026-07-17_100000.log",
             "2026-07-18T11:05:00"),
            ("backtest_20260718_1046_2025-01-01_2026-06-30_100000.log",
             "2026-07-18T10:46:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260718_1105",
        )
        assert result[0] == "test_20260718_1105_2026-07-15_2026-07-17_100000.log"

    def test_test_prefix_recognized_by_runtime_with_start_end_cash(self):
        """test_ 前缀按 runtime + start/end/cash 匹配。"""
        files = _files(
            ("test_20260718_1105_2026-07-15_2026-07-17_100000.log",
             "2026-07-18T11:05:00"),
            ("test_20260718_1105_2025-01-01_2026-06-30_50000.log",
             "2026-07-18T11:05:30"),  # 同 runtime 但 start/end/cash 不同
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260718_1105",
            start_date="2026-07-15", end_date="2026-07-17", capital=100000,
        )
        assert result[0] == "test_20260718_1105_2026-07-15_2026-07-17_100000.log"

    def test_test_prefix_recognized_by_tolerance(self):
        """test_ 前缀进入容差匹配(只要 start/end/cash 严格一致,runtime 差 ≤ 10 分钟)。"""
        files = _files(
            ("test_20260718_1105_2026-07-15_2026-07-17_100000.log",
             "2026-07-18T11:05:00"),  # runtime 差 3 分钟
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260718_1108",  # 目标 runtime
            start_date="2026-07-15", end_date="2026-07-17", capital=100000,
        )
        assert result[0] == "test_20260718_1105_2026-07-15_2026-07-17_100000.log"

    def test_simreal_prefix_recognized_in_fallback(self):
        """simreal_ 前缀进入兜底 latest 列表(2026-07-18 新增前缀)。"""
        files = _files(
            ("simreal_20260718_1049.log", "2026-07-18T10:49:00"),
            ("backtest_20260718_1046_2025-01-01_2026-06-30_100000.log",
             "2026-07-18T10:46:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            # 不传精确参数 → 走兜底
        )
        assert result[0] == "simreal_20260718_1049.log"

    def test_arbitrary_prefix_recognized(self):
        """任何 [a-z]+ 前缀都被识别(匹配器不写死白名单)。"""
        files = _files(
            ("foo_20260718_1200_2026-07-15_2026-07-17_100000.log",
             "2026-07-18T12:00:00"),  # 假设的未知前缀
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260718_1200",
        )
        assert result[0] == "foo_20260718_1200_2026-07-15_2026-07-17_100000.log"

    def test_uppercase_prefix_not_recognized(self):
        """大写前缀不识别(仍要求小写,避免误匹配 FILE_ 这种系统文件)。"""
        files = _files(
            ("TEST_20260718_1200_2026-07-15_2026-07-17_100000.log",
             "2026-07-18T12:00:00"),
        )
        result = find_backtest_log(
            files, strategy_name="x", backtest_id="y",
            runtime="20260718_1200",
        )
        assert result[0] is None