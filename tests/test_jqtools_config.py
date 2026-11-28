"""jqtools 库配置管理：功能开关驱动、注入、上传参数映射。

守护两条核心约束：
1. 只配置「已开启功能」需要的项，未开启的功能不追问、不注入；
2. 注入只改临时副本，本地 jqtools/ 源文件不动。
"""

import os
import sys

import pytest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cli.commands import setup as setup_cmd  # noqa: E402
from core import jqtools  # noqa: E402

SAMPLE_JQTOOL = '''"""jqtool - 基础库。"""

TRADE_MODE = "off"
LOG_SYNC = True

# 飞书
FEISHU_APP_ID = ""
FEISHU_APP_SECRET = ""
FEISHU_RECEIVE_ID = ""
FEISHU_RECEIVE_ID_TYPE = "chat_id"

def push(msg):
    return msg
'''

SAMPLE_JQTRADE_QMT = '''"""QMT 桥。"""

QMT_SERVER = "127.0.0.1:9999"
API_KEY = ""
QMT_ACCOUNT = ""

def send(order):
    return order
'''


@pytest.fixture()
def home(tmp_path, monkeypatch):
    """隔离 ~/.jqcli，避免读到本机真实配置。"""
    root = tmp_path / "jqcli"
    root.mkdir()
    monkeypatch.setenv("JQCLI_HOME", str(root))
    return root


# ===== 注入 =====

def test_inject_replaces_only_first_occurrence_and_keeps_code():
    source = 'A = ""\nA = ""  # 第二处不动\n'
    out = jqtools.inject_constants(source, {"A": "x"})
    assert out.startswith('A = "x"\n')
    assert out.endswith('A = ""  # 第二处不动\n')


def test_inject_formats_bool_and_number_without_quotes():
    source = "TRADE_MODE = 'off'\nCOUNT = 0\n"
    out = jqtools.inject_constants(source, {"TRADE_MODE": "true", "COUNT": "12"})
    assert "TRADE_MODE = True" in out
    assert "COUNT = 12" in out


def test_inject_escapes_quotes_in_secret():
    out = jqtools.inject_constants('S = ""\n', {"S": 'a"b\\c'})
    assert out.startswith('S = "a\\"b\\\\c"')


def test_build_injections_skips_disabled_features():
    values = {"feishu": "false", "trade_bridge": "false"}
    assert jqtools.build_injections(values) == {}


def test_build_injections_feishu_only_when_enabled():
    values = {
        "feishu": "true",
        "feishu_app_id": "cli_1",
        "feishu_app_secret": "s",
        "feishu_receive_id": "oc_1",
        "trade_bridge": "false",
    }
    injections = jqtools.build_injections(values)
    assert set(injections) == {"jqtool"}
    assert injections["jqtool"]["FEISHU_APP_ID"] == "cli_1"
    assert injections["jqtool"]["FEISHU_RECEIVE_ID_TYPE"] == "chat_id"


def test_build_injections_trade_bridge_uses_selected_vendor():
    values = {"feishu": "false", "trade_bridge": "true", "trade_bridge_vendor": "qmt",
              "qmt_server": "1.2.3.4:9", "qmt_api_key": "k", "qmt_account": "acc"}
    injections = jqtools.build_injections(values)
    assert set(injections) == {"jqtrade"}
    assert injections["jqtrade"] == {
        "QMT_SERVER": "1.2.3.4:9", "API_KEY": "k", "QMT_ACCOUNT": "acc",
    }


def test_build_injections_ths_vendor_uses_ths_keys():
    values = {"trade_bridge": "true", "trade_bridge_vendor": "ths",
              "ths_server": "s", "ths_token": "t"}
    injections = jqtools.build_injections(values)
    assert injections["jqtrade"] == {"THS_SERVER": "s", "THS_TOKEN": "t"}


# ===== 配置完整性 =====

def test_missing_items_ignores_items_with_default():
    values = {"feishu": "true"}
    missing = {item.key for item in jqtools.missing_items("feishu", values)}
    assert missing == {"feishu_app_id", "feishu_app_secret", "feishu_receive_id"}


def test_missing_items_empty_when_feature_disabled():
    assert jqtools.missing_items("feishu", {"feishu": "false"}) == []


def test_disabled_trade_bridge_has_no_active_vendor():
    assert jqtools.active_vendor({"trade_bridge": "false", "trade_bridge_vendor": "qmt"}) is None


# ===== 配置读写 =====

def test_values_roundtrip_in_isolated_home(home):
    jqtools.save_values({"feishu": "true", "feishu_app_id": "cli_1"})
    values = jqtools.read_values()
    assert values["feishu"] == "true"
    assert values["feishu_app_id"] == "cli_1"
    config_file = home / "config.ini"
    assert config_file.exists()
    assert oct(config_file.stat().st_mode & 0o777) == "0o600"


def test_save_values_keeps_other_sections(home):
    config_file = home / "config.ini"
    config_file.write_text("[settings]\nfoo = bar\n", encoding="utf-8")
    jqtools.save_values({"feishu": "true"})
    text = config_file.read_text(encoding="utf-8")
    assert "[settings]" in text and "foo = bar" in text
    assert "[jqtools]" in text


# ===== 只读体检与脱敏 =====

