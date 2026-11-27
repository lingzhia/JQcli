"""验证 _check_feishu_config 启动期配置校验。

动机：飞书配置缺失目前只在调用时才暴露（send_feishu 静默返回 False）。
在 setup_quant() 入口一次性校验，让用户 1 秒定位是哪个变量空。

设计：
- 只判空（不校验格式/占位符）
- 3 项：FEISHU_APP_ID / FEISHU_APP_SECRET / FEISHU_RECEIVE_ID
  （交易桥的 THS_SERVER / ZX_SERVER / API_KEY 归 jqtrade，本模块不管）
- 不 raise，策略运行不受影响
- 通过 _default_ctx.initialized 守门只跑一次（setup_quant 是幂等的）

迁移说明：本测试原在 LingJQcli/tests/test_check_ths_feishu_config.py，
测的是单体 jqtool.py 里含 THS_SERVER / THS_TOKEN 共 5 项的检查。拆库后
配置检查留在基础层且只查飞书三项，THS/ZX 的服务端配置由交易桥自己负责，
故本文件只保留飞书部分。
"""

import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from jqtools import jqtool
from jqtools.jqtool import _default_ctx


# ============================================================
# 夹具：保存 / 恢复配置常量 + log
# ============================================================

_SAVED = {}


def setup_function():
    """备份 FEISHU_* + log，给 log 一个 MagicMock。"""
    _SAVED.clear()
    for name in (
        "FEISHU_APP_ID", "FEISHU_APP_SECRET", "FEISHU_RECEIVE_ID",
    ):
        _SAVED[name] = getattr(jqtool, name)
    jqtool.log = MagicMock()
    # 清掉 initialized 守门（如果上一次测试 setup_quant 跑过）
    _default_ctx.initialized = False


def teardown_function():
    """恢复原始配置 + log。"""
    for name, val in _SAVED.items():
        setattr(jqtool, name, val)
    _default_ctx.initialized = False


def _ok_config():
    """设置 3 项配置为正常值。"""
    jqtool.FEISHU_APP_ID = "cli_real"
    jqtool.FEISHU_APP_SECRET = "secret_real"
    jqtool.FEISHU_RECEIVE_ID = "oc_real"


def _debug_calls():
    return [str(c.args[0]) for c in jqtool.log.debug.call_args_list if c.args]


def _error_calls():
    return [str(c.args[0]) for c in jqtool.log.error.call_args_list if c.args]


# ============================================================
# 全配置正常
# ============================================================

def test_all_config_present_logs_debug_per_item():
    """3 项都填 → 每项一条 debug ✓，不报 error。"""
    _ok_config()
    jqtool._check_feishu_config()
    calls = _debug_calls()
    assert any("FEISHU_APP_ID" in c and "✓" in c for c in calls)
    assert any("FEISHU_APP_SECRET" in c and "✓" in c for c in calls)
    assert any("FEISHU_RECEIVE_ID" in c and "✓" in c for c in calls)
    assert not _error_calls()


def test_feishu_secret_not_visible_in_debug_log():
    """FEISHU_APP_SECRET 不能泄露到日志（只 ✓）。"""
    _ok_config()
    jqtool.FEISHU_APP_SECRET = "super-secret-app-secret"
    jqtool._check_feishu_config()
    debug_text = " ".join(_debug_calls())
    assert "super-secret-app-secret" not in debug_text


# ============================================================
# 缺项 → error
# ============================================================

def test_feishu_app_id_empty_logs_error():
    _ok_config()
    jqtool.FEISHU_APP_ID = ""
    jqtool._check_feishu_config()
    assert any("FEISHU_APP_ID" in c and "空" in c for c in _error_calls())


def test_feishu_app_secret_empty_logs_error():
    _ok_config()
    jqtool.FEISHU_APP_SECRET = ""
    jqtool._check_feishu_config()
    assert any("FEISHU_APP_SECRET" in c and "空" in c for c in _error_calls())


def test_feishu_receive_id_empty_logs_error():
    _ok_config()
    jqtool.FEISHU_RECEIVE_ID = ""
    jqtool._check_feishu_config()
    assert any("FEISHU_RECEIVE_ID" in c and "空" in c for c in _error_calls())


def test_all_empty_logs_three_errors():
    """全空 → 3 条 error（每项一条）。"""
    jqtool.FEISHU_APP_ID = ""
    jqtool.FEISHU_APP_SECRET = ""
    jqtool.FEISHU_RECEIVE_ID = ""
    jqtool._check_feishu_config()
    assert len(_error_calls()) == 3


def test_error_message_points_to_jqtool_py():
    """error 文案要指出改哪个文件。"""
    _ok_config()
    jqtool.FEISHU_APP_ID = ""
    jqtool._check_feishu_config()
    assert any("jqtools/jqtool.py" in c for c in _error_calls())


def test_check_does_not_raise():
    """全空也不 raise —— 策略运行不受影响。"""
    jqtool.FEISHU_APP_ID = ""
    jqtool.FEISHU_APP_SECRET = ""
    jqtool.FEISHU_RECEIVE_ID = ""
    jqtool._check_feishu_config()  # 不抛异常即通过