def test_describe_status_reports_features_without_writing(home):
    jqtools.save_values({"feishu": "true"})
    before = (home / "config.ini").read_text(encoding="utf-8")
    status = jqtools.describe_status(jqtools.read_values())
    after = (home / "config.ini").read_text(encoding="utf-8")
    assert before == after
    labels = {feature["id"]: feature for feature in status["features"]}
    assert labels["log_sync"]["enabled"] is True
    assert labels["feishu"]["enabled"] is True
    assert "feishu_app_id" in labels["feishu"]["missing"]


def test_mask_value_hides_secret_body():
    masked = jqtools.mask_value("feishu_app_secret", "abcdefghij")
    assert masked.startswith("abcd")
    assert "efghij" not in masked
    assert jqtools.mask_value("feishu_app_id", "cli_1") == "cli_1"


# ===== 上传：源文件不动 =====

class _FakeClient:
    def __init__(self):
        self.calls = []

    def upload_file(self, path):
        from api.result import ApiResult
        with open(path, "r", encoding="utf-8") as f:
            self.calls.append((os.path.basename(path), f.read()))
        return ApiResult.ok({"ok": True})


def test_upload_injects_into_temp_copy_and_leaves_source_untouched(tmp_path):
    libdir = tmp_path / "jqtools"
    libdir.mkdir()
    (libdir / "jqtool.py").write_text(SAMPLE_JQTOOL, encoding="utf-8")
    (libdir / "jqtrade_qmt.py").write_text(SAMPLE_JQTRADE_QMT, encoding="utf-8")
    values = {"feishu": "true", "feishu_app_id": "cli_x",
              "trade_bridge": "true", "trade_bridge_vendor": "qmt",
              "qmt_server": "5.6.7.8:9", "qmt_api_key": "k", "qmt_account": "acc"}

    client = _FakeClient()
    result = jqtools.upload_libraries(client, values, library_dir=str(libdir))

    names = [name for name, _ in client.calls]
    assert names == ["jqtool.py", "jqtrade.py"]
    bodies = dict(client.calls)
    assert 'FEISHU_APP_ID = "cli_x"' in bodies["jqtool.py"]
    assert 'QMT_SERVER = "5.6.7.8:9"' in bodies["jqtrade.py"]
    assert result["uploaded"] == ["jqtool.py", "jqtrade.py"]
    assert result["failed"] == []
    # 本地源文件保持原样
    assert (libdir / "jqtool.py").read_text(encoding="utf-8") == SAMPLE_JQTOOL


def test_upload_skips_trade_library_when_bridge_off(tmp_path):
    libdir = tmp_path / "jqtools"
    libdir.mkdir()
    (libdir / "jqtool.py").write_text(SAMPLE_JQTOOL, encoding="utf-8")
    (libdir / "jqtrade_qmt.py").write_text(SAMPLE_JQTRADE_QMT, encoding="utf-8")

    client = _FakeClient()
    result = jqtools.upload_libraries(
        client, {"feishu": "false", "trade_bridge": "false"}, library_dir=str(libdir),
    )
    assert result["uploaded"] == ["jqtool.py"]
    assert all(name != "jqtrade.py" for name, _ in client.calls)


# ===== CLI 参数映射 =====

def _args(**kwargs):
    defaults = {"yes": True, "jqtools": True, "jqtools_upload": True,
                "jqtools_feishu": None, "jqtools_trade_bridge": None,
                "jqtools_set": []}
    defaults.update(kwargs)
    return type("Args", (), defaults)()


def test_build_options_maps_bridge_to_feature_and_vendor():
    options, error = setup_cmd._build_options(_args(jqtools_trade_bridge="qmt"))
    assert error == ""
    assert options.jqtools_feature_overrides == {"trade_bridge": True}
    assert options.jqtools_vendor == "qmt"


def test_build_options_bridge_none_disables_feature():
    options, error = setup_cmd._build_options(_args(jqtools_trade_bridge="none"))
    assert error == ""
    assert options.jqtools_feature_overrides == {"trade_bridge": False}
    assert options.jqtools_vendor == ""


def test_build_options_parses_set_flags():
    options, error = setup_cmd._build_options(_args(jqtools_set=["feishu_app_id=cli_9"]))
    assert error == ""
    assert options.jqtools_value_overrides == {"feishu_app_id": "cli_9"}


def test_build_options_rejects_bad_set_flag():
    options, error = setup_cmd._build_options(_args(jqtools_set=["broken"]))
    assert "KEY=VALUE" in error
    assert options.jqtools is True


# ===== 交互：只问已开启功能的配置 =====

def _interactive(answers):
    recorded = []
    queue = list(answers)

    def prompt(message):
        recorded.append(message)
        return queue.pop(0) if queue else ""

    def prompt_password(message):
        recorded.append(message)
        return queue.pop(0) if queue else ""

    return recorded, prompt, prompt_password


def test_stage_interactive_asks_only_enabled_features(home):
    from core import setup_flow

    recorded, prompt, prompt_password = _interactive(
        ["", "n", "y", "qmt", "1.2.3.4:9", "key", "acc"]
    )
    values = setup_flow._interact_jqtools({}, prompt, prompt_password)

    text = "\n".join(recorded)
    assert "飞书告警" in text
    assert "FEISHU" not in text.upper() or "飞书应用 ID" not in text
    assert "飞书应用 ID" not in text          # 飞书关掉后不追问
    assert "QMT 服务端地址" in text
    assert values["trade_bridge"] == "true"
    assert values["trade_bridge_vendor"] == "qmt"
    assert values["feishu"] == "false"
